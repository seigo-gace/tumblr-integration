"""Deploy *only* the existing Tumblr operation app with a private owner token file.

No credential reads from /proc, no token logging, no Cloudflare/Telegram changes,
no AI provider requests. This is a direct Gserver owner operation, not CI.
"""
import argparse
import base64
import http.client
import json
import os
import re
from pathlib import Path
import signal
import secrets
import socket
import stat
import tempfile
import subprocess
import sys
import time
from urllib.parse import urlencode

# Invoked as python scripts/tumblr_release.py: include repository root for imports.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TARGET_BRANCH = "feat/initial-modular-core"
PRODUCTION_PORT = 8081
STAGING_PORT = 8082
AI_PROVIDER_KEYS = ("TUMBLR_OPENROUTER_API_KEY", "TUMBLR_GROQ_API_KEY",
                    "TUMBLR_GEMINI_API_KEY")
AI_OWNER_FILENAME = "ai-runtime.json"


class ReleaseError(Exception):
    pass


def source_token(token_file):
    path = Path(token_file).expanduser()
    if not path.is_file() or path.is_symlink():
        raise ReleaseError("OWNER_TOKEN_FILE_MISSING")
    if path.stat().st_mode & 0o077:
        raise ReleaseError("OWNER_TOKEN_FILE_PERMISSIONS")
    value = path.read_text(encoding="utf-8").strip()
    from tumblrkit.appserve import require_token
    require_token(value)
    return value


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    if result.returncode:
        raise ReleaseError("SOURCE_GIT_FAILED")
    return result.stdout.strip()


def request(port, path, token=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    headers = {"Authorization": "Bearer " + token} if token else {}
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        return response.status, response.read(65536)
    finally:
        conn.close()


def verify(port, sha, token):
    status, body = request(port, "/healthz")
    if status != 200 or json.loads(body).get("commit") != sha:
        raise ReleaseError("REVISION_NOT_LIVE")
    status, body = request(port, "/")
    if status != 401 or b'action="/session"' not in body or b'id="chat-form"' in body:
        raise ReleaseError("LOGIN_PAGE_NOT_LIVE")
    status, body = request(port, "/", token)
    if status != 200 or b'id="chat-form"' not in body:
        raise ReleaseError("AUTHORIZED_UI_NOT_LIVE")
    status, body = request(port, "/drafts", token)
    if status != 200 or "drafts" not in json.loads(body):
        raise ReleaseError("DRAFT_STORE_UNAVAILABLE")
    verify_browser_session(port, token)
    verify_attachments(port, token)


def verify_isolated_stage(port, token):
    status, body = request(port, "/discovery/candidates", token)
    data = json.loads(body) if status == 200 else {}
    if status != 200 or data.get("posts") != [] or data.get("total") != 0:
        raise ReleaseError("STAGING_DISCOVERY_NOT_ISOLATED")
    status, body = request(port, "/oauth/status", token)
    if status != 200 or json.loads(body).get("connected") is not False:
        raise ReleaseError("STAGING_OAUTH_NOT_ISOLATED")


def verify_browser_session(port, token):
    """Exercise the actual owner form flow, without printing the key or cookie."""
    login_status, login_body = request(port, "/login")
    if login_status != 200:
        raise ReleaseError("OWNER_LOGIN_FORM_NOT_LIVE")
    nonce = re.search(rb'name="csrf" value="([A-Za-z0-9_-]+)"', login_body)
    if not nonce:
        raise ReleaseError("OWNER_LOGIN_CSRF_NOT_LIVE")
    body = urlencode({"token": token, "csrf": nonce.group(1).decode("ascii")}).encode("utf-8")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        connection.request(
            "POST", "/session", body=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "text/html",
                # Deliberately test a rewritten proxy Origin.  The one-time
                # form nonce, not a spoofable forwarded Host, must permit it.
                "Origin": "https://reverse-proxy-origin.invalid",
                "Host": "127.0.0.1:" + str(port),
                "Sec-Fetch-Site": "cross-site",
            },
        )
        response = connection.getresponse()
        status = response.status
        cookie = response.getheader("Set-Cookie", "")
        location = response.getheader("Location", "")
        response.read(65536)
    finally:
        connection.close()
    if status != 303 or location != "/" or not cookie.startswith("tg_tumblr_session="):
        raise ReleaseError("OWNER_FORM_SESSION_REJECTED")
    cookie_header = cookie.split(";", 1)[0]
    for path, marker in (("/", b'id="chat-form"'),
                         ("/app.js", b"/assistant"),
                         ("/styles.css", b".draft-")):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
        try:
            conn.request("GET", path, headers={"Cookie": cookie_header})
            response = conn.getresponse()
            page_status = response.status
            data = response.read(65536)
        finally:
            conn.close()
        if page_status != 200 or marker not in data:
            raise ReleaseError("OWNER_FORM_STATIC_LAYOUT_REJECTED")


