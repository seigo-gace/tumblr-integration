import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tumblrkit.appserve import AppServer, ServeError, build_release, rollback_release

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
SHA_A = "a" * 40
SHA_B = "b" * 40
TOKEN = "test-access-token-1"


def fetch(url, token=None, method="GET", data=None, headers=None, timeout=5):
    request_headers = dict(headers or {})
    if token:
        request_headers["Authorization"] = "Bearer " + token
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, response.read(), dict(response.headers)
    except HTTPError as error:
        return error.code, error.read(), dict(error.headers)


class AppServeTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.tmp = Path(self.work.name)

    def test_full_length_japanese_draft_http_preserves_character_limits(self):
        from tumblrkit.assistant import Assistant
        from tumblrkit.bridge import Bridge
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN,assistant=Assistant(bridge=Bridge({}),providers=[])) as server:
            base=f"http://127.0.0.1:{server.port}"
            def submit(path,payload,method="POST"):
                return fetch(base+path,TOKEN,method=method,
                    data=json.dumps(payload,ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type":"application/json"})
            body="あ"*1700+"末尾確認"
            status,raw,_=submit("/assistant",{"message":"投稿文をゼロから作る\n本文: "+body})
            self.assertEqual(status,200,raw)
            self.assertEqual(json.loads(raw)["state"],"completed")
            self.assertTrue(any(d["text"]==body for d in server.httpd.draft_store.list()))
            status,raw,_=submit("/drafts",{"text":body})
            self.assertEqual(status,201,raw)
            draft=json.loads(raw)
            status,raw,_=submit("/drafts/"+draft["id"],
                {"text":"い"*2000,"expected_text":body},"PUT")
            self.assertEqual(status,200,raw)
            self.assertEqual(submit("/drafts",{"text":"あ"*2001})[0],400)
            self.assertEqual(submit("/assistant",{"message":"あ"*40000})[0],400)

    def test_ai_status_is_owner_only_and_does_not_expose_values(self):
        from unittest.mock import patch
        build_release(APP, self.tmp, SHA_A)
        with AppServer(self.tmp / "current", TOKEN) as server:
            base = f"http://127.0.0.1:{server.port}"
            self.assertEqual(fetch(base + "/ai/status")[0], 401)
            with patch.dict("os.environ", {
                "TUMBLR_AI_ROUTING_MODE": "free_router",
                "TUMBLR_AI_LIVE_ENABLED": "0",
                "TUMBLR_OPENROUTER_API_KEY": "test-only-secret",
                "TUMBLR_OPENROUTER_MODEL": "openrouter/free",
                "TUMBLR_AI_QUOTA_DB": "/test-only-private/quota.sqlite3",
            }, clear=False):
                status, body, _ = fetch(base + "/ai/status", TOKEN)
                self.assertEqual(status, 200)
                result = json.loads(body)
                self.assertEqual(result["providers"], ["openrouter"])
                self.assertFalse(result["live_enabled"])
                self.assertFalse(result["provider_verified"])
                self.assertTrue(result["configured"])
                self.assertNotIn(b"test-only-secret", body)
                self.assertNotIn(b"test-only-private", body)

    def test_build_stamps_commit_and_keeps_script_bytes(self):
        release = build_release(APP, self.tmp, SHA_A)
        html = (release / "index.html").read_text(encoding="utf-8")
        self.assertIn(SHA_A, html)
        self.assertNotIn("__TUMBLR_COMMIT__", html)
        self.assertEqual((release / "app.js").read_bytes(), (APP / "app.js").read_bytes())
        self.assertIn('id="oauth-status"', html)
        client=(release / "app.js").read_text(encoding="utf-8")
        self.assertIn('fetch("/oauth/status"', client)
        self.assertIn("oauthStatus.textContent=", client)
        self.assertIn('post({message:text})', client)
        self.assertIn('view.related_basis==="observed_cooccurring_tags"', client)
        self.assertIn("function showMoreRelated()", client)
        self.assertIn("until=Math.min(shown+8,view.related_tags.length)", client)
        self.assertIn("関連タグをさらに表示", client)
        for action in ("engagement.like","engagement.reblog","engagement.follow"):
            self.assertIn('selected_action:spec[0]',client)
            self.assertIn(action,client)
        meta = json.loads((release / "RELEASE.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["files"]["app.js"], hashlib.sha256((APP / "app.js").read_bytes()).hexdigest())

    def test_result_video_delivery_range_and_release_integrity(self):
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            for kind in ("win","lose"):
                url=base+"/participate/animation/"+kind+".mp4"
                expected=(APP/("result-"+kind+".mp4")).read_bytes()
                status,body,headers=fetch(url)
                self.assertEqual((status,body),(200,expected))
                self.assertEqual(headers["Content-Type"],"video/mp4")
                self.assertEqual(headers["Accept-Ranges"],"bytes")
                status,body,headers=fetch(url,headers={"Range":"bytes=0-1"})
                self.assertEqual((status,body),(206,expected[:2]))
                self.assertEqual(headers["Content-Range"],f"bytes 0-1/{len(expected)}")
                self.assertEqual(fetch(url,headers={"Range":"bytes=-10"})[1],expected[-10:])
                self.assertEqual(fetch(url,headers={"Range":"bytes=999999999-"} )[0],416)
                status,body,headers=fetch(url,method="HEAD")
                self.assertEqual((status,body),(200,b""))
                self.assertEqual(int(headers["Content-Length"]),len(expected))
                self.assertEqual(fetch(url+"?unexpected=1")[0],400)
            self.assertEqual(fetch(base+"/participate/animation/unknown.mp4")[0],404)
        # Older release manifests must remain rollback-capable.
        meta_path=release/"RELEASE.json"
        meta=json.loads(meta_path.read_text())
        for kind in ("win","lose"):
            name="result-"+kind+".mp4"
            del meta["files"][name]
            (release/name).unlink()
        meta_path.write_text(json.dumps(meta))
        build_release(APP,self.tmp,SHA_B)
        self.assertEqual(rollback_release(self.tmp),SHA_A)

    def test_install_manifest_public_but_owner_app_private(self):
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            status,body,headers=fetch(base+"/manifest.webmanifest")
            self.assertEqual(status,200)
            self.assertIn("application/manifest+json",headers["Content-Type"])
            self.assertEqual(headers["Cache-Control"],"no-store")
            manifest=json.loads(body)
            self.assertEqual(manifest["display"],"standalone")
            self.assertEqual(manifest["start_url"],"/")
            self.assertEqual(fetch(base+"/assistant-icon.svg")[0],200)
            self.assertEqual(fetch(base+"/")[0],401)
            self.assertEqual(fetch(base+"/app.js")[0],401)
            self.assertEqual(fetch(base+"/manifest.webmanifest?unexpected=1")[0],400)

    def test_existing_telegram_owner_adapter_is_available_to_app_bridge(self):
        class OwnerTelegram:
            def __init__(self):
                self.calls = []
            def perform(self, action, target, payload):
                self.calls.append((action, target))
                return {"verified": True, "status": "member_verified"}
        owner=OwnerTelegram()
        release=build_release(APP, self.tmp, SHA_A)
        with AppServer(release, TOKEN, telegram_adapter=owner) as server:
            self.assertIs(server.assistant.bridge.adapters["telegram"], owner)
            from tumblrkit.bridge import ActionRequest
            result=server.assistant.bridge.dispatch(
                ActionRequest("tg-existing", "telegram.check_membership", "g1"))
            self.assertEqual(result.state, "completed")
            self.assertEqual(owner.calls, [
                ("telegram.check_membership", "g1")])
        with AppServer(release, TOKEN) as server:
            self.assertNotIn("telegram", server.assistant.bridge.adapters)

    def test_screen_requires_token_and_health_has_no_screen(self):
        build_release(APP, self.tmp, SHA_A)
        with AppServer(self.tmp / "current", TOKEN) as server:
            base = f"http://127.0.0.1:{server.port}"
            status, body, _ = fetch(base + "/healthz")
            self.assertEqual(status, 200)
            payload = json.loads(body)
            self.assertEqual(payload["commit"], SHA_A)
            self.assertNotIn(b"<form", body)
            status, body, _ = fetch(base + "/")
            self.assertEqual(status, 401)
            self.assertNotIn(b"id=\"chat-form\"", body)
            status, body, _ = fetch(base + "/", TOKEN)
            self.assertEqual(status, 200)
            self.assertIn(b"id=\"chat-form\"", body)
            self.assertIn(SHA_A.encode(), body)
            status, _, _ = fetch(base + "/app.js", "wrong-access-token")
            self.assertEqual(status, 401)
            status, _, _ = fetch(base + "/styles.css?token=" + TOKEN)
            self.assertEqual(status, 400)

    def test_owner_referral_management_never_issues_public_join_url(self):
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            from tumblrkit.core import connect,create_campaign
            from contextlib import closing
            with closing(connect(str(server.httpd.draft_store.path))) as db:
                from tumblrkit.campaign_runtime import CampaignContest
                create_campaign(db,"legacy-only","Historical",{})
                CampaignContest(db,clock=lambda:1000).create("recruit","Campaign",deadline=2000,winners=1)
            request={"action":"issue","campaign_id":"recruit","referrer_id":"alice"}
            self.assertEqual(fetch(base+"/referrals",method="POST",
                                   data=json.dumps(request).encode(),
                                   headers={"Content-Type":"application/json"})[0],401)
            def submit(body):
                return fetch(base+"/referrals",TOKEN,method="POST",
                             data=json.dumps(body).encode(),
                             headers={"Content-Type":"application/json"})
            status,raw,_=submit(dict(request,campaign_id="legacy-only"))
            self.assertEqual(status,400,raw)
            self.assertEqual(json.loads(raw)["error"],"referral_campaign_required")
            status,raw,_=submit(request)
            self.assertEqual(status,200,raw)
            result=json.loads(raw)
            self.assertTrue(result["referral_code"])
            self.assertNotIn("url",result)
            status,raw,_=submit({"action":"report","campaign_id":"recruit"})
            self.assertEqual(status,200,raw)
            self.assertEqual(json.loads(raw)["referrers"][0]["verified_members"],0)
            status,raw,_=submit({"action":"revoke","campaign_id":"recruit","referrer_id":"alice"})
            self.assertEqual(status,200,raw)
            self.assertEqual(json.loads(raw)["state"],"revoked")
            self.assertEqual(submit(request)[0],400)

    def test_owner_schedules_existing_draft_without_provider_call(self):
        import time
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            stored=server.httpd.draft_store.save("公開予定の本文")
            digest=hashlib.sha256(stored["text"].encode("utf-8")).hexdigest()
            payload={"action":"queue","draft_id":stored["id"],
                     "publish_at":int(time.time())+3600,
                     "expected_digest":digest}
            status,raw,_=fetch(base+"/schedules",TOKEN,method="POST",
                               data=json.dumps(payload).encode("utf-8"),
                               headers={"Content-Type":"application/json"})
            self.assertEqual(status,200,raw)
            scheduled=json.loads(raw)["schedule_id"]
            status,raw,_=fetch(base+"/schedules",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(raw)["schedules"][0]["schedule_id"],scheduled)
            self.assertEqual(json.loads(raw)["schedules"][0]["state"],"pending")
            self.assertEqual(fetch(base+"/schedules")[0],401)
            old=payload["publish_at"]
            def change(at,expected):
                return fetch(base+"/schedules",TOKEN,method="POST",
                    data=json.dumps({"action":"reschedule","schedule_id":scheduled,"publish_at":at,
                                     "expected_digest":digest,"expected_at":expected}).encode("utf-8"),
                    headers={"Content-Type":"application/json"})
            self.assertEqual(change(old+60,old)[0],200)
            status,raw,_=change(old+120,old)
            self.assertEqual(status,400)
            self.assertEqual(json.loads(raw)["error"],"schedule_time_changed")
            self.assertEqual(server.httpd.scheduler.list()[0]["publish_at"],old+60)
            self.assertEqual(change(old+120,True)[0],400)
            self.assertEqual(change(old+120,old+60)[0],200)
            payload={"action":"cancel","schedule_id":scheduled}
            status,raw,_=fetch(base+"/schedules",TOKEN,method="POST",
                               data=json.dumps(payload).encode("utf-8"),
                               headers={"Content-Type":"application/json"})
            self.assertEqual(status,200,raw)
            self.assertTrue(json.loads(raw)["cancelled"])
            self.assertEqual(server.httpd.scheduler.list()[0]["state"],"cancelled")

    def test_owner_http_keeps_original_buttons_through_confirmation(self):
        from tumblrkit.assistant import Assistant
        from tumblrkit.bridge import Bridge
        from tumblrkit.cm_links import CMRegistry
        from tumblrkit.telegram_bridge_client import LocalTelegramOwner
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            key=Path(folder)/"cm-owner-key"
            key.write_text("x"*40)
            cm_path=Path(folder)/"owner-drafts.sqlite3"
            with sqlite3.connect(cm_path) as db:
                cm=CMRegistry(db)
                cm.add("sponsor","スポンサー","https://sponsor.example")
            calls=[]
            def transport(data):
                calls.append(data)
                if data["action"]=="lookup":return {"verified":False}
                if data["action"]=="publish":return {"verified":True,"message_id":"25"}
                if data["action"]=="readback":
                    recorded=next(x for x in calls if x["action"]=="publish")
                    return {"verified":True,"inline_keyboard":
                            recorded.get("buttons",[])+recorded.get("cm_buttons",[])}
                raise AssertionError(data)
            owner=LocalTelegramOwner(key,transport=transport,cm_store_path=cm_path)
            assistant=Assistant(bridge=Bridge({"telegram":owner}),providers=[])
            release=build_release(APP,self.tmp,SHA_A)
            with AppServer(release,TOKEN,assistant=assistant) as server:
                base=f"http://127.0.0.1:{server.port}"
                keyboard=[[{"text":"応募","url":"https://example.org/entry"}]]
                data={"selected_action":"telegram.publish_announcement",
                      "selected_target":"100","message":"告知 対象: 100\n本文: お知らせ",
                      "existing_buttons":keyboard}
                headers={"Content-Type":"application/json"}
                status,raw,_=fetch(base+"/assistant",TOKEN,method="POST",
                                   data=json.dumps(data).encode(),headers=headers)
                self.assertEqual(status,200,raw)
                preview=json.loads(raw)
                self.assertEqual(preview["state"],"confirmation_required")
                self.assertIn("応募",preview["text"])
                self.assertEqual(calls,[])
                status,raw,_=fetch(base+"/assistant",TOKEN,method="POST",
                    data=json.dumps({"confirm":True,
                                     "request_id":preview["request_id"]}).encode(),headers=headers)
                self.assertEqual(status,200,raw)
                self.assertEqual(json.loads(raw)["state"],"completed")
                posted=next(x for x in calls if x["action"]=="publish")
                self.assertEqual(posted["buttons"],keyboard)
                with sqlite3.connect(cm_path) as db:
                    self.assertEqual(CMRegistry(db).select("100")[0]["id"],"sponsor")

    def test_catalog_action_http_cannot_bypass_bridge_confirmation(self):
        class Existing:
            def __init__(self):self.calls=[]
            def preview(self,action,target):
                return {"blog":"owner","title":"保存済み候補"}
            def perform(self,action,target,payload):
                self.calls.append((action,target))
                return {"verified":True}
        from tumblrkit.assistant import Assistant
        from tumblrkit.bridge import Bridge
        owner=Existing()
        assistant=Assistant(bridge=Bridge({"engagement":owner}),providers=[])
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN,assistant=assistant) as server:
            base=f"http://127.0.0.1:{server.port}"
            payload={"catalog_action":"engagement.01","selected_target":"blog:123"}
            def submit(data):
                status,raw,_=fetch(base+"/assistant",TOKEN,method="POST",
                    data=json.dumps(data).encode("utf-8"),
                    headers={"Content-Type":"application/json"})
                return status,json.loads(raw)
            status,proposal=submit(payload)
            self.assertEqual(status,200)
            self.assertEqual(proposal["state"],"confirmation_required")
            self.assertEqual(owner.calls,[])
            status,finished=submit({"confirm":True,"request_id":proposal["request_id"]})
            self.assertEqual(status,200)
            self.assertEqual(finished["state"],"completed")
            self.assertEqual(owner.calls,[("engagement.like","blog:123")])
            status,missing=submit({"catalog_action":"campaign.07","selected_target":"campaign"})
            self.assertEqual(status,200)
            self.assertEqual(missing["state"],"not_connected")

    def test_owner_can_read_exact_original_79_action_catalog(self):
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            self.assertEqual(fetch(base+"/action-catalog")[0],401)
            status,body,_=fetch(base+"/action-catalog",TOKEN)
            self.assertEqual(status,200)
            data=json.loads(body)
            self.assertEqual(data["total"],79)
            self.assertEqual(data["status"],"design_index")
            self.assertEqual(data["actions"][0]["id"],"account.01")
            self.assertEqual(data["actions"][-1]["id"],"analytics.11")
            self.assertNotIn("verified",data)
            self.assertNotIn("executed",data)

    def test_saved_image_is_downloaded_with_original_safe_mime(self):
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            ident="a"*32
            output=server.httpd.media_save.root/(ident+".png")
            output.write_bytes(b"\x89PNG\r\n\x1a\n"+b"image-only")
            output.chmod(0o600)
            class ExistingMedia:
                def file(self,job_id):
                    if job_id!=ident:
                        raise ValueError("invalid")
                    return output
            server.httpd.media_save=ExistingMedia()
            self.assertEqual(fetch(base+"/media/file/"+ident)[0],401)
            status,body,headers=fetch(base+"/media/file/"+ident,TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(headers["Content-Type"],"image/png")
            self.assertIn(ident+".png",headers["Content-Disposition"])
            self.assertTrue(body.startswith(b"\x89PNG"))

    def test_follower_history_and_snapshot_require_owner_oauth(self):
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            self.assertEqual(fetch(base+"/analytics/followers")[0],401)
            status,raw,_=fetch(base+"/analytics/followers",TOKEN)
            self.assertEqual(status,409,raw)
            self.assertIn(b"analytics_oauth_not_connected",raw)
            data=json.dumps({"action":"snapshot"}).encode("utf-8")
            self.assertEqual(fetch(base+"/analytics/followers",method="POST",
                                   data=data,headers={"Content-Type":"application/json"})[0],401)
            self.assertEqual(fetch(base+"/analytics/followers",TOKEN,method="POST",
                                   data=data,headers={"Content-Type":"application/json",
                                                     "Origin":"https://unrelated.example"})[0],403)
            status,raw,_=fetch(base+"/analytics/followers",TOKEN,method="POST",
                               data=data,headers={"Content-Type":"application/json"})
            self.assertEqual(status,409,raw)
            self.assertIn(b"analytics_oauth_not_connected",raw)

    def test_follower_snapshot_preserves_fixed_error_codes_without_leaking_details(self):
        from unittest.mock import patch
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            data=json.dumps({"action":"snapshot"}).encode("utf-8")
            for error,expected in (
                ("tumblr_auth_expired","tumblr_auth_expired"),
                ("oauth_credential_file_unavailable","oauth_credential_file_unavailable"),
                ("tumblr_budget_exhausted","tumblr_budget_exhausted"),
                ("analytics_private_detail","analytics_snapshot_unavailable"),
                ("arbitrary provider response","analytics_snapshot_unavailable"),
            ):
                with patch("tumblrkit.follower_analytics.FollowerAnalytics.snapshot",
                           side_effect=ValueError(error)):
                    status,raw,_=fetch(base+"/analytics/followers",TOKEN,method="POST",
                                       data=data,headers={"Content-Type":"application/json"})
                    self.assertEqual(status,409)
                    self.assertEqual(json.loads(raw),{"error":expected})

    def test_claim_ticket_is_owner_only_one_time_and_never_in_listing(self):
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            from tumblrkit.core import connect
            from tumblrkit.campaign_runtime import CampaignContest
            from contextlib import closing
            with closing(connect(str(server.httpd.draft_store.path))) as db:
                manager=CampaignContest(db,clock=lambda:1000,eligibility=lambda *_:True)
                manager.create("lottery","Prize",deadline=1100,winners=1)
                manager.enter("lottery","42")
                manager.clock=lambda:1100
                manager.draw("lottery")
                # App API uses real system clock, so the stored claim deadline
                # must represent a future moment for this offline HTTP test.
                db.execute(
                    "UPDATE campaign_entries SET claim_deadline=? "
                    "WHERE campaign_id=?",(4_000_000_000,"lottery"))
                db.commit()
            body={"action":"issue_claim","campaign_id":"lottery","applicant_id":"42"}
            encoded=json.dumps(body).encode("utf-8")
            headers={"Content-Type":"application/json"}
            self.assertEqual(fetch(base+"/campaigns",method="POST",
                                   data=encoded,headers=headers)[0],401)
            status,raw,_=fetch(base+"/campaigns",TOKEN,method="POST",
                               data=encoded,headers=headers)
            self.assertEqual(status,200,raw)
            ticket=json.loads(raw)["claim_ticket"]
            status,raw,_=fetch(base+"/campaigns",TOKEN,method="POST",
                data=json.dumps({"action":"entries","campaign_id":"lottery"}).encode(),
                headers=headers)
            self.assertEqual(status,200)
            self.assertNotIn(ticket,raw.decode())
            redeemed={"action":"redeem_claim","campaign_id":"lottery",
                      "applicant_id":"42","claim_ticket":ticket}
            status,raw,_=fetch(base+"/campaigns",TOKEN,method="POST",
                data=json.dumps(redeemed).encode(),headers=headers)
            self.assertEqual(status,200,raw)
            self.assertEqual(json.loads(raw)["status"],"claimed")
            status,raw,_=fetch(base+"/campaigns",TOKEN,method="POST",
                data=json.dumps(redeemed).encode(),headers=headers)
            self.assertEqual(status,400)

    def test_owner_notification_view_is_local_and_not_delivered(self):
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            from tumblrkit.core import connect
            from tumblrkit.campaign_runtime import CampaignContest
            from contextlib import closing
            dbpath=str(server.httpd.draft_store.path)
            with closing(connect(dbpath)) as db:
                clock=[1000]
                manager=CampaignContest(
                    db,clock=lambda:clock[0],eligibility=lambda *_:True)
                manager.create("local-notice","Prize",deadline=1100,winners=1)
                manager.enter("local-notice","42")
                clock[0]=1100
                manager.draw("local-notice")
            payload={"action":"notices","campaign_id":"local-notice"}
            status,raw,_=fetch(base+"/campaigns",TOKEN,method="POST",
                data=json.dumps(payload).encode(),
                headers={"Content-Type":"application/json"})
            self.assertEqual(status,200,raw)
            notices=json.loads(raw)["notices"]
            self.assertEqual(len(notices),1)
            self.assertEqual(notices[0]["state"],"pending")
            self.assertIsNone(notices[0]["message_ref"])
            self.assertEqual(fetch(base+"/campaigns",method="POST",
                data=json.dumps(payload).encode(),
                headers={"Content-Type":"application/json"})[0],401)

    def test_owner_campaign_and_referral_use_existing_verified_gate_adapter(self):
        release=build_release(APP,self.tmp,SHA_A)
        class ExistingGate:
            def __init__(self):self.calls=[]
            def perform(self,action,target,payload):
                self.calls.append((action,target))
                return {"verified":action=="telegram.check_membership" and
                        target=="123:42"}
        gate=ExistingGate()
        with AppServer(release,TOKEN,telegram_adapter=gate) as server:
            base=f"http://127.0.0.1:{server.port}"
            def submit(path,payload):
                status,raw,_=fetch(base+path,TOKEN,method="POST",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type":"application/json"})
                return status,json.loads(raw)
            import time
            status,created=submit("/campaigns",{
                "action":"create","campaign_id":"gate-campaign",
                "prize":"賞品","deadline":int(time.time())+3600,
                "winners":1,"claim_seconds":3600,"gate_topic_id":"123"})
            self.assertEqual(status,200,created)
            status,configured=submit("/campaigns",{
                "action":"configure","campaign_id":"gate-campaign",
                "deadline":int(time.time())+7200,"winners":2,
                "claim_seconds":600,"gate_topic_id":"123"})
            self.assertEqual(status,200,configured)
            self.assertEqual(configured["winners"],2)
            status,denied=submit("/campaigns",{
                "action":"enter","campaign_id":"gate-campaign","applicant_id":"77"})
            self.assertEqual(status,409)
            status,accepted=submit("/campaigns",{
                "action":"enter","campaign_id":"gate-campaign","applicant_id":"42"})
            self.assertEqual(status,200,accepted)
            self.assertEqual(accepted["state"],"entered")
            status,locked=submit("/campaigns",{
                "action":"configure","campaign_id":"gate-campaign",
                "deadline":int(time.time())+9300,"winners":1,
                "claim_seconds":600,"gate_topic_id":"456"})
            self.assertEqual(status,400,locked)
            self.assertEqual(locked["error"],"campaign_terms_locked")
            status,inspection=submit("/campaigns",{
                "action":"audit","campaign_id":"gate-campaign","limit":20})
            self.assertEqual(status,200,inspection)
            self.assertEqual(inspection["total_entries"],1)
            self.assertEqual(inspection["entries"],[
                {"applicant_id":"42","gate_state":"verified"}])
            self.assertFalse(inspection["mutated"])
            status,invalid_audit=submit("/campaigns",{
                "action":"audit","campaign_id":"gate-campaign","limit":21})
            self.assertEqual(status,400,invalid_audit)
            status,expiry=submit("/campaigns",{
                "action":"expiries","campaign_id":"gate-campaign"})
            self.assertEqual(status,200,expiry)
            self.assertEqual(expiry["due_unclaimed"],[])
            self.assertEqual(expiry["state"],"open")
            self.assertFalse(expiry["promotion_executed"])
            status,tier=submit("/referrals",{
                "action":"set_tier","campaign_id":"gate-campaign",
                "threshold":2,"reward":"紹介特典"})
            self.assertEqual(status,200,tier)
            self.assertEqual(tier["threshold"],2)
            status,referral=submit("/referrals",{
                "action":"issue","campaign_id":"gate-campaign","referrer_id":"10"})
            self.assertEqual(status,200,referral)
            status,locked_tier=submit("/referrals",{
                "action":"set_tier","campaign_id":"gate-campaign",
                "threshold":3,"reward":"変更不可"})
            self.assertEqual(status,400,locked_tier)
            self.assertEqual(locked_tier["error"],"referral_tiers_locked")
            status,verified=submit("/referrals",{
                "action":"confirm","campaign_id":"gate-campaign",
                "member_id":"42","referral_code":referral["referral_code"]})
            self.assertEqual(status,200,verified)
            self.assertEqual(verified["state"],"verified")
            self.assertIn(("telegram.check_membership","123:42"),gate.calls)
            self.assertIn(("telegram.check_membership","123:77"),gate.calls)

    def test_owner_campaign_management_uses_existing_private_db(self):
        release=build_release(APP, self.tmp, SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            self.assertEqual(fetch(base+"/campaigns")[0],401)
            payload={"action":"create","campaign_id":"cm-campaign",
                     "prize":"景品","deadline":4_000_000_000,
                     "winners":1,"claim_seconds":3600}
            status,raw,_=fetch(
                base+"/campaigns",TOKEN,method="POST",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type":"application/json"})
            self.assertEqual(status,200,raw)
            self.assertIn("seed_commitment",json.loads(raw))
            status,raw,_=fetch(base+"/campaigns",TOKEN)
            self.assertEqual(status,200,raw)
            record=json.loads(raw)["campaigns"]
            self.assertEqual(record[0]["campaign_id"],"cm-campaign")
            self.assertNotIn("seed",record[0])
            self.assertEqual(record[0]["entries"],0)
            self.assertTrue((self.tmp/"data"/"drafts.sqlite3").is_file())
            status,_,_=fetch(base+"/campaigns",method="POST",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type":"application/json"})
            self.assertEqual(status,401)
            status,_,_=fetch(base+"/campaigns",TOKEN,method="POST",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type":"application/json",
                         "Origin":"https://forged.example"})
            self.assertEqual(status,403)

    def test_dashboard_owner_only_and_real_aggregate_without_sensitive_fields(self):
        import sqlite3
        from tumblrkit.core import connect
        from tumblrkit.campaign_runtime import CampaignContest
        from tumblrkit.privacy_requests import SCHEMA
        from contextlib import closing
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN) as server:
            base=f"http://127.0.0.1:{server.port}"
            self.assertEqual(fetch(base+"/admin")[0],401)
            self.assertEqual(fetch(base+"/admin/summary")[0],401)
            status,html,_=fetch(base+"/admin",TOKEN)
            self.assertEqual(status,200)
            self.assertIn(b'id="admin-dashboard"',html)
            self.assertIn(b'id="chat-form"',html)
            self.assertNotIn(b'id="layout-toggle"',html)
            for alias in ("/","/admin/","/index.html"):
                code,other,_=fetch(base+alias,TOKEN)
                self.assertEqual(code,200)
                self.assertEqual(other,html)
            self.assertEqual(fetch(base+"/admin/")[0],401)
            self.assertEqual(fetch(base+"/admin/summary?other=1",TOKEN)[0],400)
            with closing(connect(str(server.httpd.draft_store.path))) as db:
                owner=CampaignContest(db)
                owner.create("dashboard-test","景品",deadline=4_000_000_000,winners=2,campaign_title="実データ検証")
                with db:
                    db.executemany("INSERT INTO campaign_entries(campaign_id,applicant_id,entered_at,status) VALUES(?,?,?,?)",
                       [("dashboard-test","applicant-1",10,"winner"),("dashboard-test","applicant-2",11,"entered")])
                    db.execute(SCHEMA)
                    db.execute("INSERT INTO privacy_rights_requests(id,receipt_digest,kind,detail,created_at) VALUES(?,?,?,?,?)",
                               ("request","private-digest","disclosure","PRIVATE_DETAIL",10))
            status,raw,_=fetch(base+"/admin/summary",TOKEN)
            self.assertEqual(status,200,raw)
            data=json.loads(raw)
            row=data["campaigns"][0]
            self.assertEqual((row["title"],row["entries"],row["winners"],row["planned_winners"]),
                             ("実データ検証",2,1,2))
            self.assertEqual(row["shipping_pending"],0)
            self.assertIsNone(row["shipped"])
            self.assertEqual([x["applicant_id"] for x in row["recent"]],["applicant-2","applicant-1"])
            self.assertEqual(data["privacy_pending"],1)
            self.assertNotIn(b"PRIVATE_DETAIL",raw)
            self.assertNotIn(b"private-digest",raw)
            self.assertNotIn(b'"seed"',raw)
            self.assertNotIn(b'"address"',raw)
            self.assertNotIn(b'"email"',raw)

    def test_session_cookie_opens_the_screen_once(self):
        build_release(APP, self.tmp, SHA_A)
        with AppServer(self.tmp / "current", TOKEN) as server:
            base = f"http://127.0.0.1:{server.port}"
            status, _, headers = fetch(
                base + "/session",
                method="POST",
                data=b"token=" + TOKEN.encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            self.assertEqual(status, 204)
            cookie = headers["Set-Cookie"].split(";", 1)[0]
            status, body, _ = fetch(base + "/app.js", headers={"Cookie": cookie})
            self.assertEqual(status, 200)
            self.assertIn(b'fetch("/assistant"', body)
            self.assertNotIn(b"https://", body)
            self.assertNotIn(b"localStorage", body)

    def test_oauth_routes_require_owner_and_state_and_never_return_tokens(self):
        import os
        import http.client
        from urllib.parse import parse_qs, urlsplit
        from tumblrkit.account_runtime import OwnerOAuth
        from test_account_runtime import FakeTransport
        build_release(APP, self.tmp, SHA_A)
        secret_dir = self.tmp / "private-oauth"
        secret_dir.mkdir(mode=0o700)
        os.chmod(secret_dir, 0o700)
        for name, value in (("consumer-key", "test-consumer-key-123"), ("client-secret", "test-consumer-secret-123")):
            path = secret_dir / name
            path.write_text(value)
            os.chmod(path, 0o600)
        account = OwnerOAuth(secret_dir, "recruitment", FakeTransport())
        with AppServer(self.tmp / "current", TOKEN) as server:
            server.httpd.owner_oauth = account
            base = "http://127.0.0.1:" + str(server.port)
            status, _, _ = fetch(base + "/oauth/status")
            self.assertEqual(status, 401)
            status, _, _ = fetch(base + "/oauth/start", method="POST", data=b"")
            self.assertEqual(status, 401)
            status, body, _ = fetch(base + "/oauth/start", TOKEN, method="POST",
                                    data=b"", headers={"Origin": base})
            self.assertEqual(status, 200)
            url = json.loads(body)["authorize_url"]
            query = parse_qs(urlsplit(url).query)
            state = query["state"][0]
            status, body, _ = fetch(base + "/oauth/callback?state=wrong&code=valid")
            self.assertEqual(status, 400)
            status, body, _ = fetch(base + "/oauth/callback?state=" + state + "&code=valid")
            self.assertEqual(status, 200)
            self.assertNotIn(b"initial-access-token", body)
            status, body, _ = fetch(base + "/oauth/status", TOKEN)
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(body)["connected"])
            # After a real OAuth callback both publishing and Engagement
            # adapters must be rebound to this *same* verified owner; a
            # disconnected class name is not implementation.
            self.assertIn("tumblr",server.httpd.assistant.bridge.adapters)
            self.assertIn("engagement",server.httpd.assistant.bridge.adapters)
            owner=server.httpd.assistant.bridge.adapters["tumblr"]
            engage=server.httpd.assistant.bridge.adapters["engagement"]
            self.assertIs(owner.engagement,engage)
            self.assertEqual(engage.owner,"recruitment")
            self.assertEqual(engage.store.path,
                             secret_dir / "discovery.sqlite3")
            status, _, _ = fetch(base + "/oauth/callback?state=" + state + "&code=valid")
            self.assertEqual(status, 400)
            disconnect=json.dumps({"confirmation":"disconnect_local_tumblr"}).encode()
            status,_,_=fetch(base+"/oauth/disconnect",method="POST",
                             data=disconnect,headers={"Content-Type":"application/json",
                                                      "Origin":base})
            self.assertEqual(status,401)
            status,_,_=fetch(base+"/oauth/disconnect",TOKEN,method="POST",
                             data=disconnect,headers={"Content-Type":"application/json",
                                                      "Origin":"https://attacker.invalid"})
            self.assertEqual(status,403)
            status,_,_=fetch(base+"/oauth/disconnect",TOKEN,method="POST",
                             data=json.dumps({"confirmation":"skip"}).encode(),
                             headers={"Content-Type":"application/json","Origin":base})
            self.assertEqual(status,400)
            status,body,_=fetch(base+"/oauth/disconnect",TOKEN,method="POST",
                             data=disconnect,headers={"Content-Type":"application/json",
                                                      "Origin":base})
            self.assertEqual(status,200,body)
            self.assertEqual(json.loads(body)["tumblr_remote_revocation"],"not_performed")
            self.assertFalse(account.store.tokens.exists())
            self.assertFalse(account.store.access.exists())
            status,body,_=fetch(base+"/oauth/status",TOKEN)
            self.assertEqual(status,200)
            self.assertFalse(json.loads(body)["connected"])

    def test_discovery_cache_and_exclusions_are_owner_only_and_offline(self):
        import os
        from tumblrkit.discovery_store import DiscoveryStore
        build_release(APP, self.tmp, SHA_A)
        private = self.tmp / "discovery-private"
        private.mkdir(mode=0o700)
        os.chmod(private,0o700)
        with AppServer(self.tmp / "current", TOKEN) as server:
            server.httpd.discovery_store = DiscoveryStore(private / "state.sqlite3")
            base = f"http://127.0.0.1:{server.port}"
            status,_,_ = fetch(base + "/discovery/candidates")
            self.assertEqual(status,401)
            status,body,_ = fetch(base + "/discovery/candidates",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["posts"],[])
            exclusion=json.dumps({"blog":"example"}).encode()
            status,_,_ = fetch(base + "/discovery/exclude",method="POST",data=exclusion,
                               headers={"Content-Type":"application/json","Origin":base})
            self.assertEqual(status,401)
            status,_,_ = fetch(base + "/discovery/exclude",TOKEN,method="POST",data=exclusion,
                               headers={"Content-Type":"application/json","Origin":"https://evil.invalid"})
            self.assertEqual(status,403)
            status,body,_ = fetch(base + "/discovery/exclude",TOKEN,method="POST",data=exclusion,
                                  headers={"Content-Type":"application/json","Origin":base})
            self.assertEqual(status,200)
            self.assertTrue(json.loads(body)["excluded"])
            self.assertEqual(server.httpd.discovery_store.excluded_blogs(),{"example"})
            status,_,_=fetch(base+"/discovery/excluded")
            self.assertEqual(status,401)
            status,body,_=fetch(base+"/discovery/excluded",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["blogs"],["example"])
            status,_,_=fetch(base+"/discovery/include",TOKEN,method="POST",
                data=exclusion,headers={"Content-Type":"application/json",
                                        "Origin":"https://evil.invalid"})
            self.assertEqual(status,403)
            status,body,_=fetch(base+"/discovery/include",TOKEN,method="POST",
                data=exclusion,headers={"Content-Type":"application/json","Origin":base})
            self.assertEqual(status,200,body)
            self.assertTrue(json.loads(body)["refresh_required"])
            self.assertEqual(server.httpd.discovery_store.excluded_blogs(),set())
            status,_,_=fetch(base+"/discovery/include",TOKEN,method="POST",
                data=exclusion,headers={"Content-Type":"application/json","Origin":base})
            self.assertEqual(status,400)

    def test_discovery_one_post_recheck_is_owner_only_and_offline(self):
        import os
        from tumblrkit.discovery_store import DiscoveryStore
        from tumblrkit.tumblr_read import TumblrReadAdapter
        from tumblrkit.bridge import Bridge
        from tumblrkit.assistant import Assistant
        class Stub:
            def __init__(self):
                self.calls=[]
                self.results=[
                    {"meta":{"status":200},"response":{"posts":[{"id_string":"123","blog_name":"one"}]}},
                    ValueError("tumblr_post_unavailable"),
                ]
            def get(self,path,token):
                self.calls.append(path)
                output=self.results.pop(0)
                if isinstance(output,BaseException): raise output
                return output
        private=self.tmp/"private-discovery"
        private.mkdir(mode=0o700)
        os.chmod(private,0o700)
        tokenfile=private/"access-token"
        tokenfile.write_text("nonreal-dummy-oauth-token")
        os.chmod(tokenfile,0o600)
        store=DiscoveryStore(private/"discovery.sqlite3")
        store.save_page("tag:test",[{"name":"one","url":"https://one.tumblr.com"}],[
            {"candidate_id":"one:123","blog":"one","post_id":"123",
             "url":"https://one.tumblr.com/post/123","title":"test","type":"text",
             "date":"","thumbnail_url":"","text_excerpt":"","tags":[],
             "note_count":0,"media_refs":[]},
        ],1,complete=True)
        stub=Stub()
        assistant=Assistant(bridge=Bridge({"tumblr":TumblrReadAdapter("owner",tokenfile,transport=stub)}),providers=[])
        build_release(APP,self.tmp,SHA_A)
        with AppServer(self.tmp/"current",TOKEN,assistant=assistant) as server:
            base=f"http://127.0.0.1:{server.port}"
            uri=base+"/discovery/recheck"
            payload=json.dumps({"candidate_id":"one:123"}).encode()
            headers={"Content-Type":"application/json","Origin":base}
            status,_,_=fetch(uri,method="POST",data=payload,headers=headers)
            self.assertEqual(status,401)
            status,_,_=fetch(uri,TOKEN,method="POST",data=payload,
                             headers={"Content-Type":"application/json","Origin":"https://attacker.invalid"})
            self.assertEqual(status,403)
            self.assertEqual(stub.calls,[])
            status,body,_=fetch(uri,TOKEN,method="POST",data=payload,headers=headers)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["state"],"visible")
            self.assertEqual(len(stub.calls),1)
            status,body,_=fetch(uri,TOKEN,method="POST",data=payload,headers=headers)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["state"],"unavailable")
            self.assertEqual(len(stub.calls),2)
            self.assertEqual(store.read_candidates(),[])

    def test_engagement_history_http_owner_only_bounded(self):
        from tumblrkit.assistant import Assistant
        from tumblrkit.bridge import Bridge
        class ExistingReceipts:
            def __init__(self):
                self.calls=[]
            def history(self,offset,limit):
                self.calls.append((offset,limit))
                return {"verified":True,"total":1,"offset":offset,"limit":limit,
                        "items":[{"action":"engagement.like","target":"alpha:1",
                                  "state":"verified","provider_post_id":"1",
                                  "updated_at":100}]}
        owner=ExistingReceipts()
        assistant=Assistant(bridge=Bridge({"engagement":owner}),providers=[])
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN,assistant=assistant) as server:
            base=f"http://127.0.0.1:{server.port}"
            status,_,_=fetch(base+"/engagement/history")
            self.assertEqual(status,401)
            status,body,_=fetch(base+"/engagement/history?offset=0&limit=1",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["items"][0]["state"],"verified")
            self.assertEqual(owner.calls,[(0,1)])
            for path in ("/engagement/history?limit=0",
                         "/engagement/history?limit=101",
                         "/engagement/history?unknown=1",
                         "/engagement/history?offset=0&offset=2"):
                status,_,_=fetch(base+path,TOKEN)
                self.assertEqual(status,400)

    def test_analytics_period_comparison_requires_owner_and_valid_period(self):
        from tumblrkit.analytics_runtime import AnalyticsAdapter
        from tumblrkit.discovery_store import DiscoveryStore
        from tumblrkit.assistant import Assistant
        from tumblrkit.bridge import Bridge
        import os
        private=self.tmp/"analytics-private"
        private.mkdir(mode=0o700)
        os.chmod(private,0o700)
        store=DiscoveryStore(private/"discovery.sqlite3")
        store.save_page("tag:analytics",[
            {"name":"alpha","url":"https://alpha.tumblr.com"}],[{
                "candidate_id":"alpha:123","blog":"alpha","post_id":"123",
                "url":"https://alpha.tumblr.com/post/123","title":"observed",
                "type":"image","date":"","thumbnail_url":"","text_excerpt":"",
                "tags":[],"note_count":0,"media_refs":[],
            }],1,complete=True)
        adapter=AnalyticsAdapter(store)
        assistant=Assistant(bridge=Bridge({"analytics":adapter}),providers=[])
        release=build_release(APP,self.tmp,SHA_A)
        with AppServer(release,TOKEN,assistant=assistant) as server:
            base=f"http://127.0.0.1:{server.port}"
            status,_,_=fetch(base+"/analytics/compare?period=week")
            self.assertEqual(status,401)
            status,body,_=fetch(base+"/analytics/compare?period=week",TOKEN)
            self.assertEqual(status,200)
            result=json.loads(body)
            self.assertTrue(result["verified"])
            self.assertEqual(result["current"]["new_candidates"],1)
            self.assertEqual(result["previous"]["new_candidates"],0)
            status,_,_=fetch(base+"/analytics/post?candidate_id=alpha%3A123")
            self.assertEqual(status,401)
            status,body,_=fetch(base+"/analytics/post?candidate_id=alpha%3A123",TOKEN)
            self.assertEqual(status,200)
            post=json.loads(body)
            self.assertTrue(post["verified"])
            self.assertEqual(post["candidate_id"],"alpha:123")
            self.assertEqual(post["confirmed_own_actions"],[])
            for invalid in ("/analytics/post","/analytics/post?candidate_id=bad",
                            "/analytics/post?candidate_id=alpha%3A123&candidate_id=alpha%3A124"):
                status,_,_=fetch(base+invalid,TOKEN)
                self.assertEqual(status,400)
            status,_,_=fetch(base+"/analytics/report?period=week")
            self.assertEqual(status,401)
            status,report,headers=fetch(base+"/analytics/report?period=week",TOKEN)
            self.assertEqual(status,200)
            self.assertTrue(report.startswith(chr(0xfeff).encode("utf-8")))
            self.assertIn(b"metric,value,period,basis",report)
            for path in ("/analytics/report","/analytics/report?period=year",
                         "/analytics/report?period=week&period=month"):
                status,_,_=fetch(base+path,TOKEN)
                self.assertEqual(status,400)
            for path in ("/analytics/compare","/analytics/compare?period=all",
                         "/analytics/compare?period=week&period=today"):
                status,_,_=fetch(base+path,TOKEN)
                self.assertEqual(status,400)

    def test_library_http_owner_only_bulk_update_and_resume(self):
        import os
        from tumblrkit.discovery_store import DiscoveryStore
        from tumblrkit.library import Library
        private=self.tmp/"library-private"
        private.mkdir(mode=0o700)
        os.chmod(private,0o700)
        store=DiscoveryStore(private/"discovery.sqlite3")
        store.save_page("tag:test",[{"name":"alpha","url":"https://alpha.tumblr.com"}],[{
            "candidate_id":"alpha:123","blog":"alpha","post_id":"123",
            "url":"https://alpha.tumblr.com/post/123","title":"test image",
            "type":"image","date":"","thumbnail_url":"","text_excerpt":"",
            "tags":[],"note_count":0,"media_refs":[{"url":"https://64.media.tumblr.com/photo.jpg","type":"image"}],
        }],1,complete=True)
        build_release(APP,self.tmp,SHA_A)
        with AppServer(self.tmp/"current",TOKEN) as server:
            server.httpd.library=Library(store)
            base=f"http://127.0.0.1:{server.port}"
            status,_,_=fetch(base+"/library")
            self.assertEqual(status,401)
            status,body,_=fetch(base+"/library",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["total"],1)
            self.assertEqual(len(json.loads(body)["items"][0]["media"]),1)
            status,body,_=fetch(base+"/library?query=alpha",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["total"],1)
            status,body,_=fetch(base+"/library?query=missing",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["total"],0)
            status,_,_=fetch(base+"/library?query=alpha&query=beta",TOKEN)
            self.assertEqual(status,400)
            status,_,_=fetch(base+"/library?query="+("a"*101),TOKEN)
            self.assertEqual(status,400)
            selected=json.dumps({"candidate_ids":["alpha:123"]}).encode()
            headers={"Content-Type":"application/json","Origin":base}
            status,_,_=fetch(base+"/library/selected",method="POST",
                             data=selected,headers=headers)
            self.assertEqual(status,401)
            status,_,_=fetch(base+"/library/selected",TOKEN,method="POST",
                             data=selected,headers={"Content-Type":"application/json",
                                                    "Origin":"https://attacker.invalid"})
            self.assertEqual(status,403)
            status,body,_=fetch(base+"/library/selected",TOKEN,method="POST",
                                data=selected,headers=headers)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["items"][0]["candidate_id"],"alpha:123")
            self.assertEqual(len(json.loads(body)["items"][0]["media"]),1)
            status,_,_=fetch(base+"/library/selected",TOKEN,method="POST",
                             data=json.dumps({"candidate_ids":["alpha:999"]}).encode(),
                             headers=headers)
            self.assertEqual(status,400)
            update=json.dumps({"candidate_ids":["alpha:123"],"field":"favorite","value":True}).encode()
            headers={"Content-Type":"application/json","Origin":base}
            status,_,_=fetch(base+"/library/update",method="POST",data=update,headers=headers)
            self.assertEqual(status,401)
            status,_,_=fetch(base+"/library/update",TOKEN,method="POST",data=update,
                headers={"Content-Type":"application/json","Origin":"https://evil.invalid"})
            self.assertEqual(status,403)
            status,body,_=fetch(base+"/library/update",TOKEN,method="POST",data=update,headers=headers)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["updated"],1)
            status,body,_=fetch(base+"/library?filter=favorite",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["total"],1)
            progress=json.dumps({"candidate_id":"alpha:123","media_index":0}).encode()
            status,body,_=fetch(base+"/library/progress",TOKEN,method="POST",data=progress,headers=headers)
            self.assertEqual(status,200)
            self.assertTrue(json.loads(body)["verified"])
            status,body,_=fetch(base+"/library?filter=seen",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["last_position"]["candidate_id"],"alpha:123")
            status,_,_=fetch(base+"/library?filter=bad",TOKEN)
            self.assertEqual(status,400)
            status,_,_=fetch(base+"/library/update",TOKEN,method="POST",
                              data=json.dumps({"candidate_ids":["alpha:999"],"field":"seen","value":True}).encode(),
                              headers=headers)
            self.assertEqual(status,400)
        self.assertEqual(Library(store).list("favorite")["total"],1)

    def test_media_save_private_http_end_to_end_without_tumblr(self):
        import os
        from tumblrkit.discovery_store import DiscoveryStore
        from tumblrkit.media_save import MediaSave
        class Downloader:
            def __init__(self):self.calls=[]
            def probe(self,url):
                self.calls.append("HEAD")
                return 64
            def fetch(self,url,path,expected):
                self.calls.append("GET")
                with open(path,"xb") as f:f.write(b"\x00"*64)
                return 64
        class Transcoder:
            def convert(self,src,dst):
                dst.write_bytes(b"\x00\x00\x00\x18ftypisom"+b"x"*64)
                return dst.stat().st_size
        folder=self.tmp/"media-private"
        folder.mkdir(mode=0o700)
        os.chmod(folder,0o700)
        store=DiscoveryStore(folder/"discovery.sqlite3")
        store.save_page("tag:test",[{"name":"owner","url":"https://owner.tumblr.com"}],[{
            "candidate_id":"owner:55","blog":"owner","post_id":"55",
            "url":"https://owner.tumblr.com/post/55","title":"clip",
            "type":"video","date":"","thumbnail_url":"","text_excerpt":"",
            "tags":[],"note_count":0,
            "media_refs":[{"url":"https://64.media.tumblr.com/clip.mp4","type":"video"}]
        }],1,complete=True)
        media_root=folder/"media"
        media_root.mkdir(mode=0o700)
        stub=Downloader()
        build_release(APP,self.tmp,SHA_A)
        with AppServer(self.tmp/"current",TOKEN) as server:
            server.httpd.media_save=MediaSave(store,media_root,stub,Transcoder())
            base=f"http://127.0.0.1:{server.port}"
            status,_,_=fetch(base+"/media/jobs")
            self.assertEqual(status,401)
            status,body,_=fetch(base+"/media/jobs",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["jobs"],[])
            status,_,_=fetch(base+"/media/capacity")
            self.assertEqual(status,401)
            status,body,_=fetch(base+"/media/capacity",TOKEN)
            self.assertEqual(status,200)
            initial_capacity=json.loads(body)
            self.assertTrue(initial_capacity["verified"])
            self.assertEqual(initial_capacity["retained_bytes"],0)
            status,_,_=fetch(base+"/media/capacity?unknown=yes",TOKEN)
            self.assertEqual(status,400)
            payload=json.dumps({"candidate_id":"owner:55","media_index":0,"rights_confirmed":True}).encode()
            no_rights=json.dumps({"candidate_id":"owner:55","media_index":0,"rights_confirmed":False}).encode()
            headers={"Content-Type":"application/json","Origin":base}
            status,_,_=fetch(base+"/media/save",method="POST",data=payload,headers=headers)
            self.assertEqual(status,401)
            status,_,_=fetch(base+"/media/save",TOKEN,method="POST",data=payload,
                             headers={"Content-Type":"application/json","Origin":"https://evil.invalid"})
            self.assertEqual(status,403)
            status,_,_=fetch(base+"/media/save",TOKEN,method="POST",data=no_rights,headers=headers)
            self.assertEqual(status,400)
            self.assertEqual(stub.calls,[])
            status,body,_=fetch(base+"/media/save",TOKEN,method="POST",data=payload,headers=headers)
            self.assertEqual(status,200)
            result=json.loads(body)
            self.assertTrue(result["verified"])
            self.assertEqual(result["state"],"completed")
            self.assertEqual(stub.calls,["HEAD","GET"])
            job_id=result["job_id"]
            for retry_id in ("f"*32,None):
                retry=json.dumps({"candidate_id":"owner:55","media_index":0,"rights_confirmed":True,"retry_job_id":retry_id}).encode()
                status,body,_=fetch(base+"/media/save",TOKEN,method="POST",data=retry,headers=headers)
                self.assertEqual(status,400)
                self.assertEqual(json.loads(body)["error"],"MEDIA_RETRY_JOB_MISMATCH" if retry_id else "MEDIA_JOB_INVALID")
            retry=json.dumps({"candidate_id":"owner:55","media_index":0,"rights_confirmed":True,"retry_job_id":job_id}).encode()
            status,body,_=fetch(base+"/media/save",TOKEN,method="POST",data=retry,headers=headers)
            self.assertEqual(status,200)
            self.assertTrue(json.loads(body)["from_cache"])
            self.assertEqual(stub.calls,["HEAD","GET"])
            status,_,_=fetch(base+"/media/file/"+job_id)
            self.assertEqual(status,401)
            status,body,_=fetch(base+"/media/file/"+job_id,TOKEN)
            self.assertEqual(status,200)
            self.assertIn(b"ftyp",body)
            self.assertEqual(fetch(base+"/media/file/"+job_id+"?preview=1")[0],401)
            status,preview_body,preview_headers=fetch(base+"/media/file/"+job_id+"?preview=1",TOKEN)
            self.assertEqual(status,200)
            self.assertTrue(preview_headers["Content-Disposition"].startswith("inline;"))
            self.assertEqual(preview_body,body)
            self.assertEqual(fetch(base+"/media/file/"+job_id+"?preview=bad",TOKEN)[0],400)
            status,body,_=fetch(base+"/media/save",TOKEN,method="POST",data=payload,headers=headers)
            self.assertEqual(status,200)
            self.assertTrue(json.loads(body)["from_cache"])
            self.assertEqual(stub.calls,["HEAD","GET"])
            status,body,_=fetch(base+"/media/jobs",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["jobs"][0]["state"],"completed")
            self.assertEqual(json.loads(body)["total"],1)
            self.assertFalse(json.loads(body)["has_next"])
            status,body,_=fetch(base+"/media/jobs?candidate_id=owner%3A55",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["total"],1)
            status,body,_=fetch(base+"/media/jobs?candidate_id=owner%3A999",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["total"],0)
            status,_,_=fetch(base+"/media/jobs?candidate_id=owner%3A55&candidate_id=owner%3A56",TOKEN)
            self.assertEqual(status,400)
            status,_,_=fetch(base+"/media/jobs?candidate_id=invalid",TOKEN)
            self.assertEqual(status,400)
            status,body,_=fetch(base+"/media/capacity",TOKEN)
            self.assertEqual(status,200)
            self.assertGreater(json.loads(body)["retained_bytes"],0)
            status,body,_=fetch(base+"/media/jobs?offset=0&limit=1",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["total"],1)
            status,body,_=fetch(base+"/media/jobs?offset=1&limit=1",TOKEN)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["jobs"],[])
            status,_,_=fetch(base+"/media/jobs?offset=-1",TOKEN)
            self.assertEqual(status,400)
            status,_,_=fetch(base+"/media/jobs?limit=1000",TOKEN)
            self.assertEqual(status,400)
            status,_,_=fetch(base+"/media/jobs?other=1",TOKEN)
            self.assertEqual(status,400)
        self.assertEqual(MediaSave(store,media_root,stub,Transcoder()).list()["jobs"][0]["source_post_id"],"55")

    def test_rollback_restores_previous_commit(self):
        build_release(APP, self.tmp, SHA_A)
        build_release(APP, self.tmp, SHA_B)
        self.assertEqual(rollback_release(self.tmp), SHA_A)
        self.assertEqual((self.tmp / "current-commit.txt").read_text(encoding="utf-8").strip(), SHA_A)
        self.assertEqual(rollback_release(self.tmp), SHA_B)

    def test_public_bind_bad_commit_and_tamper_are_refused(self):
        with self.assertRaises(ServeError):
            AppServer(APP, TOKEN, host="0.0.0.0")
        with self.assertRaises(ServeError):
            build_release(APP, self.tmp, "not-a-commit")
        release = build_release(APP, self.tmp, SHA_A)
        meta_path = release / "RELEASE.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["files"]["app.js"] = "0" * 64
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        with self.assertRaises(ServeError):
            with AppServer(release, TOKEN):
                pass
        with self.assertRaises(ServeError):
            rollback_release(self.tmp)


if __name__ == "__main__":
    unittest.main()
