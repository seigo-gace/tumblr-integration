"""Assistant loop for the operation screen.

Proposals stay separate from execution. Publish and announcement actions need
an explicit confirmation. Missing providers, unknown tools and failed calls are
not reported as completed work. Secret-like text is removed before any provider
prompt. Paid fallback is not attempted.
"""
import json
import hashlib
import os
import socket
import sqlite3
import re
import uuid
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from tumblrkit.bridge import ALLOWED, CONFIRM, Bridge, ActionRequest, ActionResult
from tumblrkit.conversation import (
    BRIDGE_TARGET_FIELD, ALL_FIELDS as OPERATION_FIELDS, advance_dialog, blank_dialog, choice_prompt,
    everyday, extract, find_actions, ingest, operation_names, operation_field_schema, pick_waiting, consultation_request, _extract_fields,
    registered_patrol, step, tag_registration_request, unlisted_management_request, continuation_request,
    single_owner_request, numbered_engagement_sequence, explicit_blog_target, bulk_follow_request, SHORTCUT_CHOICES,
)
from tumblrkit.action_catalog import BRIDGE_ROUTES, resolve_bridge_action
from tumblrkit.result_operations import compose as compose_results, validate_steps
from tumblrkit import dependent_plan
from tumblrkit.plan_checkpoint import CheckpointError
from tumblrkit.official_operations import OPERATIONS as OFFICIAL_OPERATIONS
from tumblrkit.official_controls import CONTROLS, FIELDS as CONTROL_FIELDS
from tumblrkit.api_safety import TumblrBudgetCooldown,TumblrBudgetWait

MODULES = (
    "account", "discovery", "library", "media", "engagement",
    "publishing", "campaigns", "referrals", "analytics",
)
INDEX = (
    ("tumblr.discover", ("検索", "見つけ", "発見")),
    ("tumblr.list_posts", ("一覧", "投稿を見")),
    ("tumblr.publish_draft", ("公開", "投稿して")),
    ("tumblr.edit_post", ("投稿を編集", "公開後編集")),
    ("tumblr.delete_post", ("投稿を削除", "公開投稿削除")),
    ("tumblr.reconcile_post", ("投稿の状態確認", "変更結果を照合")),
    ("telegram.check_membership", ("参加確認", "メンバー確認")),
    ("telegram.publish_announcement", ("告知",)),
    ("analytics.get_summary", ("分析", "集計")),
    ("engagement.like", ("スキ", "好き", "すき", "いいね", "Like")),
    ("engagement.reblog", ("リブログ", "Reblog")),
    ("engagement.follow", ("フォローして", "Follow")),
)
SECRET = re.compile(r"(?i)(bearer\s+[A-Za-z0-9._~+/=-]{8,}|api[_-]?key\s*[:=]\s*\S+|sk-[A-Za-z0-9]+|ghp_[A-Za-z0-9]+)")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TELEGRAM = re.compile(r"(?i)\b(tg://\S+|@[A-Za-z0-9_]{5,})")
TARGET = re.compile(r"対象(?:[:：]\s*|\s+)([^\r\n]{1,64})")
GOALS = frozenset(("巡回", "投稿", "キャンペーン", "集計", "メディア"))
# These are the *currently wired* dispatch actions only. Future catalog IDs
# must be imported from the exact original 79-ID artifact, not invented here.
GOAL_ACTIONS = {
    "巡回": ("tumblr.discover", "tumblr.list_posts",
             "engagement.like", "engagement.reblog", "engagement.follow"),
    "投稿": ("tumblr.list_posts", "tumblr.publish_draft",
             "tumblr.edit_post", "tumblr.delete_post",
             "tumblr.reconcile_post"),
    "キャンペーン": (),
    "集計": ("analytics.get_summary",),
    "メディア": ("tumblr.discover",),
}
# Owner operations already implemented outside the Bridge. They become assistant
# actions only when the running app binds the same stores the owner screens use.
CATALOG_FIELDS = {
    "publisher.01": (frozenset({"text"}),),
    "publisher.02": (frozenset({"draft_id", "text", "expected_text"}),),
    "publisher.03": (frozenset({"draft_id"}),),
    "publisher.04": (frozenset({"draft_id", "attachment_ids", "media_job_ids"}),),
    "publisher.05": (frozenset({"draft_id"}), frozenset({"draft_id", "apply"})),
    "engagement.02": (frozenset({"candidate_id", "comment"}),),
    "engagement.07": (frozenset({"engagement_action", "target"}),),
    "campaign.02": (frozenset({"campaign_id"}), frozenset({"campaign_id","source_draft_id"})),
    "campaign.08": (frozenset({"campaign_id"}), frozenset({"campaign_id", "event_id"})),
    "referral.02": (frozenset({"campaign_id", "referrer_id"}),),
    "referral.03": (
        frozenset({"campaign_id", "source_post_id"}),
        frozenset({"campaign_id", "source_post_id", "destination", "confirmed"}),
    ),
    "referral.04": (frozenset({"campaign_id", "name"}),frozenset({"campaign_id","name","gate_topic_id"})),
    "analytics.09": (frozenset(),),
    "analytics.10": (frozenset(),),
}
CATALOG_GOALS = {
    "巡回": (("engagement.02", "discovery"), ("engagement.07", "engagement_history")),
    "投稿": tuple((action, "drafts") for action in (
        "publisher.01", "publisher.02", "publisher.03", "publisher.04", "publisher.05")),
    "キャンペーン": (("campaign.02", "campaign"), ("campaign.08", "campaign"),
                 ("referral.02", "campaign"), ("referral.03", "campaign"), ("referral.04", "campaign")),
    "集計": (("analytics.09", "analytics"), ("analytics.10", "analytics")),
}
CATALOG_EXTERNAL = frozenset({"engagement.07", "campaign.08"})



# Stable production model IDs verified against official provider catalogs.
# Do not automatically substitute a preview, higher-priced or unknown model.
GEMINI_MODEL = "gemini-3.5-flash-lite"
GROQ_MODEL = "openai/gpt-oss-20b"
GEMINI_MODEL_URL = "https://generativelanguage.googleapis.com/v1beta/models/" + GEMINI_MODEL
GROQ_MODEL_URL = "https://api.groq.com/openai/v1/models/" + GROQ_MODEL


class ProviderError(Exception):
    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        # Fixed diagnostic labels only, never provider bodies or prompts.
        self.detail = detail


def redact(text):
    cleaned = SECRET.sub("[redacted]", text)
    cleaned = EMAIL.sub("[redacted]", cleaned)
    cleaned = TELEGRAM.sub("[redacted]", cleaned)
    # One-time campaign claim/reverse-link capabilities and OAuth secrets
    # are credentials too, even when pasted as a URL rather than a header.
    cleaned = re.sub(r"(?i)([?&](?:ticket|reverse|code|state|access_token|refresh_token|client_secret|api_key|token|invite_hash)=)[^&#\s<>]+",
                     r"\1[redacted]", cleaned)
    # Invitation links are bearer capabilities. Strip the secret even when
    # the user pastes a complete URL, or a labelled invite_hash in chat.
    cleaned = re.sub(r"(?i)(https?://(?:www\.)?tumblr\.com/join/)[^/?#\s<>]+",
                     r"\1[redacted]", cleaned)
    cleaned = re.sub(r"(?i)((?:invite_hash|招待コード|招待ハッシュ)[ \t]*[:：=][ \t]*)[^\s<>]+",
                     r"\1[redacted]", cleaned)
    return cleaned


def match_index(text):
    found = [action for action, words in INDEX if any(word in text for word in words)]
    if unlisted_management_request(text):
        return ["unlisted"]
    return found



