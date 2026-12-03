import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tumblrkit.account_runtime import OwnerOAuth
from tumblrkit.oauth import TOKEN, USER_INFO


class FakeTransport:
    def __init__(self, blogs=("recruitment",)):
        self.blogs = blogs
        self.posts = []
        self.reads = []
    def post_form(self, url, data):
        self.posts.append((url, dict(data)))
        if data["grant_type"] == "refresh_token":
            return {"access_token": "new-access-token-123", "refresh_token": "new-refresh-token-456",
                    "token_type": "bearer", "expires_in": 3600, "scope": "basic write offline_access"}
        return {"access_token": "initial-access-token-123", "refresh_token": "initial-refresh-token-456",
                "token_type": "bearer", "expires_in": 3600, "scope": "basic write offline_access"}
    def get_json(self, url, token):
        self.reads.append((url, token))
        return {"response": {"user": {"blogs": [{"name": name, "primary": i == 0} for i, name in enumerate(self.blogs)]}}}


class OwnerAccountTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        os.chmod(self.root, 0o700)
        for file, value in (("consumer-key", "a-valid-consumer-key"),
                            ("client-secret", "a-valid-client-secret")):
            p = self.root / file
            p.write_text(value)
            os.chmod(p, 0o600)
        self.transport = FakeTransport()
        self.oauth = OwnerOAuth(self.root, "recruitment", self.transport)

    def test_blog_setup_is_private_and_locks_after_connection(self):
        from tumblrkit.account_runtime import register_owner_blog, load_owner_blog
        self.assertEqual(register_owner_blog(self.root, "recruitment.tumblr.com"), "recruitment")
        self.assertEqual(load_owner_blog(self.root), "recruitment")
        self.assertEqual((self.root / "owner-blog").stat().st_mode & 0o077, 0)
        state = parse_qs(urlsplit(self.oauth.start()).query)["state"][0]
        self.oauth.callback("state=" + state + "&code=valid-code")
        with self.assertRaises(ValueError):
            register_owner_blog(self.root, "private-personal")

    def test_status_distinguishes_local_configuration_and_saved_grant(self):
        before = self.oauth.status()
        self.assertTrue(before["configured"])
        self.assertFalse(before["connected"])
        self.assertFalse(before["provider_verified"])
        state = parse_qs(urlsplit(self.oauth.start()).query)["state"][0]
        self.oauth.callback("state=" + state + "&code=valid-code")
        calls = (len(self.transport.posts), len(self.transport.reads))
        self.assertTrue(self.oauth.status()["can_publish"])
        (self.root / "client-secret").unlink()
        after = self.oauth.status()
        self.assertTrue(after["connected"])
        self.assertFalse(after["configured"])
        self.assertFalse(after["provider_verified"])
        self.assertEqual(calls, (len(self.transport.posts), len(self.transport.reads)))
        self.assertNotIn("token", json.dumps(after))

    def test_first_authorization_discovers_primary_blog(self):
        oauth = OwnerOAuth(self.root, None, self.transport)
        state = parse_qs(urlsplit(oauth.start()).query)["state"][0]
        result = oauth.callback("state=" + state + "&code=valid-code")
        self.assertEqual(result["blog"], "recruitment")
        self.assertEqual(oauth.status()["connected"], True)
        self.assertEqual(oauth.store.read()["blog"], "recruitment")

    def test_concurrent_first_consent_cannot_replace_completed_owner(self):
        holder = {}
        class InterleavedTransport(FakeTransport):
            def get_json(self, url, token):
                if not self.reads:
                    self.reads.append((url, token))
                    holder["owner"].callback("state="+holder["second"]+"&code=second")
                    return {"response": {"user": {"blogs": [
                        {"name": "other-blog", "primary": True}]}}}
                return super().get_json(url, token)
        owner = OwnerOAuth(self.root, None, InterleavedTransport())
        holder["owner"] = owner
        first = parse_qs(urlsplit(owner.start()).query)["state"][0]
        holder["second"] = parse_qs(urlsplit(owner.start()).query)["state"][0]
        stale = parse_qs(urlsplit(owner.start()).query)["state"][0]
        with self.assertRaisesRegex(ValueError, "oauth_authorization_invalidated"):
            owner.callback("state="+first+"&code=first")
        self.assertEqual(owner.store.read()["blog"], "recruitment")
        self.assertEqual(owner.blog, "recruitment")
        calls = len(owner.transport.posts)
        with self.assertRaisesRegex(ValueError, "oauth_state_expired_or_reused"):
            owner.callback("state="+stale+"&code=stale")
        self.assertEqual(len(owner.transport.posts), calls)

    def test_no_primary_blog_fails_closed(self):
        class NoPrimary(FakeTransport):
            def get_json(self, url, token):
                return {"response": {"user": {"blogs": [{"name": "recruitment"}]}}}
        oauth = OwnerOAuth(self.root, None, NoPrimary())
        state = parse_qs(urlsplit(oauth.start()).query)["state"][0]
        with self.assertRaises(ValueError):
            oauth.callback("state=" + state + "&code=valid-code")
        self.assertFalse(oauth.store.access.exists())

    def test_disconnect_invalidates_in_flight_callback_before_token_write(self):
        account_holder={}
        class DisconnectDuringIdentity(FakeTransport):
            def get_json(self,url,token):
                account_holder["owner"].disconnect("disconnect_local_tumblr")
                return super().get_json(url,token)
        owner=OwnerOAuth(self.root,"recruitment",DisconnectDuringIdentity())
        account_holder["owner"]=owner
        state=parse_qs(urlsplit(owner.start()).query)["state"][0]
        with self.assertRaisesRegex(ValueError,"oauth_authorization_invalidated"):
            owner.callback("state="+state+"&code=valid-code")
        self.assertFalse(owner.store.tokens.exists())
        self.assertFalse(owner.store.access.exists())
        self.assertFalse(owner.status()["connected"])

    def test_local_disconnect_requires_explicit_confirmation_and_invalidates_pending_states(self):
        params=parse_qs(urlsplit(self.oauth.start()).query)
        self.oauth.callback("state="+params["state"][0]+"&code=valid-code")
        pending=parse_qs(urlsplit(self.oauth.start()).query)["state"][0]
        with self.assertRaisesRegex(ValueError,"oauth_disconnect_confirmation_required"):
            self.oauth.disconnect("not-confirmed")
        self.assertTrue(self.oauth.store.tokens.is_file())
        self.assertTrue(self.oauth.store.access.is_file())
        result=self.oauth.disconnect("disconnect_local_tumblr")
        self.assertFalse(result["connected"])
        self.assertTrue(result["local_credentials_removed"])
        self.assertEqual(result["tumblr_remote_revocation"],"not_performed")
        self.assertFalse(self.oauth.store.tokens.exists())
        self.assertFalse(self.oauth.store.access.exists())
        self.assertFalse(self.oauth.status()["connected"])
        with self.assertRaisesRegex(ValueError,"oauth_not_connected"):
            self.oauth.refresh_if_needed()
        with self.assertRaisesRegex(ValueError,"oauth_state_expired_or_reused"):
            self.oauth.callback("state="+pending+"&code=valid-code")
        again=self.oauth.disconnect("disconnect_local_tumblr")
        self.assertFalse(again["previous_credentials_present"])

    def test_authorization_owner_and_refresh_lifecycle(self):
        url = self.oauth.start()
        params = parse_qs(urlsplit(url).query)
        self.assertEqual(params["scope"], ["basic write offline_access"])
        self.assertEqual(params["redirect_uri"], ["https://tumblr.hentaigay.org/oauth/callback"])
        self.assertNotIn("a-valid-client-secret", url)
        result = self.oauth.callback("state=" + params["state"][0] + "&code=valid-code")
        self.assertEqual(result["blog"], "recruitment")
        self.assertEqual(self.oauth.status()["connected"], True)
        self.assertEqual(self.oauth.refresh_if_needed(), "initial-access-token-123")
        record = self.oauth.store.read()
        record["expires_at"] = int(time.time()) - 1
        self.oauth.store._atomic(self.oauth.store.tokens, json.dumps(record))
        self.assertEqual(self.oauth.refresh_if_needed(), "new-access-token-123")
        self.assertEqual(self.oauth.store.access.read_text().strip(), "new-access-token-123")
        self.assertEqual(self.transport.posts[1][0], TOKEN)
        self.assertEqual(self.transport.reads[0][0], USER_INFO)
        for name in ("account-tokens.json", "access-token"):
            self.assertEqual((self.root / name).stat().st_mode & 0o077, 0)
        with self.assertRaises(ValueError):
            self.oauth.callback("state=" + params["state"][0] + "&code=again")

    def test_write_requires_explicit_reauthorization_and_survives_refresh(self):
        # Legacy OAuth credential (before write consent) can still read, but
        # cannot create a post even when the access token exists.
        from tumblrkit.oauth import AccountTokens
        self.oauth.store.write(AccountTokens(
            "legacy-access-token", "bearer", "legacy-refresh-token", 3600),
            "recruitment")
        self.assertFalse(self.oauth.status()["can_publish"])
        with self.assertRaisesRegex(ValueError,"tumblr_write_consent_required"):
            self.oauth.publish_access_token()
        params=parse_qs(urlsplit(self.oauth.start()).query)
        self.assertIn("write",params["scope"][0].split())
        self.oauth.callback("state="+params["state"][0]+"&code=grant-code")
        self.assertTrue(self.oauth.status()["can_publish"])
        self.assertEqual(self.oauth.publish_access_token(),"initial-access-token-123")
        record=self.oauth.store.read()
        record["expires_at"]=int(time.time())-1
        self.oauth.store._atomic(self.oauth.store.tokens,json.dumps(record))
        self.assertEqual(self.oauth.publish_access_token(),"new-access-token-123")
        self.assertTrue(self.oauth.status()["can_publish"])

    def test_missing_provider_scope_does_not_infer_write_consent(self):
        class NoScope(FakeTransport):
            def post_form(self, url, data):
                response = super().post_form(url, data)
                if data["grant_type"] == "authorization_code":
                    response.pop("scope")
                return response
        oauth = OwnerOAuth(self.root, "recruitment", NoScope())
        state = parse_qs(urlsplit(oauth.start()).query)["state"][0]
        oauth.callback("state=" + state + "&code=valid-code")
        self.assertTrue(oauth.status()["connected"])
        self.assertFalse(oauth.status()["can_publish"])
        self.assertEqual(oauth.store.read()["scopes"], [])
        with self.assertRaisesRegex(ValueError, "tumblr_write_consent_required"):
            oauth.publish_access_token()

    def test_provider_narrowed_scope_does_not_gain_write_privilege(self):
        class Narrow(FakeTransport):
            def post_form(self,url,data):
                response=super().post_form(url,data)
                if data["grant_type"]=="authorization_code":
                    return {**response,"scope":"basic offline_access"}
                return response
        oauth=OwnerOAuth(self.root,"recruitment",Narrow())
        params=parse_qs(urlsplit(oauth.start()).query)
        oauth.callback("state="+params["state"][0]+"&code=grant-code")
        self.assertFalse(oauth.status()["can_publish"])
        with self.assertRaisesRegex(ValueError,"tumblr_write_consent_required"):
            oauth.publish_access_token()

    def test_publish_rechecks_write_consent_after_refresh_narrows_scope(self):
        class NarrowRefresh(FakeTransport):
            def post_form(self, url, data):
                response = super().post_form(url, data)
                if data["grant_type"] == "refresh_token":
                    return {**response, "scope": "basic offline_access"}
                return response

        oauth = OwnerOAuth(self.root, "recruitment", NarrowRefresh())
        params = parse_qs(urlsplit(oauth.start()).query)
        oauth.callback("state=" + params["state"][0] + "&code=grant-code")
        self.assertTrue(oauth.status()["can_publish"])
        record = oauth.store.read()
        record["expires_at"] = int(time.time()) - 1
        oauth.store._atomic(oauth.store.tokens, json.dumps(record))
        with self.assertRaisesRegex(ValueError, "tumblr_write_consent_required"):
            oauth.publish_access_token()
        self.assertFalse(oauth.status()["can_publish"])
        self.assertEqual(oauth.refresh_if_needed(), "new-access-token-123")

    def test_refresh_without_rotation_retains_previous_refresh_token(self):
        from tumblrkit.oauth import AccountTokens
        class NoRotation(FakeTransport):
            def post_form(self, url, data):
                response = super().post_form(url, data)
                if data["grant_type"] == "refresh_token":
                    response.pop("refresh_token")
                return response
        oauth = OwnerOAuth(self.root, "recruitment", NoRotation())
        oauth.store.write(AccountTokens(
            "previous-access-token", "bearer", "previous-refresh-token", 3600,
            ("basic", "write", "offline_access")), "recruitment")
        for _ in range(2):
            saved = oauth.store.read()
            saved["expires_at"] = int(time.time()) - 1
            oauth.store._atomic(oauth.store.tokens, json.dumps(saved))
            self.assertEqual(oauth.publish_access_token(), "new-access-token-123")
            self.assertEqual(oauth.store.read()["refresh_token"], "previous-refresh-token")
        self.assertEqual([data["refresh_token"] for _, data in oauth.transport.posts],
                         ["previous-refresh-token"] * 2)

    def test_refresh_must_not_escalate_saved_scopes(self):
        from tumblrkit.oauth import AccountTokens
        class ElevatedRefresh(FakeTransport):
            def post_form(self, url, data):
                response = super().post_form(url, data)
                if data["grant_type"] == "refresh_token":
                    return {**response, "scope": "basic write offline_access"}
                return response
        oauth = OwnerOAuth(self.root, "recruitment", ElevatedRefresh())
        oauth.store.write(AccountTokens(
            "legacy-access-token", "bearer", "legacy-refresh-token", 3600,
            ("basic", "offline_access")), "recruitment")
        record = oauth.store.read()
        record["expires_at"] = int(time.time()) - 1
        oauth.store._atomic(oauth.store.tokens, json.dumps(record))
        with self.assertRaisesRegex(ValueError, "oauth_refresh_scopes_invalid"):
            oauth.refresh_if_needed()
        self.assertFalse(oauth.status()["can_publish"])
        self.assertEqual(oauth.store.read()["access_token"], "legacy-access-token")

    def test_refresh_rejects_non_bearer_and_boolean_expiry_without_overwriting(self):
        from tumblrkit.oauth import AccountTokens
        for invalid in ({"token_type": "mac"}, {"expires_in": True}, {"token_type": None}, {"refresh_token": None}, {"refresh_token": ""}):
            with self.subTest(invalid=invalid):
                class MalformedRefresh(FakeTransport):
                    def post_form(self, url, data):
                        response = super().post_form(url, data)
                        if data["grant_type"] == "refresh_token":
                            return {**response, **invalid}
                        return response
                oauth = OwnerOAuth(self.root, "recruitment", MalformedRefresh())
                oauth.store.write(AccountTokens(
                    "previous-access-token", "bearer", "previous-refresh-token", 3600,
                    ("basic", "write", "offline_access")), "recruitment")
                saved = oauth.store.read()
                saved["expires_at"] = int(time.time()) - 1
                oauth.store._atomic(oauth.store.tokens, json.dumps(saved))
                with self.assertRaisesRegex(ValueError, "oauth_refresh_invalid"):
                    oauth.refresh_if_needed()
                self.assertEqual(oauth.store.read()["access_token"], "previous-access-token")
                self.assertEqual(oauth.store.access.read_text().strip(), "previous-access-token")

    def test_wrong_blog_never_persists(self):
        self.transport.blogs = ("personal-private",)
        state = parse_qs(urlsplit(self.oauth.start()).query)["state"][0]
        with self.assertRaises(ValueError):
            self.oauth.callback("state=" + state + "&code=valid-code")
        self.assertFalse(self.oauth.store.access.exists())
        self.assertFalse(self.oauth.store.tokens.exists())

    def test_invalid_state_never_calls_provider(self):
        self.oauth.start()
        with self.assertRaises(ValueError):
            self.oauth.callback("state=unknown&code=valid-code")
        self.assertEqual(self.transport.posts, [])

    def test_secret_permissions_rejected(self):
        os.chmod(self.root / "client-secret", 0o644)
        with self.assertRaises(ValueError):
            self.oauth.start()

    def test_refresh_requires_saved_refresh_token(self):
        state = parse_qs(urlsplit(self.oauth.start()).query)["state"][0]
        self.oauth.callback("state=" + state + "&code=valid-code")
        record = self.oauth.store.read()
        record["refresh_token"] = ""
        record["expires_at"] = int(time.time()) - 1
        self.oauth.store._atomic(self.oauth.store.tokens, json.dumps(record))
        with self.assertRaises(ValueError):
            self.oauth.refresh_if_needed()


if __name__ == "__main__":
    unittest.main()