def verify_attachments(port, token):
    """Exercise upload, private view, chat reference and cleanup on both ports."""
    photo = bytes.fromhex("89504e470d0a1a0a") + b"tiny-staging-probe"
    payload = json.dumps({
        "name": "upload-test.png",
        "data": base64.b64encode(photo).decode("ascii"),
    }).encode("utf-8")
    def call(method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
        headers = {"Authorization": "Bearer " + token}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            return response.status, response.read(1024 * 1024)
        finally:
            conn.close()
    status, body = call("POST", "/attachments", payload)
    if status != 201:
        raise ReleaseError("ATTACHMENT_UPLOAD_FAILED")
    record = json.loads(body)
    ident = record.get("id", "")
    try:
        status, data = call("GET", "/attachments/" + ident)
        if status != 200 or data != photo:
            raise ReleaseError("ATTACHMENT_READBACK_FAILED")
        post_body = json.dumps({"message": "添付の確認", "attachments": [ident]}).encode("utf-8")
        status, response = call("POST", "/assistant", post_body)
        if status != 200 or json.loads(response).get("state") != "attachments_received":
            raise ReleaseError("ATTACHMENT_CHAT_REFERENCE_FAILED")
    finally:
        status, body = call("DELETE", "/attachments/" + ident)
        if status != 200 or not json.loads(body).get("deleted"):
            raise ReleaseError("ATTACHMENT_CLEANUP_FAILED")


def wait_port(port, opened, seconds=12):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        conn = socket.socket()
        conn.settimeout(.5)
        ok = conn.connect_ex(("127.0.0.1", port)) == 0
        conn.close()
        if ok == opened:
            return True
        time.sleep(.3)
    return False


def ai_owner_path():
    return Path.home() / ".config" / "tgtumbler" / "tumblr-operation-app" / AI_OWNER_FILENAME


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReleaseError("AI_OWNER_CONFIG_INVALID")
        result[key] = value
    return result


def owner_ai_settings(root, config):
    """Convert an explicitly supplied, project-private config into env settings.

    No automatic provider discovery, credential retrieval, quota creation or
    fallback to another project's credentials.
    """
    if (not isinstance(config, dict)
            or set(config) != {"live_enabled", "routing_mode", "openrouter_model", "provider_keys"}
            or type(config["live_enabled"]) is not bool
            or config["routing_mode"] not in ("free_router", "legacy_split")
            or not isinstance(config["openrouter_model"], str)
            or not isinstance(config["provider_keys"], dict)
            or not set(config["provider_keys"]) <= set(AI_PROVIDER_KEYS)):
        raise ReleaseError("AI_OWNER_CONFIG_INVALID")
    keys = config["provider_keys"]
    if any(not isinstance(value, str) or not 1 <= len(value) <= 4096
           or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)
           for value in keys.values()):
        raise ReleaseError("AI_OWNER_CONFIG_INVALID")
    return {
        **keys,
        "TUMBLR_AI_LIVE_ENABLED": "1" if config["live_enabled"] else "0",
        "TUMBLR_AI_ROUTING_MODE": config["routing_mode"],
        "TUMBLR_OPENROUTER_MODEL": config["openrouter_model"],
        "TUMBLR_AI_QUOTA_DB": str(root.resolve() / "dist" / "data" / "ai-quota.sqlite3"),
    }


