"""One-time owner-local interactive setup; never puts the password in GitHub, logs or Chat.

Execution must happen in the owner's interactive WSL shell. The helper is
deliberately not run by Actions, GPT CHAT, a remote public endpoint or CI.
"""
import argparse
import getpass
import hmac
import json
import warnings
import stat
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tumblrkit.appserve import require_token, ServeError
from scripts.tumblr_release import (AI_PROVIDER_KEYS, AI_OWNER_FILENAME, ReleaseError,
                                    owner_ai_settings, owner_runtime_env, validated_live_ai)


class SetupError(Exception):
    pass


def private_password_file():
    folder = Path.home() / ".config" / "tgtumbler" / "tumblr-operation-app"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = folder.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077):
        raise SetupError("PRIVATE_FOLDER_PERMISSIONS")
    return folder / "tumblr-app-access-token"


def setup_token(path):
    if path.exists():
        if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
            raise SetupError("EXISTING_TOKEN_FILE_UNSAFE")
        require_token(path.read_text(encoding="utf-8").strip())
        return "EXISTING"
    value = getpass.getpass("Tumblr操作アプリのログインキー (8文字以上): ")
    require_token(value)
    repeat = getpass.getpass("確認のためもう一度入力: ")
    if not hmac.compare_digest(value.encode("utf-8"), repeat.encode("utf-8")):
        raise SetupError("LOGIN_KEY_CONFIRMATION_MISMATCH")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write(value + "\n")
    return "CREATED_BY_OWNER"


def ask_new_token():
    for attempt in range(3):
        value = getpass.getpass("新しいログインキー (8文字以上・空白不可): ")
        try:
            require_token(value)
        except ServeError:
            print("入力形式エラー：8〜256文字、空白・改行なしで入力してください。", flush=True)
            continue
        repeat = getpass.getpass("確認のためもう一度入力: ")
        if not hmac.compare_digest(value.encode("utf-8"), repeat.encode("utf-8")):
            print("確認用の入力が一致しません。", flush=True)
            continue
        return value
    raise SetupError("LOGIN_KEY_INPUT_RETRY_EXCEEDED")


def reset_token(path, root, target_sha):
    # Keep the old on-disk key until the new server has passed its live checks.
    if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
        raise SetupError("EXISTING_TOKEN_FILE_UNSAFE")
    value = ask_new_token()
    fd, name = tempfile.mkstemp(prefix=".tumblr-login-next-", dir=path.parent)
    pending = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(value + "\n")
        del value
        process = subprocess.run(
            [sys.executable, "-B", str(root / "scripts" / "tumblr_release.py"),
             "--token-file", str(pending), "--target-sha", target_sha],
            cwd=root, check=False)
        if process.returncode:
            raise SetupError("RELEASE_FAILED_OLD_KEY_FILE_PRESERVED")
        os.replace(pending, path)
        print("OWNER_TOKEN=UPDATED", flush=True)
    finally:
        if pending.exists():
            pending.unlink()


def setup_ai_config(path, root):
    """Owner-local provisioning of existing project credentials, never rotation.

    The registered CI values are write-only outside their workflow. Consume an
    already supplied owner environment first; only the interactive owner may
    enter an existing key if the private runtime has not received it.
    """
    info = path.parent.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077):
        raise SetupError("PRIVATE_FOLDER_PERMISSIONS")
    try:
        path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not validated_live_ai(root, owner_runtime_env(root, path=path)):
            raise SetupError("EXISTING_AI_CONFIG_NOT_ENABLED")
        return "EXISTING"
    keys = {name: os.environ[name] for name in AI_PROVIDER_KEYS if os.environ.get(name)}
    if not keys.get("TUMBLR_OPENROUTER_API_KEY"):
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise SetupError("OWNER_AI_LOCAL_INPUT_REQUIRED")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                keys["TUMBLR_OPENROUTER_API_KEY"] = getpass.getpass(
                    "登録済み本番OpenRouter APIキー（入力は非表示）: ").strip()
            except (getpass.GetPassWarning, EOFError):
                raise SetupError("OWNER_AI_LOCAL_INPUT_REQUIRED") from None
    config = {"live_enabled": True, "routing_mode": "free_router",
              "openrouter_model": "openrouter/free", "provider_keys": keys}
    supplied = owner_ai_settings(root, config)
    if any(name in os.environ and os.environ[name] != value
           for name, value in supplied.items()):
        raise SetupError("AI_OWNER_ENV_CONFLICT")
    if not validated_live_ai(root, supplied):
        raise SetupError("AI_CONFIG_INVALID")
    # Reuse the app's existing private owner directory. Create atomically;
    # never overwrite another credential or persist a partial configuration.
    fd, name = tempfile.mkstemp(prefix=".ai-runtime-", dir=path.parent)
    pending = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(config, stream, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(pending, path)
    finally:
        pending.unlink(missing_ok=True)
    return "CREATED_BY_OWNER"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target-sha", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--reset-token", action="store_true")
    mode.add_argument("--activate-ai", action="store_true", help="Owner-local activation using existing project key")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    path = private_password_file()
    if args.reset_token:
        reset_token(path, root, args.target_sha)
    else:
        state = setup_token(path)
        print("OWNER_TOKEN=" + state, flush=True)
        if args.activate_ai:
            ai_state = setup_ai_config(path.parent / AI_OWNER_FILENAME, root)
            print("OWNER_AI_CONFIGURATION=" + ai_state, flush=True)
        process = subprocess.run(
            [sys.executable, "-B", str(root / "scripts" / "tumblr_release.py"),
             "--token-file", str(path), "--target-sha", args.target_sha],
            cwd=root, check=False)
        if process.returncode:
            raise SetupError("RELEASE_FAILED")
    print("TUMBLR_LOGIN_READY=YES", flush=True)
    print("URL=https://tumblr.hentaigay.org/login", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, SetupError, ReleaseError) as error:
        print("OWNER_SETUP=FAIL_" + str(error).split("\n", 1)[0][:80], flush=True)
        sys.exit(1)
