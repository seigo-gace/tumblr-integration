"""The 79 catalog operations are selected inside the assistant conversation."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tumblrkit.action_catalog import BRIDGE_ROUTES, BY_ID, CATALOG
from tumblrkit.assistant import Assistant, ScriptedProvider
from tumblrkit.bridge import CONFIRM, Bridge
from tumblrkit.conversation import FIELDS, LOCAL_CONFIRM, blank_dialog, find_actions, _required, extract
from tumblrkit.conversation_ops import HANDLERS, perform
from tumblrkit.drafts import DraftStore
from tumblrkit.discovery_store import DiscoveryStore


SAMPLES = {
    "text": "本文: あいさつ",
    "expected_text": "現在の本文: 元の文",
    "draft_id": "下書きID: " + ("ab" * 16),
    "source_draft_id": "原稿ID: " + ("cd" * 16),
    "target": "対象: demo",
    "query": "検索語: cat",
    "candidate_id": "候補ID: blog:1",
    "comment": "コメント: 見た",
    "engagement_action": "取消操作: like",
    "campaign_id": "企画ID: launch",
    "prize": "景品: 本",
    "deadline": "締切: 2000000000",
    "winners": "当選人数: 1",
    "claim_seconds": "受取秒数: 86400",
    "gate_topic_id": "GATE話題: なし",
    "entry_mode": "応募条件: 既存会員も対象",
    "channel_counts": "条件別当選人数: なし",
    "channel_quantities": "条件別賞品個数: なし",
    "reblog_post_id": "リブログ対象投稿ID: なし",
    "channel_draw_mode": "抽選方式: なし",
    "campaign_title": "企画名: なし",
    "result_mode": "結果発表方式: なし",
    "event_id": "通知ID: event-1",
    "referrer_id": "紹介者: user-1",
    "source_post_id": "投稿ID: post-1",
    "destination": "共有先: なし",
    "name": "名前: 紹介企画",
    "member_id": "メンバー: member-1",
    "threshold": "段階人数: 3",
    "reward": "特典: 壁紙",
    "period": "期間: week",
    "publish_at": "予約時刻: 2000000000",
    "schedule_id": "予約ID: sched-1",
    "media_index": "メディア番号: 0",
    "rights": "権利: 承諾",
    "mode": "登録解除: 登録",
    "attachment_ids": "添付ID: なし",
    "media_job_ids": "動画ジョブ: なし",
    "apply": "適用タグ: なし",
}


def utterance(action_id):
    return "\n".join([BY_ID[action_id].name, *(SAMPLES[field] for field in FIELDS[action_id])])


class Probe:
    def __init__(self):
        self.seen = []
        self.publisher = SimpleNamespace(
            drafts=SimpleNamespace(get=lambda target: {"text": "固定本文"}),
            lifecycle=SimpleNamespace(preview=lambda action, target: {
                "approval": "ab" * 32, "post_id": "post-1",
                "current_text": "now", "new_text": "next",
            }),
        )

    def perform(self, action, target, payload):
        self.seen.append((action, target))
        return {"verified": True, "rows": []}

    def preview(self, action, target):
        return {"blog": "demo", "title": "item"}


class ConversationTests(unittest.TestCase):
    def test_campaign_result_mode_is_optional_and_new_labels_resolve(self):
        self.assertNotIn("source_draft_id",_required("campaign.02"))
        self.assertEqual(extract("原稿ID: "+("cd"*16)),{"source_draft_id":"cd"*16})
        self.assertNotIn("result_mode",_required("campaign.01"))
        self.assertNotIn("result_mode",_required("campaign.03"))
        self.assertEqual(extract("結果発表方式: 本人確認"),{"result_mode":"本人確認"})
        self.assertEqual(find_actions("結果確認の案内を送る"),["campaign.08"])
        self.assertEqual(find_actions("期限切れを処理する"),["campaign.10"])

    def test_discovery_checkpoint_uses_canonical_saved_source_without_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            store = DiscoveryStore(Path(directory) / "discovery.sqlite3")
            store.save_page("tag:cats", [], [], 10, False, "123")
            store.save_page("followers:followers", [], [], 0, True)
            for target in ("cats", "tag:cats", "タグ cats"):
                with self.subTest(target=target):
                    result = perform("discovery.07", {"target": target}, {"discovery": store})
                    self.assertTrue(result["verified"])
                    self.assertTrue(result["has_checkpoint"])
                    self.assertEqual(result["source"], "tag:cats")
                    self.assertEqual(result["cursor"], 10)
                    self.assertEqual(result["watermark"], "123")
                    self.assertFalse(result["complete"])
                    self.assertIn("未取得", result["summary"])
            result = perform("discovery.07", {"target": "フォロワー"}, {"discovery": store})
            self.assertTrue(result["has_checkpoint"])
            self.assertTrue(result["complete"])
            self.assertEqual(result["source"], "followers:followers")
            self.assertEqual(result["stored_total"], 0)
            result = perform("discovery.07", {"target": "unknown"}, {"discovery": store})
            self.assertFalse(result["has_checkpoint"])
            self.assertNotIn("cursor", result)
            self.assertIn("ありません", result["summary"])

    def test_new_arrivals_refreshes_a_saved_source_instead_of_claiming_cached_results(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DiscoveryStore(Path(folder) / "discovery.sqlite3")
            store.save_page("tag:cats", [], [], 0, True)
            probe = Probe()
            result = perform("discovery.01", {"target":"cats"}, {"discovery":store,"tumblr":probe})
            self.assertTrue(result["verified"])
            self.assertEqual(probe.seen,[("tumblr.discover","refresh:tag:cats")])

    def test_natural_language_explicit_tag_source_is_not_prefixed_twice(self):
        probe=Probe()
        assistant=Assistant(bridge=Bridge({"tumblr":probe}),providers=[])
        result=assistant.turn("タグから探す\n対象: tag:cats")
        self.assertEqual(result["state"],"completed")
        self.assertEqual(probe.seen,[("tumblr.discover","tag:cats")])

    def test_every_official_name_selects_its_own_operation(self):
        self.assertEqual(len(FIELDS), 79)
        self.assertEqual(set(FIELDS), {item.action_id for item in CATALOG})
        for item in CATALOG:
            with self.subTest(action=item.action_id):
                self.assertEqual(find_actions(item.name), [item.action_id])

    def test_every_operation_can_be_used_from_one_conversation(self):
        owner = []

        def catalog_perform(action, payload):
            if action=="publisher.schedule_preview":
                return {"verified":True,"text":"保存済み本文","expected_digest":"a"*64,
                        "expected_at":1999999999 if payload["action"]=="publisher.09" else None}
            owner.append(action)
            return {"verified": True, "summary": action}

        probe = Probe()
        assistant = Assistant(
            bridge=Bridge({name: probe for name in ("tumblr", "engagement", "analytics", "telegram")}),
            providers=[], catalog_perform=catalog_perform)
        for item in CATALOG:
            with self.subTest(action=item.action_id):
                owner.clear()
                probe.seen.clear()
                assistant.dialog = blank_dialog()
                assistant.pending.clear()
                result = assistant.turn(utterance(item.action_id))
                bridged = BRIDGE_ROUTES.get(item.action_id)
                needs_confirm = item.action_id in LOCAL_CONFIRM or (bridged and bridged[0] in CONFIRM)
                if needs_confirm:
                    self.assertEqual(result["state"], "confirmation_required", result["text"])
                    self.assertNotIn(item.action_id, owner)
                    self.assertEqual(probe.seen, [])
                    result = assistant.turn(confirm=True, request_id=result["request_id"])
                self.assertEqual(result["state"], "completed", result["text"])
                if bridged:
                    self.assertTrue(probe.seen, item.action_id)
                    self.assertNotIn(item.action_id, owner)
                else:
                    self.assertEqual(owner, [item.action_id])
                    self.assertEqual(probe.seen, [])

    def test_missing_field_is_asked_then_the_next_sentence_executes(self):
        seen = []

        def catalog_perform(action, payload):
            seen.append(payload["text"])
            return {"verified": True, "summary": payload["text"], "published": False}

        assistant = Assistant(providers=[], catalog_perform=catalog_perform)
        asked = assistant.turn("投稿文をゼロから作る")
        self.assertEqual(asked["state"], "guidance")
        self.assertIn("本文", asked["text"])
        self.assertEqual(seen, [])
        done = assistant.turn("こんにちは")
        self.assertEqual(done["state"], "completed")
        self.assertIn("こんにちは", done["text"])
        self.assertEqual(seen, ["こんにちは"])
        self.assertFalse(done["executed"])

    def test_multi_field_followup_preserves_all_owner_answers(self):
        seen = []
        def owner(action, payload):
            seen.append((action, payload))
            return {"verified": True, "summary": "保存"}
        assistant = Assistant(providers=[], catalog_perform=owner)
        asked = assistant.turn(BY_ID["publisher.02"].name)
        self.assertEqual(asked["state"], "guidance")
        done = assistant.turn("下書きID: " + "ab" * 16 + "\n本文: 新しい文\n現在の本文: 元の文")
        if done["state"] == "confirmation_required":
            self.assertEqual(seen, [])
            done = assistant.turn(confirm=True, request_id=done["request_id"])
        self.assertEqual(done["state"], "completed", done)
        self.assertEqual(seen, [("publisher.02", {"draft_id": "ab" * 16, "text": "新しい文", "expected_text": "元の文"})])

    def test_unrelated_label_is_not_used_as_current_required_field(self):
        seen = []
        assistant = Assistant(providers=[], catalog_perform=lambda action,payload:
                              seen.append((action,payload)) or {"verified":True,"summary":"done"})
        self.assertEqual(assistant.turn(BY_ID["publisher.01"].name)["state"],"guidance")
        answer=assistant.turn("企画ID: another-campaign")
        self.assertEqual(answer["state"],"guidance")
        self.assertEqual(seen,[])
        done=assistant.turn("本文: 本来の投稿文")
        self.assertEqual(done["state"],"completed")
        self.assertEqual(seen,[("publisher.01",{"text":"本来の投稿文"})])

    def test_invalid_time_asks_again_without_losing_other_fields(self):
        from tumblrkit.conversation import ingest, step, operation_timestamp
        dialog = blank_dialog()
        ingest(dialog, BY_ID["publisher.08"].name + "\n下書きID: " + "ab" * 16 + "\n予約時刻: 明日の夜")
        decision = step(dialog)
        self.assertEqual(decision["kind"], "ask")
        self.assertNotIn("publish_at", dialog["fields"])
        self.assertEqual(dialog["fields"]["draft_id"], "ab" * 16)
        ingest(dialog, "2030年12月10日 21時00分 JST")
        decision = step(dialog)
        self.assertIn(decision["kind"], ("confirm", "run"))
        self.assertEqual(decision["fields"]["publish_at"], str(operation_timestamp("2030-12-10T12:00:00Z")))
        if decision["kind"] == "confirm":
            self.assertIn("2030-12-10 21:00:00 JST", decision["text"])

    def test_absolute_time_parser_rejects_ambiguous_invalid_dates(self):
        from tumblrkit.conversation import operation_timestamp
        expected = operation_timestamp("2030-12-10T12:00Z")
        self.assertEqual(operation_timestamp("2030年12月10日 21時00分 日本時間"), expected)
        self.assertEqual(operation_timestamp("2030-12-10T21:00+09:00"), expected)
        self.assertEqual(operation_timestamp(str(expected)), expected)
        for value in ("明日", "2030-12-10 21:00", "2030年2月30日 21時00分 JST", "2030-12-10T25:00Z", "2030-12-10T21:00+09:99", True, "999999999999"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "operation_time_invalid"):
                operation_timestamp(value)

    def test_labelled_body_is_data_not_an_additional_operation(self):
        seen = []
        def owner(action, payload):
            seen.append((action, payload))
            return {"verified": True, "summary": "保存"}
        assistant = Assistant(providers=[], catalog_perform=owner)
        body = "今すぐ投稿、投稿を削除、登録タグを巡回してフォローする"
        command = "投稿文をゼロから作る\n本文: " + body
        self.assertEqual(find_actions(command), ["publisher.01"])
        result = assistant.turn(command)
        self.assertEqual(result["state"], "completed", result)
        self.assertEqual(seen, [("publisher.01", {"text": body})])

    def test_labelled_field_cannot_trigger_patrol(self):
        from tumblrkit.conversation import registered_patrol
        self.assertIsNone(registered_patrol("本文: 登録タグを巡回してフォローする"))
        self.assertEqual(registered_patrol("登録タグを巡回してフォローする"), {"follow": True})

    def test_multiple_operations_keep_their_own_fields(self):
        seen = []
        assistant = Assistant(providers=[], catalog_perform=lambda action,payload:
                              seen.append((action,payload)) or {"verified":True,"summary":"done"})
        command = (BY_ID["publisher.01"].name + "\n本文: 最初の投稿\n"
                   + BY_ID["publisher.01"].name + "\n本文: 次の投稿と" + BY_ID["campaign.04"].name)
        self.assertEqual(find_actions(command),["publisher.01","publisher.01"])
        result=assistant.turn(command,session_id="owner")
        self.assertEqual(result["state"],"completed",result)
        self.assertEqual(seen,[("publisher.01",{"text":"最初の投稿"}),
                               ("publisher.01",{"text":"次の投稿と"+BY_ID["campaign.04"].name})])

    def test_queued_fields_survive_confirmation(self):
        seen = []
        assistant = Assistant(providers=[], catalog_perform=lambda action,payload:
                              seen.append((action,payload)) or {"verified":True,"summary":"done"})
        command=(BY_ID["campaign.06"].name+"\n企画ID: first\n締切: 2000000000\n"
                 + BY_ID["publisher.01"].name+"\n本文: 後続の投稿")
        first=assistant.turn(command,session_id="owner")
        self.assertEqual(first["state"],"confirmation_required",first)
        self.assertEqual(seen,[])
        done=assistant.turn(confirm=True,request_id=first["request_id"],session_id="owner")
        self.assertEqual(done["state"],"completed",done)
        self.assertEqual(seen,[("campaign.06",{"campaign_id":"first","deadline":"2000000000"}),
                               ("publisher.01",{"text":"後続の投稿"})])

    def test_bounded_batch_preserves_remaining_operation(self):
        seen=[]
        assistant=Assistant(providers=[],catalog_perform=lambda action,payload:
                            seen.append(action) or {"verified":True,"summary":"done"})
        result=assistant.turn("。".join([BY_ID["analytics.10"].name]*9),session_id="owner")
        self.assertEqual(result["state"],"input_required",result)
        self.assertEqual(len(seen),8)
        done=assistant.turn("続ける",session_id="owner",request_id=result["request_id"])
        self.assertEqual(done["state"],"completed",done)
        self.assertEqual(seen,["analytics.10"]*9)

    def test_two_named_operations_run_in_one_reply(self):
        owner = []

        def catalog_perform(action, payload):
            owner.append(action)
            return {"verified": True, "summary": "流入を確認しました。"}

        probe = Probe()
        assistant = Assistant(
            bridge=Bridge({"analytics": probe}), providers=[], catalog_perform=catalog_perform)
        result = assistant.turn("今日の集計。未分類流入を見る")
        self.assertEqual(result["state"], "completed")
        self.assertIn("analytics.get_summary", [action for action, _ in probe.seen])
        self.assertEqual(probe.seen[0][1], "today")
        self.assertEqual(owner, ["analytics.10"])
        self.assertIn("流入を確認しました", result["text"])

    def test_plain_patrol_request_asks_what_to_scan_then_runs_it(self):
        probe = Probe()
        assistant = Assistant(bridge=Bridge({"tumblr": probe}), providers=[])
        asked = assistant.turn("巡回をしろ", goals=["巡回"])
        self.assertEqual(asked["state"], "guidance")
        self.assertIn("フォロワー", asked["text"])
        self.assertIn("新着", asked["text"])
        self.assertNotIn("操作名", asked["text"])
        self.assertEqual(probe.seen, [])
        done = assistant.turn("フォロワー")
        self.assertEqual(done["state"], "completed")
        self.assertEqual(probe.seen, [("tumblr.discover", "followers")])
        self.assertTrue(done["executed"])

    def test_summary_request_runs_today_without_an_official_name(self):
        probe = Probe()
        assistant = Assistant(bridge=Bridge({"analytics": probe}), providers=[])
        result = assistant.turn("集計して", goals=["集計"])
        self.assertEqual(result["state"], "completed")
        self.assertEqual(probe.seen, [("analytics.get_summary", "today")])

    def test_new_posts_request_asks_for_a_tag_then_scans_it(self):
        probe = Probe()

        def catalog_perform(action, payload):
            return perform(action, payload, {"tumblr": probe})

        assistant = Assistant(bridge=Bridge({"tumblr": probe}), providers=[],
                              catalog_perform=catalog_perform)
        asked = assistant.turn("巡回をしろ")
        self.assertIn("新着", asked["text"])
        narrowed = assistant.turn("新着")
        self.assertIn("タグ", narrowed["text"])
        self.assertEqual(probe.seen, [])
        done = assistant.turn("cats")
        self.assertEqual(done["state"], "completed")
        self.assertEqual(probe.seen, [("tumblr.discover", "tag:cats")])

    def test_registered_hashtag_patrol_checks_the_store_before_any_follow(self):
        def catalog_perform(action, payload):
            self.assertEqual(action, "discovery.registered_tags")
            return {"verified": True, "tags": [], "summary": "なし"}

        assistant = Assistant(providers=[], catalog_perform=catalog_perform)
        result = assistant.turn("登録されている#を巡回してフォロしてこい", goals=["巡回", "メディア"])
        self.assertFalse(result["executed"])
        self.assertIn("0件", result["text"])
        self.assertNotIn("操作名", result["text"])
        self.assertIn("タグ", result["text"])

    def test_registered_hashtag_patrol_continues_across_authenticated_turns(self):
        probe = Probe()

        def catalog_perform(action, payload):
            if action == "discovery.registered_tags":
                return {"verified": True, "tags": [], "summary": "なし"}
            return perform(action, payload, {"tumblr": probe})

        assistant = Assistant(bridge=Bridge({"tumblr": probe}), providers=[],
                              catalog_perform=catalog_perform)
        first = assistant.turn(
            "登録されている#を巡回してフォロしてこい", goals=["巡回", "メディア"],
            session_id="owner-a")
        self.assertEqual(first["state"], "input_required")
        self.assertIn("0件", first["text"])
        self.assertNotIn("操作名", first["text"])
        self.assertTrue(first.get("request_id"))
        self.assertEqual(probe.seen, [])
        second = assistant.turn(
            "cats", goals=["巡回", "メディア"], session_id="owner-a",
            request_id=first["request_id"])
        self.assertEqual(probe.seen, [("tumblr.discover", "tag:cats")])
        self.assertIn("フォロー", second["text"])
        self.assertNotIn(("engagement.follow", "demo"), probe.seen)

    def test_registered_hashtag_with_a_saved_tag_scans_then_asks_before_follow(self):
        probe = Probe()

        def catalog_perform(action, payload):
            if action == "discovery.registered_tags":
                return {"verified": True, "tags": ["cats"], "summary": "登録済みタグ: cats。"}
            raise AssertionError(action)

        def perform(self, action, target, payload):
            self.seen.append((action, target))
            return {"verified": True, "fresh_blogs":["demo"], "rows": [{
                "blog": "demo", "title": "demo", "type": "blog", "date": "",
                "thumbnail_url": "", "url": "https://demo.tumblr.com",
            }]}

        probe.perform = perform.__get__(probe, Probe)
        assistant = Assistant(
            bridge=Bridge({"tumblr": probe, "engagement": probe}),
            providers=[], catalog_perform=catalog_perform)
        result = assistant.turn("登録されている#を巡回してフォロしてこい")
        self.assertEqual(probe.seen, [("tumblr.discover", "refresh:tag:cats")])
        self.assertEqual(result["state"], "confirmation_required")
        self.assertIn("フォロー", result["text"])
        self.assertFalse(result["executed"])

    def test_empty_registry_selected_tag_keeps_all_observed_follow_candidates(self):
        probe=Probe()
        candidates=["blog"+str(i) for i in range(9)]
        probe.preview=lambda action,target:{"blog":target,"title":target,"url":"https://"+target+".tumblr.com"}
        def scan(action,target,payload):
            probe.seen.append((action,target))
            if action=="tumblr.discover":
                return {"verified":True,"rows":[{"blog":"oldcache"}],"page_blogs":candidates,"fresh_blogs":[]}
            if target=="blog0":
                raise ValueError("engagement_provider_refused")
            return {"verified":True,"rows":[]}
        probe.perform=scan
        assistant=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":[]})
        first=assistant.turn("登録タグを巡回してフォローして",session_id="owner")
        result=assistant.turn("cats",session_id="owner",request_id=first["request_id"])
        self.assertEqual(result["state"],"confirmation_required",result)
        self.assertIn("blog0",result["text"])
        self.assertIn("残りの候補 8件",result["text"])
        self.assertEqual(probe.seen,[("tumblr.discover","tag:cats")])
        failed=assistant.turn(confirm=True,request_id=result["request_id"],session_id="owner")
        self.assertEqual(failed["state"],"input_required",failed)
        result=assistant.turn("続ける",request_id=failed["request_id"],session_id="owner")
        self.assertIn("blog1",result["text"])
        for i in range(1,9):
            self.assertEqual(result["state"],"confirmation_required",result)
            self.assertIn("blog"+str(i),result["text"])
            result=assistant.turn(confirm=True,request_id=result["request_id"],session_id="owner")
        self.assertEqual(result["state"],"completed",result)
        self.assertEqual(probe.seen[1:],[("engagement.follow",b) for b in candidates])
        self.assertNotIn(("engagement.follow","oldcache"),probe.seen)

    def test_natural_single_commands_and_scoped_read_context(self):
        probe=Probe()
        def scan(action,target,payload):
            probe.seen.append((action,target))
            if action=="tumblr.discover":
                return {"verified":True,"rows":[{"blog":"one","candidate_id":"one:123","title":"first","type":"text","url":"https://one.tumblr.com/post/123"},
                    {"blog":"two","candidate_id":"two:456","title":"second","type":"text","url":"https://two.tumblr.com/post/456"}]}
            self.assertEqual(payload,{"explicit_target":True})
            return {"verified":True,"rows":[]}
        probe.perform=scan
        assistant=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[])
        first=assistant.turn("タグから探す\n対象: cats",session_id="owner")
        self.assertEqual(first["state"],"completed")
        self.assertTrue(first.get("context_id"))
        self.assertEqual(first["views"][0]["rows"][1]["result_index"],2)
        foreign=assistant.turn("2番をフォロして",session_id="other",request_id=first["context_id"])
        self.assertEqual(foreign["state"],"failed")
        question=assistant.turn("フォロして",session_id="owner",request_id=first["context_id"])
        self.assertEqual(question["state"],"input_required")
        self.assertEqual(probe.seen,[("tumblr.discover","tag:cats")])
        followed=assistant.turn("2番",session_id="owner",request_id=question["request_id"])
        self.assertEqual(followed["state"],"completed",followed)
        self.assertEqual(probe.seen[-1],("engagement.follow","two"))
        opened=assistant.turn("1番の本投稿を開いて",session_id="owner",request_id=followed["context_id"])
        self.assertEqual(opened["state"],"completed",opened)
        self.assertEqual(opened["view"]["rows"][0]["url"],"https://www.tumblr.com/one/123")
        self.assertEqual(len(probe.seen),2)
        with tempfile.TemporaryDirectory() as folder:
            store=DiscoveryStore(Path(folder)/"discovery.sqlite3")
            bot=Assistant(providers=[],catalog_perform=lambda action,payload:perform(action,payload,{"discovery":store}))
            self.assertEqual(bot.turn("#catsを登録して",session_id="owner")["state"],"completed")
            ask=bot.turn("タグ登録して",session_id="owner")
            self.assertEqual(ask["state"],"input_required")
            self.assertEqual(bot.turn("dogs\n日本語",session_id="owner",request_id=ask["request_id"])["state"],"completed")
            self.assertEqual(set(store.registered_tags()),{"cats","dogs","日本語"})

    def test_registered_patrol_continues_all_tags_and_reports_individual_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            store=DiscoveryStore(Path(folder)/"discovery.sqlite3")
            tags=["tag"+str(i) for i in range(12)]
            for tag in tags:
                store.save_page("tag:"+tag,[],[],0,True)
            self.assertEqual(set(store.registered_tags()),set(tags))
            probe=Probe()
            def scan(action,target,payload):
                probe.seen.append((action,target))
                if target=="refresh:tag:tag1":
                    raise ValueError("discovery_page_post_unverified")
                return {"verified":True,"rows":[],"fresh_blogs":[]}
            probe.perform=scan
            assistant=Assistant(bridge=Bridge({"tumblr":probe}),providers=[],
                catalog_perform=lambda action,payload:perform(action,payload,{"discovery":store}))
            result=assistant.turn("登録タグを巡回して",session_id="owner")
            self.assertEqual(result["state"],"input_required")
            self.assertEqual(len(probe.seen),5)
            self.assertTrue(result["continue_patrol"])
            while result["state"]=="input_required":
                result=assistant.turn("続ける",session_id="owner",request_id=result["request_id"])
            self.assertEqual(result["state"],"failed")
            self.assertIn("取得確認 11件、失敗 1件、未巡回 0件",result["text"])
            self.assertEqual(len(probe.seen),12)
            self.assertEqual(set(target for _,target in probe.seen),{"refresh:tag:"+tag for tag in tags})

    def test_numbered_results_remain_exact_across_searches_and_abort(self):
        probe=Probe()
        def scan(action,target,payload):
            probe.seen.append((action,target))
            if action=="tumblr.discover":
                blog=target.rsplit(":",1)[1]
                return {"verified":True,"rows":[{"blog":blog,"candidate_id":blog+":123","title":blog,"type":"text","url":"https://"+blog+".tumblr.com/post/123"}]}
            return {"verified":True,"rows":[]}
        probe.perform=scan
        bot=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[])
        first=bot.turn("タグから探す\n対象: one",session_id="owner")
        second=bot.turn("タグから探す\n対象: two",session_id="owner",request_id=first["context_id"])
        self.assertEqual(second["view"]["rows"][0]["result_index"],2)
        third=bot.turn("1番の本投稿を開いて",session_id="owner",request_id=second["context_id"])
        self.assertEqual(third["view"]["rows"][0]["url"],"https://www.tumblr.com/one/123")
        pending=bot.turn("2番をいいねして",session_id="owner",request_id=third["context_id"])
        self.assertEqual(pending["state"],"confirmation_required")
        aborted=bot.turn(abort=True,session_id="owner",request_id=pending["request_id"])
        reopened=bot.turn("2番の本投稿を開いて",session_id="owner",request_id=aborted["context_id"])
        self.assertEqual(reopened["view"]["rows"][0]["url"],"https://www.tumblr.com/two/123")
        self.assertFalse(any(action=="engagement.like" for action,_ in probe.seen))

    def test_registered_patrol_preserves_numbered_results_across_batches(self):
        probe=Probe()
        tags=["tag"+str(i) for i in range(7)]
        def scan(action,target,payload):
            probe.seen.append((action,target))
            if action=="tumblr.discover":
                blog=target.rsplit(":",1)[1]
                return {"verified":True,"rows":[{"blog":blog,"candidate_id":blog+":123","title":blog,"type":"text","url":"https://"+blog+".tumblr.com/post/123"}]}
            self.assertEqual(payload,{"explicit_target":True})
            return {"verified":True,"rows":[]}
        probe.perform=scan
        assistant=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":tags})
        first=assistant.turn("登録タグを巡回して",session_id="owner")
        self.assertEqual(first["state"],"input_required")
        self.assertEqual([v["rows"][0]["result_index"] for v in first["views"]],[1,2,3,4,5])
        second=assistant.turn("続ける",session_id="owner",request_id=first["request_id"])
        self.assertEqual(second["state"],"completed")
        self.assertEqual([v["rows"][0]["result_index"] for v in second["views"]],[6,7])
        result=assistant.turn("1番をフォローして",session_id="owner",request_id=second["context_id"])
        self.assertEqual(result["state"],"completed",result)
        self.assertEqual(probe.seen[-1],("engagement.follow","tag0"))
        opened=assistant.turn("7番の本投稿を開いて",session_id="owner",request_id=result["context_id"])
        self.assertEqual(opened["view"]["rows"][0]["url"],"https://www.tumblr.com/tag6/123")
        self.assertEqual(len(probe.seen),8)

    def test_natural_numbered_actions_dispatch_exact_existing_catalog_targets(self):
        probe=Probe()
        def scan(action,target,payload):
            probe.seen.append((action,target))
            if action=="tumblr.discover":
                return {"verified":True,"rows":[
                    {"blog":"one","candidate_id":"one:123","title":"one","url":"https://one.tumblr.com/post/123"},
                    {"blog":"two","candidate_id":"two:456","title":"two","url":"https://two.tumblr.com/post/456"}]}
            return {"verified":True,"rows":[]}
        probe.perform=scan
        local=[]
        def owner(action,payload):
            local.append((action,payload))
            return {"verified":True,"summary":"done"}
        bot=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[],catalog_perform=owner)
        turn=bot.turn("タグから探す\n対象: art",session_id="owner")
        for message,action in (
            ("2番の画像を見せて","library.02"),
            ("2番をお気に入りにして","library.04"),
            ("2番を既読にして","library.03"),
            ("2番をあとで見るに登録して","library.05"),
            ("2番の反応を見せて","analytics.06")):
            turn=bot.turn(message,session_id="owner",request_id=turn["context_id"])
            self.assertEqual(turn["state"],"completed",turn)
            self.assertEqual(local[-1],(action,{"candidate_id":"two:456"}))
        turn=bot.turn("2番をいいねして",session_id="owner",request_id=turn["context_id"])
        self.assertEqual(turn["state"],"confirmation_required",turn)
        self.assertEqual(len(probe.seen),1)
        turn=bot.turn(confirm=True,session_id="owner",request_id=turn["request_id"])
        self.assertEqual(turn["state"],"completed",turn)
        self.assertEqual(probe.seen[-1],("engagement.like","two:456"))
        turn=bot.turn("2番の画像を保存して",session_id="owner",request_id=turn["context_id"])
        self.assertEqual(turn["state"],"input_required",turn)
        self.assertIn("メディア番号",turn["text"])

    def test_ambiguous_same_blog_post_reference_never_selects_arbitrary_post(self):
        probe=Probe()
        probe.perform=lambda *_:{"verified":True,"rows":[
            {"blog":"one","candidate_id":"one:123","title":"first","url":"https://one.tumblr.com/post/123"},
            {"blog":"one","candidate_id":"one:456","title":"second","url":"https://one.tumblr.com/post/456"}]}
        calls=[]
        bot=Assistant(bridge=Bridge({"tumblr":probe}),providers=[],
            catalog_perform=lambda action,fields:calls.append((action,fields)) or {"verified":True})
        first=bot.turn("タグから探す\n対象: art",session_id="owner")
        ask=bot.turn("3番をお気に入りにして",session_id="owner",request_id=first["context_id"])
        self.assertEqual(ask["state"],"input_required")
        ask=bot.turn("この投稿",session_id="owner",request_id=ask["request_id"])
        self.assertEqual(ask["state"],"input_required")
        self.assertIn("1番",ask["text"])
        self.assertIn("2番",ask["text"])
        self.assertEqual(calls,[])
        done=bot.turn("2番",session_id="owner",request_id=ask["request_id"])
        self.assertEqual(done["state"],"completed")
        self.assertEqual(calls,[("library.04",{"candidate_id":"one:456"})])

    def test_registered_patrol_collects_fifty_in_fresh_pages_and_retains_cooldown(self):
        from tumblrkit.api_safety import TumblrBudgetCooldown
        probe=Probe()
        calls=[]
        def scan(action,target,payload):
            calls.append(target)
            if len(calls)==2:
                raise TumblrBudgetCooldown(41)
            start={1:0,3:20,4:40}[len(calls)]
            count=10 if start==40 else 20
            rows=[{"blog":"blog"+str(i),"candidate_id":"blog"+str(i)+":1","title":"post","type":"image"} for i in range(start,start+count)]
            return {"verified":True,"rows":[{"blog":"oldcache","candidate_id":"oldcache:1"}]+rows,
                    "page_rows":rows,"page_count":count,"complete":start==40,"next_target":"tag:art"}
        probe.perform=scan
        bot=Assistant(bridge=Bridge({"tumblr":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":["art"]})
        first=bot.turn("登録タグを巡回して",session_id="owner")
        self.assertEqual(first["state"],"input_required",first)
        self.assertEqual(first["patrol_resume_after_seconds"],41)
        self.assertEqual(len(first["views"][0]["rows"]),20)
        second=bot.turn("続ける",session_id="owner",request_id=first["request_id"])
        self.assertEqual(second["state"],"completed",second)
        views=first["views"]+second["views"]
        self.assertEqual(len({v["patrol_group"] for v in views}),1)
        self.assertEqual([row["result_index"] for v in views for row in v["rows"]],list(range(1,51)))
        self.assertEqual(calls,["refresh:tag:art","tag:art","tag:art","tag:art"])

    def test_selected_bulk_follow_one_confirmation_and_paced_exact_targets(self):
        from tumblrkit.api_safety import TumblrBudgetCooldown
        probe=Probe()
        probe.preview=lambda action,target:{"blog":target,"title":target}
        calls=[]
        def perform(action,target,payload):
            calls.append((action,target,payload))
            if target=="second" and len(calls)==2:
                raise TumblrBudgetCooldown(39)
            return {"verified":True,"rows":[]}
        probe.perform=perform
        bot=Assistant(bridge=Bridge({"engagement":probe}),providers=[])
        proposal=bot.turn("一括フォロー\nfirst\nsecond\nfirst",session_id="owner")
        self.assertEqual(proposal["state"],"confirmation_required",proposal)
        self.assertIn("2件",proposal["text"])
        self.assertEqual(calls,[])
        first=bot.turn(confirm=True,request_id=proposal["request_id"],session_id="owner")
        self.assertEqual(first["state"],"input_required")
        self.assertTrue(first["continue_follow_batch"])
        waiting=bot.turn("続ける",request_id=first["request_id"],session_id="owner")
        self.assertEqual(waiting["follow_resume_after_seconds"],39)
        self.assertIn("未処理 1件",waiting["text"])
        done=bot.turn("続ける",request_id=waiting["request_id"],session_id="owner")
        self.assertEqual(done["state"],"completed",done)
        self.assertIn("確認済み 2/2件",done["text"])
        self.assertEqual(calls,[("engagement.follow","first",{}),("engagement.follow","second",{}),("engagement.follow","second",{})])

    def test_natural_bulk_follow_uses_numbered_results_and_one_confirmation(self):
        probe=Probe()
        probe.preview=lambda action,target:{"blog":target}
        calls=[]
        rows=[{"blog":"one","candidate_id":"one:1","title":"a"},
              {"blog":"two","candidate_id":"two:2","title":"b"},
              {"blog":"one","candidate_id":"one:3","title":"c"}]
        def perform(action,target,payload):
            if action=="tumblr.discover":
                return {"verified":True,"rows":rows}
            calls.append(target)
            return {"verified":True,"rows":[]}
        probe.perform=perform
        bot=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[])
        found=bot.turn("タグから探す\n対象: art",session_id="owner")
        proposal=bot.turn("1〜3番を一括フォローして",session_id="owner",request_id=found["context_id"])
        self.assertEqual(proposal["state"],"confirmation_required",proposal)
        self.assertIn("2件",proposal["text"])
        self.assertEqual(calls,[])
        wrong=bot.turn(confirm=True,session_id="other",request_id=proposal["request_id"])
        self.assertEqual(wrong["state"],"failed")
        first=bot.turn("実行して",session_id="owner",request_id=proposal["request_id"])
        self.assertTrue(first["continue_follow_batch"],first)
        done=bot.turn("続ける",session_id="owner",request_id=first["request_id"])
        self.assertEqual(done["state"],"completed",done)
        self.assertEqual(calls,["one","two"])

    def test_natural_bulk_follow_all_scope_and_missing_context(self):
        probe=Probe()
        probe.preview=lambda action,target:{"blog":target}
        probe.perform=lambda *_:{"verified":True,"rows":[{"blog":"blog"+str(i),"candidate_id":"blog"+str(i)+":1"} for i in range(50)]}
        bot=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[])
        no_context=bot.turn("全部フォローして",session_id="owner")
        self.assertNotEqual(no_context["state"],"confirmation_required")
        found=bot.turn("タグから探す\n対象: art",session_id="owner")
        invalid=bot.turn("1〜51番を一括フォローして",session_id="owner",request_id=found["context_id"])
        self.assertNotEqual(invalid["state"],"confirmation_required")
        proposal=bot.turn("この巡回結果を全部フォローして",session_id="owner",request_id=invalid["context_id"])
        self.assertEqual(proposal["state"],"confirmation_required",proposal)
        self.assertIn("50件",proposal["text"])
        from tumblrkit.conversation import bulk_follow_request
        for phrase in ("この巡回結果を全部フォローして","今回の巡回結果をすべてフォローして","表示中のブログを全件フォローして","この巡回結果をまとめてフォローして","全部フォローして"):
            self.assertEqual(bulk_follow_request(phrase),("all",None),phrase)
        self.assertEqual(bulk_follow_request("知らないブログを全部フォローして"),("invalid",None))

    def test_bulk_follow_exhaustion_preserves_unprocessed_and_unknown_is_not_replayed(self):
        probe=Probe()
        probe.preview=lambda action,target:{"blog":target}
        calls=[]
        def perform(action,target,payload):
            calls.append(target)
            if calls==["one"]:raise ValueError("tumblr_budget_exhausted")
            if target=="one":raise ValueError("engagement_post_uncertain")
            return {"verified":True,"rows":[]}
        probe.perform=perform
        bot=Assistant(bridge=Bridge({"engagement":probe}),providers=[])
        proposal=bot.turn("一括フォロー\none\ntwo",session_id="owner")
        limited=bot.turn(confirm=True,request_id=proposal["request_id"],session_id="owner")
        self.assertEqual(limited["state"],"input_required")
        self.assertIn("未処理 2件",limited["text"])
        uncertain=bot.turn("続ける",request_id=limited["request_id"],session_id="owner")
        self.assertEqual(uncertain["state"],"input_required")
        self.assertFalse(uncertain.get("continue_follow_batch",False))
        done=bot.turn("続ける",request_id=uncertain["request_id"],session_id="owner")
        self.assertEqual(done["state"],"failed")
        self.assertIn("確認済み 1/2件",done["text"])
        self.assertEqual(calls,["one","one","two"])
        self.assertEqual(bot.turn("一括フォロー\nnot valid",session_id="owner")["state"],"failed")

    def test_registered_patrol_same_post_multiple_tags_has_one_result_number(self):
        probe=Probe()
        def scan(action,target,payload):
            return {"verified":True,"rows":[{"blog":"one","candidate_id":"one:123","title":"same post","type":"image","url":"https://one.tumblr.com/post/123"}]}
        probe.perform=scan
        bot=Assistant(bridge=Bridge({"tumblr":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":["a","b","c","d","e","f"]})
        first=bot.turn("登録タグを巡回して",session_id="owner")
        self.assertEqual(sum(len(v["rows"]) for v in first["views"]),1)
        self.assertEqual(first["views"][0]["rows"][0]["result_index"],1)
        final=bot.turn("続ける",session_id="owner",request_id=first["request_id"])
        self.assertEqual(final["views"][0]["duplicate_count"],1)
        self.assertEqual(final["views"][0]["rows"],[])
        opened=bot.turn("1番の本投稿を開いて",session_id="owner",request_id=final["context_id"])
        self.assertEqual(opened["view"]["rows"][0]["url"],"https://www.tumblr.com/one/123")

    def test_repeat_patrol_displays_post_again_with_same_number_not_a_new_number(self):
        probe=Probe()
        probe.perform=lambda *_:{"verified":True,"rows":[{"blog":"one","candidate_id":"one:123","title":"same post","type":"image","url":"https://one.tumblr.com/post/123"}]}
        bot=Assistant(bridge=Bridge({"tumblr":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":["a","b"]})
        first=bot.turn("登録タグを巡回して",session_id="owner")
        self.assertEqual(sum(len(v["rows"]) for v in first["views"]),1)
        second=bot.turn("登録タグを巡回して",session_id="owner",request_id=first["context_id"])
        self.assertEqual(second["state"],"completed")
        self.assertEqual(sum(len(v["rows"]) for v in second["views"]),1)
        self.assertEqual(second["views"][0]["rows"][0]["result_index"],1)

    def test_individual_follow_and_original_link_do_not_drop_remaining_patrol(self):
        probe=Probe()
        tags=["tag"+str(i) for i in range(7)]
        def scan(action,target,payload):
            probe.seen.append((action,target))
            if action=="tumblr.discover":
                blog=target.rsplit(":",1)[1]
                return {"verified":True,"rows":[{"blog":blog,"candidate_id":blog+":123","title":blog,"type":"text","url":"https://"+blog+".tumblr.com/post/123"}]}
            return {"verified":True,"rows":[]}
        probe.perform=scan
        bot=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":tags})
        first=bot.turn("登録タグを巡回して",session_id="owner")
        followed=bot.turn("1番をフォローして",session_id="owner",request_id=first["request_id"])
        self.assertEqual(followed["operation_state"],"completed")
        self.assertEqual(followed["state"],"input_required")
        opened=bot.turn("https://www.tumblr.com/tag0/123の本投稿を開いて",session_id="owner",request_id=followed["request_id"])
        self.assertEqual(opened["operation_state"],"completed")
        self.assertEqual(opened["view"]["rows"][0]["url"],"https://www.tumblr.com/tag0/123")
        final=bot.turn("続ける",session_id="owner",request_id=opened["request_id"])
        self.assertEqual(final["state"],"completed")
        self.assertEqual(len(probe.seen),8)

    def test_natural_continuation_and_delete_during_registered_patrol(self):
        from tumblrkit.api_safety import TumblrBudgetCooldown
        with tempfile.TemporaryDirectory() as folder:
            store=DiscoveryStore(Path(folder)/"discovery.sqlite3")
            store.set_registered_tags(["tag:キメ","other"],True)
            probe=Probe()
            def scan(action,target,payload):
                probe.seen.append((action,target))
                if len(probe.seen)==1:
                    raise TumblrBudgetCooldown(59)
                return {"verified":True,"rows":[]}
            probe.perform=scan
            bot=Assistant(bridge=Bridge({"tumblr":probe}),providers=[],
                catalog_perform=lambda action,fields:perform(action,fields,{"discovery":store}))
            first=bot.turn("登録タグを巡回して",session_id="owner")
            self.assertEqual(first["patrol_resume_after_seconds"],59)
            removed=bot.turn("#tag:キメ このタグは削除しろ",session_id="owner",request_id=first["request_id"])
            self.assertEqual(removed["operation_state"],"completed",removed)
            self.assertEqual(store.registered_tags(),["other"])
            self.assertEqual(len(probe.seen),1)
            done=bot.turn("つづけろ",session_id="owner",request_id=removed["request_id"])
            self.assertEqual(done["state"],"completed",done)
            self.assertEqual(probe.seen[-1],("tumblr.discover","refresh:tag:other"))
            self.assertEqual(len(probe.seen),2)

    def test_direct_patrol_bypasses_waiting_ai_dialog_and_continues_by_id(self):
        from tumblrkit.api_safety import TumblrBudgetCooldown
        probe=Probe()
        def scan(action,target,payload):
            probe.seen.append((action,target))
            if len(probe.seen)==1:
                raise TumblrBudgetCooldown(20)
            return {"verified":True,"rows":[]}
        probe.perform=scan
        bot=Assistant(bridge=Bridge({"tumblr":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":["cats"]})
        waiting=bot.turn("巡回をしろ",session_id="owner")
        self.assertEqual(waiting["state"],"input_required")
        first=bot.turn(catalog_action="discovery.registered_patrol",catalog_payload={},session_id="owner")
        self.assertEqual(first["state"],"input_required",first)
        self.assertEqual(first["patrol_resume_after_seconds"],20)
        self.assertNotEqual(waiting["request_id"],first["request_id"])
        done=bot.turn(catalog_action="discovery.continue_patrol",catalog_payload={},request_id=first["request_id"],session_id="owner")
        self.assertEqual(done["state"],"completed",done)
        self.assertEqual(probe.seen,[("tumblr.discover","refresh:tag:cats")]*2)
        old=bot.turn("フォロワー",request_id=waiting["request_id"],session_id="owner")
        self.assertEqual(old["state"],"completed",old)
        self.assertEqual(probe.seen[-1],("tumblr.discover","followers"))

    def test_direct_patrol_rejects_conflicts_and_empty_registry(self):
        bot=Assistant(providers=[],catalog_perform=lambda *_:{"verified":True,"tags":[]})
        empty=bot.turn(catalog_action="discovery.registered_patrol",catalog_payload={},session_id="owner")
        self.assertEqual(empty["state"],"completed",empty)
        self.assertFalse(empty["executed"])
        bad=bot.turn(message="フォローして",catalog_action="discovery.registered_patrol",catalog_payload={},session_id="owner")
        self.assertEqual(bad["state"],"invalid_tool",bad)
        bad=bot.turn(catalog_action="discovery.direct_scan",catalog_payload={"target":"unknown","refresh":True},session_id="owner")
        self.assertEqual(bad["state"],"invalid_tool",bad)

    def test_dashboard_structured_operations_bypass_model_and_keep_ai_scope(self):
        provider=ScriptedProvider("openrouter",{"reply":"AI must not be called"},paid=False)
        calls=[]
        def perform_action(action,fields):
            calls.append((action,dict(fields)))
            return {"verified":True,"summary":"saved","draft_id":"a"*32}
        bot=Assistant(providers=[provider],catalog_perform=perform_action)
        waiting=bot.turn("巡回をしろ",session_id="owner")
        self.assertEqual(waiting["state"],"input_required")
        result=bot.turn(catalog_action="dashboard.execute",catalog_payload={"action":"publisher.01","fields":{"text":"direct text"}},session_id="owner:dashboard")
        self.assertEqual(result["state"],"completed",result)
        self.assertEqual(calls,[("publisher.01",{"text":"direct text"})])
        self.assertEqual(provider.prompts,[])
        wrong=bot.turn(catalog_action="dashboard.execute",catalog_payload={"action":"publisher.01","fields":{}},session_id="owner:dashboard")
        self.assertEqual(wrong["state"],"unclear",wrong)
        self.assertEqual(wrong["missing_fields"],["text"])
        self.assertEqual(len(calls),1)

    def test_dashboard_invalid_form_is_editable_without_chat(self):
        bot=Assistant(providers=[],catalog_perform=lambda *_:self.fail("invalid form executed"))
        result=bot.turn(catalog_action="dashboard.execute",catalog_payload={"action":"campaign.06","fields":{"campaign_id":"fixture","deadline":"invalid-date"}},session_id="owner:dashboard")
        self.assertEqual(result["state"],"unclear",result)
        self.assertFalse(result["executed"],result)
        self.assertFalse(result.get("request_id"),result)

    def test_continuation_parser_does_not_treat_questions_as_commands(self):
        from tumblrkit.conversation import continuation_request,tag_registration_request
        for phrase in ("つづけろ","続けろ！","再開してくれ","続きを取得して"):
            self.assertTrue(continuation_request(phrase),phrase)
        for phrase in ("続ける方法を教えて","#続けろ","続けない"):
            self.assertFalse(continuation_request(phrase),phrase)
        self.assertEqual(tag_registration_request("#tag:キメ このタグは削除しろ"),("解除","#tag:キメ"))
        self.assertIsNone(tag_registration_request("#tag:キメ このタグは削除しない"))

    def test_tag_registration_without_scan_and_removal_of_legacy_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            store=DiscoveryStore(Path(folder)/"discovery.sqlite3")
            store.save_page("tag:old",[],[],0,True)
            store.save_page("tag:remove",[],[],0,True)
            perform("discovery.06",{"target":"#new, #日本語","mode":"登録"},{"discovery":store})
            perform("discovery.06",{"target":"#remove","mode":"解除"},{"discovery":store})
            self.assertEqual(set(store.registered_tags()),{"old","new","日本語"})
            self.assertIsNone(store.saved_checkpoint("tag:new"))
            store.save_page("tag:remove",[],[],0,True)
            self.assertNotIn("remove",store.registered_tags())
            assistant=Assistant(providers=[],catalog_perform=lambda action,payload:perform(action,payload,{"discovery":store}))
            shown=assistant.turn("登録タグ一覧",session_id="owner")
            self.assertEqual(shown["state"],"completed")
            self.assertEqual({r["name"] for v in shown["views"] for r in v["rows"]},{"#old","#new","#日本語"})

    def test_tag_instruction_headers_are_not_registered_as_tags(self):
        with tempfile.TemporaryDirectory() as folder:
            store=DiscoveryStore(Path(folder)/"discovery.sqlite3")
            bot=Assistant(providers=[],catalog_perform=lambda action,fields:perform(action,fields,{"discovery":store}))
            turn=bot.turn("下記タグを登録しろ\n#cats\n#dogs",session_id="owner")
            self.assertEqual(turn["state"],"completed",turn)
            self.assertEqual(set(store.registered_tags()),{"cats","dogs"})
            turn=bot.turn("以下のタグを追加してください",session_id="owner")
            self.assertEqual(turn["state"],"input_required",turn)
            turn=bot.turn("下記タグ：\n#日本語\n#下記タグ",session_id="owner",request_id=turn["request_id"])
            self.assertEqual(turn["state"],"completed",turn)
            self.assertEqual(set(store.registered_tags()),{"cats","dogs","日本語","下記タグ"})

    def test_explicit_follow_cooldown_retains_exact_target_and_resumes(self):
        from tumblrkit.api_safety import TumblrBudgetCooldown
        probe=Probe()
        calls=[]
        def perform_follow(action,target,payload):
            calls.append((action,target,payload))
            if len(calls)==1:
                raise TumblrBudgetCooldown(46)
            return {"verified":True,"rows":[]}
        probe.perform=perform_follow
        bot=Assistant(bridge=Bridge({"engagement":probe}),providers=[])
        first=bot.turn("demoをフォローして",session_id="owner")
        self.assertEqual(first["state"],"input_required",first)
        self.assertEqual(first["follow_resume_after_seconds"],46)
        self.assertFalse(first["executed"])
        done=bot.turn("続ける",session_id="owner",request_id=first["request_id"])
        self.assertEqual(done["state"],"completed",done)
        self.assertEqual(calls,[("engagement.follow","demo",{"explicit_target":True})]*2)

    def test_full_pasted_tag_list_and_long_answer_are_not_truncated(self):
        with tempfile.TemporaryDirectory() as folder:
            store=DiscoveryStore(Path(folder)/"discovery.sqlite3")
            store.save_page("tag:legacy",[],[],0,True)
            assistant=Assistant(providers=[],catalog_perform=lambda action,payload:perform(action,payload,{"discovery":store}))
            tags=["tag"+str(i)+"-"+"x"*40 for i in range(120)]+["two words","投稿を削除","日本語"]
            first=assistant.turn("登録タグを追加",session_id="owner")
            self.assertEqual(first["state"],"input_required")
            imported=assistant.turn("\n".join(tags),request_id=first["request_id"],session_id="owner")
            self.assertEqual(imported["state"],"completed",imported)
            self.assertEqual(set(store.registered_tags()),set(tags+["legacy"]))
            self.assertEqual({r["name"] for v in imported["views"] for r in v["rows"]},{"#"+t for t in tags+["legacy"]})
            shown=assistant.turn("登録タグ一覧",session_id="owner")
            self.assertEqual({r["name"] for v in shown["views"] for r in v["rows"]},{"#"+t for t in tags+["legacy"]})
            invalid=assistant.turn("登録タグを追加\n#valid\n#bad/tag",session_id="owner")
            self.assertEqual(invalid["state"],"input_required")
            self.assertNotIn("valid",store.registered_tags())
            self.assertEqual(set(store.registered_tags()),set(tags+["legacy"]))
            labelled=assistant.turn("対象を登録・解除\n対象: #first\n#second\n登録解除: 登録")
            self.assertEqual(labelled["state"],"completed",labelled)
            self.assertIn("first",store.registered_tags())
            self.assertIn("second",store.registered_tags())
        from tumblrkit.conversation import ingest,step
        dialog=blank_dialog()
        dialog["current"]="publisher.01"
        long="x"*2001+"投稿を削除"
        ingest(dialog,"本文: "+long)
        self.assertEqual(dialog["fields"]["text"],long)
        self.assertEqual(step(dialog)["kind"],"ask")
        self.assertNotIn("text",dialog["fields"])
        ingest(dialog,"x"*2001)
        self.assertEqual(len(dialog["fields"]["text"]),2001)
        self.assertEqual(step(dialog)["kind"],"ask")

    def test_registered_patrol_existing_observation_and_failed_follow_keeps_queue(self):
        probe=Probe()
        probe.preview=lambda action,target:{"blog":target,"title":target,"url":"https://"+target+".tumblr.com"}
        calls=[]
        def scan(action,target,payload):
            calls.append((action,target))
            if action=="tumblr.discover":
                return {"verified":True,"rows":[],"page_blogs":["first","second"],"fresh_blogs":[]}
            if target=="first":
                raise ValueError("engagement_provider_refused")
            return {"verified":True,"rows":[]}
        probe.perform=scan
        assistant=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":["a"]})
        first=assistant.turn("登録タグを巡回してフォローして",session_id="owner")
        self.assertEqual(first["state"],"confirmation_required")
        self.assertEqual(calls,[("tumblr.discover","refresh:tag:a")])
        failed=assistant.turn(confirm=True,request_id=first["request_id"],session_id="owner")
        self.assertEqual(failed["state"],"input_required")
        self.assertEqual(failed["error_code"],"engagement_provider_refused")
        next_one=assistant.turn("続ける",request_id=failed["request_id"],session_id="owner")
        self.assertEqual(next_one["state"],"confirmation_required")
        self.assertIn("second",next_one["text"])
        done=assistant.turn(confirm=True,request_id=next_one["request_id"],session_id="owner")
        self.assertEqual(done["state"],"completed")
        self.assertEqual(calls,[("tumblr.discover","refresh:tag:a"),("engagement.follow","first"),("engagement.follow","second")])

    def test_registered_patrol_paces_and_preserves_exact_follow_confirmation(self):
        from tumblrkit.api_safety import TumblrBudgetCooldown
        probe=Probe()
        probe.preview=lambda action,target:{"blog":target,"title":target,"url":"https://"+target+".tumblr.com"}
        calls=[]
        def scan(action,target,payload):
            calls.append((action,target))
            if calls==[("tumblr.discover","refresh:tag:a"),("tumblr.discover","refresh:tag:b")]:
                raise TumblrBudgetCooldown(59)
            if action=="engagement.follow" and calls.count((action,target))==1:
                raise TumblrBudgetCooldown(58)
            return {"verified":True,"rows":[],"page_blogs":["demo"]}
        probe.perform=scan
        assistant=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":["a","b"]})
        first=assistant.turn("登録タグを巡回してフォローして",session_id="owner")
        self.assertEqual(first["state"],"input_required")
        self.assertEqual(first["patrol_resume_after_seconds"],59)
        self.assertEqual(first["error_code"],"tumblr_budget_cooldown")
        second=assistant.turn("続ける",request_id=first["request_id"],session_id="owner")
        self.assertEqual(second["state"],"confirmation_required")
        self.assertIn("取得確認 2件、失敗 0件、未巡回 0件",second["text"])
        blocked=assistant.turn(confirm=True,request_id=second["request_id"],session_id="owner")
        self.assertEqual(blocked["state"],"confirmation_required")
        self.assertEqual(blocked["request_id"],second["request_id"])
        self.assertEqual(blocked["retry_after_seconds"],58)
        done=assistant.turn(confirm=True,request_id=blocked["request_id"],session_id="owner")
        self.assertEqual(done["state"],"completed")

    def test_registered_patrol_budget_preflight_preserves_unprocessed_tag(self):
        probe=Probe()
        def scan(action,target,payload):
            probe.seen.append((action,target))
            raise ValueError("tumblr_budget_exhausted")
        probe.perform=scan
        assistant=Assistant(bridge=Bridge({"tumblr":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":["a","b","c"]})
        result=assistant.turn("登録タグを巡回して",session_id="owner")
        self.assertEqual(len(probe.seen),1)
        self.assertIn("失敗 0件、未巡回 3件",result["text"])
        self.assertFalse(result["continue_patrol"])

    def test_selected_discovery_error_reports_only_known_code(self):
        probe=Probe()
        def scan(action,target,payload):
            raise ValueError("discovery_page_post_unverified")
        probe.perform=scan
        assistant=Assistant(bridge=Bridge({"tumblr":probe}),providers=[])
        result=assistant.turn(selected_action="tumblr.discover",selected_target="blog:demo")
        self.assertEqual(result["error_code"],"discovery_page_post_unverified")
        self.assertFalse(result["executed"])
        def unknown(action,target,payload):
            raise ValueError("secret remote text")
        probe.perform=unknown
        result=assistant.turn(selected_action="tumblr.discover",selected_target="blog:demo")
        self.assertNotIn("error_code",result)
        self.assertNotIn("secret remote text",result["text"])

    def test_registered_patrol_rate_limit_stops_current_batch(self):
        probe=Probe()
        def scan(action,target,payload):
            probe.seen.append((action,target))
            raise ValueError("tumblr_rate_limited")
        probe.perform=scan
        assistant=Assistant(bridge=Bridge({"tumblr":probe}),providers=[],
            catalog_perform=lambda *_:{"verified":True,"tags":["a","b","c"]})
        result=assistant.turn("登録タグを巡回して",session_id="owner")
        self.assertEqual(result["state"],"input_required")
        self.assertEqual(len(probe.seen),1)
        self.assertIn("失敗 0件、未巡回 3件",result["text"])
        self.assertFalse(result["continue_patrol"])

    def test_delete_by_its_official_name_asks_instead_of_refusing(self):
        result = Assistant(providers=[]).turn("投稿を削除")
        self.assertEqual(result["state"], "guidance")
        self.assertIn("対象", result["text"])
        refused = Assistant(providers=[]).turn("ブログを削除して")
        self.assertEqual(refused["state"], "refused_unlisted")

    def test_local_handlers_cover_every_non_bridge_operation(self):
        local = {item.action_id for item in CATALOG if item.action_id not in BRIDGE_ROUTES}
        self.assertEqual(set(HANDLERS), local)
        self.assertEqual(len(local), 65)
        for action in sorted(local):
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    perform(action, {}, {})

    def test_ai_composition_saves_generated_body_not_instruction(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DraftStore(Path(folder) / "drafts.sqlite3")
            provider = ScriptedProvider("openrouter", {"action": "publisher.01",
                "fields": {"text": "猫の写真をお届けします。"}}, paid=False)
            assistant = Assistant(providers=[provider], catalog_perform=lambda action, payload:
                                  perform(action, payload, {"drafts": store}))
            result = assistant.turn("猫の写真を紹介する投稿文を書いて", goals=["投稿"])
            self.assertEqual(result["state"], "completed")
            self.assertFalse(result["executed"])
            self.assertEqual(store.list()[0]["text"], "猫の写真をお届けします。")
            self.assertIn("文章生成だけ", provider.prompts[0])

    def test_ai_composition_questions_keep_brief_without_saving_it(self):
        seen = []
        provider = ScriptedProvider("openrouter", {"action": "publisher.01",
            "question": "どんな写真ですか？"}, paid=False)
        assistant = Assistant(providers=[provider], catalog_perform=lambda action, payload:
                              seen.append(payload) or {"verified": True, "summary": payload["text"]})
        first = assistant.turn("投稿文を書いて", session_id="owner")
        self.assertEqual(first["state"], "input_required")
        self.assertEqual(seen, [])
        provider.payload = {"action": "publisher.01", "fields": {"text": "猫の写真です。"}}
        done = assistant.turn("猫です", request_id=first["request_id"], session_id="owner")
        self.assertEqual(done["state"], "completed")
        self.assertEqual(seen, [{"text": "猫の写真です。"}])
        self.assertIn("投稿文を書いて", provider.prompts[-1])
        self.assertIn("猫です", provider.prompts[-1])

    def test_ai_composition_without_provider_does_not_save_instruction(self):
        seen = []
        assistant = Assistant(providers=[], catalog_perform=lambda action, payload: seen.append(payload))
        result = assistant.turn("猫の投稿文を書いて")
        self.assertEqual(result["state"], "not_connected")
        self.assertEqual(seen, [])

    def test_media_save_requires_confirmed_completed_file_and_handles_cache(self):
        ident = "a" * 32
        checked = []
        options = []
        def save(*args, **kwargs):
            options.append(kwargs)
            suffix = ".png" if kwargs.get("expected_kind") == "image" else ".mp4"
            return {"verified": True, "job": {"id": ident, "state": "completed", "output_name": ident + suffix}}
        media = SimpleNamespace(save=save, file=lambda value: checked.append(value))
        payload = {"candidate_id": "alpha:100", "media_index": 0, "rights": "承諾"}
        result = perform("media.02", payload, {"media": media})
        self.assertEqual(result["view"]["id"], ident)
        self.assertEqual(checked, [ident])
        self.assertEqual(options[-1], {"rights_confirmed": True, "expected_kind": "video"})
        result = perform("media.03", payload, {"media": media})
        self.assertEqual(options[-1], {"rights_confirmed": True, "expected_kind": "image"})
        self.assertTrue(result["view"]["output_name"].endswith(".png"))
        result = perform("media.05", payload, {"media": media})
        self.assertEqual(options[-1], {"rights_confirmed": True, "retry_only": True})
        self.assertEqual(checked, [ident, ident, ident])
        media.save = lambda *args, **kwargs: {"verified": False, "state": "completed", "job_id": ident}
        with self.assertRaises(ValueError):
            perform("media.02", payload, {"media": media})
        self.assertEqual(checked, [ident, ident, ident])

    def test_conversation_compare_preserves_values_and_multiple_views(self):
        metrics = {"verified": True, "current": {"new_candidates": 7, "verified_engagements": 2},
                   "previous": {"new_candidates": 3, "verified_engagements": 1},
                   "not_measured": ["表示回数"]}
        result = perform("analytics.04", {"period": "week"},
                         {"analytics": SimpleNamespace(compare=lambda period: metrics)})
        self.assertEqual([row["value"] for row in result["view"]["rows"]], [7, 2, 3, 1])
        self.assertIn("表示回数", result["summary"])
        assistant = Assistant(providers=[], catalog_perform=lambda action, payload: result)
        turn = assistant.turn(BY_ID["analytics.04"].name + "\n期間: week")
        self.assertEqual(turn["views"][0]["rows"], result["view"]["rows"])

    def test_campaign_reports_use_the_existing_gate_and_ledger(self):
        from tumblrkit.core import connect
        from tumblrkit.campaign_runtime import CampaignContest
        from contextlib import closing
        import time
        with tempfile.TemporaryDirectory() as folder, closing(connect(str(Path(folder) / "core.sqlite3"))) as db:
            contest = CampaignContest(db, eligibility=lambda *_: True)
            contest.create("launch", "賞品", deadline=int(time.time())+600, winners=1,
                           claim_seconds=60, gate_topic_id="100")
            contest.enter("launch", "123")
            calls = []
            telegram = SimpleNamespace(perform=lambda action, target, payload:
                                       calls.append((action, target)) or {"verified": True})
            services = {"campaign_db": db, "telegram": telegram}
            result = perform("campaign.04", {"campaign_id": "launch"}, services)
            self.assertEqual(result["view"]["rows"][0]["name"], "123")
            result = perform("campaign.05", {"campaign_id": "launch"}, services)
            self.assertEqual(result["view"]["rows"][0]["status"], "verified")
            self.assertEqual(calls, [("telegram.check_membership", "100:123")])
            self.assertEqual(contest.entries("launch")[0]["applicant_id"], "123")
            with self.assertRaises(ValueError):
                perform("campaign.04", {"campaign_id": "unknown"}, services)

    def test_conversation_preview_keeps_entire_saved_text_and_authoring(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DraftStore(Path(folder) / "drafts.sqlite3")
            body = "本文" * 990 + "末尾確認"
            saved = store.save(body)
            ident = saved["id"]
            store.set_meta(ident, body, {"attachment_ids": ["image-1"],
                                        "media_job_ids": ["video-2"], "tags": ["猫", "写真"]})
            assistant = Assistant(providers=[], catalog_perform=lambda action, payload:
                                  perform(action, payload, {"drafts": store}))
            result = assistant.turn(BY_ID["publisher.06"].name + "\n下書きID: " + ident)
            self.assertEqual(result["state"], "completed")
            self.assertIn(body, result["text"])
            self.assertIn("画像添付: image-1", result["text"])
            self.assertIn("動画添付: video-2", result["text"])
            self.assertIn("タグ: 猫、写真", result["text"])
            self.assertEqual(result["view"]["kind"], "draft_preview")
            self.assertEqual(result["view"]["attachment_ids"], ["image-1"])
            self.assertEqual(result["view"]["media_job_ids"], ["video-2"])
            self.assertFalse(result["executed"])
            self.assertEqual(store.get(ident)["text"], body)

    def test_tag_suggestions_visible_in_both_assistant_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DraftStore(Path(folder) / "drafts.sqlite3")
            discovery = SimpleNamespace(suggest_tags=lambda text: ["art", "night"])
            services = {"drafts": store, "discovery": discovery}
            draft = store.save("art night")["id"]
            assistant = Assistant(providers=[], catalog_perform=lambda action, payload: perform(action, payload, services))
            first = assistant.turn(catalog_action="publisher.05", catalog_payload={"draft_id": draft})
            self.assertEqual(first["state"], "completed")
            self.assertEqual(first["catalog_result"]["suggestions"], ["art", "night"])
            self.assertIn("タグ候補: art、night", first["text"])
            second = assistant.turn(BY_ID["publisher.05"].name + "\n下書きID: " + draft + "\n適用タグ: art")
            if second["state"] == "confirmation_required":
                second = assistant.turn(confirm=True, request_id=second["request_id"])
            self.assertEqual(second["state"], "completed")
            self.assertIn("今回適用したタグ: art", second["text"])
            self.assertEqual(store.preview(draft)["tags"], ["art"])
            self.assertFalse(second["executed"])

    def test_reused_draft_id_is_visible_for_next_conversation_operation(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DraftStore(Path(folder) / "drafts.sqlite3")
            first = perform("publisher.01", {"text": "再利用する文"}, {"drafts": store})
            copied = perform("publisher.03", {"draft_id": first["draft_id"]}, {"drafts": store})
            self.assertEqual(copied["draft_id"], copied["id"])
            self.assertNotEqual(copied["draft_id"], first["draft_id"])
            self.assertIn("下書きID: " + copied["draft_id"], copied["summary"])
            preview = perform("publisher.06", {"draft_id": copied["draft_id"]}, {"drafts": store})
            self.assertEqual(preview["draft_id"], copied["draft_id"])
            self.assertFalse(preview["published"])

    def test_new_draft_text_is_saved_by_the_existing_store(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DraftStore(Path(folder) / "drafts.sqlite3")
            result = perform("publisher.01", {"text": "保存する文"}, {"drafts": store})
            self.assertTrue(result["verified"])
            self.assertFalse(result["published"])
            self.assertIn("保存する文", store.preview(result["draft_id"])["text"])
            self.assertIn("下書きID", result["summary"])


if __name__ == "__main__":
    unittest.main()
