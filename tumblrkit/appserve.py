"""Loopback build, serve and rollback for the Tumblr operation screen.

The screen is not returned without an injected access token. DNS, Tunnel,
Access and Secret files are outside this module.
"""
import argparse
import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from tumblrkit.assistant import Assistant
from tumblrkit.bridge import Bridge
from tumblrkit.tumblr_read import adapter_from_env, TumblrReadAdapter
from tumblrkit.account_runtime import OwnerOAuth, load_owner_blog, register_owner_blog
from tumblrkit.drafts import DraftStore
from tumblrkit.assistant_snapshot import SnapshotStore
from tumblrkit.plan_checkpoint import PlanCheckpoint, CheckpointError
from tumblrkit.discovery_store import DiscoveryStore
from tumblrkit.library import Library
from tumblrkit.media_save import MediaSave, MediaError, Transcoder
from tumblrkit.attachments import AttachmentStore, AttachmentError, MAX_ATTACHMENT_BYTES, MAX_CHAT_MEDIA_BYTES, IMAGE_TYPES

COMMIT_MARK = "__TUMBLR_COMMIT__"
COMMIT_RE = re.compile(r"[0-9a-f]{7,40}\Z")
STATIC_NAMES = ("index.html", "styles.css", "app.js")
RESULT_MEDIA_NAMES = ("result-win.mp4", "result-lose.mp4")
INSTALL_ASSET_NAMES = ("manifest.webmanifest", "assistant-icon.svg")
RELEASE_NAMES = STATIC_NAMES + RESULT_MEDIA_NAMES + INSTALL_ASSET_NAMES
CONTENT_TYPES = {
    "index.html": "text/html; charset=utf-8",
    "styles.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "manifest.webmanifest": "application/manifest+json; charset=utf-8",
    "assistant-icon.svg": "image/svg+xml",
}
COOKIE = "tg_tumblr_session"
SESSION_TTL = 12 * 60 * 60
LOGIN_CSRF_TTL = 10 * 60
# Only existing fixed failure codes may leave the authenticated snapshot handler.
# Provider responses and exception details must never be returned verbatim.
FOLLOWER_SNAPSHOT_ERRORS = frozenset({
    "analytics_request_invalid", "analytics_oauth_not_connected",
    "analytics_owner_readback_invalid", "analytics_owner_not_verified",
    "analytics_followers_not_reported",
    "oauth_not_connected", "oauth_refresh_unavailable", "oauth_refresh_invalid",
    "oauth_refresh_scopes_invalid", "oauth_http_status", "oauth_network_unavailable",
    "oauth_response_too_large", "oauth_response_invalid",
    "oauth_credentials_directory_unavailable", "oauth_credentials_directory_unsafe",
    "oauth_credential_file_unavailable", "oauth_credential_file_unsafe",
    "oauth_credential_invalid", "oauth_directory_unavailable", "oauth_directory_unsafe",
    "oauth_file_symlink", "oauth_file_unsafe", "oauth_file_too_large",
    "oauth_stored_token_invalid", "oauth_stored_scopes_invalid",
    "oauth_token_file_unavailable", "oauth_token_permissions", "oauth_token_invalid",
    "tumblr_auth_expired", "tumblr_permission_denied", "tumblr_rate_limited",
    "tumblr_unavailable", "tumblr_http_status", "tumblr_response_too_large",
    "tumblr_response_invalid", "tumblr_budget_directory_unsafe", "tumblr_budget_symlink",
    "tumblr_budget_file_unsafe", "tumblr_budget_cooldown", "tumblr_budget_exhausted",
    "tumblr_budget_unavailable",
})
LOGIN_PAGE = """<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="dark"><title>Tumblr操作｜ログイン</title><style>body{font-family:system-ui,sans-serif;margin:0;min-height:100vh;display:grid;place-items:center;background:#10121a;color:#f5f6fa;padding:20px}main{width:min(100%,420px);border:1px solid #3a4052;border-radius:18px;background:#1b1e29;padding:28px}h1{font-size:1.45rem}p{color:#b3bbcf;line-height:1.6}label{display:block;margin:20px 0 8px}input{width:100%;box-sizing:border-box;padding:13px;background:#10121a;color:white;border:1px solid #576eac;border-radius:10px;font:inherit}button{width:100%;margin-top:18px;padding:13px;background:#8caaff;color:#10121a;border:0;border-radius:10px;font:inherit;font-weight:700}small{display:block;margin-top:16px;color:#b3bbcf}</style></head><body><main><h1>Tumblr 操作センター</h1><p>Master専用の操作画面です。アクセス用の秘密キーを入力してください。</p><form method="post" action="/session"><label for="token">アクセスキー</label><input id="token" name="token" type="password" autocomplete="off" required minlength="8" maxlength="256"><button type="submit">ログイン</button></form><small>ログイン情報をブラウザの保存領域には記録しません。12時間でセッションが失効します。</small></main></body></html>"""


def _owner_tumblr_adapter(owner_oauth,blog,release):
    """Single reusable Owner account boundary for read and confirmed publish."""
    reader=TumblrReadAdapter(
        blog,owner_oauth.store.access,
        token_provider=owner_oauth.refresh_if_needed)
    from tumblrkit.publisher_runtime import PublisherAdapter
    draft_path=Path(release).resolve().parent.parent / "data" / "drafts.sqlite3"
    reader.publisher=PublisherAdapter(
        blog,DraftStore(draft_path),owner_oauth.publish_access_token,
        read_transport=reader.transport,budget=reader.transport.budget)
    from tumblrkit.engagement_runtime import EngagementAdapter
    reader.engagement=EngagementAdapter(
        blog,DiscoveryStore(owner_oauth.store.folder / "discovery.sqlite3"),
        owner_oauth.publish_access_token,reader.transport,reader.transport.budget)
    return reader


def _bind_owner_adapters(bridge, owner_oauth, blog, release, attachments=None, media=None):
    reader=_owner_tumblr_adapter(owner_oauth,blog,release)
    reader.publisher.attachments=attachments
    reader.publisher.media=media
    bridge.adapters["tumblr"]=reader
    bridge.adapters["engagement"]=reader.engagement


class ServeError(SystemExit):
    pass


def require_commit(commit):
    if not isinstance(commit, str) or COMMIT_RE.fullmatch(commit) is None:
        raise ServeError("INVALID_COMMIT")
    return commit


def require_token(token):
    if not isinstance(token, str) or not 8 <= len(token) <= 256 or not all(char.isprintable() and not char.isspace() for char in token):
        raise ServeError("ACCESS_TOKEN_REQUIRED")
    return token


def loopback_host(host):
    if host == "localhost":
        host = "127.0.0.1"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ServeError("NON_LOOPBACK_BIND_FORBIDDEN") from None
    if not address.is_loopback:
        raise ServeError("NON_LOOPBACK_BIND_FORBIDDEN")
    return host


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _repoint(link, relative):
    temporary = link.with_name(link.name + ".tmp")
    if temporary.is_symlink() or temporary.exists():
        temporary.unlink()
    temporary.symlink_to(relative)
    os.replace(temporary, link)


