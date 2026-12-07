"""No live Tumblr traffic: verify rate limiting across repeated uses and restarts."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tumblrkit.api_safety import TumblrReadBudget
from tumblrkit.tumblr_read import TumblrReadAdapter


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        os.chmod(self.folder, 0o700)
        self.clock = [1800000000]
        self.path = self.folder / "tumblr-api-budget.sqlite3"

    def budget(self):
        return TumblrReadBudget(self.path, clock=lambda: self.clock[0])

    def test_private_file_and_persistent_cooldown(self):
        self.budget().reserve()
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        with self.assertRaisesRegex(ValueError, "tumblr_budget_cooldown"):
            self.budget().reserve()
        self.clock[0] += 61
        self.budget().reserve()

    def test_only_local_gap_exposes_short_retry_delay(self):
        from tumblrkit.api_safety import TumblrBudgetCooldown
        self.budget().reserve(1)
        with self.assertRaises(TumblrBudgetCooldown) as e:
            self.budget().reserve(1)
        self.assertEqual(e.exception.retry_after_seconds,60)
        self.clock[0]+=19
        with self.assertRaises(TumblrBudgetCooldown) as e:
            self.budget().reserve(1)
        self.assertEqual(e.exception.retry_after_seconds,41)
        self.budget().pause_after_limit()
        with self.assertRaisesRegex(ValueError,"tumblr_budget_cooldown") as e:
            self.budget().reserve(1)
        self.assertNotIsInstance(e.exception,TumblrBudgetCooldown)

    def test_hourly_limit_fails_closed(self):
        for n in range(6):
            self.clock[0] += 61
            self.budget().reserve()
        self.clock[0] += 61
        with self.assertRaisesRegex(ValueError, "tumblr_budget_exhausted"):
            self.budget().reserve()

    def test_participant_reads_share_provider_quota_without_owner_cooldown(self):
        self.budget().reserve(2)
        # Multiple applicants and pages in the same second are independent of
        # the deliberately stricter owner's interactive operation policy.
        for _ in range(12):
            self.budget().reserve_participant(4)
        with self.assertRaisesRegex(ValueError,"tumblr_budget_cooldown"):
            self.budget().reserve(1)
        self.clock[0]+=61
        self.budget().reserve(2)
        # Both paths are charged against the provider quota.
        with self.budget()._open() as db:
            bucket=self.clock[0]//3600
            self.assertEqual(dict(db.execute("SELECT period,calls FROM tumblr_api_read_budget WHERE bucket=?",(bucket,))),{"hour":4,"participant_hour":48})

    def test_participant_provider_quota_and_429_remain_shared(self):
        import sqlite3
        self.budget().reserve(2)
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO tumblr_api_read_budget VALUES('participant_hour',?,997)",(self.clock[0]//3600,))
        self.budget().reserve_participant(1)
        with self.assertRaisesRegex(ValueError,"tumblr_budget_exhausted"):
            self.budget().reserve_participant(1)
        self.clock[0]+=61
        with self.assertRaisesRegex(ValueError,"tumblr_budget_exhausted"):
            self.budget().reserve(1)
        self.budget().pause_after_limit()
        self.clock[0]+=3600
        with self.assertRaisesRegex(ValueError,"tumblr_budget_cooldown"):
            self.budget().reserve_participant()
        with self.assertRaisesRegex(ValueError,"tumblr_budget_cooldown"):
            self.budget().reserve()

    def test_429_pauses_across_restart(self):
        self.budget().reserve()
        self.budget().pause_after_limit()
        self.clock[0] += 300
        with self.assertRaisesRegex(ValueError, "tumblr_budget_cooldown"):
            self.budget().reserve()

    def test_unsafe_directory_or_symlink_fails(self):
        os.chmod(self.folder, 0o755)
        with self.assertRaises(ValueError):
            self.budget().reserve()
        os.chmod(self.folder, 0o700)
        marker = self.folder / "marker"
        marker.write_text("unsafe")
        self.path.symlink_to(marker)
        with self.assertRaises(ValueError):
            self.budget().reserve()

    def test_http_429_disables_followup_requests_without_retry(self):
        from urllib.error import HTTPError
        from tumblrkit.tumblr_read import OfficialTransport
        budget = self.budget()
        budget.reserve()
        transport = OfficialTransport(budget)
        with patch("tumblrkit.tumblr_read.urlopen",
                   side_effect=HTTPError("https://api.tumblr.com/v2/user/info",429,
                                         "limit",{},None)) as opened:
            with self.assertRaisesRegex(ValueError, "tumblr_rate_limited"):
                transport.get("/v2/user/info", "sample-nonreal-bearer")
            opened.assert_called_once()
        self.clock[0] += 120
        with self.assertRaisesRegex(ValueError, "tumblr_budget_cooldown"):
            self.budget().reserve()

    def test_http_401_and_403_are_distinct_without_token_leakage(self):
        from urllib.error import HTTPError
        from tumblrkit.tumblr_read import OfficialTransport
        for status,code in ((401,"tumblr_auth_expired"),(403,"tumblr_permission_denied")):
            with self.subTest(status=status):
                transport=OfficialTransport(self.budget())
                with patch("tumblrkit.tumblr_read.urlopen",
                           side_effect=HTTPError("https://api.tumblr.com/v2/user/info",
                                                 status,"sensitive-body",{},None)):
                    with self.assertRaisesRegex(ValueError,"^"+code+"$"):
                        transport.get("/v2/user/info","sample-nonreal-bearer")

    def test_real_adapter_blocks_before_any_network_call(self):
        token = self.folder / "access-token"
        token.write_text("testing-access-token-not-real")
        os.chmod(token, 0o600)
        adapter = TumblrReadAdapter("myblog", token)
        adapter.transport.budget = self.budget()
        adapter.transport.budget.reserve()
        with patch("tumblrkit.tumblr_read.urlopen") as opened:
            with self.assertRaisesRegex(ValueError, "tumblr_budget_cooldown"):
                adapter.perform("tumblr.list_posts", "myblog", {})
            opened.assert_not_called()


    def test_known_hourly_exhaustion_exposes_wait_without_consuming_calls(self):
        from tumblrkit.api_safety import TumblrBudgetWait
        for _ in range(6):
            self.clock[0]+=61
            self.budget().reserve(2)
        self.clock[0]+=61
        with self.assertRaises(TumblrBudgetWait) as error:
            self.budget().reserve(2)
        self.assertEqual(error.exception.retry_after_seconds,3600-self.clock[0]%3600)
        self.clock[0]+=error.exception.retry_after_seconds
        self.budget().reserve(2)


if __name__ == "__main__":
    unittest.main()