def owner_runtime_env(root, environ=None, path=None):
    """Load only the existing app owner's private config, if provisioned.

    Keep legacy environment injection compatible when no file exists.
    Fail closed on conflicting settings rather than silently switching keys,
    modes or quota ledgers. Values never enter commands, logs or staging.
    """
    env = dict(os.environ if environ is None else environ)
    path = ai_owner_path() if path is None else Path(path)
    try:
        path.lstat()
    except FileNotFoundError:
        return env
    folder = path.parent
    try:
        folder_info = folder.lstat()
        if (not stat.S_ISDIR(folder_info.st_mode)
                or folder_info.st_uid != os.getuid() or folder_info.st_mode & 0o077):
            raise ReleaseError("AI_OWNER_FOLDER_UNSAFE")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or not 1 <= info.st_size <= 16384):
                raise ReleaseError("AI_OWNER_CONFIG_UNSAFE")
            raw = stream.read(16385)
        if len(raw) > 16384:
            raise ReleaseError("AI_OWNER_CONFIG_INVALID")
        config = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json)
    except (OSError, UnicodeError, ValueError):
        raise ReleaseError("AI_OWNER_CONFIG_UNREADABLE") from None
    supplied = owner_ai_settings(root, config)
    for key, value in supplied.items():
        if key in env and env[key] != value:
            raise ReleaseError("AI_OWNER_ENV_CONFLICT")
    env.update(supplied)
    return env


def validated_live_ai(root, environ=None):
    """Opt-in only with existing owner-private keys and persistent quota DB.

    Never read or log provider values. An absent opt-in preserves old behavior.
    """
    env = os.environ if environ is None else environ
    if env.get("TUMBLR_AI_LIVE_ENABLED") != "1":
        return False
    from tumblrkit.assistant import ai_runtime_status
    status = ai_runtime_status(env)
    if status["configuration_error"]:
        raise ReleaseError("AI_PROVIDER_ROUTING_INVALID")
    if not status["configured"]:
        raise ReleaseError("AI_PROVIDER_KEY_NOT_CONFIGURED")
    if (status["routing_mode"] == "legacy_split"
            and set(status["providers"]) != {"gemini", "groq", "openrouter"}):
        raise ReleaseError("AI_SPLIT_REQUIRES_ALL_THREE_PROVIDERS")
    raw = env.get("TUMBLR_AI_QUOTA_DB", "")
    if not raw or not os.path.isabs(raw):
        raise ReleaseError("AI_QUOTA_PERSISTENT_PATH_REQUIRED")
    path = Path(raw)
    permanent = root / "dist" / "data"
    if (not permanent.is_dir() or permanent.is_symlink()
            or permanent.stat().st_uid != os.getuid()
            or permanent.stat().st_mode & 0o077
            or path.is_symlink() or not path.is_file()
            or path.resolve().parent != permanent.resolve()
            or path.stat().st_uid != os.getuid()
            or not stat.S_ISREG(path.stat().st_mode)
            or path.stat().st_mode & 0o077):
        raise ReleaseError("AI_QUOTA_PRIVATE_FILE_REQUIRED")
    return True


def start(port, release, token, root, live_ai=False, isolated_home=None, production_env=None):
    if port == STAGING_PORT and isolated_home is None:
        raise ReleaseError("STAGING_ISOLATION_REQUIRED")
    if isolated_home is not None and (live_ai or production_env is not None):
        raise ReleaseError("STAGING_AI_FORBIDDEN")
    logdir = (root / "dist" / "private-logs" if isolated_home is None
              else Path(isolated_home) / "private-logs")
    logdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    logfile = logdir / ("tumblr-" + str(port) + ".log")
    fd = os.open(logfile, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    if isolated_home is None:
        env = dict(os.environ if production_env is None else production_env)
    else:
        # Stage must not inherit production OAuth, Telegram, AI or other
        # application configuration; its HOME and private stores are disposable.
        env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
               if key in os.environ}
        home = Path(isolated_home).resolve(strict=True)
        (home / ".config" / "tgtumbler" / "tumblr-oauth").mkdir(parents=True, mode=0o700)
        env["HOME"] = str(home)
    env["TUMBLR_APP_ACCESS_TOKEN"] = token
    env["TUMBLR_AI_LIVE_ENABLED"] = "1" if live_ai else "0"
    with os.fdopen(fd, "ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-B", "-m", "tumblrkit.appserve", "serve",
             "--bind", "127.0.0.1", "--port", str(port), "--release", str(release)],
            cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True, close_fds=True)
    return process