class DurableFreeQuota:
    """Fail-closed, cross-restart reservation before any live provider request.

    Counts attempted requests, including failures. One SQLite file must be shared
    by every running copy of this operation app on the same host.
    """

    # Public zero-cost request ceilings for the configured model/provider.
    # Gemini's actual free limits vary by project: defer to provider rejection.
    # Token limits and other clients sharing the organization are authoritative
    # at the provider, not approximated by counting characters or requests.
    LIMITS = {"groq": (1000,30), "openrouter": (50,20), "gemini": (None,None)}

    def __init__(self, env):
        self.enabled = env.get("TUMBLR_AI_LIVE_ENABLED") == "1"
        self.path = env.get("TUMBLR_AI_QUOTA_DB", "").strip()

    def reserve(self, provider):
        if not self.enabled or not self.path:
            raise ProviderError("ai_disabled")
        import sqlite3
        import stat
        import time
        from pathlib import Path
        from contextlib import closing

        if provider not in self.LIMITS:
            raise ProviderError("model_forbidden")
        now = int(time.time())
        day = now // 86400
        try:
            path = Path(self.path)
            # Release preflight is not a lifetime guarantee. Never recreate a
            # deleted quota ledger or follow a substituted file at runtime.
            if not path.is_absolute() or path.is_symlink() or path.parent.is_symlink():
                raise OSError("quota_path_invalid")
            info = path.stat()
            folder = path.parent.stat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or not stat.S_ISDIR(folder.st_mode)
                    or folder.st_uid != os.getuid() or folder.st_mode & 0o077):
                raise OSError("quota_path_invalid")
            with closing(sqlite3.connect(path.as_uri()+"?mode=rw", uri=True,
                                         timeout=3, isolation_level=None)) as db:
                db.execute("PRAGMA busy_timeout=3000")
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS ai_request_budget "
                    "(day INTEGER NOT NULL, provider TEXT NOT NULL, count INTEGER NOT NULL, "
                    "last_attempt INTEGER NOT NULL, PRIMARY KEY(day, provider))"
                )
                db.execute("CREATE TABLE IF NOT EXISTS ai_minute_attempts (provider TEXT NOT NULL, attempted INTEGER NOT NULL)")
                db.execute("CREATE INDEX IF NOT EXISTS ai_minute_provider_time ON ai_minute_attempts(provider,attempted)")
                db.execute("CREATE TABLE IF NOT EXISTS ai_provider_wait (provider TEXT PRIMARY KEY, until INTEGER NOT NULL)")
                blocked=db.execute("SELECT until FROM ai_provider_wait WHERE provider=?",(provider,)).fetchone()
                if blocked and blocked[0]>now:
                    db.execute("ROLLBACK")
                    raise ProviderError("quota_cooldown")
                cap,rpm=self.LIMITS[provider]
                previous=db.execute("SELECT count FROM ai_request_budget WHERE day=? AND provider=?",(day,provider)).fetchone()
                if cap is not None and previous and previous[0]>=cap:
                    db.execute("ROLLBACK")
                    raise ProviderError("quota_exhausted")
                db.execute("DELETE FROM ai_minute_attempts WHERE attempted<=?",(now-60,))
                recent=db.execute("SELECT COUNT(*) FROM ai_minute_attempts WHERE provider=?",(provider,)).fetchone()[0]
                if rpm is not None and recent>=rpm:
                    db.execute("ROLLBACK")
                    raise ProviderError("quota_cooldown")
                db.execute("INSERT INTO ai_minute_attempts VALUES(?,?)",(provider,now))
                db.execute(
                    "INSERT INTO ai_request_budget(day,provider,count,last_attempt) "
                    "VALUES(?,?,1,?) ON CONFLICT(day,provider) DO UPDATE SET "
                    "count=count+1,last_attempt=excluded.last_attempt",
                    (day, provider, now),
                )
                db.execute("COMMIT")
        except ProviderError:
            raise
        except (OSError, sqlite3.Error):
            raise ProviderError("quota_unavailable") from None

    def record_usage(self,provider,payload):
        """Store only numeric consumption, never messages or response text."""
        if not isinstance(payload,dict):return
        usage=payload.get("usageMetadata" if provider=="gemini" else "usage")
        if not isinstance(usage,dict):return
        total=usage.get("totalTokenCount" if provider=="gemini" else "total_tokens")
        if type(total) is not int or total<0:return
        self._record(provider,total_tokens=total)

    def record_wait(self,provider,seconds):
        if type(seconds) is int and 1<=seconds<=86400*7:
            self._record(provider,seconds=seconds)

    def _record(self,provider,total_tokens=None,seconds=None):
        import sqlite3,stat
        from pathlib import Path
        from contextlib import closing
        now=int(time.time())
        try:
            path=Path(self.path)
            if not path.is_absolute() or path.is_symlink() or path.parent.is_symlink():
                raise OSError("quota_path_invalid")
            info,folder=path.stat(),path.parent.stat()
            if (not stat.S_ISREG(info.st_mode) or not stat.S_ISDIR(folder.st_mode)
                    or info.st_uid!=os.getuid() or folder.st_uid!=os.getuid()
                    or info.st_mode&0o077 or folder.st_mode&0o077):
                raise OSError("quota_path_invalid")
            with closing(sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,timeout=3)) as db,db:
                if total_tokens is not None:
                    db.execute("CREATE TABLE IF NOT EXISTS ai_token_usage(day INTEGER,provider TEXT,tokens INTEGER NOT NULL,PRIMARY KEY(day,provider))")
                    db.execute("INSERT INTO ai_token_usage VALUES(?,?,?) ON CONFLICT(day,provider) DO UPDATE SET tokens=tokens+excluded.tokens",(now//86400,provider,total_tokens))
                if seconds is not None:
                    db.execute("CREATE TABLE IF NOT EXISTS ai_provider_wait(provider TEXT PRIMARY KEY,until INTEGER NOT NULL)")
                    db.execute("INSERT INTO ai_provider_wait VALUES(?,?) ON CONFLICT(provider) DO UPDATE SET until=MAX(until,excluded.until)",(provider,now+seconds))
        except (OSError,sqlite3.Error):
            raise ProviderError("quota_unavailable") from None

class ScriptedProvider:
    def __init__(self, name, payload=None, error=None, paid=True):
        self.name = name
        self.paid = paid
        self.payload = payload
        self.error = error
        self.prompts = []

    def complete(self, prompt):
        self.prompts.append(prompt)
        if self.error:
            raise ProviderError(self.error)
        return dict(self.payload or {})


class HttpProvider:
    def __init__(self, name, url, headers, paid, transport, model=None, quota=None):
        self.name = name
        self.url = url
        self.headers = headers
        self.paid = paid
        self.transport = transport
        self.model = model
        self.quota = quota

    def complete(self, prompt, *, response_schema=None):
        if self.quota is not None:
            self.quota.reserve(self.name)
        status, payload = self.transport.post(self.url, self.headers, json.dumps(self._body(prompt, response_schema=response_schema)).encode("utf-8"))
        failure = _http_failure(status, payload)
        if self.quota is not None:
            self.quota.record_usage(self.name,payload)
            if status==429:
                self.quota.record_wait(self.name,getattr(self.transport,"retry_after_seconds",None))
        if failure:
            raise ProviderError(failure)
        try:
            plan = _decode_model_object(_provider_text(self.name, payload), allow_fence=self.name=="openrouter")
            if not isinstance(plan, dict):
                raise ProviderError("invalid_response", "non_object")
            return plan
        except json.JSONDecodeError:
            raise ProviderError("invalid_response", "invalid_json") from None
        except (TypeError, KeyError, IndexError, AttributeError):
            raise ProviderError("invalid_response", "response_envelope") from None

    def _body(self, prompt, *, response_schema=None):
        if self.name == "gemini":
            config = {"responseMimeType": "application/json"}
            if response_schema is not None:
                config["responseJsonSchema"] = response_schema
            return {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": config,
            }
        model = self.model or (GROQ_MODEL if self.name == "groq" else "openrouter/free")
        body = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        if self.name in ("groq","openrouter"):
            body["response_format"] = {"type": "json_object"}
            body["stream"] = False
        if self.name == "openrouter":
            # Route only to a backend that accepts the requested JSON contract.
            body["provider"] = {"require_parameters": True}
        if self.name == "groq":
            # GPT-OSS uses include_reasoning, not the older reasoning_format.
            body["include_reasoning"] = False
            body["stream"] = False
        return body


def providers_from_env(env, transport=None):
    quota = DurableFreeQuota(env) if transport is None else None
    transport = transport or UrllibTransport()
    chosen = []
    # Keep the existing provider keys, but use only zero-price models by default.
    # The former provider split is available only through explicit owner configuration.
    mode = env.get("TUMBLR_AI_ROUTING_MODE", "free_router")
    if mode not in ("free_router", "legacy_split"):
        raise ProviderError("invalid_routing_mode")
    if mode == "legacy_split" and env.get("TUMBLR_GEMINI_API_KEY"):
        chosen.append(HttpProvider(
            "gemini",
            GEMINI_MODEL_URL + ":generateContent",
            {"x-goog-api-key": env["TUMBLR_GEMINI_API_KEY"]},
            True,
            transport,
            quota=quota,
        ))
    if mode == "legacy_split" and env.get("TUMBLR_GROQ_API_KEY"):
        chosen.append(HttpProvider(
            "groq",
            "https://api.groq.com/openai/v1/chat/completions",
            {"authorization": "Bearer " + env["TUMBLR_GROQ_API_KEY"]},
            True,
            transport,
            quota=quota,
        ))
    model = env.get("TUMBLR_OPENROUTER_MODEL", "openrouter/free")
    if env.get("TUMBLR_OPENROUTER_API_KEY"):
        if not str(model).endswith(":free") and model != "openrouter/free":
            raise ProviderError("paid_model_forbidden")
        chosen.append(HttpProvider(
            "openrouter",
            "https://openrouter.ai/api/v1/chat/completions",
            {"authorization": "Bearer " + env["TUMBLR_OPENROUTER_API_KEY"]},
            False,
            transport,
            model=model,
            quota=quota,
        ))
    return chosen


def ai_runtime_status(env):
    """Configuration only: no provider requests, quota writes or secret output."""
    mode = env.get("TUMBLR_AI_ROUTING_MODE", "free_router")
    result = {"routing_mode": mode if mode in ("free_router", "legacy_split") else "invalid",
              "live_enabled": env.get("TUMBLR_AI_LIVE_ENABLED") == "1",
              "quota_configured": bool(env.get("TUMBLR_AI_QUOTA_DB", "").strip()),
              "providers": [], "configuration_error": None, "provider_verified": False}
    try:
        result["providers"] = [provider.name for provider in providers_from_env(env)]
    except ProviderError as exc:
        result["configuration_error"] = exc.code if exc.code in (
            "invalid_routing_mode", "paid_model_forbidden") else "invalid_configuration"
    result["configured"] = bool(result["providers"]) and result["configuration_error"] is None
    return result


def _decode_model_object(raw, *, allow_fence=False):
    """Parse exactly one complete JSON object; never salvage partial output."""
    if not isinstance(raw,str):
        raise ProviderError("invalid_response","non_text_content")
    if not raw.strip():
        raise ProviderError("invalid_response","empty_visible_text")
    if allow_fence:
        fenced=re.fullmatch(r"\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n```\s*",raw,re.DOTALL|re.IGNORECASE)
        if fenced:raw=fenced.group(1)
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ProviderError("invalid_response","duplicate_json_key")
            result[key]=value
        return result
    def reject_constant(value):
        raise ProviderError("invalid_response","invalid_json_constant")
    return json.loads(raw,object_pairs_hook=unique,parse_constant=reject_constant)


def _http_failure(status, payload):
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict) and error.get("type") == "permissions_error":
        return "model_forbidden"
    if status == 429 or (isinstance(error, dict) and error.get("status") == "RESOURCE_EXHAUSTED"):
        return "rate_limited"
    if status == 401:
        return "provider_auth_failed"
    if status == 404:
        return "model_forbidden"
    if status == 403:
        return "provider_access_denied"
    if status == 402 or error == "quota":
        return "free_tier_exhausted"
    if 500 <= status <= 599:
        return "provider_unavailable"
    if status != 200 or not isinstance(payload, dict):
        return "failed"
    return None


def _provider_text(name, payload):
    if name == "gemini":
        candidate = payload["candidates"][0]
        reason = candidate.get("finishReason", "STOP")
        if reason != "STOP":
            # Preserve all provider stop decisions; never turn partial or
            # blocked output into an executable operation.
            detail = {"MAX_TOKENS": "output_truncated", "SAFETY": "provider_safety",
                      "RECITATION": "provider_recitation",
                      "PROHIBITED_CONTENT": "provider_safety",
                      "BLOCKLIST": "provider_safety"}.get(
                          reason if isinstance(reason, str) else "", "provider_incomplete")
            raise ProviderError("invalid_response", detail)
        parts = candidate["content"]["parts"]
        visible = [part["text"] for part in parts
                   if isinstance(part.get("text"), str) and not part.get("thought")]
        if not visible:
            raise ProviderError("invalid_response", "empty_visible_text")
        return "".join(visible)
    choice = payload["choices"][0]
    reason=choice.get("finish_reason","stop")
    if reason!="stop":
        detail={"length":"output_truncated","content_filter":"provider_safety","tool_calls":"unexpected_tool_call","error":"provider_incomplete"}.get(reason if isinstance(reason,str) else "","provider_incomplete")
        raise ProviderError("invalid_response",detail)
    message=choice["message"]
    if message.get("refusal"):
        raise ProviderError("invalid_response","provider_safety")
    if message.get("tool_calls") or message.get("function_call"):
        raise ProviderError("invalid_response","unexpected_tool_call")
    return message["content"]


class UrllibTransport:
    MAX_RESPONSE_BYTES = 1024 * 1024
    # Free-router inference can outlast a 20-second socket deadline.
    FREE_ROUTER_TIMEOUT = 45
    DEFAULT_TIMEOUT = 20

    def post(self, url, headers, body):
        self.retry_after_seconds=None
        request = Request(url, data=body, headers={
            "content-type": "application/json",
            "accept": "application/json",
            "user-agent": "tgtumbler-assistant",
            **headers,
        }, method="POST")
        try:
            timeout=self.FREE_ROUTER_TIMEOUT if url == "https://openrouter.ai/api/v1/chat/completions" else self.DEFAULT_TIMEOUT
            with urlopen(request, timeout=timeout) as response:
                raw = response.read(self.MAX_RESPONSE_BYTES + 1)
                if len(raw) > self.MAX_RESPONSE_BYTES:
                    raise ProviderError("invalid_response","response_too_large")
                try:
                    return response.status, json.loads(raw.decode("utf-8"))
                except (UnicodeError, ValueError):
                    raise ProviderError("invalid_response","invalid_http_json") from None
        except HTTPError as error:
            value=error.headers.get("Retry-After") if error.headers else None
            if isinstance(value,str) and value.isdecimal() and len(value)<=7:
                self.retry_after_seconds=int(value)
            try:
                raw = error.read(self.MAX_RESPONSE_BYTES + 1)
                payload = json.loads(raw.decode("utf-8")) if len(raw) <= self.MAX_RESPONSE_BYTES else {}
            except (UnicodeError, ValueError, OSError):
                payload = {}
            return error.code, payload
        except (TimeoutError, socket.timeout):
            raise ProviderError('network_unavailable') from None
        except (URLError, OSError):
            raise ProviderError('network_unavailable') from None


def _order(text, providers, compose=False):
    simple = (not compose and len(text) <= 80 and
              not any(word in text for word in ("計画", "文章", "書いて", "構成", "企画", "設計", "提案", "投稿文", "本文")))
    names = ["groq", "gemini"] if simple else ["gemini", "groq"]
    ranked = []
    for name in names:
        ranked.extend(item for item in providers if item.name == name)
    ranked.extend(item for item in providers if item.name == "openrouter")
    return ranked


def _resolve_catalog_bridge(action_id,target=""):
    # Explicit canonical source names and bare terms denote the same target.
    # Normalize only the prefix owned by this particular discovery operation.
    prefix={"discovery.05":"tag:","discovery.04":"related:"}.get(action_id)
    if prefix and isinstance(target,str):
        target=target.strip()
        if target.startswith(prefix):
            target=target[len(prefix):].strip()
    return resolve_bridge_action(action_id,target)


class Assistant:
    def __init__(self, bridge=None, providers=None, transport=None, draft_store=None,
                 catalog_perform=None):
        self.bridge = bridge or Bridge({})
        self.providers = providers
        self.transport = transport
        self.pending = {}
        self.dialog = blank_dialog()
        self._turn_lock = threading.RLock()
        self._scoped_turns = {}
        # Per-primary transient outage window, no background retries.
        # The existing durable quota still admits every external attempt.
        self._provider_outage_until = {}
        # One durable Owner draft store; no second in-memory draft ledger.
        self.draft_store = draft_store
        self.catalog_perform = catalog_perform
        self.snapshot_store = None
        self.plan_checkpoint = None

    # These read owners return the same verified discovery view contract.
    # A fresh result plan cannot mix a write or an arbitrary provider request.
    RESULT_SOURCES=frozenset(("discovery.01","discovery.02","discovery.03","discovery.04","discovery.05","tumblr_api.blog_posts","tumblr_api.tagged","tumblr_api.dashboard","tumblr_api.blog_likes","tumblr_api.user_likes"))

    def _available(self):
        if self.providers is not None:
            return list(self.providers)
        return providers_from_env(os.environ, self.transport)

    def turn(self, message="", confirm=False, request_id=None, draft=False, abort=False,
             goals=None, selected_action=None, selected_target=None, catalog_action=None,
             catalog_payload=None, existing_buttons=None, session_id=None):
        """Correlate authenticated HTTP turns without sharing conversation state.

        session_id is a trusted server-side scope, never prompt data.
        Calls without a scope retain the original direct-call interface.
        """
        args = dict(message=message, confirm=confirm, request_id=request_id,
                    draft=draft, abort=abort, goals=goals,
                    selected_action=selected_action, selected_target=selected_target,
                    catalog_action=catalog_action, catalog_payload=catalog_payload,
                    existing_buttons=existing_buttons)
        with self._turn_lock:
            if session_id is None:
                response=self._turn(**args)
                self.dialog.pop("fresh_result_composed",None)
                return response
            if not isinstance(session_id, str) or not session_id:
                return self._pack("failed", "会話を識別できません。実行していません。",
                                  False, recovery=True)
            # Direct owner UI uses a structured, read-only route. Reuse an
            # existing durable read patrol instead of creating a duplicate.
            if (catalog_action=="discovery.registered_patrol" and request_id is None
                    and catalog_payload=={} and not any((message,confirm,draft,abort,selected_action,selected_target,existing_buttons))
                    and self.plan_checkpoint):
                try:
                    active=next((job["resume_plan"] for job in self.plan_checkpoint.patrol_summaries()
                                 if job["status"]=="reading"),None)
                except (ValueError,OSError,sqlite3.Error):
                    return self._pack("failed","保存済み巡回の状態を確認できません。新しい巡回は開始していません。",False,recovery=True)
                if active:
                    restored=self.restore_plan(session_id,active)
                    if restored.get("state")=="input_required":
                        for key,record in list(self._scoped_turns.items()):
                            if (key[0]==session_id and key[1]!=restored.get("request_id")
                                    and record["kind"]=="input" and record["dialog"].get("plan_resume")==active
                                    and not record["dialog"].get("suspended_patrol")):
                                self._scoped_turns.pop(key,None)
                    return restored
            return self._scoped_turn(session_id, args)

    def _save_plan(self):
        if self.plan_checkpoint and (self.dialog.get("dependent_plan") or self.dialog.get("registered_job")):
            try:
                self.plan_checkpoint.save(self.dialog)
            except (ValueError,OSError,sqlite3.Error) as exc:
                raise CheckpointError("plan_checkpoint_unavailable") from exc

    def restore_plan(self,session_id,token):
        with self._turn_lock:
            try:
                if not self.plan_checkpoint:raise ValueError("plan_checkpoint_unavailable")
                dialog=self.plan_checkpoint.restore(token)
            except (ValueError,OSError,sqlite3.Error):
                return self._pack("failed","保存済み計画を復元できません。操作は実行していません。",False)
            active=bool(dialog.get("current") or dialog.get("queue") or dialog.get("tag_queue") or dialog.get("bulk_follow_queue"))
            response=self._pack("input_required" if active else "completed",
                "保存済み計画の状態を復元しました。実行済み・結果不明の操作は再送しません。承認は復元していません。"+(" 続行するには「続ける」と指示してください。" if active else ""),
                False,recovery=active)
            if active:
                ident=uuid.uuid4().hex
                response["request_id"]=ident
                due=dialog.get("plan_wait_until")
                wait=max(0,due-int(self.plan_checkpoint.clock())) if type(due) is int else 0
                self._scoped_turns[(session_id,ident)]={"kind":"input","dialog":dialog,"pending":{},
                    "goals":[],"expires":time.monotonic()+(30*24*60*60 if dialog.get("registered_job") else 12*60*60+wait)}
                if 1<=wait<=86400 and (dialog.get("current") in OFFICIAL_OPERATIONS or dialog.get("current") in self.RESULT_SOURCES):
                    response["plan_resume_after_seconds"]=wait
            if dialog.get("registered_job"):
                response.update(resume_plan=token,durable_patrol=True,
                                patrol_active=bool(dialog.get("registered_active") and dialog.get("tag_queue")))
                if response["patrol_active"]:
                    due=dialog.get("patrol_due_at")
                    if type(due) is int:
                        wait=due-int(self.plan_checkpoint.clock())
                        if 1<=wait<=86400:response["patrol_resume_after_seconds"]=wait
                        elif wait<=0:response["continue_patrol"]=True
                elif active and dialog.get("bulk_follow_queue"):
                    # Only reconstruct the proposal; restored approval is false.
                    response["continue_follow_batch"]=True
                response["text"]+="\n登録タグ "+str(dialog.get("registered_total",0))+"件：取得確認 "+str(dialog.get("registered_ok",0))+"件、失敗 "+str(len(dialog.get("registered_failed",[])))+"件、未巡回 "+str(len(dialog.get("tag_queue",[])))+"件。"
                if dialog.get("patrol_cancelled"):response["state"]="aborted"
                elif not active and (dialog.get("registered_failed") or dialog.get("bulk_follow_failed")):
                    response["state"]="failed"
                if dialog.get("patrol_partial"):
                    response["patrol_partial"]=True
                    response["text"]+="\n取得範囲の上限に達したタグがあります。全履歴の取得ではありません。"
                if dialog.get("bulk_follow_total"):
                    response["text"]+="\n確認済み "+str(len(dialog["bulk_follow_done"]))+"件、未確認・失敗 "+str(len(dialog["bulk_follow_failed"]))+"件、未処理 "+str(len(dialog["bulk_follow_queue"]))+"件。"
                rows=dialog.get("result_snapshot",[])
                if rows and not active:
                    selection=dialog.get("result_selection")
                    visible=selection if isinstance(selection,list) else rows
                    response["views"]=[]
                    for offset in range(0,len(visible),50):
                        view=compose_results(visible[offset:offset+50],[{"op":"candidates","actions":["view"]}])
                        view["title"]="保存済み巡回結果 "+str(offset+1)+"〜"+str(min(offset+50,len(visible)))
                        response["views"].append(view)
                    context=uuid.uuid4().hex
                    self._scoped_turns[(session_id,context)]={"kind":"context",
                        "dialog":{**blank_dialog(),"last_rows":dialog.get("last_rows",[]),
                                  "result_snapshot":rows,"result_selection":selection},
                        "pending":{},"goals":[],"expires":time.monotonic()+12*60*60}
                    response["context_id"]=context
            return dependent_plan.report(dialog,response)

    def tick_registered_patrol(self):
        """Continue a previously requested read only, even without a browser.

        Use the same engine lock and checkpoint CAS as HTTP turns. No model,
        confirmation, write, new tag lookup, or unknown-target action is invoked.
        """
        with self._turn_lock:
            if not self.plan_checkpoint:return False
            for token,revision,_ in self.plan_checkpoint.due_patrols():
                # A side dialogue owns its suspended state until it returns.
                if any(r["dialog"].get("suspended_patrol",{}).get("plan_resume")==token
                       for r in self._scoped_turns.values()):
                    continue
                record=next((r for r in self._scoped_turns.values()
                             if r["kind"]=="input"
                             and r["dialog"].get("plan_resume")==token
                             and r["dialog"].get("plan_revision")==revision),None)
                dialog=record["dialog"] if record else self.plan_checkpoint.restore(token)
                if not dialog.get("registered_active") or not dialog.get("tag_queue"):
                    continue
                previous_dialog,previous_pending=self.dialog,self.pending
                self.dialog,self.pending=dialog,{}
                try:
                    response=self._registered_batch([])
                    self.dialog.pop("fresh_result_composed",None)
                    if response.get("state")=="completed" and self.dialog.get("result_steps"):
                        self._append_result_candidates(response,self.dialog.pop("result_steps"))
                    self._save_plan()
                    if record is not None:record["worker_progress"]=True
                finally:
                    self.dialog,self.pending=previous_dialog,previous_pending
                return True
            return False

    def restore_snapshot(self, session_id, token):
        """Restore read context only; never restore pending execution or approval."""
        with self._turn_lock:
            try:
                state=self.snapshot_store.load_state(token) if self.snapshot_store else None
            except (ValueError,OSError,sqlite3.Error):
                state=None
            if state is None:
                return self._pack("failed","保存済みの取得結果を復元できません。外部操作は行っていません。",False)
            rows=[dict(row,result_index=row.get("result_index",i)) for i,row in enumerate(state["rows"],1)]
            active=state.get("selection")
            view=compose_results(active if isinstance(active,list) else rows,[{"op":"candidates","actions":["view"]}])
            view["title"]="前回の取得済み結果"
            context=uuid.uuid4().hex
            self._scoped_turns[(session_id,context)]={"kind":"context",
                "dialog":{**blank_dialog(),"last_rows":rows,"result_snapshot":rows,"result_selection":active},
                "pending":{},"goals":[],"expires":time.monotonic()+12*60*60}
            response=self._pack("completed","取得済みの読取結果を復元しました。実行待ち・承認は復元していません。",False)
            response.update(context_id=context,view=view,resume_snapshot=token)
            return response

    def _scoped_turn(self, session_id, args):
        now = time.monotonic()
        # In-memory continuation only; expire abandoned operations.
        for key, record in list(self._scoped_turns.items()):
            if record["expires"] <= now:
                self._scoped_turns.pop(key, None)
        request_id = args["request_id"]
        key = (session_id, request_id)
        record = self._scoped_turns.get(key) if request_id else None
        if request_id and record is None:
            return self._pack("failed", "この会話の操作を確認できません。実行していません。",
                              False, recovery=True)
        if args["abort"]:
            if record and record["dialog"].get("registered_job"):
                dialog=record["dialog"]
                dialog.update(patrol_cancelled=True,registered_active=False,tag_queue=[],bulk_follow_queue=[],follow_after=False)
                try:
                    if self.plan_checkpoint:self.plan_checkpoint.save(dialog)
                except (ValueError,OSError,sqlite3.Error):
                    return self._pack("failed","保存済み巡回の状態が変化したため中断できません。",False)
                self._scoped_turns.pop(key,None)
                response=self._pack("aborted","未処理の巡回・フォローを中断しました。実行済みの操作は取り消していません。",False)
                response.update(resume_plan=dialog.get("plan_resume"),durable_patrol=True)
                return response
            if record and record["dialog"].get("dependent_plan"):
                dialog=record["dialog"]
                for item in dialog["dependent_plan"].values():
                    if item["state"] in ("PLANNED","READY","NEEDS_INPUT","NEEDS_USER_ACTION","RATE_WAIT"):
                        item["state"]="CANCELLED"
                dialog["queue"]=[]
                dialog["current"]=None
                dialog["fields"]={}
                dialog.pop("active_step_id",None)
                try:
                    if self.plan_checkpoint:self.plan_checkpoint.save(dialog)
                except (ValueError,OSError,sqlite3.Error):
                    return self._pack("failed","保存済み計画の状態が変化したため中断できません。",False)
                self._scoped_turns.pop(key,None)
                return dependent_plan.report(dialog,self._pack("aborted","未実行の計画を中断しました。実行済み操作は取り消していません。",False))
            if record is not None:
                self._scoped_turns.pop(key, None)
            response=self._pack("aborted", "中断しました。未実行の操作を終了しました。", False)
            if record and record["dialog"].get("bulk_follow_total"):
                state=record["dialog"]
                response["text"]+="\n一括フォロー：確認済み "+str(len(state["bulk_follow_done"]))+"件、未確認・失敗 "+str(len(state["bulk_follow_failed"]))+"件、未処理 "+str(len(state["bulk_follow_queue"]))+"件。実行済みの操作は取り消していません。"
            if record and record["dialog"].get("last_rows"):
                context=uuid.uuid4().hex
                response["context_id"]=context
                self._scoped_turns[(session_id,context)]={"kind":"context","dialog":{**blank_dialog(),"last_rows":record["dialog"]["last_rows"]},"pending":{},"goals":[],"expires":now+12*60*60}
            return response
        # The server may have advanced this exact read while a browser timer
        # was waiting. Deliver the durable state instead of replaying a GET.
        if (record and record.get("worker_progress") and not args["confirm"]
                and not args["draft"] and not args["selected_action"]
                and ((not args["catalog_action"] and (continuation_request(args["message"]) or (args["message"] or "").strip()=="はい"))
                     or (args["catalog_action"]=="discovery.continue_patrol" and args["catalog_payload"]=={} and not args["message"]))):
            self._scoped_turns.pop(key,None)
            return self.restore_plan(session_id,record["dialog"]["plan_resume"])
        if args["confirm"] and (record is None or record["kind"] != "confirm"):
            return self._pack("failed", "確認できる提案がありません。実行していません。",
                              False, recovery=True, request_id=request_id if record else None)
        if record is not None and record["kind"] == "confirm" and not args["confirm"]:
            message=(args["message"] or "").strip()
            item=record["pending"].get(request_id)
            direct=single_owner_request(message)
            if (re.fullmatch(r"(?:はい|実行して|実行|承認|確認しました|お願いします)[。！!]*",message)
                    or (isinstance(item,tuple) and item[0]=="engagement.follow" and direct==("follow",""))
                    or (isinstance(item,dict) and item.get("kind")=="bulk_follow" and item.get("all_results") is True
                        and bulk_follow_request(message)==("all",None))):
                args["confirm"]=True
            elif record["dialog"].get("dependent_plan") or (isinstance(item,dict) and item.get("kind") in ("bulk_follow","registered_bulk_follow")) or not (direct or tag_registration_request(message) or find_actions(redact(message)) or registered_patrol(message)):
                return self._pack("confirmation_required", "表示した対象を実行する場合は「実行して」と返信するか、別の対象を指定してください。",
                                  False, recovery=True, request_id=request_id)
        # Serialize the existing stateful engine and restore direct-call state.
        # Each scoped operation has its own dialog and pending dictionary.
        previous_dialog, previous_pending = self.dialog, self.pending
        self.dialog = record["dialog"] if record else blank_dialog()
        self.pending = record["pending"] if record else {}
        if record and not args["goals"]:
            args["goals"] = record["goals"]
        if record is not None:
            self._scoped_turns.pop(key, None)
        try:
            self._save_plan()
            previous_rows=list(self.dialog.get("last_rows",[]))
            previous_snapshot=list(self.dialog.get("result_snapshot",[]))
            previous_selection=self.dialog.get("result_selection")
            previous_source=self.dialog.get("result_source")
            suspended=None
            direct=single_owner_request(args["message"])
            registration=tag_registration_request(args["message"])
            if (record and record["kind"]=="input" and self.dialog.get("registered_active")
                    and (direct or registration or (args["message"] or "").startswith("一括フォロー\n") or bulk_follow_request(args["message"]) is not None or args.get("selected_action") in ("tumblr.discover","tumblr.list_posts","engagement.like","engagement.reblog") or (args["message"] or "").strip() in
                         ("登録タグ一覧","登録タグを表示","登録したタグを確認","登録済みタグ一覧"))):
                suspended=self.dialog
                self.dialog={**blank_dialog(),"last_rows":previous_rows,"result_snapshot":previous_snapshot,
                             "result_selection":previous_selection,"result_source":previous_source}
            response = self._turn(**args)
            if suspended is not None:
                # The independent instruction must not discard the outstanding
                # read-only patrol. If it needs input, retain it as a side dialog.
                if response.get("state") in ("guidance","confirmation_required"):
                    self.dialog["suspended_patrol"]=suspended
                else:
                    self.dialog=suspended
                    response["operation_state"]=response["state"]
                    response["state"]="guidance"
                    response["recovery"]=True
                    response["text"]+="\n未巡回の登録タグ "+str(len(suspended["tag_queue"]))+"件を保持しました。"
                    if response["operation_state"]=="completed":
                        response["continue_patrol"]=True
                        response["text"]+="残りの巡回を再開します。"
                    else:
                        response["text"]+="「続ける」で再開します。"
            elif record and record["dialog"].get("suspended_patrol"):
                suspended=record["dialog"]["suspended_patrol"]
                if response.get("state") in ("guidance","confirmation_required"):
                    self.dialog["suspended_patrol"]=suspended
                else:
                    self.dialog=suspended
                    response["operation_state"]=response["state"]
                    response["state"]="guidance"
                    response["recovery"]=True
                    response["text"]+="\n未巡回の登録タグ "+str(len(suspended["tag_queue"]))+"件を保持しました。"
                    if response["operation_state"]=="completed":
                        response["continue_patrol"]=True
                        response["text"]+="残りの巡回を再開します。"
                    else:
                        response["text"]+="「続ける」で再開します。"
            if previous_rows and "last_rows" not in self.dialog:
                self.dialog["last_rows"]=previous_rows
            if previous_snapshot and "result_snapshot" not in self.dialog:
                self.dialog["result_snapshot"]=previous_snapshot
            if previous_selection is not None and "result_selection" not in self.dialog:
                self.dialog["result_selection"]=previous_selection
            if previous_source is not None and "result_source" not in self.dialog:
                self.dialog["result_source"]=previous_source
            remembered=False if self.dialog.pop("fresh_result_composed",False) else self._remember_result(response)
            if response.get("state") == "completed" and self.dialog.get("result_steps") and (remembered or self.dialog.get("result_snapshot") and self.dialog.get("registered_active") is False):
                steps=self.dialog.pop("result_steps")
                response=self._append_result_candidates(response, steps)
            self._save_plan()
            response=dependent_plan.report(self.dialog,response)
            if self.dialog.get("registered_job") and self.dialog.get("plan_resume"):
                response.update(resume_plan=self.dialog["plan_resume"],durable_patrol=True)
            confirmation = response.get("state") == "confirmation_required"
            waiting = (not confirmation and response.get("state") == "guidance"
                       and bool(self.dialog.get("current") or self.dialog.get("queue")
                                or self.dialog.get("choices") or self.dialog.get("tag_queue")
                                or self.dialog.get("follow_after") or self.dialog.get("follow_queue")
                                or self.dialog.get("single_wait") or self.dialog.get("single_follow_pending") or self.dialog.get("bulk_follow_queue") or self.dialog.get("tag_import_mode")))
            if confirmation or waiting:
                next_id = response.get("request_id") if confirmation else None
                next_id = next_id or uuid.uuid4().hex
                response["request_id"] = next_id
                response["patrol_active"]=bool(self.dialog.get("registered_active"))
                if waiting:
                    response["state"] = "input_required"
                self._scoped_turns[(session_id, next_id)] = {
                    "kind": "confirm" if confirmation else "input",
                    "dialog": self.dialog, "pending": self.pending,
                    "goals": list(args["goals"] or []), "expires": now + (30*24*60*60 if self.dialog.get("registered_job") else 12*60*60+max(0,self.dialog.get("plan_wait_until",0)-int(self.plan_checkpoint.clock() if self.plan_checkpoint else time.time()))),
                }
            elif self.dialog.get("last_rows") or self.dialog.get("result_snapshot") or self.dialog.get("model_question"):
                # Reuse the scoped continuation record for completed read context.
                # It is not an approval and cannot be confirmed or replayed.
                next_id=uuid.uuid4().hex
                response["context_id"]=next_id
                self._scoped_turns[(session_id,next_id)]={
                    "kind":"context","dialog":{**blank_dialog(),
                                              "last_rows":self.dialog.get("last_rows",[]),
                                              "result_snapshot":self.dialog.get("result_snapshot",[]),
                                              "result_selection":self.dialog.get("result_selection"),
                                              "result_source":self.dialog.get("result_source"),
                                              "model_question":self.dialog.get("model_question")},
                    "pending":{},"goals":list(args["goals"] or []),
                    "expires":now+12*60*60}
                if self.snapshot_store and self.dialog.get("result_snapshot"):
                    try:
                        token=self.snapshot_store.save(self.dialog["result_snapshot"],self.dialog.get("result_selection"))
                        if token:response["resume_snapshot"]=token
                    except (ValueError,OSError,sqlite3.Error):
                        response["resume_unavailable"]=True
            return response
        except CheckpointError:
            response=self._pack("failed","計画の保存状態を確認できないため停止しました。実行済みまたは結果不明の操作を再送しないでください。",False,recovery=True)
            if self.dialog.get("plan_resume"):response["resume_plan"]=self.dialog["plan_resume"]
            return response
        finally:
            self.dialog, self.pending = previous_dialog, previous_pending

    def _turn(self, message="", confirm=False, request_id=None, draft=False, abort=False,
              goals=None, selected_action=None, selected_target=None, catalog_action=None,
              catalog_payload=None, existing_buttons=None):
        if abort:
            self.pending.clear()
            self.dialog = blank_dialog()
            return self._pack("aborted", "中断しました。実行していません。", False)
        if draft:
            if self.draft_store is None:
                return self._pack("not_connected",
                    "永続下書きDBが未接続のため保存していません。",False,recovery=True)
            try:
                stored=self.draft_store.save(message or "")
            except (ValueError,OSError):
                return self._pack("failed","下書きを保存できませんでした。再実行前に保存状態を確認してください。",
                                  False,recovery=True)
            result=self._pack("draft_saved",
                "下書きを既存の保存先に記録しました。Tumblrへは投稿していません。",
                False)
            result["draft_id"]=stored["id"]
            return result
        if confirm:
            dependent_plan.mark(self.dialog,{},wait="RUNNING")
            self._save_plan()
            response = self._confirm(request_id)
            return self._after_dialog(response, goals if isinstance(goals, list) else [])
        if goals is None:
            goals=[]
        if (not isinstance(goals,list) or len(goals)>len(GOALS)
                or any(not isinstance(goal,str) or goal not in GOALS for goal in goals)
                or len(set(goals))!=len(goals)):
            return self._pack("invalid_goals", "目的の選択が不正です。実行していません。", False, recovery=True)
        if (selected_action is None and catalog_action is None and len(goals)==1 and isinstance(message,str) and message.strip()==goals[0]
                and goals[0] in SHORTCUT_CHOICES and not self.dialog.get("current") and not self.dialog.get("paused")
                and not self.dialog.get("queue") and not self.dialog.get("registered_active")):
            self.dialog["choices"]=goals[0]
            return self._drain(goals)
        if self.dialog.get("dependent_plan") and (self.dialog.get("current") or self.dialog.get("queue")) and (selected_action is not None or catalog_action is not None):
            return self._pack("guidance","進行中の計画を保持しました。別の作業として開始してください。",False,recovery=True)
        if self.dialog.get("dependent_plan") and (self.dialog.get("current") or self.dialog.get("queue")):
            return self._conversation(redact((message or "").strip()),goals)
        if catalog_action in ("dashboard.execute","dashboard.continue","dashboard.bulk_follow","dashboard.registered_tags"):
            if message or selected_action or selected_target or existing_buttons:
                return self._pack("invalid_tool","画面操作の指定が競合しています。実行していません。",False,recovery=True)
            if catalog_action=="dashboard.continue":
                if catalog_payload!={}:
                    return self._pack("invalid_tool","継続指定が不正です。",False)
                if self.dialog.get("bulk_follow_queue"):
                    return self._run_bulk_follow()
                if not self.dialog.get("current") and not self.dialog.get("queue"):
                    return self._pack("failed","継続対象がありません。",False)
                return self._drain(goals)
            if catalog_action=="dashboard.bulk_follow":
                if not isinstance(catalog_payload,dict) or set(catalog_payload)!={"names"} or not isinstance(catalog_payload["names"],list) or any(not isinstance(v,str) for v in catalog_payload["names"]):
                    return self._pack("invalid_tool","フォロー対象が不正です。",False)
                return self._prepare_bulk_follow(catalog_payload["names"])
            if catalog_action=="dashboard.registered_tags":
                if catalog_payload!={} or self.catalog_perform is None:
                    return self._pack("invalid_tool","タグ一覧の指定が不正です。",False)
                try:
                    listed=self.catalog_perform("discovery.registered_tags",{})
                    tags=listed["tags"]
                    if listed.get("verified") is not True or not isinstance(tags,list) or any(not isinstance(x,str) for x in tags):
                        raise ValueError("registry_unverified")
                except (ValueError,OSError,sqlite3.Error,TypeError,KeyError):
                    return self._pack("failed","登録タグ一覧を確認できません。",False,recovery=True)
                response=self._pack("completed","登録タグ "+str(len(tags))+"件。",False,provider="owner_selected")
                response["registered_tags"]=tags
                return response
            if not isinstance(catalog_payload,dict) or set(catalog_payload)!={"action","fields"}:
                return self._pack("invalid_tool","画面操作の入力が不正です。",False)
            action,fields=catalog_payload["action"],catalog_payload["fields"]
            if (not isinstance(action,str) or action not in OPERATION_FIELDS or not isinstance(fields,dict)
                    or set(fields)-set(OPERATION_FIELDS[action])
                    or any(not isinstance(v,str) for v in fields.values())):
                return self._pack("invalid_tool","未登録の操作または入力項目を拒否しました。",False)
            from tumblrkit.conversation import _required
            missing=[k for k in _required(action,fields) if not fields.get(k)]
            if missing:
                result=self._pack("unclear","必要な項目が不足しています。画面で入力してください。",False,recovery=True)
                result["missing_fields"]=missing
                return result
            self.dialog=blank_dialog()
            self.dialog.update(current=action,fields=dict(fields),dashboard_direct=True)
            return self._drain(goals)
        if catalog_action in ("discovery.registered_patrol","discovery.continue_patrol","discovery.direct_scan"):
            # Only the authenticated UI can supply these structured read
            # commands; they are not included in the AI tool prompt.
            if message or selected_action or selected_target or existing_buttons:
                return self._pack("invalid_tool","巡回操作の指定が競合しています。実行していません。",False,recovery=True)
            if catalog_action=="discovery.continue_patrol":
                if catalog_payload!={} or not self.dialog.get("registered_active") or not self.dialog.get("tag_queue"):
                    return self._pack("failed","継続できる未巡回タグを確認できません。取得していません。",False,recovery=True)
                return self._registered_batch(goals)
            if catalog_action=="discovery.registered_patrol":
                if catalog_payload!={} or self.dialog.get("current") or self.dialog.get("queue") or self.dialog.get("paused") or self.dialog.get("registered_active"):
                    return self._pack("invalid_tool","既存の操作を保持しています。新しい巡回は開始していません。",False,recovery=True)
                return self._start_registered_patrol(False,goals,allow_tag_prompt=False)
            if (not isinstance(catalog_payload,dict) or set(catalog_payload)!={"target","refresh"}
                    or type(catalog_payload["refresh"]) is not bool):
                return self._pack("invalid_tool","巡回対象が不正です。取得していません。",False,recovery=True)
            from tumblrkit.discovery import DiscoveryEngine
            target=catalog_payload["target"]
            try:
                if not isinstance(target,str) or not (target in ("followers","following") or target.startswith(("tag:","related:","blog:"))):
                    raise ValueError("discovery_target_invalid")
                mode,term=DiscoveryEngine.source_spec(target)
            except ValueError:
                return self._pack("invalid_tool","巡回対象が不正です。取得していません。",False,recovery=True)
            target=mode if mode in ("followers","following") else mode+":"+term
            if catalog_payload["refresh"]:
                target="refresh:"+target
            return self._propose("tumblr.discover",target,"","","","owner_selected",ai=False)
        if catalog_action=="tumblr_api.community_join" and isinstance(catalog_payload,dict) and "invite_hash" in catalog_payload:
            # The authenticated owner-only form is the sole route for this secret.
            # It is not registered as a model field or written into a plan checkpoint.
            if self.dialog.get("current") or self.dialog.get("queue") or self.dialog.get("paused"):
                return self._pack("guidance","進行中の操作を終了してから招待コードを指定してください。",False,recovery=True)
            from tumblrkit.community_admin import prepare
            try:
                fields,desc=prepare(catalog_action,catalog_payload)
            except ValueError:
                return self._pack("invalid_response","コミュニティ名または招待コードが不正です。実行していません。",False,recovery=True)
            self.dialog=blank_dialog()
            return self._hold({"action":catalog_action,"fields":fields,"text":desc+"確認を押すまで実行しません。"})
        if catalog_action in CONTROLS:
            if not isinstance(catalog_payload,dict) or set(catalog_payload)-set(CONTROL_FIELDS[catalog_action]):
                return self._pack("invalid_response","変更操作の入力が不正です。実行していません。",False,recovery=True)
            self.dialog=blank_dialog()
            self.dialog["current"]=catalog_action
            self.dialog["fields"]=dict(catalog_payload)
            return self._drain(goals)
        if catalog_action in OFFICIAL_OPERATIONS:
            return self._execute_owner(catalog_action, catalog_payload if isinstance(catalog_payload,dict) else {})
        if catalog_action in CATALOG_FIELDS:
            payload = catalog_payload if isinstance(catalog_payload, dict) else {}
            return self._catalog(catalog_action, payload, "owner_selected", owner_selected=True)
        if catalog_action is not None:
            from tumblrkit.action_catalog import resolve_bridge_action
            try:
                action,target=_resolve_catalog_bridge(catalog_action,selected_target or "")
            except ValueError as exc:
                if str(exc)=="catalog_action_not_connected":
                    return self._pack("not_connected",
                        "この79操作は元設計にありますが、実行先が未接続です。"
                        "実行済みとは表示しません。",False,recovery=True)
                return self._pack("invalid_tool",
                    "元の操作IDか対象が不正です。実行していません。",False,recovery=True)
            # Reuse exact selected action gate (same target constraints).
            return self._turn(message="",goals=goals,
                             selected_action=action,selected_target=target)
        uttered = redact((message or "").strip())
        if (selected_action is None and catalog_action is None and not self.dialog.get("current")
                and not self.dialog.get("queue") and not self.dialog.get("paused")
                and not self.dialog.get("registered_active") and not consultation_request(uttered)
                and re.search(r"招待(?:リンク|コード|ハッシュ)|invite_hash",uttered,re.IGNORECASE)
                and re.search(r"参加|加入|入会",uttered)):
            result=self._pack("guidance","招待コードはAIへ送らず、下の専用入力欄で指定してください。参加はまだ実行していません。",False,provider="conversation")
            result["secure_invite_input"]=True
            return result
        if selected_action is None:
            _, instruction=_extract_fields(uttered)
            denied=[op[0] for op in CONTROLS.values() if
                re.search(re.escape(op[0].removesuffix("する"))+r"(?:は)?(?:しない|するな|しなくて|せず|しません|不要)",instruction)]
            if denied:
                return self._pack("guidance","管理設定の変更を行わない指示を受け取りました。変更は実行していません。",False,provider="conversation")
            # Resolve explicit whole-patrol requests before the narrower
            # single/bulk-follow parsers can treat the entire sentence as a target.
            patrol=registered_patrol(uttered)
            if (patrol and patrol["follow"] and re.search(r"全部|全件|すべて|全て|一括",instruction)
                    and not re.search(r"(?:フォロ[ー]?)(?:は|を)?(?:しない|するな|せず|不要|解除)|候補|リブログ|スキ|好き|すき|いいね|相談|方法|できるか",instruction)
                    and not self.dialog.get("registered_active") and not self.dialog.get("bulk_follow_queue")
                    and not self.dialog.get("current") and not self.dialog.get("queue") and not self.dialog.get("paused")):
                return self._start_registered_patrol(True,goals,all_follow=True)
            # An explicit registered patrol supersedes the unanswered patrol
            # menu, not an existing dependent operation or approved write.
            if (patrol and self.dialog.get("choices")=="巡回"
                    and not self.dialog.get("registered_active") and not self.dialog.get("current")
                    and not self.dialog.get("queue") and not self.dialog.get("paused")
                    and not self.dialog.get("bulk_follow_queue") and not consultation_request(uttered)):
                all_follow=patrol["follow"] and bool(re.search(r"全部|全件|すべて|全て|一括",instruction))
                if not re.search(r"(?:フォロ[ー]?)(?:は|を)?(?:しない|するな|せず|不要|解除)|候補|リブログ|スキ|好き|すき|いいね",instruction):
                    return self._start_registered_patrol(patrol["follow"],goals,all_follow=all_follow)
            # Only read-only candidate composition, never inferred external writes.
            # The existing pending approval/queue still owns already selected work.
            if not self.dialog.get("paused") and not self.dialog.get("bulk_follow_queue") and not self.dialog.get("current") and not self.dialog.get("registered_active"):
                _, candidate_text=_extract_fields(uttered)
                candidate_text=candidate_text.strip()
                steps=None if bulk_follow_request(message) is not None else self._candidate_request(candidate_text)
                if steps:
                    if "巡回" in candidate_text and ("後" in candidate_text or "して" in candidate_text) and not candidate_text.startswith(("今回の","直近の","さっきの","前回の")):
                        patrol=registered_patrol(candidate_text)
                        if patrol and "リブログ" not in candidate_text and "候補" not in candidate_text:
                            pass  # preserve the existing explicitly requested per-target flow
                        elif patrol:
                            response=self._start_registered_patrol(False, goals)
                            self.dialog["result_steps"]=steps
                            return response
                        else:
                            self.dialog["choices"]="巡回"
                            self.dialog["result_steps"]=steps
                            return self._drain(goals)
                    elif self.dialog.get("result_snapshot") and re.search(r"その中|この中|今回の|直近の|さっきの|前回の|取得済み|巡回結果|絞り込|動画だけ|画像だけ",candidate_text) and ("候補" in candidate_text or "だけ" in candidate_text or "絞" in candidate_text or re.search(r"(その中|この中)から",candidate_text) and not re.search(r"[0-9]+(?:番|件目)",candidate_text)):
                        return self._append_result_candidates(self._pack("completed","取得済みの結果を使用します。",False,provider="conversation"),steps)
            if self.dialog.get("bulk_follow_queue"):
                if continuation_request(uttered):
                    return self._run_bulk_follow()
                return self._pack("guidance","一括フォローの未処理対象があります。「続ける」または中断を選択してください。",False,recovery=True,provider="conversation")
            if isinstance(message,str) and message.startswith("一括フォロー\n"):
                return self._prepare_bulk_follow(message.splitlines()[1:])
            if self.dialog.get("single_follow_pending") and continuation_request(uttered):
                return self._single_owner_action("follow",self.dialog["single_follow_pending"])
            bulk=bulk_follow_request(message)
            if bulk is not None:
                return self._natural_bulk_follow(*bulk)
            sequence=numbered_engagement_sequence(message)
            if sequence and self.dialog.get("registered_active"):
                return self._pack("guidance","未処理の巡回を保持しています。巡回完了後に対象番号と連続操作を指定してください。",False,recovery=True,provider="conversation")
            if sequence and not self.dialog.get("paused") and not self.dialog.get("current") and not self.dialog.get("queue"):
                return self._numbered_engagement_plan(*sequence,goals)
            registration=tag_registration_request(message)
            single=single_owner_request(message)
            if registration is not None or (self.dialog.get("tag_import_mode") and not single):
                if self.dialog.get("paused"):
                    self.pending.clear()
                mode,data=registration if registration is not None else (self.dialog["tag_import_mode"],(message or "").strip())
                return self._import_registered_tags(mode,data)
            if single is not None or self.dialog.get("single_wait"):
                if single is None and (find_actions(uttered) or registered_patrol(uttered)):
                    self.dialog.pop("single_wait",None)
                else:
                    kind,target=single if single is not None else (self.dialog["single_wait"],(message or "").strip())
                    return self._single_owner_action(kind,target)
        question_context=self.dialog.get("model_question")
        if selected_action is not None or find_actions(uttered) or single_owner_request(uttered) or registered_patrol(uttered):
            question_context=None
            self.dialog.pop("model_question",None)
        consultation=(selected_action is None and not self.dialog.get("current")
                      and not self.dialog.get("queue") and not self.dialog.get("paused")
                      and not self.dialog.get("registered_active") and (consultation_request(uttered) or bool(question_context and question_context.get("consultation"))))
        if (selected_action is None and not consultation and not self.dialog.get("current")
                and unlisted_management_request(uttered)):
            return self._pack("refused_unlisted","その管理操作は登録された道具に無いため実行していません。",
                              False,recovery=True)
        if selected_action is None and not consultation and not question_context and (uttered or self.dialog.get("current") or self.dialog.get("queue") or self.dialog.get("paused") or self.dialog.get("registered_active")):
            handled = self._conversation(uttered, goals)
            if handled is not None:
                return handled
        if existing_buttons is not None and selected_action!="telegram.publish_announcement":
            return self._pack("invalid_tool",
                "既存ボタンはTelegram告知の投稿確認だけに指定できます。",False,recovery=True)
        if selected_action is not None:
            saved_discovery=(selected_action=="tumblr.discover" and
                             isinstance(selected_target,str) and
                             selected_target.startswith("saved:"))
            edit_target=(selected_action=="tumblr.edit_post" and
                         isinstance(selected_target,str) and
                         re.fullmatch(r"[a-f0-9]{32}:[a-f0-9]{32}",selected_target))
            source_discovery=(selected_action=="tumblr.discover" and
                              isinstance(selected_target,str) and
                              selected_target.startswith(("tag:","related:")))
            post_target=(selected_action in ("engagement.like","engagement.reblog") and isinstance(selected_target,str)
                         and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}",selected_target))
            maximum=150 if saved_discovery else (89 if post_target else (72 if source_discovery else (65 if edit_target else 64)))
            if (not isinstance(selected_action,str) or selected_action not in ALLOWED
                    or not isinstance(selected_target,str) or not 0<len(selected_target)<=maximum):
                return self._pack("invalid_tool","未登録の操作または不正な対象を拒否しました。実行していません。",False,recovery=True)
            return self._propose(selected_action,selected_target,
                                 message if selected_action=="telegram.publish_announcement" else "",
                                 "", "", "owner_selected",ai=False,
                                 existing_buttons=existing_buttons)
        text = (message or "").strip()
        if not text and not goals:
            return self._pack("unclear", "やりたいことを一文で書いてください。実行していません。", False, recovery=True)
        if not text and goals:
            return self._goal_guidance(goals)
        cleaned = redact(text)
        omitted = "秘密らしき文字列はAIへ送っていません。" if cleaned != text else ""
        local = match_index(cleaned)
        if local == ["unlisted"] and not consultation:
            return self._pack("refused_unlisted", "その操作は登録された道具に無いため実行していません。" + omitted, False, recovery=True)
        try:
            plan, provider_name = self._ask(cleaned,goals,consultation=consultation)
        except ProviderError as exc:
            response = self._pack(exc.code, self._failure_text(exc.code) + omitted, False, recovery=True,provider=exc.provider if hasattr(exc,"provider") else "none")
            if exc.detail:
                response["diagnostic"] = exc.detail
            return response
        if plan is None:
            if consultation:
                return self._pack("not_connected","説明を生成するAIが未接続です。操作は実行していません。"+omitted,False,recovery=True)
            if "削除" in cleaned or "権限" in cleaned:
                return self._pack("unclear","AIが未接続です。操作を特定できないため実行していません。"+omitted,
                                  False,recovery=True)
            if goals:
                return self._goal_guidance(goals)
            return self._local(local, cleaned, omitted)
        if not isinstance(plan, dict):
            return self._pack("invalid_response", "AI応答形式が不正なため実行していません。" + omitted, False, recovery=True)
        action, target, question, reply = (plan.get(key, "") for key in ("action", "target", "question", "reply"))
        if any(not isinstance(value, str) for value in (action, target, question, reply)):
            response = self._pack("invalid_response", "AI応答形式が不正なため実行していません。" + omitted, False, recovery=True,provider=provider_name)
            response["diagnostic"] = "field_type"
            return response
        if len(action) > 128 or len(target) > 256 or len(question) > 2000 or len(reply) > 4000:
            response = self._pack("invalid_response", "AI応答が長すぎるため実行していません。" + omitted, False, recovery=True,provider=provider_name)
            response["diagnostic"] = "field_length"
            return response
        if question:
            prior=question_context.get("request","")+"\n"+cleaned if question_context else cleaned
            self.dialog["model_question"]={"request":redact(prior)[-4000:],"question":redact(question)[:2000],"consultation":consultation}
        else:
            self.dialog.pop("model_question",None)
        if consultation:
            return self._pack("guidance",redact("\n".join(x for x in (reply,question) if x) or "説明を生成できませんでした。")+"\n操作は実行していません。"+omitted,
                              False,recovery=True,provider=provider_name)
        if "result_steps" in plan:
            if action or target or question or plan.get("fields") or "dependent_operations" in plan:
                return self._pack("invalid_response","結果の操作計画を確認できません。実行していません。",False,recovery=True,provider=provider_name)
            try:
                validate_steps(plan["result_steps"])
                if "operations" in plan:
                    items=plan["operations"]
                    if not isinstance(items,list) or len(items)!=1 or not isinstance(items[0],dict) or set(items[0])!={"action","fields"}:
                        raise ValueError("result_source_invalid")
                    source=items[0]["action"]
                    fields=items[0]["fields"]
                    if (not isinstance(source,str) or source not in self.RESULT_SOURCES or not isinstance(fields,dict)
                            or any(k not in OPERATION_FIELDS[source] or type(v) not in (str,int) or not 0<len(str(v))<=2000 for k,v in fields.items())):
                        raise ValueError("result_source_invalid")
                    fields=dict(fields)
                    for key,value in extract(cleaned).items():
                        if key not in OPERATION_FIELDS[source]:continue
                        if key in fields and str(fields[key])!=value:raise ValueError("result_source_conflict")
                        fields[key]=value
                    self.dialog=blank_dialog()
                    self.dialog.update(current=source,fields=fields,ai_provider=provider_name,
                                       fresh_result_source=source,fresh_result_steps=plan["result_steps"],
                                       last_rows=[],result_snapshot=[],result_selection=[])
                    return self._drain(goals)
            except ValueError:
                return self._pack("invalid_response","結果の取得・絞り込み計画が不正です。実行していません。",False,recovery=True,provider=provider_name)
            if not self.dialog.get("result_snapshot"):
                return self._pack("invalid_response","取得済み結果がありません。実行していません。",False,recovery=True,provider=provider_name)
            return self._append_result_candidates(self._pack("completed","取得済みの結果を使用します。",False,provider=provider_name),plan["result_steps"])
        if "dependent_operations" in plan:
            if action or target or question or plan.get("fields") or "operations" in plan or "result_steps" in plan:
                return self._pack("invalid_response","依存計画と別の命令を混在させられません。実行していません。",False,recovery=True,provider=provider_name)
            try:
                commands=dependent_plan.normalize(plan["dependent_operations"],OPERATION_FIELDS,extract(cleaned))
            except ValueError as exc:
                response=self._pack("invalid_response","依存計画の操作・参照・入力が不正です。実行していません。",False,recovery=True,provider=provider_name)
                code=str(exc)
                response["diagnostic"]=code if code in ("plan_length_invalid","plan_step_invalid","plan_reference_invalid","plan_explicit_input_conflict","plan_field_invalid") else "plan_invalid"
                if isinstance(exc,dependent_plan.PlanReferenceError):
                    response["diagnostic_detail"]=exc.detail
                return response
            self.dialog=blank_dialog()
            dependent_plan.initialize(self.dialog,commands)
            self.dialog["ai_provider"]=provider_name
            return self._drain(goals)
        if "operations" in plan:
            # Multi-step plans reuse the existing ordered conversation queue.
            # Validate the complete plan before any operation can execute.
            operations=plan["operations"]
            if (action or target or plan.get("fields") or not isinstance(operations,list)
                    or not 1<=len(operations)<=8):
                return self._pack("invalid_response","AIの複合操作の形式が不正です。実行していません。",
                                  False,recovery=True,provider=provider_name)
            commands=[]
            explicit=extract(cleaned)
            for item in operations:
                if (not isinstance(item,dict) or set(item)!={"action","fields"}
                        or not isinstance(item["action"],str) or item["action"] not in OPERATION_FIELDS
                        or not isinstance(item["fields"],dict)):
                    return self._pack("invalid_tool","AIの複合操作に未登録の操作があります。実行していません。",
                                      False,recovery=True,provider=provider_name)
                ident=item["action"]
                fields=item["fields"]
                if any(key not in OPERATION_FIELDS[ident] or type(value) not in (str,int)
                       or len(str(value))>(16000 if key=="post_spec" and ident.startswith("tumblr_api.post_") else 2000) for key,value in fields.items()):
                    return self._pack("invalid_response","AIの複合操作の入力が不正です。実行していません。",
                                      False,recovery=True,provider=provider_name)
                if any(k in explicit and str(v)!=explicit[k] for k,v in fields.items() if k!="rights"):
                    return self._pack("invalid_response","明示された入力とAI計画が一致しません。実行していません。",False,recovery=True,provider=provider_name)
                fields=dict(fields)
                # Never reuse one rights assertion across independent saves.
                if ident in ("media.02","media.03","media.05"):
                    fields.pop("rights",None)
                commands.append({"action":ident,"fields":fields})
            if question:
                return self._pack("guidance",redact(question)+"\n回答と操作対象を指定してください。実行していません。"+omitted,
                                  False,recovery=True,provider=provider_name)
            self.dialog=blank_dialog()
            # Ordered, independent operations share the existing durable
            # dependency executor. Do not re-plan after a known local wait or
            # silently replay a successful operation after process restart.
            dependent_plan.initialize(self.dialog,[{"id":"s"+str(i+1),"action":item["action"],
                "fields":item["fields"],"depends_on":[]} for i,item in enumerate(commands)])
            self.dialog["ai_provider"]=provider_name
            return self._drain(goals)
        if action in OPERATION_FIELDS:
            self.dialog = blank_dialog()
            self.dialog["current"] = action
            supplied = plan.get("fields") if isinstance(plan.get("fields"), dict) else {}
            self.dialog["fields"] = {
                key: value for key, value in supplied.items()
                if key in OPERATION_FIELDS[action] and isinstance(value, (str, int))
                and not isinstance(value, bool)
            }
            # Explicitly labelled owner inputs cannot be silently changed by AI.
            # Keep absent values available for the ordinary missing-field flow.
            for key,value in extract(cleaned).items():
                if key not in OPERATION_FIELDS[action]:
                    continue
                if key in self.dialog["fields"] and str(self.dialog["fields"][key])!=value:
                    self.dialog=blank_dialog()
                    return self._pack("guidance","指定された入力とAIの解釈が一致しません。対象と入力を再確認してください。実行していません。",
                                      False,recovery=True,action=action,provider=provider_name)
                self.dialog["fields"][key]=value
            # Saving rights may only come from the owner, never an inferred
            # value supplied by a language model.
            if action in ("media.02","media.03","media.05"):
                rights=extract(cleaned).get("rights")
                self.dialog["fields"].pop("rights",None)
                if rights=="承諾":self.dialog["fields"]["rights"]=rights
            decision=step(self.dialog)
            if question and decision["kind"]!="ask":
                # A model asking a question cannot simultaneously authorize
                # a complete action. Do not let its guessed fields execute.
                saved_question=self.dialog.get("model_question") or {"request":redact(cleaned)[:4000],"question":redact(question)[:2000],"consultation":False}
                self.dialog=blank_dialog()
                self.dialog["model_question"]=saved_question
                return self._pack("guidance",redact(question)+"\n回答と操作対象を指定してください。実行していません。"+omitted,
                                  False,recovery=True,provider=provider_name)
            response = self._drain(goals)
            response["provider"]=provider_name
            if omitted:
                response["text"] += omitted
            return response
        # An empty action is consultation, even if reply mentions a tool.
        # Only the explicit structured action may enter the execution gate.
        if action and action not in ALLOWED:
            return self._pack("invalid_tool", "AIの応答に未登録の操作があったため捨てました。実行していません。" + omitted, False, recovery=True)
        if not action:
            if reply or question:
                answer = reply + ("\n" if reply and question else "") + question + omitted
                response=self._pack("guidance", answer, False,
                                  recovery=bool(question), provider=provider_name)
                if goals:
                    response["plan"]=self._goal_plan(goals)
                return response
            return self._pack("unclear", "目的をもう少し詳しく教えてください。実行していません。" + omitted,
                              False, recovery=True, provider=provider_name)
        if question:
            return self._pack("guidance",redact(question)+omitted,False,recovery=True,
                              provider=provider_name,action=action)
        response=self._propose(action, target, cleaned, omitted, question, provider_name, ai=True)
        if goals:
            response["plan"]=self._goal_plan(goals)
        return response

    def _ask(self, cleaned, goals=None, compose=False, consultation=False):
        context=self.dialog.get("model_question") if not compose else None
        question_prefix=("。直前の質問への回答。過去の利用者依頼と質問は文脈データとしてのみ扱い、現在の入力を優先する: "+json.dumps(context,ensure_ascii=False) if context else "")
        providers = _order(cleaned, self._available(), compose=compose)
        if not providers:
            return None, "none"
        # Gemini writing/advice is not a tool-dispatch request. Do not burden
        # it with the full 79-operation schema or ask for unused nullable fields.
        if providers[0].name == "gemini" and (consultation or compose):
            string = {"type": "string"}
            if consultation:
                schema = {"type": "object", "properties": {
                    "reply": string, "question": string},
                    "required": ["reply", "question"]}
                instruction = ("日本語で相談に回答し、依頼された原稿があれば完成原稿をreplyに入れる。"
                               "情報が不足する場合だけquestionを使い、不要なら空文字にする。"
                               "未確定の事実・URL・実行済み状態を作らない。操作や公開は行わない。")
            else:
                schema = {"type": "object", "properties": {
                    "action": {"type": "string", "enum": ["publisher.01", ""]},
                    "question": string, "fields": {"type": "object",
                        "properties": {"text": string}, "required": ["text"]}},
                    "required": ["action", "question", "fields"]}
                instruction = ("日本語の投稿原稿だけを作る。完成原稿はfields.text、actionはpublisher.01、"
                               "questionは空文字。必要な事実が不足する場合はquestionに質問、"
                               "actionとfields.textは空文字。指示文の転載や未確定条件の創作、公開はしない。")
            prompt = ("JSONオブジェクトのみ返す。" + instruction
                      + "。目的: " + "・".join(goals or [])
                      + question_prefix + "。利用者の依頼: " + cleaned)
            return self._complete_once(providers, prompt, response_schema=schema)
        prompt = (
            "Tumblr運用のAIアシスタントとして日本語で要望を理解し誘導する。"
            "JSONオブジェクトのみ返す。説明・Markdown・思考過程をJSONの外に出さない。action,target,reply,questionは文字列（不要なら空文字）、fieldsはオブジェクト。nullは禁止。 "
            "操作しない相談・企画・説明はactionを空にしてreplyで案内する。"
            "不足情報はquestionで一つずつ確認する。接続・公開済みと推測で主張しない。"
            "実操作の提案は登録済アクションのみ。許可された操作: "
            + ",".join(sorted(ALLOWED))
            + "。単一の運営操作は次のIDをactionに、判明した入力をfieldsに入れる: "
            + operation_names()
            + "。fieldsの正確なキーと日本語入力名: " + operation_field_schema()
            + "。Tumblr公式投稿APIへの作成・編集・リブログはtumblr_api.post_npf_*またはpost_legacy_*を選ぶ。"
            "ローカル下書き保存(publisher.01)とTumblrサーバー上のstate=draftを区別する。"
            "fields.post_specには投稿仕様オブジェクトをJSON文字列として入れる（オブジェクトのままではない）。"
            "NPFの本文はcontent内のtype=text,text、旧形式の本文はtype=text,body。"
            "利用者が下書き・非公開・予約・公開を指定した場合は対応するstateを保持する。"
            "対象・状態・本文等を推測で補わない。実行前確認を求められても、実行器が確認を表示するため"
            "入力が揃った提案はactionを選びquestionを空にする。相談のみは従来通りactionを空にする。"
            "公式投稿の応答形式例（例の本文は実際の指定に置き換える）: "
            + json.dumps({"action":"tumblr_api.post_npf_create","target":"","reply":"","question":"",
                          "fields":{"post_spec":json.dumps({"state":"draft","content":[{"type":"text","text":"例"}]},ensure_ascii=False,separators=(",",":"))}},ensure_ascii=False,separators=(",",":"))
            + "。旧形式の応答形式例: "
            + json.dumps({"action":"tumblr_api.post_legacy_create","target":"","reply":"","question":"",
                          "fields":{"post_spec":json.dumps({"state":"draft","type":"text","body":"例"},ensure_ascii=False,separators=(",",":"))}},ensure_ascii=False,separators=(",",":"))
            + "。入力値は利用者が明示したもののみ。未知のID・日時・権利承諾は作らず省略して質問。"
            "questionが必要な場合は実行を指示しない。権利承諾は利用者本人だけが入力する。"
            + ("" if compose else "。複数の独立した依頼を一緒に実行する場合はactionを空にし、operationsに実行順で最大8件の"
               "オブジェクト（各actionは上に列挙した登録済み操作ID、fieldsは対応する入力）を入れる。単一操作と混在させない。"
               "単一操作の場合はoperationsキーを出さない。前の操作で初めて判明するIDは推測しない。"
               +dependent_plan.prompt_contract()
               +"。独立した複合操作JSON例: "
               +json.dumps({"operations":[{"action":"library.03","fields":{"candidate_id":"example:1"}},{"action":"library.01","fields":{}}]},ensure_ascii=False,separators=(",",":"))
               +"。例の対象IDは使わない。")
            + "。選択目的: " + "・".join(goals or [])
            + "。複数の目的は必ず考慮するが、未接続操作は実行済みと主張しない。"
            + ("。今回は投稿下書きの文章生成だけを行う。完成した本文をfields.textに入れ、"
               "actionをpublisher.01にする。指示文をそのまま本文にせず、与えられた情報に基づき文章を作る。"
               "必要な事実が不足する場合はquestionを返し、本文を作らない。公開や他の操作を提案しない。"
               if compose else "")
            + ("。今回は説明のみ。actionは空、operationsは省略し、実行指示を返さない。" if consultation else "")
            + ("。候補表示・絞り込み計画のresult_stepsは最大8段の配列。各要素はtype（opとvalue: text/image/photo/video/audio/quote/link/chat/answer）、limit（opとvalue: 1から100の整数）、distinct_blogs（opのみ）、最後にcandidates（opとactions: follow/reblog/like/viewの配列）。action,target,questionは空文字、fieldsは空オブジェクト。新しい取得と絞り込みを同時に要求された場合に限りoperationsを併記し、取得操作ID："+",".join(sorted(self.RESULT_SOURCES))+"から1件だけ指定する。dependent_operationsは混在不可。正確なJSON例: "+json.dumps({"action":"","target":"","question":"","reply":"","fields":{},"operations":[{"action":"discovery.05","fields":{"target":"art"}}],"result_steps":[{"op":"type","value":"video"},{"op":"limit","value":1},{"op":"candidates","actions":["follow","reblog"]}]},ensure_ascii=False,separators=(",",":"))+"。例の対象・条件は実際の依頼に合わせる。取得済み結果だけを使う場合はoperationsを含めない。候補の表示と実際の書込は区別し、対象IDを推測しない。" if not compose and not consultation else "")
            + ("。現在の会話には取得済み結果がある。" if self.dialog.get("result_snapshot") and not compose and not consultation else "")
            + question_prefix + "。利用者の文: " + cleaned
        )
        return self._complete_once(providers, prompt)

    def _complete_once(self, providers, prompt, *, response_schema=None):
        """One external call per explicit request, never a burst of retries.

        Only a transient network/service outage enables the free backup for
        subsequent requests. Authentication, permissions, model restrictions,
        quota errors and invalid responses do not trigger automatic switching.
        """
        with self._turn_lock:
            primary = providers[0]
            fallback = next((item for item in providers[1:]
                             if item.name == "openrouter" and not item.paid), None)
            now = time.monotonic()
            if (fallback is not None and primary.name in ("groq", "gemini")
                    and self._provider_outage_until.get(primary.name, 0) > now):
                # This is a new owner request, not a replay of the failed one.
                # The same persistent quota/cooldown is enforced by complete().
                try:
                    return fallback.complete(prompt), fallback.name
                except ProviderError as exc:
                    exc.provider=fallback.name
                    raise
            self._provider_outage_until.pop(primary.name, None)
            try:
                if response_schema is not None and isinstance(primary, HttpProvider) and primary.name == "gemini":
                    return primary.complete(prompt, response_schema=response_schema), primary.name
                return primary.complete(prompt), primary.name
            except ProviderError as exc:
                exc.provider=primary.name
                if (fallback is not None and primary.name in ("groq", "gemini")
                        and exc.code in ("network_unavailable", "provider_unavailable")):
                    self._provider_outage_until[primary.name] = time.monotonic() + 300
                    raise ProviderError("free_backup_available") from None
                raise

    def _goal_plan(self, goals):
        """Display only real dispatch contracts; never silently omit a goal."""
        actions=[]
        unavailable=[]
        seen=set()
        for goal in goals:
            candidates=GOAL_ACTIONS[goal]
            catalog=CATALOG_GOALS.get(goal, ()) if self.catalog_perform is not None else ()
            if not candidates and not catalog:
                unavailable.append(goal)
            for action in candidates:
                if action in ALLOWED and action not in seen:
                    seen.add(action)
                    domain=action.split(".",1)[0]
                    actions.append({
                        "action":action,"goal":goal,
                        "basis":"既存Bridgeに登録された操作契約",
                        "connected":domain in self.bridge.adapters,
                        "requires_target":True,
                        "confirmation_required":action in CONFIRM,
                    })
            for action, screen in catalog:
                if action in seen:
                    continue
                seen.add(action)
                actions.append({
                    "action":action,"goal":goal,
                    "basis":"既存の運営操作",
                    "connected":True,
                    "catalog":True,
                    "owner_ui":screen,
                    "requires_target":action not in ("analytics.09","analytics.10"),
                    "confirmation_required":action in CATALOG_EXTERNAL,
                })
        return {"goals":list(goals),"recommendations":actions,
                "not_connected_goals":unavailable,
                "all_actions_count":len(actions),"evidence":"existing_bridge_registry",
                "executed":False}

    def _goal_guidance(self, goals):
        self.dialog = blank_dialog()
        everyday(self.dialog, "", goals)
        return self._drain(goals)

    def _conversation(self, text, goals):
        if self.dialog.get("paused"):
            if not find_actions(text):
                request_id = next(iter(self.pending), None)
                return self._pack(
                    "confirmation_required",
                    "確認を押すまで実行しません。別の操作名を書くと、その操作に移ります。",
                    False, recovery=True, request_id=request_id)
            self.pending.clear()
            self.dialog = blank_dialog()
        if self.dialog.get("dependent_plan") and (self.dialog.get("current") or self.dialog.get("queue")):
            if continuation_request(text):
                return self._drain(goals)
            if find_actions(text):
                return self._pack("guidance","実行中の依存計画とは別の操作です。未処理の計画を保持しています。新しい操作は別の作業として開始してください。",False,recovery=True)
            if self.dialog.get("current"):
                ingest(self.dialog,text)
                return self._drain(goals)
            return self._pack("guidance","残りの計画を続ける場合は「続ける」と指示してください。",False,recovery=True)
        if self.dialog.get("registered_active") and not self.dialog.get("paused"):
            if continuation_request(text) or text.strip()=="はい":
                return self._registered_batch(goals)
            if not find_actions(text) and not registered_patrol(text):
                return self._pack("guidance", "未巡回の登録タグが残っています。「続ける」で残りを取得します。",
                                  False, recovery=True, provider="conversation")
            if self.dialog.get("registered_job"):
                return self._pack("guidance","未巡回の登録タグを保持しています。続けるか中断を選択してください。",False,recovery=True,provider="conversation")
            self.dialog = blank_dialog()
        if (self.dialog.get("queue") and not self.dialog.get("current")
                and continuation_request(text)):
            return self._drain(goals)
        if self.dialog.get("registered_follow_active") and (continuation_request(text) or text.strip()=="次の候補"):
            return self._next_registered_follow(goals)
        if not self.dialog.get("paused") and text.strip() in ("登録タグ一覧","登録タグを表示","登録したタグを確認","登録済みタグ一覧"):
            if self.catalog_perform is None:
                return self._pack("not_connected","登録タグの保存先が未接続です。",False,recovery=True,provider="conversation")
            try:
                listed=self.catalog_perform("discovery.registered_tags",{})
            except (ValueError,OSError,sqlite3.Error):
                return self._pack("failed","登録タグの取得に失敗しました。",False,recovery=True,provider="conversation")
            tags=listed.get("tags") if isinstance(listed,dict) and listed.get("verified") is True else None
            if not isinstance(tags,list) or any(not isinstance(t,str) for t in tags):
                return self._pack("failed","登録タグの取得結果を確認できません。",False,recovery=True,provider="conversation")
            # Use the existing result renderer; do not truncate the registry.
            response=self._pack("completed","TGtumblerの登録タグ "+str(len(tags))+"件。Tumblr本体のフォロー中タグ一覧ではありません。",False,provider="conversation")
            response["views"]=[{"kind":"records","status":"connected","title":"登録タグ "+str(i+1)+"〜"+str(min(i+100,len(tags))),
                                "columns":["name"],"rows":[{"name":"#"+tag} for tag in tags[i:i+100]],"total":len(tags[i:i+100])}
                               for i in range(0,len(tags),100)]
            return response
        patrol = registered_patrol(text)
        if patrol and not self.dialog.get("paused"):
            steps=self.dialog.get("result_steps")
            all_follow=patrol["follow"] and bool(re.search(r"全部|すべて|全て|一括",text))
            response=self._start_registered_patrol(False if steps else patrol["follow"], goals, all_follow=all_follow and not steps)
            if steps:self.dialog["result_steps"]=steps
            return response
        named = find_actions(text)
        current = self.dialog.get("current")
        brief = self.dialog.get("draft_brief", "")
        explicit_compose = bool(
            re.search(r"(?:投稿文|下書き|本文).{0,80}(?:作って|書いて|生成して|作成して)", text)
            or (current == "publisher.01" and re.search(r"AI.{0,40}(?:作って|書いて|生成して|作成して|考えて)", text)))
        if (text and not self.dialog.get("queue") and current in (None, "publisher.01")
                and all(action == "publisher.01" for action in named)
                and "text" not in extract(text) and (explicit_compose or brief)):
            return self._compose_draft(text, goals)
        if brief and (named or "text" in extract(text)):
            self.dialog.pop("draft_brief", None)
        if pick_waiting(self.dialog, text):
            return self._drain(goals)
        if ingest(self.dialog, text) == "passthrough" and not everyday(self.dialog, text, goals):
            return None
        return self._drain(goals)

    def author_copy(self, kind, context):
        """Generate copy only; factual terms and private codes are composed locally."""
        if kind not in ("campaign", "referral") or not isinstance(context, dict):
            raise ValueError("ai_copy_invalid")
        purpose = ("企画の参加を呼びかける導入文。賞品の説明: " + redact(str(context.get("prize", "")))
                   if kind == "campaign" else "既存の紹介制度を案内する自然な導入文。")
        brief = (purpose + "\n導入文だけを600文字以内で作成。締切、人数、賞品の確約、"
                 "紹介コード、URL、応募方法、特典の具体的条件は生成しない。"
                 "確定条件はシステムが別途追加する。")
        try:
            plan, provider = self._ask(brief, ["キャンペーン" if kind == "campaign" else "紹介"], compose=True)
        except ProviderError as exc:
            raise ValueError(exc.code) from None
        if plan is None:
            raise ValueError("ai_not_connected")
        fields = plan.get("fields") if isinstance(plan, dict) else None
        body = fields.get("text") if isinstance(fields, dict) else None
        if (plan.get("action") != "publisher.01" or plan.get("question")
                or not isinstance(body, str) or not 0 < len(body.strip()) <= 600
                or re.search(r"https?://|www\.|t\.me/", body, re.IGNORECASE)):
            raise ValueError("ai_copy_unverified")
        return {"text":redact(body.strip()), "provider":provider}

    def _compose_draft(self, text, goals):
        """Generate a local draft, never publish or save the instruction as text."""
        if self.catalog_perform is None:
            return self._pack("not_connected", "下書き保存先が未接続です。保存していません。",
                              False, recovery=True, action="publisher.01")
        brief = self.dialog.get("draft_brief", "")
        brief = (brief + "\n" + text).strip()
        if len(brief) > 4000:
            self.dialog = blank_dialog()
            return self._pack("invalid_response", "依頼が長すぎます。短くして再度指定してください。",
                              False, recovery=True, action="publisher.01")
        self.dialog = blank_dialog()
        try:
            plan, provider = self._ask(brief, goals, compose=True)
        except ProviderError as exc:
            return self._pack(exc.code, self._failure_text(exc.code), False, recovery=True,
                              action="publisher.01")
        if plan is None:
            return self._pack("not_connected", "文章生成AIが未接続です。指示文は保存していません。",
                              False, recovery=True, action="publisher.01")
        if isinstance(plan, dict) and plan.get("action") in ("publisher.01", "", None):
            question = plan.get("question")
            if isinstance(question, str) and question.strip() and len(question) <= 2000:
                self.dialog["current"] = "publisher.01"
                self.dialog["draft_brief"] = brief
                return self._pack("guidance", redact(question), False, recovery=True,
                                  action="publisher.01", provider=provider)
            fields = plan.get("fields")
            body = fields.get("text") if isinstance(fields, dict) else None
            if (plan.get("action") == "publisher.01" and isinstance(body, str)
                    and 0 < len(body.strip()) <= 2000 and body.strip() != brief):
                return self._execute_owner("publisher.01", {"text": redact(body.strip())})
        return self._pack("invalid_response", "投稿本文を生成できませんでした。保存・公開していません。",
                          False, recovery=True, action="publisher.01", provider=provider)

    def _drain(self, goals):
        prompt = choice_prompt(self.dialog)
        if prompt and not self.dialog.get("current") and not self.dialog.get("queue"):
            response = self._pack("guidance", prompt, False, recovery=True, provider="conversation")
            if self.dialog.get("choices") in SHORTCUT_CHOICES:
                response["choices"]=[{"label":label,"message":message} for label,message in SHORTCUT_CHOICES[self.dialog["choices"]]]
            if goals:
                response["plan"] = {"goals": list(goals), "recommendations": [],
                                    "not_connected_goals": [], "all_actions_count": 0,
                                    "evidence": "existing_bridge_registry", "executed": False}
            return response
        texts = []
        views = []
        executed = False
        response = None
        fresh_source_completed=False
        for _ in range(8):
            if not self.dialog.get("current"):
                if not self.dialog.get("queue"):
                    break
                advance_dialog(self.dialog)
            decision = step(self.dialog)
            if decision["kind"] == "done":
                break
            if decision["kind"] == "ask":
                if self.dialog.get("dashboard_direct") and not self.dialog.get("dependent_plan"):
                    # A rejected form has no side effect. Return it to the
                    # editable dashboard instead of demanding a chat reply.
                    self.dialog=blank_dialog()
                    return self._pack("unclear",decision["text"],False,recovery=True,action=decision["action"],provider="owner_selected")
                dependent_plan.mark(self.dialog,{},wait="NEEDS_INPUT")
                self._save_plan()
                response = self._pack("guidance", "\n".join(texts + [decision["text"]]), False,
                                      recovery=True, action=decision["action"], provider="conversation")
                break
            dependent_plan.mark(self.dialog,{},wait="RUNNING")
            self._save_plan()
            response = self._hold(decision) if decision["kind"]=="confirm" else self._run_decision(decision)
            if self.dialog.get("fresh_result_steps"):
                if decision["action"]==self.dialog.get("fresh_result_source") and response["state"]=="completed":
                    fresh_source_completed=True
                else:
                    self.dialog.pop("fresh_result_steps",None)
                    self.dialog.pop("fresh_result_source",None)
            if response["state"] == "confirmation_required":
                dependent_plan.mark(self.dialog,response,wait="NEEDS_USER_ACTION")
                self._save_plan()
                if texts:
                    response["text"] = "\n".join(texts) + "\n" + response["text"]
                break
            if response.get("preflight_retry") is True:
                dependent_plan.mark(self.dialog,response,wait="RATE_WAIT")
                delay=response.get("retry_after_seconds")
                if type(delay) is int and 1<=delay<=86400:
                    now=int(self.plan_checkpoint.clock()) if self.plan_checkpoint else int(time.time())
                    self.dialog["plan_wait_until"]=now+delay
                    if decision["action"] in OFFICIAL_OPERATIONS or decision["action"] in self.RESULT_SOURCES:
                        response["plan_resume_after_seconds"]=delay
                self._save_plan()
                response["state"]="guidance"
                response["recovery"]=True
                response["text"]="\n".join(texts+[response["text"],"利用間隔が解除されたら「続ける」で同じ処理を再開できます。"])
                break
            self.dialog.pop("plan_wait_until",None)
            dependent_plan.mark(self.dialog,response)
            self._save_plan()
            if response["state"] != "completed":
                if texts:
                    response["text"] = "\n".join(texts) + "\n" + response["text"]
                self.dialog["current"] = None
                self.dialog["fields"] = {}
                if self.dialog.get("queue"):
                    response["operation_state"]=response["state"]
                    response["state"]="guidance"
                    response["recovery"]=True
                    response["remaining_operations"]=len(self.dialog["queue"])
                    response["text"]+="\n残り "+str(len(self.dialog["queue"]))+"件を保持しました。失敗した操作は再送しません。依存関係を確認し、続行可能な場合だけ「続ける」と指示してください。" 
                break
            executed = executed or response["executed"] is True
            texts.append(response["text"])
            if isinstance(response.get("views"),list):
                views.extend(v for v in response["views"] if isinstance(v,dict))
            elif isinstance(response.get("view"), dict):
                views.append(response["view"])
            self._note_blogs(response)
            self.dialog["current"] = None
            self.dialog["fields"] = {}
            if self.dialog.get("tag_queue"):
                self.dialog["current"] = "discovery.05"
                self.dialog["fields"] = {"target": self.dialog["tag_queue"].pop(0)}
                continue
            if self.dialog.get("follow_after"):
                self.dialog["follow_after"] = False
                blogs = self.dialog.get("follow_blogs") or []
                if blogs:
                    self.dialog["follow_queue"] = list(blogs)
                    self.dialog["registered_follow_active"] = True
                    response=self._next_registered_follow(goals)
                    response["text"]="\n".join(texts+[response["text"]])
                    break
                texts.append("フォローできる新しいブログはありません。フォローはしていません。")
            if not self.dialog.get("queue"):
                response["text"] = "\n".join(texts)
                response["executed"] = executed
                break
        if (response is not None and response.get("state") == "completed"
                and (self.dialog.get("current") or self.dialog.get("queue"))):
            response = self._pack("guidance", "\n".join(texts + [
                "残りの操作があります。「続ける」で再開できます。"]), False,
                recovery=True, provider="conversation")
        if response is None and self.dialog.get("dependent_plan"):
            response = self._pack("failed","依存関係を満たす残りの操作はありません。",False,recovery=True,provider="conversation")
        if response is None:
            response = self._pack("guidance", "やりたい操作名を書いてください。実行はまだしていません。",
                                  False, recovery=True, provider="conversation")
        if views:
            response["views"] = views
        if fresh_source_completed:
            steps=self.dialog.pop("fresh_result_steps")
            self.dialog.pop("fresh_result_source",None)
            sources=[v for v in views if v.get("action")=="tumblr.discover" and not v.get("candidate_selection")]
            if len(sources)==1 and sources[0].get("from_cache") is not True and response["state"]=="completed":
                sources[0]["replace_result_context"]=True
                self._remember_result(response)
                response=self._append_result_candidates(response,steps)
                self.dialog["fresh_result_composed"]=True
            else:
                response.update(state="failed",recovery=True)
                self.dialog.update(last_rows=[],result_snapshot=[],result_selection=[],fresh_result_composed=True)
                response["text"]+="\n新しい取得結果を照合できません。以前の結果を代用せず、候補操作は行っていません。"
        if self.dialog.get("ai_provider"):
            response["provider"]=self.dialog["ai_provider"]
        if goals:
            response["plan"] = {"goals": list(goals), "recommendations": [],
                                "not_connected_goals": [], "all_actions_count": 0,
                                "evidence": "existing_bridge_registry", "executed": False}
        return response

    def _hold_winner_notices(self, fields, provider):
        # The exact recipient set comes only from the existing owner ledger.
        if self.catalog_perform is None:
            return self._pack("not_connected","通知の保存先が未接続です。送信していません。",
                              False,recovery=True,action="campaign.08",provider=provider)
        try:
            result=self.catalog_perform("campaign.winner_notice_preview",
                                        {"campaign_id":fields["campaign_id"]})
        except (KeyError,ValueError,TypeError,OSError):
            return self._pack("failed","結果案内の対象を確認できません。送信していません。",
                              False,recovery=True,action="campaign.08",provider=provider)
        ids=result.get("notice_ids") if isinstance(result,dict) and result.get("verified") is True else None
        if (not isinstance(ids,list) or any(not isinstance(x,str) or not re.fullmatch(r"[0-9a-f]{64}",x)
                                          for x in ids) or len(set(ids))!=len(ids)):
            return self._pack("failed","結果案内の対象を確認できません。送信していません。",
                              False,recovery=True,action="campaign.08",provider=provider)
        announcement=result.get("result_announcement")
        if announcement is not None and (not isinstance(announcement,dict) or not isinstance(announcement.get("text"),str) or not re.fullmatch(r"[0-9a-f]{64}",str(announcement.get("digest","")))):
            return self._pack("failed","公開告知の内容を確認できません。送信していません。",False,recovery=True,action="campaign.08",provider=provider)
        if not ids and not announcement:
            self.dialog["current"]=None
            self.dialog["fields"]={}
            response=self._pack("completed","新たに送信または照合する結果案内はありません。送信待ち: "+
                                str(result.get("queued_count",0))+"件、送信受付・確認済み: "+
                                str(result.get("verified_count",0))+"件。",
                                False,action="campaign.08",provider=provider)
            campaign_id=fields.get("campaign_id")
            if isinstance(campaign_id,str) and re.fullmatch(r"[A-Za-z0-9_.:\-]{1,150}",campaign_id):
                response["next_context"]={"campaign_id":campaign_id}
        else:
            request_id=uuid.uuid4().hex
            payload={"campaign_id":fields["campaign_id"],"notice_ids":list(ids)}
            if announcement:payload["announcement_digest"]=announcement["digest"]
            self.pending[request_id]={"kind":"catalog","action":"campaign.08","payload":payload}
            self.dialog["paused"]=True
            message="企画 "+fields["campaign_id"]+" の結果案内 "+str(len(ids))+"件を送信・照合します。"
            if announcement:message+="\nTumblr公開告知：\n"+announcement["text"]
            response=self._pack("confirmation_required",message+"\n確認を押すまで送信しません。",
                                False,request_id=request_id,action="campaign.08",provider=provider)
        if isinstance(result.get("view"),dict):
            response["view"]=result["view"]
        return response

    def _hold_schedule(self, decision):
        action=decision["action"]
        fields=dict(decision["fields"])
        try:
            if self.catalog_perform is None:
                raise ValueError("schedule_not_connected")
            preview=self.catalog_perform("publisher.schedule_preview",{"action":action,**fields})
            digest=preview.get("expected_digest")
            old_at=preview.get("expected_at")
            if (preview.get("verified") is not True or not isinstance(digest,str)
                    or not re.fullmatch(r"[0-9a-f]{64}",digest)
                    or not isinstance(preview.get("text"),str)
                    or (action=="publisher.09" and type(old_at) is not int)):
                raise ValueError("schedule_preview_unverified")
        except (ValueError,TypeError,AttributeError,OSError):
            return self._pack("failed","予約対象を確認できません。予約は変更していません。",
                              False,recovery=True,action=action,provider="conversation")
        fields["expected_digest"]=digest
        if action=="publisher.09":fields["expected_at"]=old_at
        request_id=uuid.uuid4().hex
        self.pending[request_id]={"kind":"catalog","action":action,"payload":fields}
        self.dialog["paused"]=True
        return self._pack("confirmation_required",decision["text"]+"\n"+preview["text"],
                          False,request_id=request_id,action=action,provider="conversation")

    def _hold(self, decision):
        if decision["action"] in ("publisher.08","publisher.09"):
            return self._hold_schedule(decision)
        if decision["action"]=="campaign.08" and not decision["fields"].get("event_id"):
            return self._hold_winner_notices(decision["fields"],"conversation")
        request_id = uuid.uuid4().hex
        self.pending[request_id] = {"kind": "catalog", "action": decision["action"],
                                    "payload": decision["fields"]}
        self.dialog["paused"] = True
        return self._pack("confirmation_required", decision["text"], False,
                          request_id=request_id, action=decision["action"], provider="conversation")

    def _run_decision(self, decision):
        action = decision["action"]
        if action in BRIDGE_ROUTES:
            field = BRIDGE_TARGET_FIELD.get(action, "")
            supplied = decision["fields"].get(field, "") if field else ""
            try:
                bridge_action, target = _resolve_catalog_bridge(action, supplied)
            except ValueError:
                return self._pack("invalid_tool","操作対象の指定が不正です。実行していません。",
                                  False,recovery=True,action=action,provider="conversation")
            response = self._propose(bridge_action, target, "", "", "", "conversation", ai=False)
            if response["state"] == "confirmation_required":
                self.dialog["paused"] = True
            return response
        return self._execute_owner(action, decision["fields"])

    def _execute_owner(self, action, fields):
        if self.catalog_perform is None:
            return self._pack("not_connected", "この操作の保存先が未接続です。実行していません。",
                              False, recovery=True, action=action, provider="conversation")
        try:
            result = self.catalog_perform(action, fields)
        except (TumblrBudgetCooldown,TumblrBudgetWait) as exc:
            response=self._pack("failed","APIの利用間隔・上限待ちです。対象の処理はまだ送信していません。",False,recovery=True,action=action,provider="conversation")
            if str(exc) in ("tumblr_budget_cooldown","tumblr_budget_exhausted") and type(exc.retry_after_seconds) is int and 1<=exc.retry_after_seconds<=86400:
                response.update(preflight_retry=True,retry_after_seconds=exc.retry_after_seconds,error_code=str(exc))
            return response
        except ValueError as exc:
            code = str(exc)
            if not re.fullmatch(r"[A-Za-z0-9_]{1,80}", code):
                code = "operation_failed"
            response=self._pack("failed", "操作を完了できませんでした（" + code + "）。完了扱いしません。",
                              False, recovery=True, action=action, provider="conversation")
            if code in dependent_plan.UNKNOWN_EFFECT_CODES:
                response["error_code"]=code
                response["text"]="操作の反映結果が不明です（"+code+"）。再送せず、既存の照合経路で確認してください。"
            return response
        if not isinstance(result, dict) or result.get("verified") is not True:
            return self._pack("failed", "操作の結果を確認できません。完了扱いしません。",
                              False, recovery=True, action=action, provider="conversation")
        text = result.get("summary") if isinstance(result.get("summary"), str) else "操作を実行しました。"
        external = (action in CATALOG_EXTERNAL and result.get("queued") is not True) or result.get("external") is True
        # Saved preview text and bounded authoring metadata must not be truncated.
        limit = 6000 if action in ("publisher.06","campaign.02","referral.02","publisher.01","publisher.02","publisher.03") else 2000
        response = self._pack("completed", text[:limit], external, action=action, provider="conversation")
        if result.get("effect_verification")=="acknowledged":
            response["effect_verification"]="acknowledged"
        context = {}
        for key in ("campaign_id", "draft_id", "candidate_id", "referrer_id", "target", "period", "schedule_id"):
            value = result.get(key, fields.get(key))
            if (key == "target" and action.startswith("discovery.") and isinstance(value, str)
                    and 1 <= len(value) <= 72 and not re.search(r"[\x00-\x1f\x7f]", value)):
                context[key] = value
            elif isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:\-]{1,150}", value):
                context[key] = value
        if context:
            response["next_context"] = context
        if action in dependent_plan.OUTPUTS:
            response["verified_outputs"]={k:result[k] for k in dependent_plan.OUTPUTS[action] if k in result and context.get(k)==result[k]}
        if action == "discovery.01":
            response["view"] = self._result_view("tumblr.discover", result)
        if action=="discovery.06" and isinstance(result.get("tags"),list):
            tags=result["tags"]
            response["views"]=[{"kind":"records","status":"connected","title":"登録タグ "+str(i+1)+"〜"+str(min(i+100,len(tags))),
                                "columns":["name"],"rows":[{"name":"#"+tag} for tag in tags[i:i+100]],"total":len(tags[i:i+100])}
                               for i in range(0,len(tags),100)]
            return response
        if isinstance(result.get("view"), dict) and result["view"].get("kind") in (
                "draft_preview", "draft_cards", "library_page", "library_viewer", "library_source",
                "media_history", "media_download", "analytics_download", "follow_candidates", "records"): 
            response["view"] = dict(result["view"])
            if response["view"].get("kind")=="records":
                response["view"].setdefault("action",action)
        return response

    def _note_blogs(self, response):
        if not self.dialog.get("follow_after"):
            return
        candidates=response.get("observed_blogs")
        if not isinstance(candidates,list):
            return
        found = self.dialog.setdefault("follow_blogs", [])
        for blog in candidates:
            if isinstance(blog,str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}",blog) and blog not in found:
                found.append(blog)

    @staticmethod
    def _candidate_request(text):
        # This shortcut only builds a read-only result plan. No regex result
        # can grant permission to perform an external mutation.
        if not isinstance(text,str) or re.search(r"しない|するな|不要|やめ|しなく|なしで|方法|手順",text):
            return None
        actions=[name for pattern,name in ((r"フォロ(?:ー)?(?:候補|(?:を)?(?:して|しろ|する|したい))","follow"),(r"リブログ(?:候補|(?:を)?(?:して|しろ|する|したい))","reblog"),(r"(?:スキ|好き|すき|いいね)(?:候補|(?:を)?(?:して|しろ|する|したい))","like")) if re.search(pattern,text)]
        kind="video" if "動画" in text else "image" if "画像" in text else None
        if not actions and not kind:return None
        steps=[]
        if kind:steps.append({"op":"type","value":kind})
        if actions==["follow"]:steps.append({"op":"distinct_blogs"})
        steps.append({"op":"candidates","actions":actions or ["view"]})
        return steps

    def _append_result_candidates(self,response,steps):
        try:
            active=self.dialog.get("result_selection")
            view=compose_results(active if isinstance(active,list) else self.dialog.get("result_snapshot",[]),steps)
        except ValueError:
            response["text"]+="\\n候補の計画を検証できませんでした。追加操作は行っていません。"
            return response
        prior=response.get("views") or ([response["view"]] if isinstance(response.get("view"),dict) else [])
        response["views"]=prior+[view]
        self.dialog["result_selection"]=list(view["rows"])
        response["text"]+="\\n取得済み結果から候補 "+str(view["total"])+"件。対象ごとの操作を選択できます。追加の外部操作はまだ行っていません。"
        return response

    def _remember_result(self,response):
        views=response.get("views") or ([response["view"]] if isinstance(response.get("view"),dict) else [])
        append_patrol=self.dialog.pop("append_patrol_rows",False)
        rows=list(self.dialog.get("last_rows",[]))
        indexed={(r.get("candidate_id") or "blog:"+r["blog"]):r for r in rows}
        patrol_seen=self.dialog.setdefault("patrol_seen_ids",set()) if append_patrol else set()
        snapshot=list(self.dialog.get("result_snapshot",[])) if append_patrol else []
        source=self.dialog.get("result_source")
        fresh=False
        for view in views:
            if not isinstance(view,dict) or view.get("action")!="tumblr.discover" or view.get("candidate_selection"):
                continue
            view_source=view.get("next_target")
            if not isinstance(view_source,str) or not view_source:view_source=None
            if not append_patrol and not fresh and source and source==view_source and view.get("replace_result_context") is not True:
                snapshot=list(self.dialog.get("result_snapshot",[]))
            if not append_patrol:
                if fresh and source!=view_source:snapshot=[]
                source=view_source
            fresh=True
            if view.get("replace_result_context") is True:
                rows=[];indexed={};snapshot=[]
            unique=[]
            duplicate_count=0
            for row in view.get("rows",[]):
                if not isinstance(row,dict):
                    continue
                blog=row.get("blog")
                if isinstance(blog,str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}",blog):
                    ident=row.get("candidate_id") or "blog:"+blog
                    if append_patrol and ident in patrol_seen:
                        duplicate_count+=1
                        continue
                    if append_patrol:
                        patrol_seen.add(ident)
                    if ident in indexed:
                        row["result_index"]=indexed[ident]["result_index"]
                        unique.append(row)
                        continue
                    row["result_index"]=len(rows)+1
                    record={k:row.get(k) for k in ("blog","candidate_id","title","url","result_index")}
                    rows.append(record)
                    indexed[ident]=record
                unique.append(row)
            snapshot.extend(dict(r) for r in unique if isinstance(r,dict))
            if duplicate_count:
                view["source_rows_count"]=len(view["rows"])
                view["duplicate_count"]=duplicate_count
                view["rows"]=unique
        if fresh:
            self.dialog["last_rows"]=rows
            # Same-source continuation can repeat the first stored page. Keep
            # exactly one copy of each actual returned identity.
            merged={}
            for row in snapshot:
                key=row.get("candidate_id") or ("blog:"+row["blog"] if row.get("blog") else None)
                if key:merged[key]=row
            self.dialog["result_snapshot"]=list(merged.values())
            self.dialog["result_source"]=source if not append_patrol else None
            self.dialog.pop("result_selection",None)
        return fresh

    def _numbered_engagement_plan(self,index,actions,goals):
        active=self.dialog.get("result_selection")
        rows=active if isinstance(active,list) else self.dialog.get("last_rows",[])
        row=next((r for r in rows if isinstance(r,dict) and r.get("result_index")==index),None)
        blog=row.get("blog") if row else None
        candidate=row.get("candidate_id") if row else None
        if (not isinstance(blog,str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}",blog)
                or not isinstance(candidate,str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}",candidate)
                or candidate.split(":")[0]!=blog):
            return self._pack("guidance","指定された投稿番号を現在の取得済み結果から確認できません。表示した投稿の番号を指定してください。実行していません。",False,recovery=True,provider="conversation")
        # Reuse the existing dependency executor and exact owner gates.
        # No later effect is attempted unless the previous effect is verified.
        commands=[]
        for i,action in enumerate(actions):
            commands.append({"id":"s"+str(i+1),"action":action,
                             "fields":{"target":blog if action=="engagement.05" else candidate},
                             "depends_on":["s"+str(i)] if i else []})
        self.pending.clear()
        self.dialog=blank_dialog()
        dependent_plan.initialize(self.dialog,dependent_plan.normalize(commands,OPERATION_FIELDS,{}))
        return self._drain(goals)

    def _single_owner_action(self,kind,target):
        active=self.dialog.get("result_selection")
        rows=active if isinstance(active,list) else self.dialog.get("last_rows",[])
        # New explicit instruction supersedes any unrelated pending operation.
        self.pending.clear()
        self.dialog=blank_dialog()
        if rows:
            self.dialog["last_rows"]=rows
        def ask(text):
            self.dialog["single_wait"]=kind
            return self._pack("guidance",text,False,recovery=True,provider="conversation")
        number=re.fullmatch(r"(?:第)?([0-9]+)(?:番目|番|件目)(?:の投稿|のブログ)?",target)
        chosen=None
        if number:
            n=int(number.group(1))
            chosen=next((r for r in rows if r.get("result_index")==n),None)
            if chosen is None:
                return ask("表示した候補の番号を指定してください。")
        reference=target in ("","この","その","この投稿","その投稿","このブログ","そのブログ","さっきの投稿","さっきのブログ")
        if chosen is None and reference:
            post_operation=kind in ("original","original_read") or (kind in OPERATION_FIELDS and kind!="tumblr_api.unfollow")
            options=rows if post_operation else list({r["blog"]:r for r in rows}.values())
            if post_operation:
                options=[r for r in options if r.get("candidate_id")]
            if len(options)==1:
                chosen=options[0]
            elif options:
                return ask("どの候補ですか？\n"+"\n".join(str(r["result_index"])+"番："+r["blog"]+" "+str(r.get("title") or "") for r in options))
        if kind in ("original","original_read"):
            candidate=chosen.get("candidate_id") if chosen else None
            if not candidate:
                from tumblrkit.conversation import explicit_post_target
                candidate=explicit_post_target(target)
                if candidate:
                    chosen=next((r for r in rows if r.get("candidate_id")==candidate),{"title":candidate})
            if not isinstance(candidate,str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}",candidate):
                return ask("参照する投稿の番号を指定してください。")
            blog,post_id=candidate.split(":")
            url="https://www.tumblr.com/"+blog+"/"+post_id
            response=self._pack("completed","Tumblrの本投稿へのリンクです。投稿本文はまだ取得していません。",False,provider="conversation")
            response["view"]={"kind":"records","status":"connected","title":"本投稿："+blog,
                              "columns":["title","url"],"rows":[{"title":chosen.get("title") or blog,"url":url},
                              {"title":"ブログ側の投稿リンク","url":"https://"+blog+".tumblr.com/post/"+post_id}],"total":2}
            if kind=="original_read":
                adapter=self.bridge.adapters.get("tumblr")
                if not adapter or not all(hasattr(adapter,k) for k in ("blog","token_file","transport","token_provider")):
                    response.update(state="not_connected",text="本投稿の取得先が未接続です。リンクのみ表示します。",recovery=True)
                    return response
                from tumblrkit.discovery import DiscoveryEngine
                try:
                    detail=DiscoveryEngine(adapter.blog,adapter.token_file,adapter.transport,
                                           token_provider=adapter.token_provider).recheck_candidate(candidate,include_content=True,explicit=True)
                except ValueError as exc:
                    failure=self._from_bridge(ActionResult(uuid.uuid4().hex,"tumblr.discover","failed",
                                                          {"error_code":str(exc)}),"conversation")
                    response.update(state="failed",text="本投稿を取得できませんでした。"+failure["text"],recovery=True)
                    return response
                if detail.get("verified") is not True or detail.get("state")!="visible":
                    response.update(state="failed",text="本投稿は現在公式APIから取得できません。",recovery=True)
                    return response
                body=detail.get("body")
                if body is None:
                    text="本投稿の存在を公式APIで確認しましたが、本文は返されませんでした。"
                elif body:
                    text="本投稿の本文（公式API取得）\n"+body
                else:
                    text="本投稿を公式APIで取得しました。テキスト本文はありません。"
                media=detail.get("media_refs",[])
                if media:
                    text+="\nメディア参照："+str(len(media))+"件。"
                response.update(text=text,executed=True)
                response["view"]["rows"].extend({"title":"メディア "+str(i+1),"url":m["url"]}
                    for i,m in enumerate(media))
                response["view"]["total"]=len(response["view"]["rows"])
            return response
        if kind in ("tumblr_api.unfollow","tumblr_api.unlike"):
            from tumblrkit.conversation import explicit_post_target
            if kind=="tumblr_api.unfollow":
                selected=chosen.get("blog") if chosen else explicit_blog_target(target)
            else:
                selected=chosen.get("candidate_id") if chosen else explicit_post_target(target)
            if not selected:return ask("解除する対象のブログ名、投稿URL、または候補番号を指定してください。")
            self.dialog["current"]=kind
            self.dialog["fields"]={"target":selected}
            return self._drain([])
        if kind in ("engagement.01","engagement.03") and chosen is None:
            from tumblrkit.conversation import explicit_post_target
            candidate=explicit_post_target(target)
            if candidate:
                action="engagement.like" if kind=="engagement.01" else "engagement.reblog"
                if self.bridge.adapters.get("engagement") is None:
                    return self._pack("not_connected","Tumblrの交流操作に接続できません。実行していません。",False,recovery=True,action=action,provider="conversation")
                request_id=uuid.uuid4().hex
                self.pending[request_id]={"kind":"explicit_engagement","action":action,"target":candidate}
                self.dialog["paused"]=True
                label="スキ" if kind=="engagement.01" else "リブログ"
                blog,post_id=candidate.split(":")
                return self._pack("confirmation_required",label+"の対象： "+candidate+"\nhttps://"+blog+".tumblr.com/post/"+post_id+"\n承認後、公式APIで公開状態と対象を確認してから実行します。まだ送信していません。",False,request_id=request_id,action=action,provider="conversation")
        if kind in OPERATION_FIELDS:
            candidate=chosen.get("candidate_id") if chosen else None
            if not candidate:
                from tumblrkit.conversation import explicit_post_target
                candidate=explicit_post_target(target)
            if not isinstance(candidate,str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}",candidate):
                return ask("操作する投稿の番号を指定してください。")
            self.dialog["current"]=kind
            field="target" if kind in ("engagement.01","engagement.03") else "candidate_id"
            self.dialog["fields"]={field:candidate}
            return self._drain([])
        blog=chosen.get("blog") if chosen else explicit_blog_target(target)
        if not blog:
            return ask("フォローするブログ名、TumblrのURL、または表示した候補の番号を指定してください。")
        # A named, authenticated owner instruction is the approval for exactly
        # one follow. The normal adapter still verifies identity, scope, quota,
        # write and readback; no bulk or automatic retry.
        result=self.bridge.dispatch(ActionRequest(uuid.uuid4().hex,"engagement.follow",blog,
                                    payload={"explicit_target":True},confirmed=True))
        response=self._from_bridge(result,"conversation",confirmed=True,target=blog)
        if result.state=="completed":
            response["text"]=blog+" のフォロー状態を公式APIで確認しました。"
        else:
            response["text"]=blog+"："+response["text"]
            delay=result.detail.get("retry_after_seconds")
            if (result.detail.get("error_code")=="tumblr_budget_cooldown"
                    and type(delay) is int and 1<=delay<=60):
                self.dialog["single_follow_pending"]=blog
                response=self._pack("guidance",blog+" のフォローを受け付けました。アプリのAPI利用間隔が解除されるまで "+str(delay)+"秒待機し、自動で実行します。まだフォローしていません。",False,recovery=True,provider="conversation",action="engagement.follow")
                response["follow_resume_after_seconds"]=delay
            if not rows:
                self.dialog["last_rows"]=[{"blog":blog,"title":blog,"candidate_id":None,"result_index":1}]
        return response

    def _natural_bulk_follow(self, mode, targets):
        active=self.dialog.get("result_selection")
        rows=active if isinstance(active,list) else self.dialog.get("last_rows",[])
        if mode=="names":
            names=targets
        elif mode=="all":
            # Number history may contain earlier searches. Use only the active
            # filtered selection or current verified result snapshot.
            snapshot=self.dialog.get("result_snapshot")
            scoped=active if isinstance(active,list) else snapshot if isinstance(snapshot,list) else rows
            names=list(dict.fromkeys(row["blog"] for row in scoped
                      if isinstance(row,dict) and isinstance(row.get("blog"),str)))
        elif mode=="numbers":
            indexed={row.get("result_index"):row.get("blog") for row in rows}
            if any(not indexed.get(n) for n in targets):
                return self._pack("guidance","指定した候補番号を確認できません。表示した番号を指定してください。フォローしていません。",False,recovery=True,provider="conversation")
            names=list(dict.fromkeys(indexed[n] for n in targets))
        else:
            names=[]
        if not names or (mode!="all" and len(names)>50):
            return self._pack("guidance",
                "現在の取得結果にフォロー対象がありません。巡回・投稿取得を行うか、対象ブログを指定してください。フォローは実行していません。" if not names else
                "番号・名前の個別指定は一度に50ブログまでです。取得済み結果をすべて対象にする場合は「全部フォローして」と指示してください。",
                False,recovery=True,provider="conversation")
        return self._prepare_bulk_follow(names,all_results=(mode=="all"))

    def _prepare_bulk_follow(self, names, all_results=False):
        # Exact owner-selected, locally observed targets only. No automatic
        # selection from a patrol and no provider calls before approval.
        if not names or (not all_results and len(names)>50) or any(not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}",name) for name in names):
            return self._pack("failed","一括フォロー対象が不正です。実行していません。",False,recovery=True)
        names=list(dict.fromkeys(names))
        adapter=self.bridge.adapters.get("engagement")
        preview=getattr(adapter,"preview",None)
        if not callable(preview):
            return self._pack("not_connected","フォロー機能が未接続です。実行していません。",False,recovery=True)
        eligible=[]
        excluded=[]
        try:
            for name in names:
                try:
                    candidate=preview("engagement.follow",name)
                    if not isinstance(candidate,dict) or candidate.get("blog")!=name:
                        raise ValueError("engagement_target_missing")
                except ValueError:
                    if not all_results:raise
                    excluded.append(name)
                else:
                    eligible.append(name)
        except (ValueError,OSError,sqlite3.Error):
            return self._pack("failed","対象に保存されていない、除外済み、または確認できないブログがあります。フォローしていません。",False,recovery=True)
        if not eligible:
            return self._pack("guidance","現在の取得結果に実行可能なフォロー対象がありません。フォローしていません。",False,recovery=True,provider="conversation")
        names=eligible
        context={k:self.dialog[k] for k in ("last_rows","result_snapshot","result_selection","result_source") if k in self.dialog}
        self.dialog={**blank_dialog(),**context}
        self.pending.clear()
        request_id=uuid.uuid4().hex
        self.pending[request_id]={"kind":"bulk_follow","names":names,"all_results":all_results}
        return self._pack("confirmation_required",
            "選択したブログ "+str(len(names))+"件のフォロー状態を確認し、未フォローの対象をフォローします。\n"+"\n".join(names)+
            ("\n除外・確認不可 "+str(len(excluded))+"件は実行対象外です。" if excluded else "")+
            "\n確認後は順次実行し、既存の利用間隔・上限を守ります。結果未確認の操作は自動再送しません。画面を開いたままにしてください。",
            False,recovery=True,request_id=request_id,action="engagement.follow",provider="conversation")

    def _propose_registered_bulk(self):
        queue=self.dialog["bulk_follow_queue"]
        preview=getattr(self.bridge.adapters.get("engagement"),"preview",None)
        if not callable(preview):
            return self._pack("guidance","フォロー接続が未確認です。対象を保持しました。",False,recovery=True,provider="conversation")
        eligible=[]
        for blog in queue:
            try:
                candidate=preview("engagement.follow",blog)
                if not isinstance(candidate,dict) or candidate.get("blog")!=blog:
                    raise ValueError("engagement_target_missing")
            except ValueError:
                self.dialog["bulk_follow_failed"].append(blog)
            else:
                eligible.append(blog)
        self.dialog["bulk_follow_queue"]=eligible
        if not eligible:return self._pack("failed","実行可能と確認できたフォロー対象がありません。",False,recovery=True,provider="conversation")
        self.pending.clear()
        ident=uuid.uuid4().hex
        self.pending[ident]={"kind":"registered_bulk_follow","names":list(eligible)}
        return self._pack("confirmation_required","今回の全登録タグ巡回で取得した対象 "+str(len(eligible))+"件を一括フォローします。\n"+"\n".join(eligible)+"\n承認はこの対象一覧だけに適用します。AIは再呼出しせず、Tumblrの利用制限に従って順次継続します。",False,recovery=True,request_id=ident,action="engagement.follow",provider="conversation")

    def _run_bulk_follow(self):
        if self.dialog.get("registered_job") and not self.dialog.get("bulk_follow_authorized"):
            return self._propose_registered_bulk()
        queue=self.dialog["bulk_follow_queue"]
        total=self.dialog["bulk_follow_total"]
        done=self.dialog["bulk_follow_done"]
        failed=self.dialog["bulk_follow_failed"]
        if not queue:
            return self._pack("failed" if failed else "completed",
                "一括フォロー結果：確認済み "+str(len(done))+"/"+str(total)+"件、未確認・失敗 "+str(len(failed))+"件。",bool(done),recovery=bool(failed),provider="conversation")
        blog=queue[0]
        self.dialog["bulk_follow_inflight"]=blog
        self._save_plan()
        result=self.bridge.dispatch(ActionRequest(uuid.uuid4().hex,"engagement.follow",blog,confirmed=True))
        self.dialog.pop("bulk_follow_inflight",None)
        code=result.detail.get("error_code")
        delay=result.detail.get("retry_after_seconds")
        if result.state=="completed":
            queue.pop(0);done.append(blog)
            response=self._from_bridge(result,"confirmed",confirmed=True,target=blog)
            response["bulk_follow_finished_target"]=blog
            response["text"]=blog+"：公式APIでフォロー状態を確認。"
        elif code in ("tumblr_budget_cooldown","tumblr_budget_exhausted","tumblr_budget_unavailable","tumblr_budget_directory_unsafe","tumblr_budget_file_unsafe","tumblr_budget_symlink") or result.state=="not_connected":
            response=self._from_bridge(result,"confirmed",confirmed=True,target=blog)
            response["text"]=blog+"：未実行。"+response["text"]
            if code in ("tumblr_budget_cooldown","tumblr_budget_exhausted") and type(delay) is int and 1<=delay<=86400:
                response["follow_resume_after_seconds"]=delay
            else:
                response["text"]+="\n利用制限・接続の解消後に「続ける」で再開できます。"
        else:
            # Do not replay a write with an unknown remote outcome.
            queue.pop(0);failed.append(blog)
            response=self._from_bridge(result,"confirmed",confirmed=True,target=blog)
            response["bulk_follow_finished_target"]=blog
            response["text"]=blog+"：結果未確認・失敗。"+response["text"]+"\nこの対象は再送しません。"
        response["text"]+="\n一括フォロー：確認済み "+str(len(done))+"/"+str(total)+"件、未確認・失敗 "+str(len(failed))+"件、未処理 "+str(len(queue))+"件。"
        if queue:
            response["state"]="guidance";response["recovery"]=True
            if result.state=="completed" or (self.dialog.get("registered_job") and blog in failed and code not in ("tumblr_rate_limited","tumblr_auth_expired","tumblr_permission_denied")):
                response["continue_follow_batch"]=True
            elif "follow_resume_after_seconds" not in response:
                response["text"]+="\n残りは「続ける」で再開できます。"
        elif failed or self.dialog.get("registered_failed"):
            response["state"]="failed";response["recovery"]=True
        return response

    def _import_registered_tags(self,mode,data):
        # Reuse discovery.06 and its atomic validation, with no provider call.
        # Never reinterpret a pasted tag name as an operation or truncate it.
        self.dialog=blank_dialog()
        self.dialog["current"]="discovery.06"
        self.dialog["tag_import_mode"]=mode
        if not data:
            response=self._pack("guidance",
                "登録したいタグを入力してください。1行1タグ（#は省略可）。既存の登録は維持し、指定したタグだけを"+mode+"します。",
                False,recovery=True,provider="conversation")
            response["tag_import_pending"]=True
            return response
        # Ignore only unprefixed structural list headings, never a literal #tag.
        data=re.sub(r"(?m)^[ \t]*(?:下記|以下|次の|登録する)(?:の)?(?:ハッシュ)?タグ[：:]?[ \t]*$","",data)
        parts=[p.strip() for p in re.split(r"[,、\n]",data) if p.strip()]
        # "#tag:name" is the exact displayed label if that literal tag
        # exists. Otherwise accept the UI's source-prefix spelling for name.
        if mode=="解除" and any(p.startswith("#tag:") for p in parts):
            try:
                listed=self.catalog_perform("discovery.registered_tags",{})
            except (ValueError,OSError,sqlite3.Error,TypeError):
                listed=None
            names=listed.get("tags") if isinstance(listed,dict) and listed.get("verified") is True else None
            if not isinstance(names,list):
                return self._pack("guidance","登録タグを確認できないため削除していません。",False,recovery=True,provider="conversation")
            parts=[("tag:"+p[5:] if p.startswith("#tag:") and p[1:] not in names and p[5:] in names else p) for p in parts]
        target="\n".join(p if p.startswith(("#","tag:")) else "#"+p for p in parts)
        if not parts or len(target)>16000:
            response=self._pack("guidance","タグ一覧の入力が長すぎるか空です。切り捨てず、登録していません。分けて入力してください。",
                              False,recovery=True,provider="conversation")
            response["tag_import_pending"]=True
            return response
        response=self._execute_owner("discovery.06",{"target":target,"mode":mode})
        if response.get("state")=="completed":
            self.dialog=blank_dialog()
            return response
        response["state"]="guidance"
        response["text"]+="\n一覧を修正して再入力してください。"
        response["tag_import_pending"]=True
        return response

    def _start_registered_patrol(self, follow, goals, all_follow=False, allow_tag_prompt=True):
        self.dialog = blank_dialog()
        self.dialog["last_rows"] = []
        self.dialog["result_snapshot"] = []
        self.dialog["result_selection"] = None
        self.dialog["follow_after"] = bool(follow)
        self.dialog["registered_all"] = bool(all_follow)
        self.dialog["registered_job"] = bool(all_follow or not follow)
        self.dialog["follow_blogs"] = []
        self.dialog["tag_queue"] = []
        self.dialog["follow_queue"] = []
        if self.catalog_perform is None:
            return self._pack("not_connected",
                              "登録タグの保存先が未接続です。巡回もフォローもしていません。",
                              False, recovery=True, provider="conversation")
        try:
            listed = self.catalog_perform("discovery.registered_tags", {})
        except ValueError as exc:
            code = str(exc)
            if not re.fullmatch(r"[A-Za-z0-9_]{1,80}", code):
                code = "operation_failed"
            return self._pack("failed", "登録タグを確認できませんでした（" + code + "）。巡回もフォローもしていません。",
                              False, recovery=True, provider="conversation")
        tags = listed.get("tags") if isinstance(listed, dict) else None
        if not isinstance(listed, dict) or listed.get("verified") is not True or not isinstance(tags, list):
            return self._pack("failed", "登録タグの取得結果を確認できません。巡回していません。",
                              False, recovery=True, provider="conversation")
        tags = list(dict.fromkeys(tag for tag in tags if isinstance(tag, str) and tag))
        if not tags:
            if not allow_tag_prompt:
                return self._pack("completed","登録済みのタグは0件です。巡回していません。",False,provider="owner_selected")
            self.dialog["current"] = "discovery.05"
            response = self._drain(goals)
            response["text"] = ("登録済みのタグは0件です。巡回もフォローもしていません。\n"
                                + response["text"])
            return response
        self.dialog["tag_queue"] = tags
        self.dialog["last_rows"] = []
        self.dialog["patrol_seen_ids"] = set()
        self.dialog["registered_active"] = True
        if self.dialog.get("registered_job") and self.plan_checkpoint:
            self.dialog["patrol_due_at"]=int(self.plan_checkpoint.clock())
        self.dialog["registered_page_counts"] = {}
        self.dialog["registered_page_ids"] = {}
        self.dialog["registered_group"] = uuid.uuid4().hex
        self.dialog["registered_total"] = len(tags)
        self.dialog["registered_ok"] = 0
        self.dialog["registered_failed"] = []
        return self._registered_batch(goals)

    def _registered_batch(self, goals):
        """Bound response size; preserve all unprocessed tags in the existing dialog."""
        queue = self.dialog["tag_queue"]
        views = []
        texts = []
        blocked = False
        resume_delay = None
        blocked_code = None
        # The registry is local. Re-read it before every batch so a deleted
        # tag never gets fetched again by a suspended or restored patrol.
        try:
            registry=self.catalog_perform("discovery.registered_tags",{})
        except (ValueError,OSError,sqlite3.Error,TypeError):
            registry=None
        tags=registry.get("tags") if isinstance(registry,dict) and registry.get("verified") is True else None
        if not isinstance(tags,list) or any(not isinstance(t,str) for t in tags):
            self.dialog["patrol_due_at"]=None
            return self._pack("guidance","登録タグの現在状態を確認できません。未巡回を保持し、取得していません。",False,recovery=True,provider="conversation")
        removed=[tag for tag in queue if tag not in tags]
        if removed:
            queue[:]=[tag for tag in queue if tag in tags]
            self.dialog["registered_total"]-=len(removed)
            for tag in removed:
                self.dialog["registered_page_counts"].pop(tag,None)
                self.dialog["registered_page_ids"].pop(tag,None)
            texts.append("登録解除済みの未巡回タグ "+str(len(removed))+"件を巡回対象から除外しました。")
        # Sequential official calls share the existing durable quota.
        # No silent tag truncation, no retry of a failed request.
        for _ in range(5):
            if not queue:
                break
            tag = queue[0]
            self.dialog["patrol_read_inflight"]=tag
            self._save_plan()
            queue.pop(0)
            pages=self.dialog["registered_page_counts"].get(tag,0)
            target=("refresh:tag:" if not pages else "tag:")+tag
            result = self.bridge.dispatch(ActionRequest(uuid.uuid4().hex, "tumblr.discover", target))
            self.dialog.pop("patrol_read_inflight",None)
            if result.state == "completed" and result.detail.get("from_cache") is not True:
                detail=result.detail
                fresh=detail.get("page_rows")
                view = self._result_view("tumblr.discover", {**detail,"rows":fresh} if isinstance(fresh,list) else detail)
                view["title"] = "#"+tag+" の巡回結果"
                view["patrol_group"]=self.dialog["registered_group"]+":"+tag
                for key in ("stored_total","stored_offset","stored_next_target","stored_prev_target"):
                    if isinstance(fresh,list):view.pop(key,None)
                views.append(view)
                self.dialog["registered_page_counts"][tag]=pages+1
                observed=self.dialog["registered_page_ids"].setdefault(tag,set())
                if isinstance(fresh,list):
                    observed.update(row["candidate_id"] for row in fresh if isinstance(row,dict) and isinstance(row.get("candidate_id"),str))
                if (isinstance(fresh,list) and detail.get("complete") is False and len(observed)<50 and pages+1<3):
                    queue.insert(0,tag)
                else:
                    self.dialog["registered_ok"]+=1
                    if detail.get("complete") is False:
                        self.dialog.setdefault("patrol_partial",[]).append(tag)
                if self.dialog.get("registered_job"):
                    # Persist verified rows before advancing the next durable cursor.
                    self.dialog["append_patrol_rows"]=True
                    self._remember_result({"views":[view]})
                    # The outer response must not discard the checkpointed rows.
                    self.dialog["fresh_result_composed"]=True
                if self.dialog.get("follow_after"):
                    # Use this verified page, not old cache and not only newly
                    # saved records. Previously observed does not mean followed.
                    fresh = result.detail.get("page_blogs", result.detail.get("fresh_blogs", []))
                    if isinstance(fresh, list):
                        found = self.dialog["follow_blogs"]
                        for blog in fresh:
                            if isinstance(blog,str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}",blog) and blog not in found:
                                found.append(blog)
                continue
            failure = self._from_bridge(result, "conversation")
            texts.append("#"+tag+"："+("新着の取得を確認できません。" if result.state=="completed" else failure["text"]))
            code = result.detail.get("error_code")
            if code in ("tumblr_budget_cooldown", "tumblr_budget_exhausted", "tumblr_budget_unavailable", "tumblr_budget_directory_unsafe", "tumblr_budget_file_unsafe", "tumblr_budget_symlink"):
                # Local quota preflight did not issue a provider request.
                # Retain this tag as unprocessed, not as a failed remote read.
                queue.insert(0,tag)
                blocked = True
                blocked_code=code
                delay=result.detail.get("retry_after_seconds")
                if code in ("tumblr_budget_cooldown","tumblr_budget_exhausted") and type(delay) is int and 1<=delay<=86400:
                    resume_delay=delay
                break
            if result.state=="not_connected" or code in (
                    "tumblr_rate_limited","tumblr_auth_expired","tumblr_permission_denied",
                    "oauth_not_connected","oauth_refresh_unavailable","oauth_token_permissions"):
                # A stopped GET has no external write effect. Keep the exact
                # unprocessed tag; provider rejection requires explicit resume,
                # while a known local budget delay may continue automatically.
                queue.insert(0,tag)
                blocked = True
                blocked_code=code
                break
            self.dialog["registered_failed"].append(tag)
        if self.dialog.get("registered_job") and self.plan_checkpoint:
            # Only known local waits and normal read continuation are automatic.
            # Provider rejection/auth failures stay paused for explicit owner resume.
            self.dialog["patrol_due_at"]=(int(self.plan_checkpoint.clock())+(resume_delay or 0)
                if queue and (not blocked or resume_delay is not None) else None)
        total = self.dialog["registered_total"]
        ok = self.dialog["registered_ok"]
        failed = self.dialog["registered_failed"]
        summary = "登録タグ "+str(total)+"件：取得確認 "+str(ok)+"件、失敗 "+str(len(failed))+"件、未巡回 "+str(len(queue))+"件。"
        if texts:
            summary += "\n"+"\n".join(texts)
        if queue:
            note = ("\n共通の接続・利用制限で中断しました。解消後に「続ける」で未巡回分を取得できます。"
                    if blocked else "\n残りの巡回へ進みます。失敗分は自動再試行しません。")
            response = self._pack("guidance",summary+note,bool(ok),
                                  recovery=True,provider="conversation")
            # This is continuation of the already requested read-only task,
            # not an authorization to retry failures or confirm a write.
            response["continue_patrol"] = not blocked
            if blocked_code:
                response["error_code"]=blocked_code
            if resume_delay is not None:
                response["patrol_resume_after_seconds"]=resume_delay
                response["text"]+="\nAPI利用間隔："+str(resume_delay)+"秒後に未巡回分を自動継続します。中断も可能です。"
        else:
            self.dialog["registered_active"] = False
            follow = self.dialog.get("follow_after")
            self.dialog["follow_after"] = False
            blogs = self.dialog.get("follow_blogs", [])
            if follow and blogs and self.dialog.get("registered_all"):
                self.dialog["bulk_follow_queue"]=list(blogs)
                self.dialog["bulk_follow_total"]=len(blogs)
                self.dialog["bulk_follow_done"]=[]
                self.dialog["bulk_follow_failed"]=[]
                self.dialog["bulk_follow_authorized"]=False
                response=self._propose_registered_bulk()
                response["text"]=summary+"\n"+response["text"]
            elif follow and blogs:
                self.dialog["follow_queue"] = list(blogs)
                self.dialog["registered_follow_active"] = True
                response = self._next_registered_follow(goals)
                summary += "\n今回取得した投稿からのフォロー候補 "+str(len(blogs))+"件。1件ずつ確認します。"
                response["text"] = summary+"\n"+response["text"]
            else:
                if follow:
                    summary += "\n今回取得した投稿にフォロー候補はありません。"
                response = self._pack("failed" if failed else "completed",summary,
                                      bool(ok) and not failed,recovery=bool(failed),provider="conversation")
        if self.dialog.get("patrol_partial"):
            response["patrol_partial"]=True
            response["text"]+="\n設定された各タグ50件の取得範囲を超える可能性があるタグ："+str(len(set(self.dialog["patrol_partial"])))+"件。全履歴の取得ではありません。"
        if views:
            if not self.dialog.get("registered_job"):
                self.dialog["append_patrol_rows"] = True
            response["views"] = views + response.get("views", [])
        return response

    def _next_registered_follow(self, goals):
        """Advance only local previews; provider writes still require one confirmation."""
        skipped=[]
        while self.dialog.get("follow_queue"):
            blog=self.dialog["follow_queue"].pop(0)
            self.dialog["current"]="engagement.05"
            self.dialog["fields"]={"target":blog}
            response=self._drain(goals)
            if response.get("state")=="confirmation_required":
                response["text"]=("\n".join(skipped)+"\n" if skipped else "")+response["text"]+"\n残りの候補 "+str(len(self.dialog["follow_queue"]))+"件。"
                return response
            if response.get("state")=="not_connected":
                self.dialog["follow_queue"].insert(0,blog)
                return self._pack("guidance",response["text"]+"\n残りの候補を保持しました。接続回復後に「続ける」。",False,recovery=True,provider="conversation")
            skipped.append(blog+"："+response["text"])
        self.dialog["registered_follow_active"]=False
        self.dialog["current"]=None
        self.dialog["fields"]={}
        return self._pack("failed" if skipped else "completed",
                          "\n".join(skipped+["残りのフォロー候補はありません。"]),False,recovery=bool(skipped),provider="conversation")

    def _after_dialog(self, response, goals):
        if response.get("state")=="confirmation_required":
            dependent_plan.mark(self.dialog,response,wait="NEEDS_USER_ACTION")
            self._save_plan()
            return response
        if not self.dialog.get("paused"):
            return response
        self.dialog["paused"] = False
        if self.dialog.get("current") and response.get("preflight_retry") is True:
            dependent_plan.mark(self.dialog,response,wait="RATE_WAIT")
            delay=response.get("retry_after_seconds")
            if type(delay) is int and 1<=delay<=86400:
                now=int(self.plan_checkpoint.clock()) if self.plan_checkpoint else int(time.time())
                self.dialog["plan_wait_until"]=now+delay
            self._save_plan()
            response["state"]="guidance"
            response["recovery"]=True
            response["text"]+="\n利用間隔解除後に「続ける」で対象を再確認できます。前の承認は再利用しません。"
            return response
        dependent_plan.mark(self.dialog,response)
        self._save_plan()
        if self.dialog.get("registered_follow_active") and response.get("state")!="completed":
            self.dialog["current"]=None
            self.dialog["fields"]={}
            if self.dialog.get("follow_queue"):
                response["state"]="guidance"
                response["text"]+="\n残りの候補 "+str(len(self.dialog["follow_queue"]))+"件を保持しました。失敗した操作は再送しません。「続ける」で次の候補を確認できます。"
            else:
                self.dialog["registered_follow_active"]=False
            return response
        if response.get("state") != "completed":
            self.dialog["current"] = None
            self.dialog["fields"] = {}
            self.dialog["tag_queue"] = []
            self.dialog["follow_queue"] = []
            self.dialog["follow_after"] = False
            if self.dialog.get("queue"):
                response["operation_state"]=response["state"]
                response["state"]="guidance"
                response["recovery"]=True
                response["remaining_operations"]=len(self.dialog["queue"])
                response["text"]+="\n残り "+str(len(self.dialog["queue"]))+"件を保持しました。失敗した操作は再送しません。依存関係を確認し、続行可能な場合だけ「続ける」と指示してください。"
            return response
        self.dialog["current"] = None
        self.dialog["fields"] = {}
        if self.dialog.get("registered_follow_active"):
            if not self.dialog.get("follow_queue"):
                self.dialog["registered_follow_active"]=False
                return response
            extra=self._next_registered_follow(goals)
        else:
            if self.dialog.get("follow_queue"):
                self.dialog["current"] = "engagement.05"
                self.dialog["fields"] = {"target": self.dialog["follow_queue"].pop(0)}
            elif self.dialog.get("queue"):
                advance_dialog(self.dialog)
            else:
                return response
            extra = self._drain(goals)
        if extra and extra.get("text"):
            response["text"] += "\n" + extra["text"]
            views = response.get("views") or ([response["view"]] if response.get("view") else [])
            views += extra.get("views") or ([extra["view"]] if extra.get("view") else [])
            if views:
                response["views"] = views
            if extra.get("state") != "completed":
                response["state"] = extra["state"]
                response["request_id"] = extra.get("request_id")
                response["recovery"] = extra.get("recovery", True)
                response["executed"] = False
                response["action"] = extra.get("action")
        return response

    def _local(self, local, cleaned, omitted, question=""):
        if len(local) != 1:
            notice = "AI Providerは未接続です。意図を一つに決められませんでした。実行していません。"
            return self._pack("unclear", notice + omitted + question, False, recovery=True, provider="none")
        target = TARGET.search(cleaned)
        return self._propose(local[0], target.group(1) if target else "", cleaned, omitted, question, "none", ai=False)

    def _catalog(self, action, payload, provider, owner_selected=False):
        if self.catalog_perform is None:
            return self._pack("not_connected",
                "この運営操作の保存先が未接続です。実行していません。",
                False, recovery=True, action=action, provider=provider)
        if not self._catalog_payload_ok(payload) or set(payload) not in CATALOG_FIELDS[action]:
            return self._pack("unclear",
                "この運営操作に必要な入力が不足しています。画面の項目を指定してください。実行していません。",
                False, recovery=True, action=action, provider=provider)
        external = action in CATALOG_EXTERNAL or (action == "referral.03" and "destination" in payload)
        if action=="campaign.08" and "event_id" not in payload:
            return self._hold_winner_notices(payload,provider)
        if (external or not owner_selected) and provider != "confirmed":
            request_id = uuid.uuid4().hex
            self.pending[request_id] = {"kind": "catalog", "action": action, "payload": payload}
            return self._pack("confirmation_required",
                "運営操作の確認: " + action + "。確認を押すまで実行しません。",
                False, request_id=request_id, action=action, provider=provider)
        try:
            result = self.catalog_perform(action, payload)
        except ValueError as exc:
            code = str(exc)
            if not code or " " in code or len(code) > 80:
                code = "catalog_operation_invalid"
            return self._pack("failed",
                "運営操作を完了できませんでした（" + code + "）。完了扱いしません。",
                False, recovery=True, action=action, provider=provider)
        if not isinstance(result, dict) or result.get("verified") is not True:
            return self._pack("failed", "運営操作の結果を確認できません。完了扱いしません。",
                              False, recovery=True, action=action, provider=provider)
        external_done = external and result.get("verified") is True
        text = "運営操作を実行しました。"
        if result.get("published") is False or result.get("tumblr_upload") is False:
            text = "運営操作を既存の保存先で実行しました。Tumblrへは公開していません。"
        if action in ("analytics.09", "analytics.10"):
            text = "記録済みの流入を確認しました。新しい計測はしていません。件数: " + str(result.get("total", 0))
        if action == "publisher.05" and isinstance(result.get("summary"), str):
            text = result["summary"]
        elif isinstance(result.get("draft_id"), str):
            text += " 下書きID: " + result["draft_id"]
        response = self._pack("completed", text, external_done, action=action, provider=provider)
        response["catalog_result"] = {
            key: result[key] for key in ("verified", "draft_id", "published", "tumblr_upload", "total", "kind", "suggestions", "applied")
            if key in result
        }
        if isinstance(result.get("view"),dict):
            response["view"]=result["view"]
        context={key:result.get(key,payload.get(key)) for key in ("campaign_id","draft_id","candidate_id","referrer_id")}
        context={key:value for key,value in context.items() if isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9_.:\-]{1,150}",value)}
        if context:response["next_context"]=context
        return response

    @staticmethod
    def _catalog_payload_ok(payload):
        if not isinstance(payload, dict) or len(payload) > 8:
            return False
        for key, value in payload.items():
            if not isinstance(key, str) or len(key) > 40:
                return False
            if isinstance(value, str) and len(value) <= 2000:
                continue
            if isinstance(value, bool):
                continue
            if (isinstance(value, list) and len(value) <= 8
                    and all(isinstance(item, str) and 0 < len(item) <= 128 for item in value)):
                continue
            return False
        return True

    def _propose(self, action, target, cleaned, omitted, question, provider, ai, existing_buttons=None):
        if not target:
            text = "対象が不足しています。対象: 名前 の形で教えてください。実行していません。"
            return self._pack("unclear", text + omitted, False, recovery=True, provider=provider, action=action)
        engagement_preview=None
        if action.startswith("engagement."):
            adapter=self.bridge.adapters.get("engagement")
            if adapter is None:
                return self._pack("not_connected",
                    "Engagement操作の実接続がありません。実行していません。",
                    False,recovery=True,action=action,provider=provider)
            try:
                engagement_preview=adapter.preview(action,target)
            except (ValueError,OSError):
                return self._pack("failed",
                    "指定された保存済みの投稿・ブログを確認できません。実行していません。",
                    False,recovery=True,action=action,provider=provider)
        if action in ("tumblr.publish_draft","tumblr.edit_post",
                      "tumblr.delete_post"):
            tumblr=self.bridge.adapters.get("tumblr")
            publisher=getattr(tumblr,"publisher",None)
            if publisher is None:
                return self._pack(
                    "not_connected","Tumblr投稿は未連携です。本人のTumblr連携と投稿権限の承諾が必要です。投稿していません。",
                    False,recovery=True,action=action,provider=provider)
        if action=="telegram.publish_announcement":
            if "telegram" not in self.bridge.adapters:
                return self._pack("not_connected",
                    "Telegram投稿先との接続がありません。まだ送信していません。",
                    False,recovery=True,action=action,provider=provider)
            # CMなし/CM非表示 are owner control lines, never published body.
            body_source=re.sub(r"(?m)^\s*CM(?:なし|非表示)\s*$", "", cleaned or "")
            body=re.search(r"(?:^|\n)\s*本文\s*[:：]\s*(.+)\Z",
                           body_source,flags=re.DOTALL)
            if not body or not body.group(1).strip():
                return self._pack("unclear",
                    "告知する本文を入力してください。例：告知 対象: 投稿先\n本文: 告知内容",
                    False,recovery=True,action=action,provider=provider)
        if action in CONFIRM:
            request_id = uuid.uuid4().hex
            label = "AIの提案" if ai else "既存ツール索引の候補であり、AIの判断ではありません"
            text = label + "。プレビュー: " + action + " を " + target + " に対して行う操作です。まだ実行していません。"
            expected_digest=None
            preserved_buttons = []
            if action=="telegram.publish_announcement" and existing_buttons is not None:
                from tumblrkit.cm_links import validate_existing_url_buttons
                try:
                    preserved_buttons = validate_existing_url_buttons(existing_buttons)
                except ValueError:
                    return self._pack("invalid_tool",
                        "既存ボタンのURLまたは配置が不正です。投稿していません。",
                        False,recovery=True)
            cm_disabled = (action=="telegram.publish_announcement" and
                           re.search(r"(?m)^\s*CM(?:なし|非表示)\s*$", cleaned or "") is not None)
            if action=="telegram.publish_announcement":
                expected_digest=body.group(1).strip()
                text=("Telegram告知の投稿前確認。\n投稿先："+target+
                      "\n本文：\n"+expected_digest+"\n確認後、既存MPBで投稿します。")
                if preserved_buttons:
                    text += "\n既存のURLボタン（順序保持）：\n" + "\n".join(
                        " / ".join(button["text"] for button in row)
                        for row in preserved_buttons)
                cm_preview = getattr(self.bridge.adapters.get("telegram"), "preview_cm", None)
                if cm_disabled:
                    text += "\n掲載予定CM：なし（指定により非表示）"
                elif callable(cm_preview):
                    try:
                        cm_items = cm_preview(target, request_id)
                    except (ValueError, OSError, sqlite3.Error):
                        return self._pack("failed",
                            "CM台帳を確認できません。投稿前の確認を行っていません。",
                            False, recovery=True, action=action, provider=provider)
                    if cm_items:
                        text += "\n掲載予定CM（本文ではなくURLボタン）：\n" + "\n".join(
                            "PR / " + item["label"] for item in cm_items)
                    else:
                        text += "\n掲載予定CM：なし"

            if engagement_preview is not None:
                operation={"engagement.like":"スキ",
                           "engagement.reblog":"リブログ",
                           "engagement.follow":"フォロー"}[action]
                text=("Tumblr本人確認："+operation+"を1件だけ行います。\n"
                      "対象ブログ："+engagement_preview["blog"]+"\n"
                      "対象："+str(engagement_preview["title"])[:150]+"\n"
                      "確認を押すまでは実行しません。再実行を自動化しません。")
            if action=="tumblr.publish_draft":
                tumblr=self.bridge.adapters.get("tumblr")
                publisher=getattr(tumblr,"publisher",None)
                if publisher is not None:
                    try:
                        saved=(publisher.drafts.preview(target) if callable(getattr(publisher.drafts,"preview",None))
                               else publisher.drafts.get(target))
                    except (ValueError,OSError):
                        return self._pack("failed","保存済み下書きを確認できません。投稿していません。",
                                          False,recovery=True,action=action,provider=provider)
                    expected_digest=saved.get("publish_digest") or hashlib.sha256(saved["text"].encode("utf-8")).hexdigest()
                    text="Tumblr公開前確認。対象：本人のブログ\n投稿本文：\n"+saved["text"]+"\n確認ボタンを押すまで公開しません。"
                    if any(saved.get(k) for k in ("attachment_ids","media_job_ids","tags")):
                        text+="\n添付画像: "+str(len(saved.get("attachment_ids",[])))+"件、保存メディア: "+str(len(saved.get("media_job_ids",[])))+"件\nタグ: "+", ".join(saved.get("tags",[]))+"\n添付を公開する権利を確認してから承認してください。"
            if action in ("tumblr.edit_post","tumblr.delete_post"):
                try:
                    intent=publisher.lifecycle.preview(action,target)
                except (ValueError,OSError):
                    return self._pack("failed",
                        "既存投稿の状態または修正案を確認できません。実行していません。",
                        False,recovery=True,action=action,provider=provider)
                expected_digest=intent["approval"]
                edit_view=None
                if action=="tumblr.edit_post":
                    text=("本人のTumblr公開投稿の編集前確認。投稿ID："+intent["post_id"]+
                          "\n現在の本文：\n"+intent["current_text"]+
                          "\n変更後の全文：\n"+intent["new_text"]+
                          "\n確認を押すまでTumblrには反映しません。")
                    authoring=intent.get("authoring",{})
                    if authoring.get("attachment_ids") or authoring.get("media_job_ids"):
                        text+="\n既存の添付 "+str(intent.get("current_media_count",0))+"件を以下の保存済み添付に差し替えます。公開する権利を確認してください。"
                        edit_view={"kind":"draft_preview","status":"connected","title":"変更後の添付",
                                   **authoring}
                    elif intent.get("current_media_count"):
                        text+="\n既存添付は保持します。"
                    if authoring.get("tags"):
                        text+="\n変更後のタグ："+", ".join(authoring["tags"])
                    elif intent.get("current_tags"):
                        text+="\n既存タグは保持します。"
                else:
                    text=("【取り消せない削除】本人のTumblr公開投稿を削除します。"+
                          "\n投稿ID："+intent["post_id"]+
                          "\n現在の本文：\n"+intent["current_text"]+
                          "\n削除後は元へ戻せません。確認まで実行しません。")
            self.pending[request_id] = (action, target, expected_digest, cm_disabled, preserved_buttons)
            result=self._pack("confirmation_required", text + omitted + question, False, request_id=request_id, action=action, provider=provider)
            if action=="tumblr.edit_post" and edit_view is not None:
                result["view"]=edit_view
            return result
        result = self.bridge.dispatch(ActionRequest(uuid.uuid4().hex, action, target))
        return self._from_bridge(result, provider, target=target)

    def _confirm(self, request_id):
        item = self.pending.pop(request_id or "", None)
        if isinstance(item,dict) and item.get("kind")=="registered_bulk_follow":
            if item["names"]!=self.dialog.get("bulk_follow_queue"):
                return self._pack("failed","確認対象が変更されました。実行していません。",False,recovery=True)
            self.dialog["bulk_follow_authorized"]=True
            return self._run_bulk_follow()
        if isinstance(item,dict) and item.get("kind")=="bulk_follow":
            self.dialog["bulk_follow_queue"]=list(item["names"])
            self.dialog["bulk_follow_total"]=len(item["names"])
            self.dialog["bulk_follow_done"]=[]
            self.dialog["bulk_follow_failed"]=[]
            return self._run_bulk_follow()
        if isinstance(item,dict) and item.get("kind")=="explicit_engagement":
            result=self.bridge.dispatch(ActionRequest(request_id,item["action"],item["target"],payload={"explicit_target":True},confirmed=True))
            return self._from_bridge(result,"confirmed",confirmed=True,target=item["target"])
        if isinstance(item, dict) and item.get("kind") == "catalog":
            return self._execute_owner(item["action"], item["payload"])
        if not item:
            return self._pack("failed", "確認できる提案がありません。実行していません。", False, recovery=True)
        action, target, expected_digest, cm_disabled, preserved_buttons = item
        if action=="tumblr.publish_draft":
            tumblr=self.bridge.adapters.get("tumblr")
            publisher=getattr(tumblr,"publisher",None)
            try:
                current=(publisher.drafts.preview(target) if callable(getattr(publisher.drafts,"preview",None)) else publisher.drafts.get(target)) if publisher is not None else None
            except (ValueError,OSError):
                current=None
            if (current is None or expected_digest is None or
                    (current.get("publish_digest") or hashlib.sha256(current["text"].encode("utf-8")).hexdigest())!=expected_digest):
                self.pending.pop(request_id,None)
                return self._pack("failed",
                    "確認した本文が変更または削除されました。公開していません。"
                    "現在の下書きを表示して再確認してください。",
                    False,recovery=True,action=action,provider="confirmed")
        payload={"expected_digest":expected_digest} if action in (
            "tumblr.publish_draft","tumblr.edit_post","tumblr.delete_post") else {}
        if action=="telegram.publish_announcement":
            payload={"text":expected_digest}
            if preserved_buttons:
                payload["buttons"] = preserved_buttons
            if cm_disabled:
                payload["cm_disabled"] = True
        if action in ("tumblr.edit_post","tumblr.delete_post"):
            tumblr=self.bridge.adapters.get("tumblr")
            publisher=getattr(tumblr,"publisher",None)
            try:
                current=publisher.lifecycle.preview(action,target) if publisher else None
            except (ValueError,OSError):
                current=None
            if current is None or current.get("approval")!=expected_digest:
                self.pending.pop(request_id,None)
                return self._pack("failed",
                    "確認時から公開投稿または編集案が変わりました。"
                    "再度内容を表示して確認してください。Tumblrへは送信していません。",
                    False,recovery=True,action=action,provider="confirmed")
        result = self.bridge.dispatch(ActionRequest(request_id, action, target,
                                                    payload=payload,confirmed=True))
        self.pending.pop(request_id, None)
        response=self._from_bridge(result, "confirmed", confirmed=True, target=target)
        delay=result.detail.get("retry_after_seconds")
        if action=="engagement.follow" and result.state=="failed" and result.detail.get("error_code")=="tumblr_budget_cooldown" and type(delay) is int and 1<=delay<=60:
            # The typed preflight exception proves no write was attempted.
            # Keep the exact approved target; only resume a typed preflight failure.
            self.pending[request_id]=item
            response=self._pack("confirmation_required","フォロー対象："+target+"\n承認済みです。アプリのAPI利用間隔 "+str(delay)+"秒後に自動で実行します。まだフォローしていません。",False,recovery=True,request_id=request_id,action=action,provider="confirmed")
            response["retry_after_seconds"]=delay
            response["follow_resume_after_seconds"]=delay
        return response

    def _from_bridge(self, result, provider, confirmed=False, target=None):
        if result.state == "completed":
            response = self._pack("completed", "取得結果を表示します。", True, action=result.action, provider=provider)
            response["view"] = self._result_view(result.action, result.detail)
            if result.action == "analytics.get_summary" and target in ("today", "week", "month"):
                response["next_action_id"] = {"today": "analytics.01", "week": "analytics.02", "month": "analytics.03"}[target]
                response["next_context"] = {"period": target}
            elif result.action == "tumblr.discover" and isinstance(target, str):
                # Never select follow candidates from an old accumulated result page.
                if result.detail.get("from_cache") is not True:
                    observed=result.detail.get("page_blogs",result.detail.get("fresh_blogs",[]))
                    if isinstance(observed,list):
                        response["observed_blogs"]=list(dict.fromkeys(
                            blog for blog in observed if isinstance(blog,str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}",blog)))
                action_id = {"followers": "discovery.02", "following": "discovery.03"}.get(target)
                if action_id is None:
                    action_id = "discovery.04" if target.startswith("related:") else "discovery.05" if target.startswith("tag:") else None
                if action_id:
                    response["next_action_id"] = action_id
                    if re.fullmatch(r"(?:followers|following|(?:tag|related|blog):[^\x00-\x1f\x7f]{1,64})", target):
                        response["next_context"] = {"target": target}
            elif result.action in ("tumblr.publish_draft", "tumblr.edit_post", "tumblr.delete_post", "tumblr.reconcile_post") and isinstance(target, str):
                ident = target.split(":", 1)[0]
                if re.fullmatch(r"[0-9a-f]{32}", ident):
                    response["next_context"] = {"draft_id": ident, "target": ident}
            return response
        if result.state == "confirmation_required":
            return self._pack("confirmation_required", "まだ実行していません。", False, action=result.action, provider=provider)
        if result.state == "not_connected":
            lead = "確認は受け取りました。" if confirmed else "候補は見つかりました。"
            return self._pack("not_connected", lead + "接続先が無いため実行していません。", False, action=result.action, provider=provider, recovery=True)
        # Provider-error descriptions are fixed Japanese messages. Never
        # include arbitrary remote bodies, tokens or exception strings.
        notices={
            "tumblr_auth_expired":"Tumblrの認証が失効した可能性があります。再連携してください。",
            "tumblr_permission_denied":"Tumblrから権限不足またはアクセス拒否が返されました。操作を停止しました。",
            "tumblr_rate_limited":"Tumblr側の制限を検知したため停止しました。自動再試行はしません。",
            "oauth_not_connected":"Tumblrアカウントの認証情報がありません。連携してください。",
            "oauth_refresh_unavailable":"認証の更新に必要な情報がありません。再連携してください。",
            "oauth_token_permissions":"Tumblrの認証情報の保存権限が不適切です。安全のため停止しました。",
            "tumblr_unavailable":"Tumblrへの接続に失敗しました。取得済みデータは変更しません。",
            "tumblr_budget_cooldown":"Tumblr APIの利用間隔制限中です。取得はまだ行っていません。",
            "tumblr_budget_exhausted":"Tumblr APIの利用枠に達しました。取得はまだ行っていません。",
            "tumblr_budget_unavailable":"Tumblr API利用枠台帳を確認できません。",
            "tumblr_budget_directory_unsafe":"Tumblr API利用枠台帳の保存先を確認できません。",
            "tumblr_budget_file_unsafe":"Tumblr API利用枠台帳の保存権限を確認できません。",
            "tumblr_budget_symlink":"Tumblr API利用枠台帳の保存先が不正です。",
            "discovery_blog_not_selected":"保存済みの巡回対象を確認できません。",
            "discovery_blog_identity_unverified":"Tumblr側のブログ識別情報が一致しません。巡回位置は変更していません。",
            "discovery_blog_post_mismatch":"対象ブログと取得した投稿が一致しません。巡回位置は変更していません。",
            "discovery_page_post_unverified":"投稿の識別情報を確認できません。巡回位置は変更していません。",
            "discovery_page_blog_unverified":"取得したブログ情報を確認できません。",
            "discovery_response_unverified":"Tumblrからの巡回答を確認できません。",
            "discovery_page_incomplete":"巡回ページが不完全です。巡回位置は変更していません。",
            "discovery_page_timestamp_invalid":"巡回ページの日時を確認できません。",
            "discovery_pagination_boundary_ambiguous":"同じ日時の投稿がページ境界にあります。未取得投稿を飛ばさないため停止しました。",
            "discovery_pagination_not_advancing":"巡回ページが進んでいません。",
            "tumblr_post_unavailable":"Tumblrの対象が見つかりません。",
            "tumblr_response_too_large":"Tumblrの応答が取得上限を超えました。",
            "tumblr_response_invalid":"Tumblrの応答形式を確認できません。",
            "tumblr_http_status":"Tumblrの応答ステータスを確認できません。",
            "tumblr_publish_draft_changed":"確認後に下書き本文が変わりました。公開せず、再確認を要求します。",
            "tumblr_publish_reconcile_required":"前回の投稿結果が不確定です。二重投稿防止のため再送せず、投稿状況の照合が必要です。",
            "tumblr_publish_uncertain":"投稿結果を確認できません。二重投稿防止のため自動再送しません。",
            "tumblr_publish_readback_unverified":"Tumblrの投稿読戻しが一致しません。実行済みと扱いません。",
            "tumblr_publish_rejected":"Tumblrが投稿を拒否しました。公開完了していません。",
            "tumblr_write_consent_required":"Tumblr投稿の権限が未承諾です。Tumblr連携から投稿権限を承諾してください。投稿していません。",
            "tumblr_post_approval_stale":"投稿内容または承認対象が変更されています。再確認が必要です。",
            "tumblr_post_external_changed":"Tumblr側の現在の本文と記録が一致しません。上書き・削除は行いません。",
            "tumblr_post_reconcile_required":"前回操作の結果が不確定です。二重操作を防ぐため再送しません。",
            "tumblr_post_reconcile_missing":"照合する未完了の操作はありません。新たな投稿は実行していません。",
            "tumblr_post_readback_unverified":"Tumblr側で編集・削除結果を確認できず、完了扱いにしません。",
            "tumblr_mutation_uncertain":"変更結果を確認できません。二重操作を防ぐため自動再送しません。",
            "tumblr_mutation_rejected":"Tumblrが変更操作を拒否しました。完了していません。",

            "engagement_target_missing":"保存済みの対象を確認できないため、Tumblrには送信していません。",
            "engagement_target_invalid":"選択された対象の形式が正しくありません。操作していません。",
            "engagement_provider_refused":"Tumblr公式APIが操作を拒否しました。反映済みとは扱いません。",
            "engagement_post_uncertain":"Tumblrへの操作結果が不明です。二重操作防止のため自動再送しません。",
            "engagement_readback_unverified":"Tumblr側の反映を読み戻せませんでした。再送せず、再照合が必要です。",
            "engagement_reconcile_required":"以前の操作結果が不明です。二重操作防止のため再実行しません。",
        }
        code=result.detail.get("error_code") if isinstance(result.detail,dict) else None
        message=notices.get(code,"操作は完了していません。実行していません。")
        response=self._pack(result.state,message,False,action=result.action,provider=provider,recovery=True)
        if code in notices:
            response["error_code"]=code
        delay=result.detail.get("retry_after_seconds") if isinstance(result.detail,dict) else None
        if code in ("tumblr_budget_cooldown","tumblr_budget_exhausted") and type(delay) is int and 1<=delay<=86400:
            response.update(preflight_retry=True,retry_after_seconds=delay)
        return response

    @staticmethod
    def _result_view(action, detail):
        """Bounded, fixed-order display contract; verified adapter output only."""
        spec = {
            "tumblr.discover": ("検索結果", ("title", "type", "date", "thumbnail_url", "url")),
            "tumblr.list_posts": ("投稿一覧", ("title", "type", "date", "thumbnail_url", "url")),
            "analytics.get_summary": ("集計結果", ("label", "value", "period", "url")),
            "telegram.check_membership": ("参加状況", ("name", "status", "date", "url")),
            "tumblr.publish_draft": ("投稿結果", ("title", "status", "date", "url")),
            "tumblr.edit_post": ("編集結果", ("title", "status", "date", "url")),
            "tumblr.delete_post": ("削除結果", ("title", "status", "date", "url")),
            "tumblr.reconcile_post": ("投稿変更の照合結果", ("title", "status", "date", "url")),
            "engagement.like": ("スキ確認結果", ("name", "status", "date", "url")),
            "engagement.reblog": ("リブログ確認結果", ("name", "status", "date", "url")),
            "engagement.follow": ("フォロー確認結果", ("name", "status", "date", "url")),
            "telegram.publish_announcement": ("告知結果", ("title", "status", "date", "url")),
        }
        title, columns = spec.get(action, ("実行結果", ("name", "status", "date", "url")))
        rows = detail.get("rows", detail.get("items", []))
        if not isinstance(rows, list):
            rows = []
        safe_rows = []
        for row in rows[:100]:
            if not isinstance(row, dict):
                continue
            clean = {}
            for key in columns:
                value = row.get(key)
                if value is None or isinstance(value, bool):
                    clean[key] = ""
                elif isinstance(value, (str, int, float)):
                    clean[key] = str(value)[:500]
                else:
                    clean[key] = ""
            if action == "tumblr.discover":
                blog = row.get("blog")
                candidate = row.get("candidate_id")
                if isinstance(blog, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", blog):
                    clean["blog"] = blog
                if isinstance(candidate, str) and len(candidate) <= 100:
                    clean["candidate_id"] = candidate
            safe_rows.append(clean)
        result = {"kind": "records", "title": title, "action": action,
                  "status": "connected", "columns": list(columns), "rows": safe_rows,
                  "total": len(rows), "truncated": len(rows) > 100}
        if action=="tumblr.list_posts":
            offset=detail.get("page_offset")
            page_size=detail.get("page_size")
            verified_total=detail.get("total")
            if (type(offset) is int and offset>=0 and offset%20==0
                    and type(page_size) is int and 0<=page_size<=20):
                result["page_offset"]=offset
                result["page_size"]=page_size
                if type(verified_total) is int and verified_total>=0:
                    result["total"]=verified_total
                    result["total_verified"]=True
                else:
                    result["total"]=None
                    result["total_verified"]=False
                result["truncated"]=False
                for key in ("next_target","prev_target"):
                    value=detail.get(key)
                    if isinstance(value,str) and re.fullmatch(r"posts:(0|[1-9][0-9]{0,13})",value):
                        result[key]=value
                owner=detail.get("owner_blog")
                if isinstance(owner,str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}",owner):
                    result["owner_blog"]=owner
        if action == "tumblr.discover":
            stored_total=detail.get("stored_total")
            stored_offset=detail.get("stored_offset")
            if (type(stored_total) is int and stored_total>=0
                    and type(stored_offset) is int and stored_offset>=0):
                result["stored_total"]=stored_total
                result["stored_offset"]=stored_offset
                # Existing bounded view is a page, not the whole data set.
                result["total"]=stored_total
                result["truncated"]=False
            for key in ("stored_next_target","stored_prev_target"):
                link=detail.get(key)
                if isinstance(link,str) and len(link)<=150 and link.startswith("saved:"):
                    result[key]=link
            target = detail.get("next_target")
            if isinstance(target,str) and 0 < len(target) <= 100:
                result["next_target"] = target
                result["complete"] = detail.get("complete") is True
                result["from_cache"] = detail.get("from_cache") is True
            candidates=detail.get("related_tags")
            if (detail.get("related_basis")=="observed_cooccurring_tags"
                    and isinstance(candidates,list)):
                related=[]
                for candidate in candidates:
                    if not isinstance(candidate,dict):
                        continue
                    tag=candidate.get("tag")
                    count=candidate.get("count")
                    if (isinstance(tag,str) and 0<len(tag)<=64
                            and not any(char in tag for char in "/?#&=<>")
                            and isinstance(count,int) and not isinstance(count,bool)
                            and count>0):
                        related.append({"tag":tag,"count":count,"target":"tag:"+tag})
                result["related_tags"]=related
                result["related_basis"]="observed_cooccurring_tags"
        return result

    def _failure_text(self, code):
        if code in ("ai_disabled", "quota_unavailable"):
            return "AIの本番利用は無効です。無料枠の保護設定を確認してください。外部へ送信していません。"
        if code in ("quota_exhausted", "quota_cooldown"):
            return "無料枠保護のため、追加のAI呼出を停止しました。外部へ送信していません。"
        if code == "invalid_response":
            return "AIの応答形式を安全に解釈できませんでした。実行していません。"
        if code == "free_backup_available":
            return "主担当AIとの通信またはサービスに障害があります。操作は実行していません。次の依頼では無料OpenRouterを使用できます。"
        if code in ("network_unavailable", "provider_unavailable"):
            return "AI Providerへの通信またはサービスに障害があります。実行していません。"
        if code == "rate_limited":
            return "AI Providerの回数制限です。実行していません。"
        if code == "model_forbidden":
            return "指定したモデルは停止済みか、このキーでは許可されていません。実行していません。"
        if code == "provider_auth_failed":
            return "AI APIの認証に失敗しました。登録キーの有効性を確認してください。実行していません。"
        if code == "provider_access_denied":
            return "AI APIの利用権限が拒否されました。無料枠・キー権限を確認してください。実行していません。"
        if code == "free_tier_exhausted":
            return "無料枠を超えたため停止しました。有料への自動切替はしていません。実行していません。"
        if code == "paid_model_forbidden":
            return "有料モデルは使っていません。実行していません。"
        return "AI Providerに届きませんでした。実行していません。"

    def _pack(self, state, text, executed, recovery=False, request_id=None, action=None, provider="none"):
        return {
            "state": state,
            "text": text,
            "executed": executed,
            "recovery": recovery or state in ("confirmation_required",),
            "request_id": request_id,
            "action": action,
            "provider": provider,
        }

