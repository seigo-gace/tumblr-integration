#!/usr/bin/env python3
"""One bounded live call per selected provider. Prints status codes only."""
import os
import json
import re
import stat
import sys
import time

from tumblrkit.assistant import (ProviderError, providers_from_env, GEMINI_MODEL,
                                 GROQ_MODEL, GEMINI_MODEL_URL, GROQ_MODEL_URL)

PROMPT = (
    '{"action":"","target":"","reply":"ok","question":""}'
    " というJSONオブジェクトだけを返してください。"
)
SAFE_CODES = {
    "rate_limited",
    "free_tier_exhausted",
    "model_forbidden",
    "provider_auth_failed",
    "provider_access_denied",
    "failed",
    "invalid_response",
    "network_unavailable",
    "ai_disabled",
    "quota_exhausted",
    "quota_cooldown",
    "quota_unavailable",
    "paid_model_forbidden",
}
LAST_STATUS = {"value": None, "detail": ""}
_DETAIL = re.compile(r"[A-Za-z0-9_.-]{1,80}")


def run(env, transport=None, sleep=time.sleep):
    mode = env.get("TUMBLR_AI_ROUTING_MODE", "free_router")
    selected = _StatusTransport(transport) if transport is not None else None
    try:
        providers = providers_from_env(env, selected)
    except ProviderError as exc:
        code = exc.code if exc.code in SAFE_CODES else "failed"
        print(f"PROBE=FAIL reason={code}")
        return 2
    names = [item.name for item in providers]
    print(f"ROUTING={mode}")
    print("PROVIDERS=" + ",".join(names))
    only = env.get("TUMBLR_AI_PROBE_ONLY", "").strip()
    if mode == "free_router":
        targets = providers
        if names != ["openrouter"]:
            print("PROBE=FAIL reason=free_router_provider_mismatch")
            return 2
    elif mode == "legacy_split":
        targets = [item for item in providers if item.name in ("gemini", "groq")]
        if not only and [item.name for item in targets] != ["gemini", "groq"]:
            print("PROBE=FAIL reason=legacy_provider_mismatch")
            return 2
    else:
        print("PROBE=FAIL reason=invalid_routing_mode")
        return 2
    if only:
        targets = [item for item in targets if item.name == only]
        if [item.name for item in targets] != [only]:
            print("PROBE=FAIL reason=probe_provider_mismatch")
            return 2
    if env.get("TUMBLR_AI_LIVE_ENABLED") != "1":
        print("PROBE=FAIL reason=ai_disabled")
        return 2
    path = env.get("TUMBLR_AI_QUOTA_DB", "").strip()
    if not path or not _private_quota(path):
        print("PROBE=FAIL reason=quota_unavailable")
        return 2
    ok = True
    for index, provider in enumerate(targets):
        if index:
            sleep(61)
        LAST_STATUS["value"] = None
        LAST_STATUS["detail"] = ""
        try:
            plan = provider.complete(PROMPT)
        except ProviderError as exc:
            code = exc.code if exc.code in SAFE_CODES else "failed"
            print(f"CALL provider={provider.name} result={code}{_http()}{_detail()}")
            ok = False
            continue
        except Exception:
            print(f"CALL provider={provider.name} result=error")
            ok = False
            continue
        if isinstance(plan, dict):
            print(f"CALL provider={provider.name} result=ok")
        else:
            print(f"CALL provider={provider.name} result=invalid_response{_http()}")
            ok = False
    print("PROBE=" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def _private_quota(path):
    # Explicit probe setup only. Match the production quota file boundary:
    # no symlink, no permission repair of existing files, no shared directory.
    from pathlib import Path
    candidate = Path(path)
    try:
        if not candidate.is_absolute() or candidate.parent.is_symlink():
            return False
        directory = candidate.parent.stat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o077):
            return False
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        info = candidate.lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600)
    except OSError:
        return False


class _StatusTransport:
    def __init__(self, inner):
        self.inner = inner

    def post(self, url, headers, body):
        status, payload = self.inner.post(url, headers, body)
        LAST_STATUS["value"] = status
        LAST_STATUS["detail"] = _safe_detail(payload)
        return status, payload


