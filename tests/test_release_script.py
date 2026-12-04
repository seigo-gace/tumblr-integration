"""Offline structural checks for the manual bounded release script.

Does not execute deployment, rotate keys, restart services or call providers.
"""
import ast
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "tumblr_release.py"
OWNER_SETUP_SCRIPT = SCRIPT.with_name("tumblr_owner_setup.py")


class ReleaseScriptContract(unittest.TestCase):
    def test_script_compiles_without_running(self):
        compile(SCRIPT.read_text(encoding="utf-8"), str(SCRIPT), "exec")
        compile(OWNER_SETUP_SCRIPT.read_text(encoding="utf-8"), str(OWNER_SETUP_SCRIPT), "exec")

    def test_login_key_minimum_eight_and_direct_script_import(self):
        from tumblrkit.appserve import require_token
        self.assertEqual("abc12345", require_token("abc12345"))
        from tumblrkit.appserve import ServeError
        with self.assertRaises(ServeError):
            require_token("abc1234")
        code = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("sys.path.insert(0, str(Path(__file__).resolve().parents[1]))", code)
        html = (SCRIPT.parents[1] / "tumblrkit" / "appserve.py").read_text(encoding="utf-8")
        self.assertIn('minlength="8"', html)

    def test_owner_key_setup_local_and_private(self):
        text = OWNER_SETUP_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("getpass.getpass(", text)
        self.assertIn("0o600", text)
        self.assertIn("tumblr-app-access-token", text)
        self.assertNotIn("print(value", text)

    def test_only_owned_app_and_local_loopback(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("TUMBLR_APP_ACCESS_TOKEN", text)
        self.assertIn('env["TUMBLR_AI_LIVE_ENABLED"] = "1" if live_ai else "0"', text)
        self.assertIn('staged = start(STAGING_PORT, stage_release, stage_token, root, live_ai=False,', text)
        self.assertIn('isolated_home=isolated_home)', text)
        self.assertIn('active = start(PRODUCTION_PORT, release, token, root, live_ai=ai_live,', text)
        self.assertIn('production_env=production_env)', text)
        self.assertIn('"127.0.0.1"', text)
        self.assertIn('TARGET_BRANCH = "feat/initial-modular-core"', text)
        self.assertIn('SOURCE_SHA_CHANGED', text)
        self.assertIn('OWNER_TOKEN_FILE_MISSING', text)
        self.assertNotIn("/proc/self/environ", text)
        self.assertNotIn("print(token", text)
        self.assertNotIn("generativelanguage.googleapis.com", text)

    def test_ai_live_opt_in_requires_existing_private_persistent_quota(self):
        import importlib.util
        import os
        import tempfile
        from pathlib import Path
        spec=importlib.util.spec_from_file_location("private_tumblr_release_contract",SCRIPT)
        release=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            private=root/"dist"/"data"
            private.mkdir(parents=True,mode=0o700)
            os.chmod(private,0o700)
            quota=private/"ai-quota.sqlite3"
            quota.write_bytes(b"")
            os.chmod(quota,0o600)
            opt={"TUMBLR_AI_LIVE_ENABLED":"1","TUMBLR_OPENROUTER_API_KEY":"not-real-key",
                 "TUMBLR_AI_QUOTA_DB":str(quota)}
            self.assertFalse(release.validated_live_ai(root,{}))
            self.assertTrue(release.validated_live_ai(root,opt))
            gemini_only = {k:v for k,v in opt.items() if k!="TUMBLR_OPENROUTER_API_KEY"}
            gemini_only["TUMBLR_GEMINI_API_KEY"] = "not-real-key"
            with self.assertRaisesRegex(release.ReleaseError,"AI_PROVIDER_KEY_NOT_CONFIGURED"):
                release.validated_live_ai(root,gemini_only)
            with self.assertRaisesRegex(release.ReleaseError,"AI_SPLIT_REQUIRES_ALL_THREE_PROVIDERS"):
                release.validated_live_ai(root,{**gemini_only,"TUMBLR_AI_ROUTING_MODE":"legacy_split"})
            self.assertTrue(release.validated_live_ai(root,{**opt,
                "TUMBLR_AI_ROUTING_MODE":"legacy_split",
                "TUMBLR_GEMINI_API_KEY":"fixture-gemini",
                "TUMBLR_GROQ_API_KEY":"fixture-groq"}))
            with self.assertRaisesRegex(release.ReleaseError,"AI_PROVIDER_ROUTING_INVALID"):
                release.validated_live_ai(root,{**opt,"TUMBLR_OPENROUTER_MODEL":"paid/model"})
            with self.assertRaisesRegex(release.ReleaseError,"AI_PROVIDER_KEY_NOT_CONFIGURED"):
                release.validated_live_ai(root,{k:v for k,v in opt.items() if k!="TUMBLR_OPENROUTER_API_KEY"})
            with self.assertRaisesRegex(release.ReleaseError,"AI_QUOTA_PERSISTENT_PATH_REQUIRED"):
                release.validated_live_ai(root,{k:v for k,v in opt.items() if k!="TUMBLR_AI_QUOTA_DB"})
            os.chmod(quota,0o644)
            with self.assertRaisesRegex(release.ReleaseError,"AI_QUOTA_PRIVATE_FILE_REQUIRED"):
                release.validated_live_ai(root,opt)
            os.chmod(quota,0o600)
            os.chmod(private,0o755)
            with self.assertRaisesRegex(release.ReleaseError,"AI_QUOTA_PRIVATE_FILE_REQUIRED"):
                release.validated_live_ai(root,opt)
            os.chmod(private,0o700)
            external=root/"outside.sqlite3"
            external.write_bytes(b"")
            os.chmod(external,0o600)
            with self.assertRaisesRegex(release.ReleaseError,"AI_QUOTA_PRIVATE_FILE_REQUIRED"):
                release.validated_live_ai(root,{**opt,"TUMBLR_AI_QUOTA_DB":str(external)})

    def test_owner_ai_private_config_reuses_existing_quota_without_ambient_env(self):
        import json
        import os
        import tempfile
        from unittest.mock import patch
        from scripts import tumblr_release as release
        from scripts import tumblr_owner_setup as owner

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            private = root / "owner"
            private.mkdir(mode=0o700)
            quota = root / "dist" / "data" / "ai-quota.sqlite3"
            quota.parent.mkdir(parents=True, mode=0o700)
            quota.touch(mode=0o600)
            quota.write_bytes(b"existing-quota-marker")
            config = private / release.AI_OWNER_FILENAME
            self.assertEqual(release.owner_runtime_env(root, {}, config), {})
            keys = {"TUMBLR_OPENROUTER_API_KEY": "fixture-only-value",
                    "TUMBLR_GEMINI_API_KEY": "fixture-gemini",
                    "TUMBLR_GROQ_API_KEY": "fixture-groq"}
            with patch.dict(os.environ, keys, clear=True):
                self.assertEqual(owner.setup_ai_config(config, root), "CREATED_BY_OWNER")
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(owner.setup_ai_config(config, root), "EXISTING")
            result = release.owner_runtime_env(root, {}, config)
            self.assertTrue(release.validated_live_ai(root, result))
            self.assertEqual(result["TUMBLR_OPENROUTER_MODEL"], "openrouter/free")
            self.assertEqual(result["TUMBLR_AI_QUOTA_DB"], str(quota))
            self.assertEqual(result["TUMBLR_OPENROUTER_API_KEY"], "fixture-only-value")
            self.assertEqual(result["TUMBLR_AI_ROUTING_MODE"], "legacy_split")
            self.assertEqual({k: result[k] for k in keys}, keys)
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(owner.setup_ai_config(config, root, "free_router"), "ROUTING_UPDATED_BY_OWNER")
                emergency = release.owner_runtime_env(root, {}, config)
                self.assertEqual(emergency["TUMBLR_AI_ROUTING_MODE"], "free_router")
                self.assertEqual({k: emergency[k] for k in keys}, keys)
                self.assertEqual(owner.setup_ai_config(config, root), "ROUTING_UPDATED_BY_OWNER")
            self.assertEqual(release.owner_runtime_env(root, {}, config)["TUMBLR_AI_ROUTING_MODE"], "legacy_split")
            self.assertEqual(quota.read_bytes(), b"existing-quota-marker")
            with self.assertRaisesRegex(release.ReleaseError, "AI_OWNER_ENV_CONFLICT"):
                release.owner_runtime_env(root, {"TUMBLR_OPENROUTER_API_KEY": "different-fixture"}, config)
            config.chmod(0o644)
            with self.assertRaisesRegex(release.ReleaseError, "AI_OWNER_CONFIG_UNSAFE"):
                release.owner_runtime_env(root, {}, config)
            config.chmod(0o600)
            raw = config.read_bytes()
            config.unlink()
            target = private / "alternate"
            target.write_bytes(raw)
            target.chmod(0o600)
            config.symlink_to(target)
            with self.assertRaisesRegex(release.ReleaseError, "AI_OWNER_CONFIG_UNREADABLE"):
                release.owner_runtime_env(root, {}, config)
            config.unlink()
            config.write_text('{"live_enabled":true,"live_enabled":false}', encoding="utf-8")
            config.chmod(0o600)
            with self.assertRaisesRegex(release.ReleaseError, "AI_OWNER_CONFIG_INVALID"):
                release.owner_runtime_env(root, {}, config)
            config.write_text(json.dumps({"live_enabled": True, "routing_mode": "free_router",
                "openrouter_model": "paid/model",
                "provider_keys": {"TUMBLR_OPENROUTER_API_KEY": "fixture-only-value"}}))
            with self.assertRaisesRegex(release.ReleaseError, "AI_PROVIDER_ROUTING_INVALID"):
                release.validated_live_ai(root, release.owner_runtime_env(root, {}, config))

    def test_owner_ai_no_key_requires_local_input_and_no_partial_file(self):
        import os
        import tempfile
        from unittest.mock import patch
        from scripts import tumblr_owner_setup as owner
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "ai-runtime.json"
            with patch.dict(os.environ, {}, clear=True), patch("sys.stdin.isatty", return_value=False):
                with self.assertRaisesRegex(owner.SetupError, "OWNER_AI_LOCAL_INPUT_REQUIRED"):
                    owner.setup_ai_config(path, root)
            self.assertFalse(path.exists())
            # Refuse to persist settings incompatible with the already supplied
            # owner environment. No partially configured credential file.
            with patch.dict(os.environ, {"TUMBLR_OPENROUTER_API_KEY": "fixture-only-value",
                                         "TUMBLR_GEMINI_API_KEY": "fixture-gemini",
                                         "TUMBLR_GROQ_API_KEY": "fixture-groq",
                                         "TUMBLR_AI_LIVE_ENABLED": "0"}, clear=True):
                with self.assertRaisesRegex(owner.SetupError, "AI_OWNER_ENV_CONFLICT"):
                    owner.setup_ai_config(path, root)
            self.assertFalse(path.exists())
            root.chmod(0o755)
            with self.assertRaisesRegex(owner.SetupError, "PRIVATE_FOLDER_PERMISSIONS"):
                owner.setup_ai_config(path, root)

    def test_explicit_stopped_process_recovery_guard(self):
        import importlib.util
        import tempfile
        from unittest.mock import patch
        spec=importlib.util.spec_from_file_location("private_tumblr_release_recovery",SCRIPT)
        release=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            with patch.object(Path,"iterdir",return_value=[]), patch.object(
                release,"wait_port",return_value=False
            ) as port:
                with self.assertRaisesRegex(release.ReleaseError,"OWNER_PROCESS_NOT_UNIQUE"):
                    release.find_old(root)
                self.assertIsNone(release.find_old(root,allow_stopped=True))
                port.assert_called_with(release.PRODUCTION_PORT,True,1)
            with patch.object(Path,"iterdir",return_value=[]), patch.object(
                release,"wait_port",return_value=True
            ):
                with self.assertRaisesRegex(release.ReleaseError,"UNKNOWN_PRODUCTION_LISTENER"):
                    release.find_old(root,allow_stopped=True)
        code=SCRIPT.read_text(encoding="utf-8")
        self.assertIn('parser.add_argument("--recover-stopped", action="store_true"',code)
        self.assertIn("old_pid = find_old(root, allow_stopped=args.recover_stopped)",code)
        self.assertIn("if old_pid is not None:",code)

    def test_process_selection_does_not_count_staging_as_production(self):
        import importlib.util
        from unittest.mock import patch
        spec=importlib.util.spec_from_file_location("private_tumblr_release_processes",SCRIPT)
        release=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        base=["python3","-B","-m","tumblrkit.appserve","serve"]
        self.assertTrue(release._production_process_args(base+["--port","8081"]))
        self.assertTrue(release._production_process_args(base+["--port=8081"]))
        self.assertFalse(release._production_process_args(base+["--port","8082"]))
        self.assertFalse(release._production_process_args(base+["--port=8082"]))
        self.assertTrue(release._production_process_args(base))
        self.assertTrue(release._production_process_args(base+["--port","invalid"]))
        self.assertTrue(release._production_process_args(base+["--port"]))
        # Simulated /proc verifies the process is not selected merely because
        # it shares the production checkout directory.
        class Entry:
            def __init__(self, name, root, argv):
                self.name=name
                self.root=root
                self.argv=argv
            def __truediv__(self, name):
                parent=self
                class Part:
                    def read_bytes(self):
                        return "\0".join(parent.argv).encode()+b"\0"
                    def resolve(self):
                        return parent.root
                return Part()
        from pathlib import Path
        with patch.object(Path,"iterdir",return_value=[
            Entry("101",Path("/tmp/tumblr-checkout"),base+["--port","8081"]),
            Entry("202",Path("/tmp/tumblr-checkout"),base+["--port","8082"]),
        ]):
            self.assertEqual(release.find_old(Path("/tmp/tumblr-checkout")),101)

    def test_staging_process_isolated_from_production_credentials_and_store(self):
        import os
        import socket
        import tempfile
        from unittest.mock import patch
        from scripts import tumblr_release as release
        from tumblrkit.appserve import build_release

        repo = SCRIPT.parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            live_home = root / "live-home"
            live_home.mkdir(mode=0o700)
            isolated_home = root / "stage-home"
            isolated_home.mkdir(mode=0o700)
            production_store = live_home / ".config" / "tgtumbler" / "tumblr-oauth"
            production_store.mkdir(parents=True)
            sentinel = production_store / "discovery.sqlite3"
            sentinel.write_bytes(b"untouched-production-marker")
            commit = "a" * 40
            stage = build_release(repo / "app", root / "stage", commit)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            poisoned = {"HOME": str(live_home), "TUMBLR_OWNER_BLOG": "production-owner",
                        "TUMBLR_OPENROUTER_API_KEY": "not-a-real-secret",
                        "TUMBLR_AI_LIVE_ENABLED": "1",
                        "TUMBLR_AI_ROUTING_MODE": "invalid-production-config"}
            with patch.dict(os.environ, poisoned), patch.object(release, "STAGING_PORT", port):
                with self.assertRaisesRegex(release.ReleaseError, "STAGING_ISOLATION_REQUIRED"):
                    release.start(port, stage, "isolated-probe-token", repo)
                with self.assertRaisesRegex(release.ReleaseError, "STAGING_AI_FORBIDDEN"):
                    release.start(port, stage, "isolated-probe-token", repo, live_ai=True,
                                  isolated_home=isolated_home)
                with self.assertRaisesRegex(release.ReleaseError, "STAGING_AI_FORBIDDEN"):
                    release.start(port, stage, "isolated-probe-token", repo,
                                  isolated_home=isolated_home, production_env=poisoned)
                # The source checkout is used solely as the Python import root.
                with patch.object(release.subprocess, "Popen", wraps=release.subprocess.Popen) as spawn:
                    child = release.start(port, stage, "isolated-probe-token", repo,
                                          isolated_home=isolated_home)
                    try:
                        self.assertTrue(release.wait_port(port, True, 15))
                        release.verify(port, commit, "isolated-probe-token")
                        release.verify_isolated_stage(port, "isolated-probe-token")
                        child_env = spawn.call_args.kwargs["env"]
                        self.assertEqual(child_env["HOME"], str(isolated_home.resolve()))
                        self.assertEqual(child_env["TUMBLR_AI_LIVE_ENABLED"], "0")
                        for key in ("TUMBLR_OWNER_BLOG", "TUMBLR_OPENROUTER_API_KEY",
                                    "TUMBLR_AI_ROUTING_MODE"):
                            self.assertNotIn(key, child_env)
                    finally:
                        child.terminate()
                        child.wait(timeout=10)
            self.assertEqual(sentinel.read_bytes(), b"untouched-production-marker")
            self.assertTrue((isolated_home / ".config" / "tgtumbler" /
                             "tumblr-oauth" / "discovery.sqlite3").is_file())

    def test_explicit_source_branch_preserves_checkout_and_sha_guard(self):
        from scripts.tumblr_release import source_ref,ReleaseError
        from unittest.mock import patch
        with patch("scripts.tumblr_release.git") as git:
            self.assertEqual(source_ref("feat/campaign-local-mail-20261204"),"refs/heads/feat/campaign-local-mail-20261204")
            git.assert_called_once_with("check-ref-format","refs/heads/feat/campaign-local-mail-20261204")
            for ref in ("--upload-pack=evil","refs/tags/x","../main","feat/x y"):
                with self.assertRaises(ReleaseError):source_ref(ref)
        code=SCRIPT.read_text(encoding="utf-8")
        self.assertIn('git("branch", "--show-current") != TARGET_BRANCH',code)
        self.assertIn('git("rev-parse", "FETCH_HEAD") != args.target_sha',code)
        self.assertIn('git("fetch", "--no-tags", "origin", source_ref(args.source_branch))',code)

    def test_clean_pinned_source_update_precedes_process_selection(self):
        code = SCRIPT.read_text(encoding="utf-8")
        self.assertLess(
            code.index('git("merge", "--ff-only", "FETCH_HEAD")'),
            code.index("old_pid = find_old(root, allow_stopped=args.recover_stopped)"))
        self.assertLess(
            code.index('if git("status", "--porcelain")'),
            code.index('git("merge", "--ff-only", "FETCH_HEAD")'))

    def test_staging_verifies_before_live_process_termination(self):
        code = SCRIPT.read_text(encoding="utf-8")
        self.assertLess(code.index("verify(STAGING_PORT"), code.index("os.kill(old_pid"))


if __name__ == "__main__":
    unittest.main()