def _production_process_args(args):
    """Identify only the owned production port; leave unknown ports guarded.

    Staging (8082) can exist after a previous failed staging cleanup and must
    not make the production process appear non-unique. A missing or malformed
    port is conservatively counted as a possible production process.
    """
    for index, argument in enumerate(args):
        if argument == "--port":
            if index + 1 >= len(args):
                return True
            value = args[index + 1]
            return not (value.isdecimal() and int(value) != PRODUCTION_PORT)
        if argument.startswith("--port="):
            value = argument[7:]
            return not (value.isdecimal() and int(value) != PRODUCTION_PORT)
    return True


def find_old(root, allow_stopped=False):
    matches = []
    for item in Path("/proc").iterdir():
        if not item.name.isdigit():
            continue
        try:
            args = [s.decode("utf-8", "replace") for s in
                    (item / "cmdline").read_bytes().split(b"\0") if s]
            if "tumblrkit.appserve" not in args or "serve" not in args:
                continue
            if (item / "cwd").resolve() != root.resolve():
                continue
            if not _production_process_args(args):
                continue
            matches.append(int(item.name))
        except (OSError, PermissionError, ValueError):
            continue
    if not matches and allow_stopped:
        # Recovery is explicit: never displace an unknown process or listener.
        if wait_port(PRODUCTION_PORT, True, 1):
            raise ReleaseError("UNKNOWN_PRODUCTION_LISTENER")
        return None
    if len(matches) != 1:
        raise ReleaseError("OWNER_PROCESS_NOT_UNIQUE")
    return matches[0]