def _release_commit(release):
    try:
        meta = json.loads((release / "RELEASE.json").read_text(encoding="utf-8"))
        commit = require_commit(meta["commit"])
        files = meta["files"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        raise ServeError("INTEGRITY_MISMATCH") from None
    if not isinstance(files, dict) or set(files) not in (set(STATIC_NAMES),set(STATIC_NAMES + RESULT_MEDIA_NAMES),set(STATIC_NAMES + INSTALL_ASSET_NAMES),set(RELEASE_NAMES)):
        raise ServeError("INTEGRITY_MISMATCH")
    for name in files:
        path = release / name
        if files[name] != _sha256(path):
            raise ServeError("INTEGRITY_MISMATCH")
    html = (release / "index.html").read_text(encoding="utf-8")
    if COMMIT_MARK in html or f'data-commit="{commit}"' not in html:
        raise ServeError("INTEGRITY_MISMATCH")
    return commit


def build_release(app_dir, dest, commit):
    commit = require_commit(commit)
    app_dir = Path(app_dir)
    dest = Path(dest)
    source_html = (app_dir / "index.html").read_text(encoding="utf-8")
    if source_html.count(COMMIT_MARK) < 1:
        raise ServeError("COMMIT_MARK_MISSING")
    release = dest / "releases" / commit
    if release.exists():
        shutil.rmtree(release)
    release.mkdir(parents=True)
    html = source_html.replace(COMMIT_MARK, commit)
    (release / "index.html").write_text(html, encoding="utf-8")
    for name in RELEASE_NAMES[1:]:
        shutil.copyfile(app_dir / name, release / name)
    files = {name: _sha256(release / name) for name in RELEASE_NAMES}
    (release / "RELEASE.json").write_text(
        json.dumps({"commit": commit, "files": files}, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    _release_commit(release)
    current = dest / "current"
    previous = dest / "previous"
    relative = os.path.join("releases", commit)
    if current.is_symlink():
        old = os.readlink(current)
        if old != relative:
            _repoint(previous, old)
    elif previous.is_symlink() or previous.exists():
        previous.unlink()
    _repoint(current, relative)
    (dest / "current-commit.txt").write_text(commit + "\n", encoding="utf-8")
    return release


def rollback_release(dest):
    dest = Path(dest)
    current = dest / "current"
    previous = dest / "previous"
    if not current.is_symlink() or not previous.is_symlink():
        raise ServeError("ROLLBACK_UNAVAILABLE")
    old = os.readlink(current)
    new = os.readlink(previous)
    if old == new or not (dest / new).is_dir():
        raise ServeError("ROLLBACK_UNAVAILABLE")
    commit = _release_commit(dest / new)
    _repoint(current, new)
    _repoint(previous, old)
    (dest / "current-commit.txt").write_text(commit + "\n", encoding="utf-8")
    return commit


def release_status(release):
    release = Path(release)
    if release.is_symlink() or release.is_dir():
        commit = _release_commit(release)
    else:
        raise ServeError("INTEGRITY_MISMATCH")
    return {"service": "tumblr-operation-app", "commit": commit, "ui": "authenticated"}


def _authenticated_scope(handler):
    """Return a server-derived scope only for an authenticated credential.

    Domain-separated HMACs keep raw credentials out of Assistant state.
    Bearer clients sharing the owner credential share an authentication scope,
    but each continuation is still identified by its own request_id.
    """
    now = time.time()
    header = handler.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        try:
            if hmac.compare_digest(header[7:].encode('utf-8'), handler.server.token.encode('utf-8')):
                return "bearer:" + hmac.new(
                    handler.server.conversation_scope_key, b"bearer", hashlib.sha256
                ).hexdigest()
        except (TypeError, ValueError):
            return None
    cookie = handler.headers.get("Cookie", "")
    for part in cookie.split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and name == COOKIE:
            with handler.server.session_lock:
                expiry = handler.server.sessions.get(value, 0)
                if expiry > now:
                    return "cookie:" + hmac.new(
                        handler.server.conversation_scope_key,
                        b"cookie:" + value.encode("utf-8"), hashlib.sha256
                    ).hexdigest()
                handler.server.sessions.pop(value, None)
    return None


def _authorized(handler):
    return _authenticated_scope(handler) is not None


def _same_origin(handler):
    """Accept the exact public HTTPS origin through the dedicated loopback Tunnel.

    Cloudflare Tunnel may forward Host as 127.0.0.1:8081 while preserving the
    browser's original Origin. Never trust arbitrary X-Forwarded-* headers.
    """
    origin = handler.headers.get("Origin", "")
    host = handler.headers.get("Host", "").lower()
    if not origin or not host:
        return False
    parsed = urlsplit(origin)
    if parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
        return False
    # Browsers control Origin; Tunnel intermediaries may rewrite Host.  The
    # server already permits only loopback peers, so require the *exact*
    # public HTTPS Origin rather than comparing it to a forwarded Host.
    if parsed.scheme == "https" and parsed.netloc.lower() == "tumblr.hentaigay.org":
        return True
    # Isolated localhost integration tests and owner-only loopback tooling.
    return (parsed.scheme == "http" and
            parsed.netloc.lower() == host and
            (host.startswith("127.0.0.1:") or host.startswith("localhost:")))


def _client_is_loopback(handler):
    try:
        return ipaddress.ip_address(handler.client_address[0]).is_loopback
    except ValueError:
        return False


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _send(self, status, body, content_type, extra=None, *, participant_form=False, head_only=False):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        # Native HTML POSTs with no-referrer may send Origin: null.
        # Participant forms need the exact origin check, not a bypass.
        # same-origin suppresses referrers to every external destination.
        self.send_header("Referrer-Policy", "same-origin" if participant_form else "no-referrer")
        form_action = "'self' https://www.tumblr.com/oauth2/authorize" if participant_form else "'self'"
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https://media.tumblr.com https://*.media.tumblr.com; media-src 'self' https://media.tumblr.com https://*.media.tumblr.com; form-action "+form_action+"; base-uri 'none'; frame-ancestors 'none'")
        if extra:
            for key, value in extra:
                self.send_header(key, value)
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _json(self, status, payload):
        self._send(status, json.dumps(payload, sort_keys=True), "application/json; charset=utf-8")

    def _unauthorized(self):
        self._send(401, "unauthorized\n", "text/plain; charset=utf-8")

    def _read_body(self, max_bytes=4096):
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length < 0 or length > max_bytes:
            self.close_connection = True
            raise ValueError("body")
        return self.rfile.read(length)

    def _presented_token(self):
        kind = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        raw = self._read_body()
        if kind == "application/json":
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict) or set(payload) != {"token"}:
                raise ValueError("token")
            return payload["token"], ""
        if kind == "application/x-www-form-urlencoded":
            fields = parse_qs(raw.decode("utf-8"), keep_blank_values=False, strict_parsing=True)
            if not {"token"} <= set(fields) <= {"token", "csrf"} or len(fields["token"]) != 1:
                raise ValueError("token")
            if "csrf" in fields and len(fields["csrf"]) != 1:
                raise ValueError("csrf")
            return fields["token"][0], fields.get("csrf", [""])[0]
        raise ValueError("type")

    def _session_cookie(self):
        value = secrets.token_urlsafe(32)
        with self.server.session_lock:
            self.server.sessions[value] = time.time() + SESSION_TTL
        return f"{COOKIE}={value}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age={SESSION_TTL}"

    def _login_page(self, status=200, error=None):
        nonce = secrets.token_urlsafe(32)
        with self.server.login_csrf_lock:
            now = time.time()
            expired = [key for key, deadline in self.server.login_csrf.items()
                       if deadline <= now]
            for key in expired:
                self.server.login_csrf.pop(key, None)
            if len(self.server.login_csrf) >= 512:
                self.server.login_csrf.clear()
            self.server.login_csrf[nonce] = now + LOGIN_CSRF_TTL
        page = LOGIN_PAGE.replace(
            "</form>",
            '<input type="hidden" name="csrf" value="' + nonce + '"></form>',
        )
        if error:
            page = page.replace(
                '<form method="post"',
                '<p role="alert" style="color:#ffb2b2">' + error + '</p><form method="post"',
            )
        self._send(status, page, "text/html; charset=utf-8")

    def _valid_form_nonce(self, nonce):
        if not isinstance(nonce, str) or not nonce:
            return False
        with self.server.login_csrf_lock:
            deadline = self.server.login_csrf.pop(nonce, 0)
        return deadline > time.time()

    def _consume_ticket(self):
        path = urlsplit(self.path).path
        prefix = "/session/ticket/"
        if not path.startswith(prefix) or not self.server.tickets:
            return False
        ticket = path[len(prefix):]
        if not _client_is_loopback(self) or ticket not in self.server.tickets:
            return False
        self.server.tickets.remove(ticket)
        self._send(302, "", "text/plain; charset=utf-8", extra=(
            ("Location", "/"),
            ("Set-Cookie", self._session_cookie()),
        ))
        return True

    def do_HEAD(self):
        from tumblrkit.campaign_participant import handle_animation
        if not _client_is_loopback(self):
            self._send(403,"","text/plain",head_only=True)
            return
        if not handle_animation(self,urlsplit(self.path),head_only=True):
            self._send(404,"","text/plain",head_only=True)

    def do_GET(self):
        if not _client_is_loopback(self):
            self._send(403, "forbidden\n", "text/plain; charset=utf-8")
            return
        parts = urlsplit(self.path)
        from tumblrkit.privacy_requests import handle_get as privacy_get
        if privacy_get(self, parts, _authorized):
            return
        from tumblrkit.campaign_participant import handle_get
        if handle_get(self,parts):
            return
        if parts.path=="/campaigns/shipping":
            if not _authorized(self):
                self._unauthorized();return
            try:
                import html
                from contextlib import closing
                from tumblrkit.core import connect
                from tumblrkit.campaign_runtime import CampaignContest
                from tumblrkit.campaign_participant import _query,_page
                campaign=_query(parts.query,{"campaign"})["campaign"]
                with closing(connect(str(self.server.draft_store.path))) as db:
                    owner=CampaignContest(db);owner._ident(campaign)
                    if not db.execute("SELECT 1 FROM campaign_contests WHERE campaign_id=?",(campaign,)).fetchone():
                        raise ValueError("campaign_missing")
                    records=db.execute("SELECT s.applicant_id,s.recipient,s.postal_code,s.address,COALESCE(a.quantity,1) "
                                       "FROM campaign_shipping_claims s LEFT JOIN campaign_channel_awards a "
                                       "ON a.campaign_id=s.campaign_id AND a.applicant_id=s.applicant_id "
                                       "WHERE s.campaign_id=? ORDER BY s.submitted_at",(campaign,)).fetchall()
                body="<h1>発送先一覧</h1><p>運営者専用・賞品発送以外に使用しないでください。</p>"
                body+="<table><thead><tr><th>応募者</th><th>氏名</th><th>郵便番号</th><th>住所</th><th>賞品数</th></tr></thead><tbody>"
                for row in records:
                    body+="<tr>"+"".join("<td>"+html.escape(str(x))+"</td>" for x in row)+"</tr>"
                _page(self,body+"</tbody></table><p><a href='/'>操作画面に戻る</a></p>")
            except (ValueError,TypeError,sqlite3.Error,OSError):
                self._send(400,"campaign unavailable","text/plain; charset=utf-8")
            return
        # Browser entry URLs can include harmless query parameters.
        # They must never obscure the login page with a plain-text 400.
        if (parts.query and not parts.path.startswith("/media/file/")
                and parts.path not in ("/", "/index.html", "/login", "/oauth/callback", "/library", "/media/jobs", "/drafts", "/analytics/compare", "/analytics/report", "/engagement/history", "/analytics/post", "/discovery/candidates")):
            self._send(400, "bad request\n", "text/plain; charset=utf-8")
            return
        if parts.path == "/oauth/callback":
            from tumblrkit.campaign_participant import callback_if_participant
            if callback_if_participant(self,parts.query):
                return
            if self.server.owner_oauth is None:
                self._send(503, "Tumblr連携は未設定です。", "text/plain; charset=utf-8")
                return
            try:
                linked = self.server.owner_oauth.callback(parts.query)
                with self.server.account_lock:
                    _bind_owner_adapters(
                        self.server.assistant.bridge,self.server.owner_oauth,
                        linked["blog"],self.server.release,self.server.attachment_store,self.server.media_save)
            except (ValueError, PermissionError, OSError, TypeError):
                self._send(400, "Tumblr認可に失敗しました。再ログイン後に連携をやり直してください。", "text/plain; charset=utf-8")
                return
            self._send(200, '<!doctype html><html lang="ja"><meta charset="utf-8"><title>Tumblr連携</title><p>Tumblrの本人確認が完了しました。</p><a href="/">操作画面に戻る</a></html>', "text/html; charset=utf-8")
            return
        if parts.path == "/engagement/history":
            if not _authorized(self):
                self._unauthorized()
                return
            from urllib.parse import parse_qs
            params=parse_qs(parts.query,keep_blank_values=True)
            if set(params)-{"offset","limit"} or any(len(v)!=1 for v in params.values()):
                self._json(400,{"error":"engagement_history_query_invalid"})
                return
            try:
                adapter=self.server.assistant.bridge.adapters.get("engagement")
                if adapter is None:
                    self._json(409,{"error":"engagement_not_connected"})
                    return
                offset=int(params.get("offset",["0"])[0])
                limit=int(params.get("limit",["50"])[0])
                if offset<0 or offset>9223372036854775807 or not 1<=limit<=100:
                    raise ValueError("engagement_history_query_invalid")
                result=adapter.history(offset,limit)
            except (ValueError,TypeError,OverflowError):
                self._json(400,{"error":"engagement_history_query_invalid"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"engagement_history_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/analytics/post":
            if not _authorized(self):
                self._unauthorized()
                return
            from urllib.parse import parse_qs
            params=parse_qs(parts.query,keep_blank_values=True)
            if set(params)!={"candidate_id"} or len(params["candidate_id"])!=1:
                self._json(400,{"error":"analytics_post_query_invalid"})
                return
            try:
                adapter=self.server.assistant.bridge.adapters.get("analytics")
                if adapter is None:
                    self._json(409,{"error":"analytics_not_connected"})
                    return
                result=adapter.post_reactions(params["candidate_id"][0])
            except ValueError as exc:
                code=str(exc)
                self._json(404 if code=="analytics_candidate_unavailable" else 400,
                           {"error":code if code.startswith("analytics_")
                            else "analytics_post_invalid"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"analytics_store_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/analytics/report":
            if not _authorized(self):
                self._unauthorized()
                return
            from urllib.parse import parse_qs
            params=parse_qs(parts.query,keep_blank_values=True)
            if set(params)!={"period"} or len(params["period"])!=1:
                self._json(400,{"error":"analytics_report_query_invalid"})
                return
            try:
                adapter=self.server.assistant.bridge.adapters.get("analytics")
                if adapter is None:
                    raise ValueError("analytics_adapter_unavailable")
                csv_content=adapter.report_csv(params["period"][0])
            except ValueError as exc:
                self._json(400,{"error":str(exc) if str(exc).startswith("analytics_")
                                else "analytics_report_invalid"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"analytics_store_unavailable"})
                return
            self._send(200,csv_content,"text/csv; charset=utf-8",
                       extra=[("Content-Disposition",
                               'attachment; filename="tumblr-analytics-'+params["period"][0]+'.csv"')])
            return
        if parts.path == "/analytics/compare":
            if not _authorized(self):
                self._unauthorized()
                return
            from urllib.parse import parse_qs
            params=parse_qs(parts.query,keep_blank_values=True)
            if set(params)!={"period"} or len(params["period"])!=1:
                self._json(400,{"error":"analytics_comparison_query_invalid"})
                return
            try:
                adapter=self.server.assistant.bridge.adapters.get("analytics")
                if adapter is None:
                    raise ValueError("analytics_adapter_unavailable")
                result=adapter.compare(params["period"][0])
            except ValueError as exc:
                self._json(400,{"error":str(exc) if str(exc).startswith("analytics_")
                                else "analytics_comparison_invalid"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"analytics_store_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/analytics/followers":
            if not _authorized(self):
                self._unauthorized()
                return
            try:
                from tumblrkit.follower_analytics import FollowerAnalytics
                reader=self.server.assistant.bridge.adapters.get("tumblr")
                result=FollowerAnalytics(reader,self.server.discovery_store).history()
            except ValueError as exc:
                self._json(409,{"error":str(exc) if str(exc).startswith("analytics_") else "analytics_history_unavailable"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"analytics_store_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/schedules":
            if not _authorized(self):
                self._unauthorized()
                return
            try:
                data=self.server.scheduler.list()
            except (sqlite3.Error,OSError,ValueError):
                self._json(503,{"error":"schedule_store_unavailable"})
                return
            self._json(200,{"schedules":data})
            return
        if parts.path == "/dashboard/operations":
            if not _authorized(self):
                self._unauthorized()
                return
            from tumblrkit.action_catalog import CATALOG, AREAS
            from tumblrkit.conversation import ALL_FIELDS, QUESTIONS, LABELS, LOCAL_CONFIRM, _required
            from tumblrkit.official_operations import OPERATIONS
            from tumblrkit.official_controls import CONTROLS
            labels={key:label for label,key in LABELS}
            actions=[(a.action_id,a.domain,a.name,a.confirmation or a.action_id in LOCAL_CONFIRM) for a in CATALOG]
            actions.extend((key,"official",op.name,False) for key,op in OPERATIONS.items())
            actions.extend((key,"official",op[0],True) for key,op in CONTROLS.items())
            self._json(200,{"areas":[{"id":domain,"name":name} for domain,name,*_ in AREAS]+[{"id":"official","name":"Tumblr公式機能"}],
                "actions":[{"id":key,"domain":domain,"name":name,"confirmation":confirm,
                   "fields":[{"id":field,"label":labels.get(field,field),"help":QUESTIONS.get(field,""),
                              "required":field in _required(key)} for field in ALL_FIELDS[key]]}
                   for key,domain,name,confirm in actions]})
            return
        if parts.path == "/action-catalog":
            if not _authorized(self):
                self._unauthorized()
                return
            from tumblrkit.action_catalog import CATALOG, BRIDGE_ROUTES, OWNER_UI_ROUTES
            # Adapter presence only means there is a real Bridge owner. It
            # never asserts external Tumblr/GATE execution or credentials.
            adapters=self.server.assistant.bridge.adapters
            self._json(200, {"source":"tumblr-chat-ux-catalog.zip",
                             "status":"design_index",
                             "total":len(CATALOG),
                             "actions":[{"id":a.action_id,"domain":a.domain,
                                         "name":a.name,"confirmation":a.confirmation,
                                         "output_type":a.output_type,
                                         "owner_ui":OWNER_UI_ROUTES.get(a.action_id),
                                         "bridge_action":BRIDGE_ROUTES[a.action_id][0]
                                           if a.action_id in BRIDGE_ROUTES else None,
                                         "adapter_bound":(
                                           BRIDGE_ROUTES[a.action_id][0].split(".",1)[0] in adapters
                                           if a.action_id in BRIDGE_ROUTES else False),
                                         "requires_target":(
                                           BRIDGE_ROUTES[a.action_id][1] is None
                                           if a.action_id in BRIDGE_ROUTES else False)}
                                        for a in CATALOG]})
            return
        if parts.path == "/admin/summary":
            if not _authorized(self):
                self._unauthorized();return
            if parts.query:
                self._json(400,{"error":"admin_query_invalid"});return
            try:
                from contextlib import closing
                from tumblrkit.core import connect
                from tumblrkit.campaign_runtime import CampaignContest
                from tumblrkit.campaign_contacts import SMTPMail,approved_privacy_text
                with closing(connect(str(self.server.draft_store.path))) as db:
                    result=CampaignContest(db).dashboard_summary()
                result["mail_configured"]=SMTPMail().ready()
                result["privacy_published"]=approved_privacy_text() is not None
            except (ValueError,sqlite3.Error,OSError):
                self._json(503,{"error":"admin_summary_unavailable"});return
            self._json(200,result);return
        if parts.path == "/campaigns":
            if not _authorized(self):
                self._unauthorized()
                return
            try:
                from tumblrkit.core import connect as campaign_connect
                from tumblrkit.campaign_runtime import CampaignContest, GateEligibility
                from contextlib import closing
                with closing(campaign_connect(str(self.server.draft_store.path))) as db:
                    campaigns = CampaignContest(db).list_campaigns()
            except (ValueError,sqlite3.Error,OSError):
                self._json(503, {"error":"campaign_store_unavailable"})
                return
            self._json(200, {"campaigns":campaigns})
            return
        if parts.path == "/media/capacity":
            if not _authorized(self):
                self._unauthorized()
                return
            if parts.query:
                self._json(400,{"error":"media_query_invalid"})
                return
            try:
                result=self.server.media_save.capacity()
            except (MediaError,ValueError,OSError,sqlite3.Error):
                self._json(503,{"error":"media_capacity_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/media/jobs":
            if not _authorized(self):
                self._unauthorized()
                return
            from urllib.parse import parse_qs
            params=parse_qs(parts.query,keep_blank_values=True)
            if set(params)-{"offset","limit","candidate_id"} or any(len(v)!=1 for v in params.values()):
                self._json(400,{"error":"media_query_invalid"})
                return
            try:
                offset=int(params.get("offset",["0"])[0])
                limit=int(params.get("limit",["100"])[0])
                result=self.server.media_save.list(candidate_id=params.get("candidate_id",[None])[0],
                                                   offset=offset,limit=limit)
            except (MediaError,ValueError,OverflowError):
                self._json(400,{"error":"media_query_invalid"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"media_store_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path.startswith("/media/file/"):
            if not _authorized(self):
                self._unauthorized()
                return
            if parts.query not in ("", "preview=1"):
                self._json(400,{"error":"media_query_invalid"})
                return
            try:
                filename=parts.path.rsplit("/",1)[1]
                file=self.server.media_save.file(filename)
                size=file.stat().st_size
                kinds={".mp4":"video/mp4",".jpg":"image/jpeg",
                       ".png":"image/png",".gif":"image/gif",".webp":"image/webp"}
                mime=kinds.get(file.suffix)
                if mime is None:
                    raise MediaError("MEDIA_FILE_UNSAFE")
                self.send_response(200)
                self.send_header("Content-Type",mime)
                self.send_header("Content-Length",str(size))
                disposition="inline" if parts.query=="preview=1" else "attachment"
                self.send_header("Content-Disposition",disposition+'; filename="'+file.name+'"')
                self.send_header("Cache-Control","no-store")
                self.send_header("X-Content-Type-Options","nosniff")
                self.send_header("Referrer-Policy","no-referrer")
                self.end_headers()
                with open(file,"rb") as source:
                    while True:
                        chunk=source.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (MediaError,OSError):
                self._json(404,{"error":"media_file_unavailable"})
            return
        if parts.path == "/library":
            if not _authorized(self):
                self._unauthorized()
                return
            from urllib.parse import parse_qs
            params=parse_qs(parts.query,keep_blank_values=True)
            if set(params)-{"filter","offset","limit","query"} or any(len(v)!=1 for v in params.values()):
                self._json(400, {"error":"library_query_invalid"})
                return
            try:
                result=self.server.library.list(
                    params.get("filter",["all"])[0],
                    int(params.get("offset",["0"])[0]),
                    int(params.get("limit",["50"])[0]),
                    params.get("query",[""])[0])
            except (ValueError,TypeError):
                self._json(400, {"error":"library_query_invalid"})
                return
            except (OSError,sqlite3.Error):
                self._json(503, {"error":"library_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/discovery/excluded":
            if not _authorized(self):
                self._unauthorized()
                return
            if parts.query:
                self._json(400,{"error":"discovery_query_invalid"})
                return
            try:
                names=sorted(self.server.discovery_store.excluded_blogs())
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"discovery_store_unavailable"})
                return
            self._json(200,{"blogs":names,"source":"owner_private_discovery"})
            return
        if parts.path == "/discovery/candidates":
            if not _authorized(self):
                self._unauthorized()
                return
            from urllib.parse import parse_qs
            params = parse_qs(parts.query, keep_blank_values=True)
            if set(params)-{"blog_offset", "blog_limit"} or any(len(v)!=1 for v in params.values()):
                self._json(400, {"error": "discovery_query_invalid"})
                return
            try:
                offset = int(params.get("blog_offset", ["0"])[0])
                limit = int(params.get("blog_limit", ["100"])[0])
                if not 0 <= offset <= 9223372036854775807 or not 1 <= limit <= 100:
                    raise ValueError("discovery_query_invalid")
                store = self.server.discovery_store
                rows = store.read_candidates(limit=100) if not params else []
                blogs = store.read_blogs(limit=limit, offset=offset)
                total = store.count_blogs()
            except (ValueError, TypeError, OverflowError):
                self._json(400, {"error": "discovery_query_invalid"})
                return
            except (OSError, sqlite3.Error):
                self._json(503, {"error": "discovery_store_unavailable"})
                return
            self._json(200, {"posts": rows, "blogs": blogs, "verified": True,
                             "total": total, "offset": offset, "limit": limit})
            return
        if parts.path=="/assistant/pending-patrol":
            if not _authorized(self):
                self._unauthorized()
                return
            try:
                checkpoint=self.server.assistant.plan_checkpoint
                jobs=checkpoint.patrol_summaries()
                token=checkpoint.pending_patrol() or (jobs[0]["resume_plan"] if jobs else None)
            except (ValueError,OSError,sqlite3.Error):
                self._json(503,{"available":False})
                return
            self._json(200,{"available":bool(token),"resume_plan":token,"jobs":jobs})
            return
        if parts.path == "/ai/status":
            if not _authorized(self):
                self._unauthorized()
                return
            from tumblrkit.assistant import ai_runtime_status
            self._json(200, ai_runtime_status(os.environ))
            return
        if parts.path == "/oauth/status":
            if not _authorized(self):
                self._unauthorized()
                return
            try:
                result = self.server.owner_oauth.status() if self.server.owner_oauth else {"connected": False, "configured": False}
            except (ValueError, OSError, TypeError):
                result = {"connected": False, "configured": None, "provider_verified": False}
            self._json(200, result)
            return
        if parts.path.startswith("/attachments/"):
            if not _authorized(self):
                self._unauthorized()
                return
            try:
                item = self.server.attachment_store.get(parts.path[len("/attachments/"):])
            except (AttachmentError, OSError):
                self._send(404, "not found\n", "text/plain; charset=utf-8")
                return
            if item is None:
                self._send(404, "not found\n", "text/plain; charset=utf-8")
                return
            is_image = item["media_type"] in IMAGE_TYPES
            # Display images on the same authenticated origin, force download
            # for all other file types. Never inline HTML/SVG or unknown bytes.
            safe_filename = "attachment-" + item["id"]
            disposition = ("inline" if is_image else "attachment") + '; filename="' + safe_filename + '"'
            self._send(200, item["data"], item["media_type"],
                       extra=[("Content-Disposition", disposition)])
            return
        if parts.path.startswith("/drafts/") and parts.path.endswith("/preview"):
            if not _authorized(self):
                self._unauthorized()
                return
            if parts.query:
                self._json(400,{"error":"draft_preview_invalid"})
                return
            identifier=parts.path[len("/drafts/"):-len("/preview")]
            if identifier.endswith("/"):
                identifier=identifier[:-1]
            try:
                result=self.server.draft_store.preview(identifier)
            except ValueError:
                self._json(404,{"error":"draft_preview_unavailable"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"draft_store_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/drafts":
            if not _authorized(self):
                self._unauthorized()
                return
            from urllib.parse import parse_qs
            params=parse_qs(parts.query,keep_blank_values=True)
            if set(params)-{"offset","limit"} or any(len(v)!=1 for v in params.values()):
                self._json(400,{"error":"invalid_draft_page"})
                return
            try:
                offset=int(params.get("offset",["0"])[0])
                limit=int(params.get("limit",["100"])[0])
                drafts=self.server.draft_store.list(offset=offset,limit=limit)
                total=self.server.draft_store.count()
            except ValueError:
                self._json(400,{"error":"invalid_draft_page"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"draft_store_unavailable"})
                return
            self._json(200,{"drafts":drafts,"total":total,"offset":offset,"limit":limit,
                             "has_next":offset+len(drafts)<total})
            return
        if parts.path in ("/healthz", "/version"):
            self._json(200, release_status(self.server.release))
            return
        if parts.path == "/login":
            self._login_page()
            return
        if self._consume_ticket():
            return
        if parts.path.startswith("/session/ticket/"):
            self._unauthorized()
            return
        name = "index.html" if parts.path in ("/", "/index.html", "/admin", "/admin/") else parts.path[1:]
        if name in INSTALL_ASSET_NAMES:
            asset=self.server.release / name
            if asset.is_file():
                self._send(200,asset.read_bytes(),CONTENT_TYPES[name])
            else:
                self._send(404,"not found\n","text/plain; charset=utf-8")
            return
        if name not in STATIC_NAMES or not _authorized(self):
            self._login_page(401) if name == "index.html" else (self._unauthorized() if name in STATIC_NAMES else self._send(404, "not found\n", "text/plain; charset=utf-8"))
            return
        self._send(200, (self.server.release / name).read_bytes(), CONTENT_TYPES[name])

    def do_POST(self):
        if not _client_is_loopback(self):
            self._send(403, "forbidden\n", "text/plain; charset=utf-8")
            return
        parts = urlsplit(self.path)
        from tumblrkit.privacy_requests import handle_post as privacy_post
        if privacy_post(self, parts, _authorized, _same_origin):
            return
        from tumblrkit.campaign_participant import handle_post
        if handle_post(self,parts,_same_origin):
            return
        if parts.query and parts.path!="/attachments/media":
            self._send(400, "bad request\n", "text/plain; charset=utf-8")
            return
        if parts.path == "/analytics/followers":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok=self.headers.get("Authorization","").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403,"origin rejected\\n","text/plain; charset=utf-8")
                return
            try:
                from tumblrkit.follower_analytics import FollowerAnalytics
                if self.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json":
                    raise ValueError("analytics_request_invalid")
                data=json.loads(self._read_body(512).decode("utf-8"))
                if data!={"action":"snapshot"}:
                    raise ValueError("analytics_request_invalid")
                reader=self.server.assistant.bridge.adapters.get("tumblr")
                result=FollowerAnalytics(reader,self.server.discovery_store).snapshot()
            except ValueError as exc:
                code = str(exc)
                self._json(409,{"error":code if code in FOLLOWER_SNAPSHOT_ERRORS else "analytics_snapshot_unavailable"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"analytics_store_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/schedules":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok=self.headers.get("Authorization","").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403,"origin rejected\\n","text/plain; charset=utf-8")
                return
            try:
                if self.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json":
                    raise ValueError("schedule_request_invalid")
                data=json.loads(self._read_body(4096).decode("utf-8"))
                if not isinstance(data,dict):
                    raise ValueError("schedule_request_invalid")
                action=data.get("action")
                scheduler=self.server.scheduler
                if action=="queue" and set(data)=={"action","draft_id","publish_at","expected_digest"}:
                    result=scheduler.queue(data["draft_id"],data["publish_at"],data["expected_digest"])
                elif action=="reschedule" and set(data) in ({"action","schedule_id","publish_at","expected_digest"},
                        {"action","schedule_id","publish_at","expected_digest","expected_at"}):
                    if "expected_at" in data and type(data["expected_at"]) is not int:
                        raise ValueError("schedule_time_invalid")
                    result=scheduler.reschedule(data["schedule_id"],data["publish_at"],data["expected_digest"],
                                                expected_at=data.get("expected_at"))
                elif action=="cancel" and set(data)=={"action","schedule_id"}:
                    result={"cancelled":scheduler.cancel(data["schedule_id"])}
                elif action=="reconcile" and set(data)=={"action","schedule_id"}:
                    result=scheduler.reconcile(data["schedule_id"])
                else:
                    raise ValueError("schedule_request_invalid")
            except (ValueError,TypeError,UnicodeError,json.JSONDecodeError) as exc:
                self._json(400,{"error":str(exc) if str(exc).startswith("schedule_") else "schedule_request_invalid"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"schedule_store_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/referrals":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok=self.headers.get("Authorization","").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403,"origin rejected\\n","text/plain; charset=utf-8")
                return
            try:
                from contextlib import closing
                from tumblrkit.core import connect as campaign_connect
                from tumblrkit.referral_runtime import ReferralManager
                from tumblrkit.campaign_runtime import GateEligibility
                if self.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json":
                    raise ValueError("referral_request_invalid")
                data=json.loads(self._read_body(4096).decode("utf-8"))
                if not isinstance(data,dict):
                    raise ValueError("referral_request_invalid")
                with closing(campaign_connect(str(self.server.draft_store.path))) as db:
                    gate=GateEligibility(db,self.server.assistant.bridge.adapters.get("telegram"))
                    from tumblrkit.referral_runtime import require_campaign_referral
                    require_campaign_referral(db,data.get("campaign_id"))
                    owner=ReferralManager(db,gate=gate)
                    if data.get("action")=="issue" and set(data)=={"action","campaign_id","referrer_id"}:
                        response=owner.issue(data["campaign_id"],data["referrer_id"])
                    elif data.get("action")=="revoke" and set(data)=={"action","campaign_id","referrer_id"}:
                        response={"state":owner.revoke(data["campaign_id"],data["referrer_id"])}
                    elif data.get("action")=="set_tier" and set(data)=={"action","campaign_id","threshold","reward"}:
                        response=owner.set_tier(
                            data["campaign_id"],data["threshold"],data["reward"])
                    elif data.get("action")=="report" and set(data)=={"action","campaign_id"}:
                        response=owner.report(data["campaign_id"])
                    elif data.get("action")=="confirm" and set(data)=={"action","campaign_id","member_id","referral_code"}:
                        response=owner.confirm(data["campaign_id"],data["member_id"],data["referral_code"])
                    else:
                        raise ValueError("referral_request_invalid")
            except PermissionError:
                self._json(409,{"error":"referral_gate_not_verified"})
                return
            except (ValueError,TypeError,UnicodeError,json.JSONDecodeError) as exc:
                self._json(400,{"error":str(exc) if str(exc).startswith("referral_") else "referral_request_invalid"})
                return
            except (sqlite3.Error,OSError):
                self._json(503,{"error":"referral_store_unavailable"})
                return
            self._json(200,response)
            return
        if parts.path == "/campaigns":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok = self.headers.get("Authorization","").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403, "origin rejected\\n", "text/plain; charset=utf-8")
                return
            try:
                from contextlib import closing
                from tumblrkit.core import connect as campaign_connect
                from tumblrkit.campaign_runtime import CampaignContest, GateEligibility
                if self.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json":
                    raise ValueError("campaign_request_invalid")
                data=json.loads(self._read_body(4096).decode("utf-8"))
                if not isinstance(data,dict) or not isinstance(data.get("action"),str):
                    raise ValueError("campaign_request_invalid")
                action=data["action"]
                with closing(campaign_connect(str(self.server.draft_store.path))) as db:
                    gate=GateEligibility(db,self.server.assistant.bridge.adapters.get("telegram"))
                    owner=CampaignContest(db,eligibility=gate)
                    from tumblrkit import campaign_channels as channels
                    if action in ("create","configure") and "channel_counts" in data and "winners" not in data:
                        data["winners"]=sum(channels.counts(data["channel_counts"]))
                    create_fields={"action","campaign_id","prize","deadline","winners","claim_seconds"}
                    if action=="create" and create_fields<=set(data)<=create_fields|{"gate_topic_id","entry_mode","channel_counts","channel_quantities","reblog_post_id","channel_draw_mode","campaign_title","result_mode"}:
                        response=owner.create(data["campaign_id"],data["prize"],
                                              deadline=data["deadline"],winners=data["winners"],
                                              claim_seconds=data["claim_seconds"],
                                              gate_topic_id=data.get("gate_topic_id"),entry_mode=data.get("entry_mode","member"),
                                              channel_counts=data.get("channel_counts"),channel_quantities=data.get("channel_quantities"),reblog_post_id=data.get("reblog_post_id"),channel_draw_mode=data.get("channel_draw_mode"),campaign_title=data.get("campaign_title"),result_mode=data.get("result_mode"),
                                              owner_blog=getattr(self.server.assistant.bridge.adapters.get("tumblr"),"blog",None))
                    elif action=="enter" and set(data)=={"action","campaign_id","applicant_id"}:
                        response={"state":owner.enter(data["campaign_id"],data["applicant_id"])}
                    elif action=="draw" and set(data)=={"action","campaign_id"}:
                        result=owner.draw(data["campaign_id"])
                        response={"campaign_id":result.campaign_id,"commitment":result.commitment,
                                  "winners":list(result.winners),"participants":result.participants,
                                  "winner_count":result.winner_count}
                    elif action=="configure" and {"action","campaign_id","deadline","winners","claim_seconds","gate_topic_id"}<=set(data)<={"action","campaign_id","deadline","winners","claim_seconds","gate_topic_id","entry_mode","channel_counts","channel_quantities","reblog_post_id","channel_draw_mode","campaign_title","result_mode"}:
                        response=owner.configure_entry_terms(
                            data["campaign_id"],deadline=data["deadline"],
                            winners=data["winners"],claim_seconds=data["claim_seconds"],
                            gate_topic_id=data["gate_topic_id"],entry_mode=data.get("entry_mode"),
                            channel_counts=data.get("channel_counts"),channel_quantities=data.get("channel_quantities"),reblog_post_id=data.get("reblog_post_id"),channel_draw_mode=data.get("channel_draw_mode"),campaign_title=data.get("campaign_title"),result_mode=data.get("result_mode"))
                    elif action=="register_related_notice" and set(data)=={"action","campaign_id","draft_id","kind"}:
                        from tumblrkit.campaign_publication import register_related_notice
                        response=register_related_notice(db,data["campaign_id"],data["draft_id"],data["kind"],
                            getattr(self.server.assistant.bridge.adapters.get("tumblr"),"blog",None))
                    elif action=="reschedule" and set(data)=={"action","campaign_id","deadline"}:
                        response=owner.change_deadline(data["campaign_id"],data["deadline"])
                    elif action=="entries" and set(data)=={"action","campaign_id"}:
                        response={"entries":owner.entries(data["campaign_id"])}
                    elif action=="outcomes" and set(data)=={"action","campaign_id"}:
                        response={"outcomes":owner.outcomes(data["campaign_id"])}
                    elif action=="audit" and set(data)=={"action","campaign_id","limit"}:
                        response=owner.audit_entries(data["campaign_id"],data["limit"])
                    elif action=="notices" and set(data)=={"action","campaign_id"}:
                        response={"notices":owner.notification_history(data["campaign_id"])}
                    elif action=="issue_claim" and set(data)=={"action","campaign_id","applicant_id"}:
                        response=owner.issue_claim_ticket(data["campaign_id"],data["applicant_id"])
                    elif action=="redeem_claim" and set(data)=={"action","campaign_id","applicant_id","claim_ticket"}:
                        response=owner.redeem_claim_ticket(
                            data["campaign_id"],data["applicant_id"],data["claim_ticket"])
                    elif action=="shipping" and set(data)=={"action","campaign_id"}:
                        # Only the existing authenticated owner route can read shipping details.
                        owner._ident(data["campaign_id"])
                        response={"claims":[{"applicant_id":r[0],"recipient":r[1],"postal_code":r[2],
                                            "address":r[3],"submitted_at":r[4]}
                                            for r in db.execute("SELECT applicant_id,recipient,postal_code,address,submitted_at "
                                                "FROM campaign_shipping_claims WHERE campaign_id=? ORDER BY submitted_at",
                                                (data["campaign_id"],))]}
                    elif action=="shipping_status" and set(data)=={"action","campaign_id"}:
                        from tumblrkit.campaign_retention import status
                        owner._ident(data["campaign_id"])
                        response=status(db,data["campaign_id"])
                    elif action=="shipping_delete" and set(data)=={"action","campaign_id","applicant_id","submitted_at"}:
                        from tumblrkit.campaign_retention import delete_shipping
                        owner._ident(data["campaign_id"]);owner._ident(data["applicant_id"])
                        response=delete_shipping(db,data["campaign_id"],data["applicant_id"],data["submitted_at"])
                    elif action=="result_announcement_preview" and set(data)=={"action","campaign_id"}:
                        from tumblrkit.campaign_publication import result_announcement_preview
                        response={"announcement":result_announcement_preview(db,data["campaign_id"])}
                    elif action=="publish_result_announcement" and set(data)=={"action","campaign_id","expected_digest"}:
                        from tumblrkit.campaign_publication import publish_result_announcement
                        response=publish_result_announcement(db,self.server.draft_store,self.server.assistant.bridge.adapters.get("tumblr"),data["campaign_id"],data["expected_digest"])
                    elif action=="notification_complete" and set(data)=={"action","campaign_id"}:
                        from tumblrkit.campaign_retention import complete_manually
                        owner._ident(data["campaign_id"])
                        response=complete_manually(db,data["campaign_id"],int(time.time()))
                    elif action=="expiries" and set(data)=={"action","campaign_id"}:
                        response=owner.expiry_preview(data["campaign_id"])
                    elif action=="promote" and set(data)=={"action","campaign_id"}:
                        response={"promoted":owner.promote_expired(data["campaign_id"])}
                    elif action=="close" and set(data)=={"action","campaign_id"}:
                        response={"state":owner.close(data["campaign_id"])}
                    else:
                        raise ValueError("campaign_request_invalid")
            except PermissionError:
                self._json(409,{"error":"campaign_eligibility_not_verified"})
                return
            except (ValueError,TypeError,OverflowError,UnicodeError,json.JSONDecodeError) as exc:
                self._json(400,{"error":str(exc) if str(exc).startswith("campaign_") else "campaign_request_invalid"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"campaign_store_unavailable"})
                return
            self._json(200,response)
            return
        if parts.path == "/oauth/configure":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok = self.headers.get("Authorization", "").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403, "origin rejected\n", "text/plain; charset=utf-8")
                return
            try:
                payload = json.loads(self._read_body().decode("utf-8"))
                if not isinstance(payload, dict) or set(payload) != {"blog"}:
                    raise ValueError("oauth_blog_invalid")
                with self.server.account_lock:
                    blog = register_owner_blog(self.server.oauth_folder, payload["blog"])
                    if self.server.owner_oauth is None:
                        self.server.owner_oauth = OwnerOAuth(self.server.oauth_folder, blog)
                        _bind_owner_adapters(
                            self.server.assistant.bridge,self.server.owner_oauth,
                            blog,self.server.release,self.server.attachment_store,self.server.media_save)
                    elif self.server.owner_oauth.blog != blog:
                        # Changed unconnected blog; use the same existing account adapter boundary.
                        self.server.owner_oauth = OwnerOAuth(self.server.oauth_folder, blog)
                        _bind_owner_adapters(
                            self.server.assistant.bridge,self.server.owner_oauth,
                            blog,self.server.release,self.server.attachment_store,self.server.media_save)
            except (ValueError, OSError, TypeError, UnicodeError, json.JSONDecodeError):
                self._json(400, {"error": "oauth_blog_setup_failed"})
                return
            self._json(200, {"configured": True, "blog": blog})
            return
        if parts.path == "/media/save":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok=self.headers.get("Authorization","").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403,"origin rejected\n","text/plain; charset=utf-8")
                return
            try:
                if self.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json":
                    raise MediaError("MEDIA_REQUEST_INVALID")
                request=json.loads(self._read_body(2048).decode("utf-8"))
                required={"candidate_id","media_index","rights_confirmed"}
                if not isinstance(request,dict) or set(request) not in (required, required|{"retry_job_id"}):
                    raise MediaError("MEDIA_REQUEST_INVALID")
                options={}
                if "retry_job_id" in request:
                    if not isinstance(request["retry_job_id"],str):
                        raise MediaError("MEDIA_JOB_INVALID")
                    options={"retry_only":True,"retry_job_id":request["retry_job_id"]}
                data=self.server.media_save.save(request["candidate_id"],request["media_index"],
                                                 request["rights_confirmed"],**options)
                self._json(200,data)
            except (ValueError,TypeError,UnicodeError,json.JSONDecodeError) as exc:
                error=str(exc) if isinstance(exc,MediaError) else "MEDIA_REQUEST_INVALID"
                if error in ("MEDIA_DISK_FULL","MEDIA_QUOTA_EXCEEDED","MEDIA_BUSY",
                             "MEDIA_JOB_IN_PROGRESS"):
                    self._json(409,{"error":error})
                elif error in ("MEDIA_HTTP_UNAVAILABLE","MEDIA_HEAD_UNSUPPORTED","MEDIA_TYPE_UNSUPPORTED",
                               "MEDIA_EXTRACTOR_NOT_FOUND","MEDIA_EXTRACTOR_UNAVAILABLE",
                               "MEDIA_ALL_METHODS_EXHAUSTED","MEDIA_PROVIDER_REFUSED",
                               "MEDIA_EXTRACTOR_AMBIGUOUS","MEDIA_POST_INVALID","MEDIA_EXTRACTOR_FAILED",
                               "MEDIA_EXTRACTOR_UNSAFE_FILE","MEDIA_LENGTH_UNKNOWN",
                               "MEDIA_SIZE_EXCEEDED","MEDIA_SIZE_CHANGED","MEDIA_IMAGE_FORMAT_INVALID",
                               "MEDIA_DESTINATION_UNSAFE",
                               "MEDIA_CONNECT_UNAVAILABLE","MEDIA_PROBE_FAILED","MEDIA_PROBE_UNAVAILABLE",
                               "MEDIA_CONVERSION_FAILED","MEDIA_CONVERSION_UNAVAILABLE",
                               "MEDIA_OUTPUT_NOT_MP4","MEDIA_OUTPUT_SIZE_EXCEEDED","MEDIA_PROCESS_FAILED"):
                    self._json(422,{"error":error})
                else:
                    self._json(400,{"error":error})
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"media_store_unavailable"})
            return
        if parts.path in ("/library/update","/library/progress","/library/selected"):
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok=self.headers.get("Authorization","").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403,"origin rejected\n","text/plain; charset=utf-8")
                return
            try:
                if self.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json":
                    raise ValueError("invalid_content_type")
                data=json.loads(self._read_body(65536).decode("utf-8"))
                if not isinstance(data,dict):
                    raise ValueError("library_payload_invalid")
                if parts.path=="/library/update":
                    if set(data)!={"candidate_ids","field","value"}:
                        raise ValueError("library_payload_invalid")
                    result=self.server.library.update(data["candidate_ids"],data["field"],data["value"])
                elif parts.path=="/library/selected":
                    if set(data)!={"candidate_ids"}:
                        raise ValueError("library_payload_invalid")
                    result=self.server.library.selected(data["candidate_ids"])
                else:
                    if set(data)!={"candidate_id","media_index"}:
                        raise ValueError("library_payload_invalid")
                    result=self.server.library.progress(data["candidate_id"],data["media_index"])
            except (ValueError,TypeError,UnicodeError,json.JSONDecodeError):
                self._json(400,{"error":"library_request_invalid"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"library_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/discovery/recheck":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok = self.headers.get("Authorization", "").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403, "origin rejected\n", "text/plain; charset=utf-8")
                return
            try:
                if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                    raise ValueError("invalid_content_type")
                data = json.loads(self._read_body(512).decode("utf-8"))
                candidate = data.get("candidate_id") if isinstance(data, dict) and set(data) == {"candidate_id"} else None
                if not isinstance(candidate, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}",candidate):
                    raise ValueError("invalid_candidate")
                adapter = self.server.assistant.bridge.adapters.get("tumblr")
                if not isinstance(adapter, TumblrReadAdapter):
                    self._json(503, {"error": "tumblr_not_connected"})
                    return
                from tumblrkit.discovery import DiscoveryEngine
                result = DiscoveryEngine(adapter.blog,adapter.token_file,adapter.transport,
                                         token_provider=adapter.token_provider).recheck_candidate(candidate)
            except (TypeError, ValueError, UnicodeError, json.JSONDecodeError) as exc:
                code = str(exc)
                if code in ("tumblr_budget_cooldown", "tumblr_budget_exhausted", "tumblr_rate_limited"):
                    self._json(429, {"error": "tumblr_read_cooldown"})
                elif code in ("tumblr_unavailable", "tumblr_post_unavailable", "discovery_candidate_check_unverified",
                              "tumblr_response_invalid", "tumblr_budget_unavailable"):
                    self._json(503, {"error": "discovery_recheck_unavailable"})
                else:
                    self._json(400, {"error": "discovery_candidate_invalid"})
                return
            except (OSError, sqlite3.Error):
                self._json(503, {"error": "discovery_recheck_unavailable"})
                return
            self._json(200, result)
            return
        if parts.path == "/discovery/include":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok=self.headers.get("Authorization","").startswith("Bearer ") and _authorized(self)
            if ((self.headers.get("Origin") and not _same_origin(self)) or
                    (not self.headers.get("Origin") and not bearer_ok)):
                self._send(403,"origin rejected\\n","text/plain; charset=utf-8")
                return
            try:
                if self.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json":
                    raise ValueError("invalid_content_type")
                data=json.loads(self._read_body(512).decode("utf-8"))
                if not isinstance(data,dict) or set(data)!={"blog"}:
                    raise ValueError("invalid_discovery_payload")
                result=self.server.discovery_store.include_blog(data["blog"])
            except (ValueError,UnicodeError,TypeError,json.JSONDecodeError):
                self._json(400,{"error":"invalid_discovery_inclusion"})
                return
            except (OSError,sqlite3.Error):
                self._json(503,{"error":"discovery_store_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/discovery/exclude":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok = self.headers.get("Authorization", "").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403, "origin rejected\n", "text/plain; charset=utf-8")
                return
            try:
                if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                    raise ValueError("invalid_content_type")
                data = json.loads(self._read_body(512).decode("utf-8"))
                if not isinstance(data, dict) or set(data) != {"blog"}:
                    raise ValueError("invalid_discovery_payload")
                self.server.discovery_store.exclude_blog(data["blog"])
            except (ValueError, UnicodeError, TypeError, json.JSONDecodeError):
                self._json(400, {"error": "invalid_discovery_exclusion"})
                return
            except (OSError, sqlite3.Error):
                self._json(503, {"error": "discovery_store_unavailable"})
                return
            self._json(200, {"excluded": True})
            return
        if parts.path == "/oauth/disconnect":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok=self.headers.get("Authorization","").startswith("Bearer ") and _authorized(self)
            if ((self.headers.get("Origin") and not _same_origin(self)) or
                    (not self.headers.get("Origin") and not bearer_ok)):
                self._send(403,"origin rejected\n","text/plain; charset=utf-8")
                return
            if self.server.owner_oauth is None:
                self._json(503,{"error":"oauth_not_configured"})
                return
            try:
                if self.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json":
                    raise ValueError("oauth_disconnect_confirmation_required")
                data=json.loads(self._read_body(256).decode("utf-8"))
                if not isinstance(data,dict) or set(data)!={"confirmation"}:
                    raise ValueError("oauth_disconnect_confirmation_required")
                result=self.server.owner_oauth.disconnect(data["confirmation"])
            except (ValueError,TypeError,UnicodeError,json.JSONDecodeError) as exc:
                self._json(400,{"error":str(exc) if str(exc).startswith("oauth_")
                                else "oauth_disconnect_invalid"})
                return
            except OSError:
                self._json(503,{"error":"oauth_disconnect_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/oauth/start":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok = self.headers.get("Authorization", "").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403, "origin rejected\n", "text/plain; charset=utf-8")
                return
            if self.server.owner_oauth is None:
                self._json(503, {"error": "oauth_not_configured"})
                return
            try:
                url = self.server.owner_oauth.start()
            except (ValueError, OSError):
                self._json(503, {"error": "oauth_setup_unavailable"})
                return
            self._json(200, {"authorize_url": url})
            return
        if parts.path in ("/attachments","/attachments/media"):
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok = self.headers.get("Authorization", "").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403, "origin rejected\n", "text/plain; charset=utf-8")
                return
            try:
                kind=self.headers.get("Content-Type","").split(";",1)[0].strip().lower()
                if parts.path=="/attachments/media":
                    fields=parse_qs(parts.query,keep_blank_values=True)
                    if kind!="application/octet-stream" or set(fields)!={"name"} or len(fields["name"])!=1:
                        raise AttachmentError("INVALID_ATTACHMENT_PAYLOAD")
                    binary=self._read_body(MAX_CHAT_MEDIA_BYTES)
                    if len(binary)!=int(self.headers.get("Content-Length","0")):
                        raise AttachmentError("INVALID_FILE_SIZE")
                    record=self.server.attachment_store.save(fields["name"][0],binary,media_only=True)
                else:
                    if kind!="application/json":raise AttachmentError("INVALID_CONTENT_TYPE")
                    payload = json.loads(self._read_body(11 * 1024 * 1024).decode("utf-8"))
                    if not isinstance(payload, dict) or set(payload) != {"name", "data"}:
                        raise AttachmentError("INVALID_ATTACHMENT_PAYLOAD")
                    encoded = payload["data"]
                    if not isinstance(encoded, str) or len(encoded) > (MAX_ATTACHMENT_BYTES * 4 // 3) + 8:
                        raise AttachmentError("INVALID_FILE_SIZE")
                    binary = base64.b64decode(encoded, validate=True)
                    record = self.server.attachment_store.save(payload["name"], binary)
            except (AttachmentError, ValueError, UnicodeError, TypeError, binascii.Error, json.JSONDecodeError):
                self._json(400, {"error": "invalid_attachment"})
                return
            except (OSError, sqlite3.Error):
                self._json(503, {"error": "attachment_store_unavailable"})
                return
            self._json(201, record)
            return
        if parts.path == "/catalog-operations":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok = self.headers.get("Authorization", "").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403, "origin rejected\n", "text/plain; charset=utf-8")
                return
            try:
                from contextlib import closing
                from tumblrkit.catalog_operations import perform as catalog_perform
                from tumblrkit.core import connect as campaign_connect
                if self.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json":
                    raise ValueError("catalog_operation_invalid")
                data=json.loads(self._read_body(8192).decode("utf-8"))
                if not isinstance(data,dict) or not isinstance(data.get("action"),str):
                    raise ValueError("catalog_operation_invalid")
                action=data.pop("action")
                adapters=self.server.assistant.bridge.adapters
                with closing(campaign_connect(str(self.server.draft_store.path))) as db:
                    result=catalog_perform(
                        action,data,
                        drafts=self.server.draft_store,
                        discovery=getattr(adapters.get("analytics"),"store",None),
                        engagement=adapters.get("engagement"),
                        campaign_db=db,
                        attachments=self.server.attachment_store,
                        media=self.server.media_save,
                        telegram=adapters.get("telegram"),
                        analytics=adapters.get("analytics"), author=self.server.assistant.author_copy)
            except ValueError as exc:
                code=str(exc)
                conflict=code.endswith("_not_connected") or code in (
                    "engagement_reconcile_required","engagement_undo_not_verified",
                    "campaign_notification_not_pending","referral_share_confirmation_required")
                if code and " " not in code and len(code)<80:
                    self._json(409 if conflict else 400,{"error":code})
                else:
                    self._json(400,{"error":"catalog_operation_invalid"})
                return
            except (OSError,sqlite3.Error,TypeError,UnicodeError,json.JSONDecodeError):
                self._json(503,{"error":"catalog_operation_unavailable"})
                return
            self._json(200,result)
            return
        if parts.path == "/drafts":
            if not _authorized(self):
                self._unauthorized()
                return
            bearer_ok = self.headers.get("Authorization", "").startswith("Bearer ") and _authorized(self)
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403, "origin rejected\n", "text/plain; charset=utf-8")
                return
            try:
                data = json.loads(self._read_body(16384).decode("utf-8"))
                if not isinstance(data, dict) or set(data) != {"text"}:
                    raise ValueError("payload")
                record = self.server.draft_store.save(data["text"])
            except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
                self._json(400, {"error": "invalid_draft"})
                return
            except OSError:
                self._json(503, {"error": "draft_store_unavailable"})
                return
            self._json(201, record)
            return
        if parts.path == "/assistant":
            scope = _authenticated_scope(self)
            if scope is None:
                self._unauthorized()
                return
            bearer_ok = scope.startswith("bearer:")
            if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
                self._send(403, "origin rejected\n", "text/plain; charset=utf-8")
                return
            self._assistant()
            return
        if parts.path != "/session":
            self._send(404, "not found\n", "text/plain; charset=utf-8")
            return
        try:
            presented, nonce = self._presented_token()
        except (ValueError, json.JSONDecodeError, UnicodeError, TypeError):
            self._login_page(400, "入力形式を確認してください。")
            return
        csrf_ok = self._valid_form_nonce(nonce)
        origin_rejected = bool(self.headers.get("Origin")) and not _same_origin(self)
        fetch_rejected = self.headers.get("Sec-Fetch-Site", "") == "cross-site"
        if (origin_rejected or fetch_rejected) and not csrf_ok:
            self._login_page(403, "ページを開き直してログインしてください。")
            return
        try:
            valid_token = isinstance(presented, str) and hmac.compare_digest(
                presented.encode("utf-8"), self.server.token.encode("utf-8")
            )
        except (UnicodeError, TypeError):
            valid_token = False
        if not valid_token:
            self._login_page(401, "ログインキーが一致しません。")
            return
        cookie = self._session_cookie()
        if "text/html" in self.headers.get("Accept", ""):
            self._send(303, b"", "text/plain; charset=utf-8",
                       extra=(("Location", "/"), ("Set-Cookie", cookie)))
        else:
            self._send(204, b"", "text/plain; charset=utf-8", extra=(("Set-Cookie", cookie),))

    def do_PUT(self):
        if not _client_is_loopback(self):
            self._send(403,"forbidden\n","text/plain; charset=utf-8")
            return
        if not _authorized(self):
            self._unauthorized()
            return
        bearer_ok = self.headers.get("Authorization","").startswith("Bearer ") and _authorized(self)
        if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
            self._send(403,"origin rejected\n","text/plain; charset=utf-8")
            return
        parts=urlsplit(self.path)
        if parts.query or not parts.path.startswith("/drafts/"):
            self._send(404,"not found\n","text/plain; charset=utf-8")
            return
        try:
            if self.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json":
                raise ValueError("INVALID_DRAFT")
            data=json.loads(self._read_body(32768).decode("utf-8"))
            if not isinstance(data,dict) or set(data)!={"text","expected_text"}:
                raise ValueError("INVALID_DRAFT")
            result=self.server.draft_store.update(
                parts.path[len("/drafts/"):],data["text"],data["expected_text"])
        except ValueError as exc:
            code=str(exc)
            if code in ("DRAFT_EDIT_CONFLICT","DRAFT_PUBLISH_LOCKED"):
                self._json(409,{"error":code.lower()})
            elif code=="DRAFT_NOT_FOUND":
                self._json(404,{"error":"draft_not_found"})
            else:
                self._json(400,{"error":"invalid_draft"})
            return
        except (UnicodeError,TypeError,json.JSONDecodeError):
            self._json(400,{"error":"invalid_draft"})
            return
        except (OSError,sqlite3.Error):
            self._json(503,{"error":"draft_store_unavailable"})
            return
        self._json(200,result)

    def do_DELETE(self):
        if not _client_is_loopback(self):
            self._send(403, "forbidden\n", "text/plain; charset=utf-8")
            return
        if not _authorized(self):
            self._unauthorized()
            return
        bearer_ok = self.headers.get("Authorization", "").startswith("Bearer ") and _authorized(self)
        if (self.headers.get("Origin") and not _same_origin(self)) or (not self.headers.get("Origin") and not bearer_ok):
            self._send(403, "origin rejected\n", "text/plain; charset=utf-8")
            return
        parts = urlsplit(self.path)
        if parts.path.startswith("/attachments/") and not parts.query:
            try:
                deleted = self.server.attachment_store.delete(parts.path[len("/attachments/"):])
            except AttachmentError:
                self._json(400, {"error": "invalid_attachment"})
                return
            except (OSError, sqlite3.Error):
                self._json(503, {"error": "attachment_store_unavailable"})
                return
            self._json(200, {"deleted": deleted})
            return
        if parts.query or not parts.path.startswith("/drafts/"):
            self._send(404, "not found\n", "text/plain; charset=utf-8")
            return
        try:
            deleted = self.server.draft_store.delete(parts.path[len("/drafts/"):])
        except ValueError as exc:
            if str(exc)=="DRAFT_PUBLISH_LOCKED":
                self._json(409, {"error":"draft_publish_locked"})
            else:
                self._json(400, {"error":"invalid_draft"})
            return
        except (OSError,sqlite3.Error):
            self._json(503, {"error": "draft_store_unavailable"})
            return
        self._json(200, {"deleted": deleted})

    def _assistant(self):
        session_id = _authenticated_scope(self)
        if session_id is None:
            self._unauthorized()
            return
        try:
            # Existing 16k-character tag import may occupy >32 KiB in UTF-8.
            payload = json.loads(self._read_body(131072).decode("utf-8"))
        except (ValueError, json.JSONDecodeError, UnicodeError):
            self._send(400, "bad request\n", "text/plain; charset=utf-8")
            return
        if not isinstance(payload, dict):
            self._send(400, "bad request\n", "text/plain; charset=utf-8")
            return
        if "dashboard" in payload:
            if payload.pop("dashboard") is not True or payload.get("message") or payload.get("goals") or payload.get("draft") or payload.get("attachments") or payload.get("media_post"):
                self._json(400,{"error":"dashboard_structured_action_required"})
                return
            if not (payload.get("catalog_action") or payload.get("selected_action") or payload.get("resume_plan") or payload.get("resume_snapshot") or payload.get("confirm") is True or payload.get("abort") is True):
                self._json(400,{"error":"dashboard_structured_action_required"})
                return
            session_id += ":dashboard"
        if "resume_plan" in payload:
            if set(payload)!={"resume_plan"}:
                self._json(400,{"error":"plan_restore_read_only"})
                return
            self._json(200,self.server.assistant.restore_plan(session_id,payload["resume_plan"]))
            return
        if "resume_snapshot" in payload:
            if set(payload)!={"resume_snapshot"}:
                self._json(400,{"error":"snapshot_restore_read_only"})
                return
            self._json(200,self.server.assistant.restore_snapshot(session_id,payload["resume_snapshot"]))
            return
        message = payload.get("message") if isinstance(payload.get("message"), str) else ""
        # Allow the existing 16k tag payload plus its short instruction prefix,
        # not an unbounded assistant request or a silently truncated message.
        if len(message)>16064:
            self._json(400, {"error": "assistant_message_too_long"})
            return
        request_id = payload.get("request_id") if isinstance(payload.get("request_id"), str) else None
        attachments = payload.get("attachments", [])
        try:
            records = self.server.attachment_store.describe(attachments)
        except (AttachmentError, OSError, sqlite3.Error, TypeError):
            self._json(400, {"error": "invalid_attachment_reference"})
            return
        if records or "media_post" in payload:
            from tumblrkit.chat_media_post import proposal
            try:
                fields=proposal(records,message,payload.get("media_post"),"media_post" in payload)
            except ValueError:
                self._json(200,{**self.server.assistant._pack("attachments_received",
                    "投稿指定を確認できません。添付は保存済みです。投稿本文・タグ・公開状態を指定してやり直してください。",False),"attachments":records})
                return
            if fields is not None:
                if any(payload.get(k) for k in ("confirm","abort","draft","catalog_action","selected_action")):
                    self._json(400,{"error":"media_post_conflicting_action"})
                    return
                result=self.server.assistant.turn(session_id=session_id,request_id=request_id,
                    catalog_action="tumblr_api.post_npf_create",catalog_payload=fields)
                result["attachments"]=records
                self._json(200,result)
                return
        # Owner-only CM commands reuse the existing private drafts SQLite.
        # Preview/management never sends a Telegram message.
        if message.strip().startswith(("CM一覧", "CMを追加", "このCMを停止",
                                       "CMを再開", "次のCMを見る")):
            from tumblrkit.cm_links import CMRegistry, handle_cm_message
            try:
                db = self.server.draft_store._connect()
                try:
                    with db:
                        response = handle_cm_message(CMRegistry(db), message)
                finally:
                    db.close()
            except (ValueError, TypeError):
                self._json(400, {"error": "cm_request_invalid"})
                return
            except (OSError, sqlite3.Error):
                self._json(503, {"error": "cm_store_unavailable"})
                return
            if response is not None:
                state, text = response
                self._json(200, self.server.assistant._pack(state, text, False))
                return
        # The current Assistant has no multimodal adapter. File bytes remain
        # private on Gserver; acknowledge receipt without pretending analysis.
        if records:
            result = self.server.assistant._pack(
                "attachments_received",
                str(len(records)) + "件の写真・ファイルを受け取りました。"
                "投稿するには「この画像を投稿して」などの指示、または添付の投稿ボタンを使ってください。AIによる画像・文書解析は未接続です。公開はしていません。",
                False,
            )
            result["attachments"] = records
            self._json(200, result)
            return
        self._json(200, self.server.assistant.turn(
            message=message,
            confirm=payload.get("confirm") is True,
            request_id=request_id,
            session_id=session_id,
            draft=payload.get("draft") is True,
            abort=payload.get("abort") is True,
            goals=payload.get("goals", []),
            selected_action=payload.get("selected_action"),
            selected_target=payload.get("selected_target"),
            catalog_action=payload.get("catalog_action"),
            catalog_payload=payload.get("catalog_payload") if isinstance(payload.get("catalog_payload"), dict) else None,
            existing_buttons=payload.get("existing_buttons"),
        ))


class AppServer:
    def __init__(self, release, token, host="127.0.0.1", port=0, ticket=False, assistant=None, telegram_adapter=None):
        self.release = Path(release)
        self.token = require_token(token)
        self.host = loopback_host(host)
        self.port = port
        self.ticket = ticket
        # Existing live owner app only; staging and injected test adapters
        # never start automatic provider traffic.
        self.patrol_worker_enabled=(port==8081 and assistant is None)
        self.owner_oauth = None
        if assistant is not None:
            self.assistant = assistant
        else:
            self.oauth_folder = Path.home() / ".config" / "tgtumbler" / "tumblr-oauth"
            owner_blog = os.environ.get("TUMBLR_OWNER_BLOG", "").strip()
            if not owner_blog and self.oauth_folder.is_dir():
                try:
                    owner_blog = load_owner_blog(self.oauth_folder) or ""
                except (ValueError, OSError):
                    owner_blog = ""
            self.owner_oauth = OwnerOAuth(self.oauth_folder, owner_blog or None)
            selected_blog = owner_blog
            if not selected_blog:
                try:
                    saved = self.owner_oauth.store.read()
                    selected_blog = saved.get("blog", "") if saved else ""
                    if selected_blog:
                        self.owner_oauth.blog = selected_blog
                except (ValueError, OSError, TypeError):
                    selected_blog = ""
            if selected_blog:
                tumblr_reader = _owner_tumblr_adapter(
                    self.owner_oauth,selected_blog,self.release)
            else:
                tumblr_reader = adapter_from_env()
            from tumblrkit.analytics_runtime import AnalyticsAdapter
            analytics=AnalyticsAdapter(
                DiscoveryStore(self.oauth_folder / "discovery.sqlite3"),
                campaign_db_path=self.release.resolve().parent.parent / "data" / "drafts.sqlite3",
                owner_blog=getattr(tumblr_reader,"blog",None))
            adapters={"analytics": analytics}
            if telegram_adapter is None:
                from tumblrkit.telegram_bridge_client import telegram_owner_from_env
                telegram_adapter = telegram_owner_from_env(
                    cm_store_path=self.release.resolve().parent.parent / "data" / "drafts.sqlite3")
            if telegram_adapter is not None:
                adapters["telegram"] = telegram_adapter
            if tumblr_reader:
                adapters["tumblr"]=tumblr_reader
                if getattr(tumblr_reader,"engagement",None) is not None:
                    adapters["engagement"]=tumblr_reader.engagement
            self.assistant = Assistant(bridge=Bridge(adapters))
        self.ticket_path = None
        self.httpd = None
        self.thread = None

    def __enter__(self):
        _release_commit(self.release)
        self.httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        self.httpd.release = self.release
        self.httpd.token = self.token
        self.httpd.conversation_scope_key = secrets.token_bytes(32)
        self.httpd.tickets = set()
        self.httpd.sessions = {}
        self.httpd.session_lock = threading.Lock()
        self.httpd.login_csrf = {}
        self.httpd.login_csrf_lock = threading.Lock()
        self.httpd.assistant = self.assistant
        self.httpd.owner_oauth = self.owner_oauth
        self.httpd.oauth_folder = getattr(self, 'oauth_folder', Path.home() / '.config' / 'tgtumbler' / 'tumblr-oauth')
        self.httpd.account_lock = threading.Lock()
        self.httpd.discovery_store = DiscoveryStore(
            Path.home() / ".config" / "tgtumbler" / "tumblr-oauth" / "discovery.sqlite3")
        self.httpd.library = Library(self.httpd.discovery_store)
        media_root=self.release.resolve().parent.parent / "data" / "media"
        media_root.mkdir(parents=True,exist_ok=True,mode=0o700)
        tools_dir=media_root.parent / "media-tools"
        # Paths are resolved when a user explicitly saves: installing approved
        # app-only tools later never requires restarting shared Gserver services.
        converter=Transcoder(str(tools_dir / "ffprobe"),str(tools_dir / "ffmpeg"))
        self.httpd.media_save = MediaSave(self.httpd.discovery_store,media_root,transcoder=converter)
        self.httpd.draft_store = DraftStore(self.release.resolve().parent.parent / "data" / "drafts.sqlite3")
        # Campaign/Referral schema is kept in the existing private drafts DB.
        # There is no new database or second posting service.
        from tumblrkit.core import connect as campaign_connect
        # The existing ledger now contains shipping information. Protect it
        # before SQLite opens it, including databases created by older releases.
        draft_path=self.httpd.draft_store.path
        draft_path.parent.mkdir(parents=True,exist_ok=True)
        fd=os.open(draft_path,os.O_RDONLY|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid():
                raise PermissionError("campaign_store_not_private")
            os.fchmod(fd,0o600)
        finally:
            os.close(fd)
        campaign_db = campaign_connect(str(draft_path))
        from tumblrkit.campaign_runtime import CampaignContest
        CampaignContest(campaign_db)
        campaign_db.close()
        # Assistant and the owner UI must use the same durable draft records.
        from tumblrkit.post_scheduler import ScheduledPublisher
        self.httpd.scheduler=ScheduledPublisher(
            self.httpd.draft_store,
            publisher=lambda: getattr(
                self.httpd.assistant.bridge.adapters.get("tumblr"),"publisher",None))
        self.httpd.assistant.draft_store = self.httpd.draft_store
        # Stable owner scope across process restarts, never a stored raw credential.
        snapshot_scope=hmac.new(self.token.encode("utf-8"),b"assistant-read-snapshot-v1",hashlib.sha256).hexdigest()
        self.httpd.assistant.snapshot_store=SnapshotStore(self.httpd.draft_store,snapshot_scope)
        self.httpd.assistant.plan_checkpoint=PlanCheckpoint(self.httpd.draft_store,snapshot_scope)
        self.httpd.attachment_store = AttachmentStore(self.release.resolve().parent.parent / "data")
        publisher=getattr(self.httpd.assistant.bridge.adapters.get("tumblr"),"publisher",None)
        if publisher is not None:
            publisher.attachments=self.httpd.attachment_store
            publisher.media=self.httpd.media_save

        def catalog_perform(action, payload):
            from contextlib import closing
            from tumblrkit.conversation_ops import perform as converse
            from tumblrkit.core import connect as campaign_connect
            from tumblrkit.follower_analytics import FollowerAnalytics
            adapters = self.httpd.assistant.bridge.adapters
            tumblr = adapters.get("tumblr")
            with closing(campaign_connect(str(self.httpd.draft_store.path))) as db:
                return converse(action, payload, {
                    "drafts": self.httpd.draft_store,
                    "discovery": self.httpd.discovery_store,
                    "engagement": adapters.get("engagement"),
                    "campaign_db": db,
                    "attachments": self.httpd.attachment_store,
                    "media": self.httpd.media_save,
                    "telegram": adapters.get("telegram"),
                    "analytics": adapters.get("analytics"),
                    "author": None if self.httpd.assistant.dialog.get("dashboard_direct") else self.httpd.assistant.author_copy,
                    "account": self.httpd.owner_oauth,
                    "library": self.httpd.library,
                    "scheduler": self.httpd.scheduler,
                    "followers": FollowerAnalytics(tumblr, self.httpd.discovery_store) if tumblr else None,
                    "tumblr": tumblr,
                })

        self.httpd.assistant.catalog_perform = catalog_perform
        if self.ticket:
            ticket = secrets.token_urlsafe(24)
            self.httpd.tickets.add(ticket)
            self.ticket_path = "/session/ticket/" + ticket
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        # One bounded owner-app timer. No new worker service or Bot.
        # Items are submitted only after explicit owner scheduling.
        self.scheduler_stop=threading.Event()
        def process_schedules():
            while not self.scheduler_stop.wait(15):
                try:
                    self.httpd.scheduler.dispatch_due()
                except (sqlite3.Error,OSError,ValueError):
                    # The persistent schedule remains visible for reconciliation.
                    pass
                # Existing timer, bounded private owner traffic only for registered links.
                try:
                    from tumblrkit.gate_entry_runtime import GateEntry
                    from contextlib import closing
                    from tumblrkit.core import connect
                    telegram=self.httpd.assistant.bridge.adapters.get("telegram")
                    if callable(getattr(telegram,"entry_events",None)):
                        with closing(connect(str(self.httpd.draft_store.path))) as db:
                            GateEntry(db,telegram).sync_once()
                except (sqlite3.Error,OSError,ValueError):
                    pass
                # Independent owner-confirmed winner delivery via existing timer.
                try:
                    from tumblrkit.gate_entry_runtime import deliver_authorized_notice
                    from contextlib import closing
                    from tumblrkit.core import connect
                    telegram=self.httpd.assistant.bridge.adapters.get("telegram")
                    from tumblrkit.campaign_contacts import SMTPMail,deliver_waiting_confirmation
                    mail=SMTPMail()
                    mail_ready=mail.ready()
                    if callable(getattr(telegram,"winner_dm",None)) or mail_ready:
                        with closing(connect(str(self.httpd.draft_store.path))) as db:
                            if mail_ready:
                                try:deliver_waiting_confirmation(db,mail)
                                except (sqlite3.Error,OSError,ValueError):pass
                            deliver_authorized_notice(db,telegram,mail=mail)
                except (sqlite3.Error,OSError,ValueError):
                    pass
                # Retention is independent of provider connectivity.
                try:
                    from tumblrkit.campaign_retention import tick,deliver_bridge_retirement
                    from contextlib import closing
                    from tumblrkit.core import connect
                    with closing(connect(str(self.httpd.draft_store.path))) as db:
                        tick(db)
                        deliver_bridge_retirement(db,self.httpd.assistant.bridge.adapters.get("telegram"))
                except (sqlite3.Error,OSError,ValueError):
                    pass
        self.scheduler_thread=threading.Thread(target=process_schedules,daemon=True)
        self.scheduler_thread.start()
        self.patrol_thread=None
        if self.patrol_worker_enabled:
            def process_patrols():
                while not self.scheduler_stop.wait(15):
                    try:
                        self.httpd.assistant.tick_registered_patrol()
                    except (sqlite3.Error,OSError,ValueError,CheckpointError):
                        # A durable read remains recoverable; no write is retried.
                        pass
            self.patrol_thread=threading.Thread(target=process_patrols,daemon=True)
            self.patrol_thread.start()

        return self

    def __exit__(self, exc_type, exc, tb):
        self.scheduler_stop.set()
        self.scheduler_thread.join(timeout=3)
        if self.patrol_thread:self.patrol_thread.join(timeout=3)
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        return False


def _cmd_build(args):
    build_release(args.app, args.dest, args.commit)
    print("BUILD_COMMIT=" + args.commit)


def _cmd_rollback(args):
    print("ROLLBACK_COMMIT=" + rollback_release(args.dest))


def _cmd_status(args):
    print(json.dumps(release_status(args.release), sort_keys=True))


def _cmd_serve(args):
    token = require_token(os.environ.get("TUMBLR_APP_ACCESS_TOKEN", ""))
    ticket = os.environ.get("TUMBLR_APP_LOOPBACK_TICKET") == "1"
    with AppServer(args.release, token, args.bind, args.port, ticket=ticket) as server:
        if server.ticket_path:
            print(f"LOOPBACK_TICKET=http://{server.host}:{server.port}{server.ticket_path}", flush=True)
        else:
            print(f"SERVING=http://{server.host}:{server.port}", flush=True)
        try:
            server.thread.join()
        except KeyboardInterrupt:
            return


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tumblrkit.appserve")
    commands = parser.add_subparsers(dest="cmd", required=True)
    build = commands.add_parser("build")
    build.add_argument("--app", type=Path, default=Path("app"))
    build.add_argument("--dest", type=Path, default=Path("dist"))
    build.add_argument("--commit", required=True)
    build.set_defaults(func=_cmd_build)
    serve = commands.add_parser("serve")
    serve.add_argument("--release", type=Path, default=Path("dist/current"))
    serve.add_argument("--bind", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=int(os.environ.get("TUMBLR_APP_PORT", "8081")))
    serve.set_defaults(func=_cmd_serve)
    rollback = commands.add_parser("rollback")
    rollback.add_argument("--dest", type=Path, default=Path("dist"))
    rollback.set_defaults(func=_cmd_rollback)
    status = commands.add_parser("status")
    status.add_argument("--release", type=Path, default=Path("dist/current"))
    status.set_defaults(func=_cmd_status)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
