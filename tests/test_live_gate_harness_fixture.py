"""Exercise the existing bounded smoke harness with isolated fixture transports.

This is not a real Telegram login, recipient readback or provider acceptance.
The harness's live labels are captured inside the test, never emitted as evidence.
"""
import hashlib
import io
import json
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit

from scripts import tumblr_live_gate_acceptance as smoke
from tumblrkit.telegram_bridge_client import LocalTelegramOwner


class LiveGateHarnessFixtureTests(unittest.TestCase):
    def test_single_notification_ticket_and_resident_title_contract(self):
        for referrer in (None,"42"):
            with self.subTest(referrer=referrer), tempfile.TemporaryDirectory() as folder:
                home=Path(folder)
                gate=home/"Project/Gserver/projects/TGtumbler/GateApp-Bot"
                private=gate/"deploy/secrets"
                private.mkdir(parents=True)
                (private/"bug_report_userbot_account.txt").write_text("43")
                key=private/"fixture-key"
                key.write_text("x"*40)
                manifest=private/"tumblr-e2e.json"
                visits={}
                notices={}
                actions=[]
                def transport(payload):
                    action=payload["action"]
                    if action=="campaign_capabilities":
                        return {"verified":True,"contract":"tumblr-gate-v1"}
                    if action=="member":
                        return {"verified":payload["user_id"] in ("42","43")}
                    if action=="entry_link":
                        return {"verified":True,"public_url":"https://t.me/GayBBS_bot?start=tc_"+payload["link_id"]}
                    if action=="entry_events":
                        return {"verified":True,"events":[v for v in visits.get(payload["link_id"],[]) if int(v["seq"])>int(payload["after"])]}
                    if action=="winner_dm":
                        self.assertNotIn(payload["operation_key"],notices)
                        self.assertEqual(payload["user_id"],"43")
                        notices[payload["operation_key"]]=dict(payload)
                        return {"verified":True,"message_id":"27"}
                    if action=="winner_readback":
                        saved=notices.get(payload["operation_key"])
                        return {"verified":bool(saved and saved["user_id"]==payload["user_id"]),"message_id":"27"}
                    raise AssertionError(action)
                bridge=LocalTelegramOwner(key,transport=transport)
                def resident(argv,**kwargs):
                    self.assertEqual(kwargs["cwd"],gate)
                    item=json.loads(manifest.read_text())
                    action=argv[-1]
                    actions.append(action)
                    if action=="tumblr_gate_entry_smoke":
                        self.assertEqual(item["message_id"],0)
                        visits[item["link"]]=[{"seq":"1","user_id":"43","opened_at":int(time.time())}]
                    elif action=="tumblr_winner_dm_smoke":
                        self.assertEqual(item["message_id"],27)
                        self.assertEqual(len(notices),1)
                        text=next(iter(notices.values()))["text"]
                        self.assertIn("企画「"+item["campaign"]+"」の結果：当選",text)
                        self.assertIn("検証専用・賞品なし",text)
                        self.assertEqual(item["receipt_digest"],hashlib.sha256(text.encode("utf-8")).hexdigest())
                        self.assertEqual(len(parse_qs(urlsplit(text.split("受取フォーム：",1)[1]).query)["ticket"]),1)
                    else:
                        raise AssertionError(action)
                    return SimpleNamespace(returncode=0,stdout="USERBOT_TEST_RESULT=PASS")
                captured=io.StringIO()
                with patch.object(Path,"home",return_value=home), patch.object(smoke,"telegram_owner_from_env",return_value=bridge), patch.object(smoke.subprocess,"run",side_effect=resident), redirect_stdout(captured):
                    smoke.run(gate,"100",referrer)
                self.assertEqual(actions,["tumblr_gate_entry_smoke","tumblr_winner_dm_smoke"])
                self.assertFalse(manifest.exists())
                self.assertIn("ISOLATED_CLAIM_LEDGER=PASS",captured.getvalue())
                self.assertNotIn("ticket=",captured.getvalue())
                self.assertEqual(len(notices),1)
                if referrer:
                    self.assertIn("REAL_VERIFIED_REFERRER_ATTRIBUTION=PASS",captured.getvalue())
                else:
                    self.assertIn("NOT_VERIFIED_NO_DISTINCT_IDENTITY",captured.getvalue())

    def test_notification_only_harness_uses_one_bound_neutral_dm(self):
        import hashlib
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder)
            gate=home/"Project/Gserver/projects/TGtumbler/GateApp-Bot"
            private=gate/"deploy/secrets";private.mkdir(parents=True)
            (private/"bug_report_userbot_account.txt").write_text("43")
            key=private/"fixture-key";key.write_text("x"*40)
            manifest=private/"tumblr-e2e.json"
            notices={};links={};actions=[]
            def transport(payload):
                action=payload["action"]
                if action=="campaign_capabilities":
                    return {"verified":True,"contract":"tumblr-gate-v1","notification_contact":True}
                if action=="notification_link":
                    links[payload["link_id"]]=None
                    return {"verified":True,"public_url":"https://t.me/GayBBS_bot?start=tc_"+payload["link_id"]}
                if action=="notification_contact":
                    return {"verified":True,"recipient":{"user_id":"43","opened_at":links[payload["link_id"]]}}
                if action=="notification_dm":
                    self.assertEqual(payload["user_id"],"43")
                    self.assertIn(payload["link_id"],links)
                    self.assertNotIn(payload["operation_key"],notices)
                    notices[payload["operation_key"]]=payload["text"]
                    return {"verified":True,"message_id":"27"}
                if action=="winner_readback":
                    return {"verified":payload["operation_key"] in notices,"message_id":"27"}
                raise AssertionError(action)
            bridge=LocalTelegramOwner(key,transport=transport)
            def resident(argv,**kwargs):
                item=json.loads(manifest.read_text());action=argv[-1];actions.append(action)
                self.assertTrue(item["notification_only"])
                if action=="tumblr_gate_entry_smoke":
                    links[item["link"]]=int(time.time())
                elif action=="tumblr_winner_dm_smoke":
                    self.assertEqual(item["message_id"],27)
                    self.assertEqual(len(notices),1)
                    text=next(iter(notices.values()))
                    self.assertIn("抽選結果を確認できます。",text)
                    self.assertNotIn("当選",text)
                    self.assertEqual(item["receipt_digest"],hashlib.sha256(text.encode()).hexdigest())
                else:
                    raise AssertionError(action)
                return SimpleNamespace(returncode=0,stdout="USERBOT_TEST_RESULT=PASS")
            captured=io.StringIO()
            with patch.object(Path,"home",return_value=home),patch.object(smoke,"telegram_owner_from_env",return_value=bridge),patch.object(smoke.subprocess,"run",side_effect=resident),redirect_stdout(captured):
                smoke.run(gate,"100",notification_only=True)
            self.assertEqual(actions,["tumblr_gate_entry_smoke","tumblr_winner_dm_smoke"])
            self.assertFalse(manifest.exists())
            self.assertIn("ISOLATED_ELIGIBILITY_UNCHANGED=PASS",captured.getvalue())
            self.assertIn("TUMBLR_PROVIDER=FIXTURE_ONLY",captured.getvalue())
            self.assertEqual(len(notices),1)