def _http():
    status = LAST_STATUS["value"]
    if isinstance(status, int) and 100 <= status <= 599:
        return f" http={status}"
    return ""


def _safe_detail(payload):
    if not isinstance(payload, dict) or not payload:
        return "empty"
    error = payload.get("error")
    if error == "quota":
        return "quota"
    if not isinstance(error, dict):
        return "unclassified"
    parts = []
    for key in ("status", "type", "code"):
        value = error.get(key)
        if isinstance(value, str) and _DETAIL.fullmatch(value):
            parts.append(value)
    return ",".join(parts) or "unclassified"


def _detail():
    detail = LAST_STATUS["detail"]
    if detail and _DETAIL.fullmatch(detail.replace(",", "")):
        return " detail=" + detail
    return ""


def metadata_get(url, headers):
    """Fixed-origin, read-only model information; no inference or quota reset."""
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, HTTPRedirectHandler, build_opener
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):
            return None
    if url not in (GEMINI_MODEL_URL, GROQ_MODEL_URL):
        raise ValueError("metadata_origin_invalid")
    request = Request(url, headers={"Accept": "application/json", **headers}, method="GET")
    try:
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                return response.status, {}
            return response.status, json.loads(raw.decode("utf-8"))
    except HTTPError as exc:
        return exc.code, {}
    except (URLError, OSError, ValueError):
        return 0, {}


def metadata_run(env, get=metadata_get):
    """Use registered project credentials only on their own official API.
    Never display keys, provider body, arbitrary errors or account identifiers.
    Model metadata is not generation entitlement or proof of free billing.
    """
    selected = (
        ("gemini", GEMINI_MODEL, GEMINI_MODEL_URL, "TUMBLR_GEMINI_API_KEY"),
        ("groq", GROQ_MODEL, GROQ_MODEL_URL, "TUMBLR_GROQ_API_KEY"),
    )
    ok = True
    for name, model, url, key_name in selected:
        key = env.get(key_name)
        if not key:
            print("METADATA provider=" + name + " result=KEY_NOT_SUPPLIED")
            ok = False
            continue
        headers = {"x-goog-api-key": key} if name == "gemini" else {"Authorization": "Bearer " + key}
        try:
            status, data = get(url, headers)
            data = data if isinstance(data, dict) else {}
            if status == 200:
                match = (data.get("name") == "models/" + model and
                         isinstance(data.get("supportedGenerationMethods"), list) and
                         "generateContent" in data["supportedGenerationMethods"]) if name == "gemini" else (
                         data.get("id") == model and data.get("active", True) is True)
                result = "MODEL_AVAILABLE" if match else "MODEL_METADATA_MISMATCH"
            else:
                result = {401: "AUTH_FAILED", 403: "ACCESS_DENIED", 404: "MODEL_NOT_FOUND",
                          429: "RATE_LIMITED"}.get(status, "REQUEST_FAILED")
        except Exception:
            status, result = 0, "REQUEST_FAILED"
        status = status if type(status) is int and 100 <= status <= 599 else 0
        print(f"METADATA provider={name} model={model} http={status} result={result}")
        ok = ok and result == "MODEL_AVAILABLE"
    print("GENERATION_CALLS=ZERO")
    print("MODEL_METADATA=" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main():
    if sys.argv[1:] == ["--metadata"]:
        return metadata_run(os.environ)
    if sys.argv[1:]:
        return 2
    import tumblrkit.assistant as assistant_mod
    from tumblrkit.assistant import UrllibTransport

    class RecordingTransport(UrllibTransport):
        def post(self, url, headers, body):
            status, payload = super().post(url, headers, body)
            LAST_STATUS["value"] = status
            LAST_STATUS["detail"] = _safe_detail(payload)
            return status, payload

    assistant_mod.UrllibTransport = RecordingTransport
    return run(os.environ)


if __name__ == "__main__":
    sys.exit(main())