def source_ref(branch):
    # The deployed checkout remains the owned TARGET_BRANCH. Only the verified
    # remote source may differ; never accept arbitrary git arguments.
    if not isinstance(branch,str) or not re.fullmatch(r"(?:main|feat/[A-Za-z0-9][A-Za-z0-9._/-]{0,127})",branch):
        raise ReleaseError("SOURCE_BRANCH_INVALID")
    git("check-ref-format","refs/heads/"+branch)
    return "refs/heads/"+branch


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--target-sha", required=True)
    parser.add_argument("--source-branch", default=TARGET_BRANCH)
    parser.add_argument("--recover-stopped", action="store_true",
                        help="Explicitly restore the existing stopped app only when no process or listener exists")
    args = parser.parse_args()
    root = Path.cwd()
    from tumblrkit.appserve import build_release
    token = source_token(args.token_file)
    if git("branch", "--show-current") != TARGET_BRANCH:
        raise ReleaseError("UNEXPECTED_BRANCH")
    if git("status", "--porcelain"):
        raise ReleaseError("DIRTY_CHECKOUT")
    # Update the pinned, clean checkout before checking owner processes.
    # Otherwise a bug fixed in this script cannot be deployed: the stale
    # preflight exits before it can fast-forward to its own correction.
    git("fetch", "--no-tags", "origin", source_ref(args.source_branch))
    if git("rev-parse", "FETCH_HEAD") != args.target_sha:
        raise ReleaseError("SOURCE_SHA_CHANGED")
    git("merge", "--ff-only", "FETCH_HEAD")
    if git("rev-parse", "HEAD") != args.target_sha:
        raise ReleaseError("SOURCE_SHA_MISMATCH")
    old_pid = find_old(root, allow_stopped=args.recover_stopped)
    stage_root = root / "dist-staging"
    stage_release = build_release(root / "app", stage_root, args.target_sha)
    release = root / "dist" / "current"
    if old_pid is not None and not wait_port(PRODUCTION_PORT, True, 1):
        raise ReleaseError("EXISTING_PRODUCTION_NOT_RUNNING")
    if old_pid is None and wait_port(PRODUCTION_PORT, True, 1):
        raise ReleaseError("UNKNOWN_PRODUCTION_LISTENER")
    if wait_port(STAGING_PORT, True, 1):
        raise ReleaseError("STAGING_PORT_IN_USE")
    # Fail before touching the old live process if the owner explicitly
    # requested live AI without approved private configuration.
    production_env = owner_runtime_env(root)
    ai_live = validated_live_ai(root, production_env)
    # A routine release must not silently turn off a previously active AI.
    # An explicit owner disable remains possible through the existing setting.
    if old_pid is not None and not ai_live and production_env.get("TUMBLR_AI_LIVE_ENABLED") != "0":
        status, data = request(PRODUCTION_PORT, "/ai/status", token)
        if status == 200 and json.loads(data).get("live_enabled") is True:
            raise ReleaseError("EXISTING_AI_CONFIGURATION_NOT_SUPPLIED")
    with tempfile.TemporaryDirectory(prefix="probe-home-", dir=stage_root) as isolated_home:
        stage_token = secrets.token_urlsafe(32)
        staged = start(STAGING_PORT, stage_release, stage_token, root, live_ai=False,
                       isolated_home=isolated_home)
        try:
            if not wait_port(STAGING_PORT, True):
                raise ReleaseError("STAGING_NOT_RUNNING")
            verify(STAGING_PORT, args.target_sha, stage_token)
            verify_isolated_stage(STAGING_PORT, stage_token)
        finally:
            staged.terminate()
            try:
                staged.wait(timeout=5)
            except subprocess.TimeoutExpired:
                staged.kill()
                staged.wait(timeout=5)
    print("TUMBLR_STAGE=PASS", flush=True)
    # Only after the detached staging app passed all checks, touch the live
    # versioned release symlink. The prior release remains rollback-capable.
    build_release(root / "app", root / "dist", args.target_sha)
    if old_pid is not None:
        os.kill(old_pid, signal.SIGTERM)
    if not wait_port(PRODUCTION_PORT, False):
        raise ReleaseError("PRODUCTION_PORT_NOT_RELEASED")
    active = start(PRODUCTION_PORT, release, token, root, live_ai=ai_live,
                   production_env=production_env)
    try:
        if not wait_port(PRODUCTION_PORT, True):
            raise ReleaseError("PRODUCTION_NOT_RUNNING")
        verify(PRODUCTION_PORT, args.target_sha, token)
        if ai_live:
            from tumblrkit.assistant import ai_runtime_status
            expected = ai_runtime_status(production_env)
            status, raw = request(PRODUCTION_PORT, "/ai/status", token)
            actual = json.loads(raw) if status == 200 else {}
            if any(actual.get(key) != expected.get(key) for key in
                   ("live_enabled", "configured", "quota_configured", "routing_mode",
                    "providers", "configuration_error")):
                raise ReleaseError("LIVE_AI_CONFIGURATION_READBACK_FAILED")
    except Exception:
        if active.poll() is None:
            active.terminate()
            try:
                active.wait(timeout=5)
            except subprocess.TimeoutExpired:
                active.kill()
        from tumblrkit.appserve import rollback_release
        try:
            previous_commit = rollback_release(root / "dist")
            if not wait_port(PRODUCTION_PORT, False, 5):
                raise ReleaseError("ROLLBACK_PORT_BUSY")
            restored = start(PRODUCTION_PORT, root / "dist" / "current", token, root,
                             live_ai=ai_live, production_env=production_env)
            if not wait_port(PRODUCTION_PORT, True):
                raise ReleaseError("ROLLBACK_NOT_RUNNING")
            status, data = request(PRODUCTION_PORT, "/healthz")
            if status != 200 or json.loads(data).get("commit") != previous_commit:
                raise ReleaseError("ROLLBACK_HEALTH_FAILED")
            print("TUMBLR_ROLLBACK=PASS", flush=True)
        except Exception:
            print("TUMBLR_ROLLBACK=FAIL", flush=True)
        raise
    print("TUMBLR_RELEASE=PASS", flush=True)
    print("TUMBLR_REVISION=" + args.target_sha, flush=True)
    print("PROVIDER_API_CALLS=ZERO", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (ReleaseError, OSError, ValueError, json.JSONDecodeError) as error:
        print("TUMBLR_RELEASE=FAIL", flush=True)
        print("ERROR_CODE=" + str(error).split("\n", 1)[0][:100], flush=True)
        sys.exit(1)
