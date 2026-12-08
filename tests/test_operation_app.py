"""Static safety contract for the TGtumbler Tumblr operation center."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / "app"

class OperationAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html=(ROOT/"index.html").read_text(encoding="utf-8")
        cls.js=(ROOT/"app.js").read_text(encoding="utf-8")
        cls.css=(ROOT/"styles.css").read_text(encoding="utf-8")
    def test_entry_elements_exist(self):
        for field in ('id="messages"','id="chat-form"','id="instruction"','id="connection"','id="revision"','id="assist"','__TUMBLR_COMMIT__'):
            self.assertIn(field,self.html)
        self.assertNotIn('id="modules"',self.html)
    def test_send_does_not_require_a_module(self):
        self.assertNotIn("操作分野を選んでください",self.js)
        self.assertIn('fetch("/assistant"',self.js)
    def test_catalog_reuses_all_nine_module_names(self):
        from tumblrkit.assistant import MODULES
        for name in ("account","discovery","library","media","engagement","publishing","campaigns","referrals","analytics"):
            self.assertIn(name,MODULES)
    def test_no_external_requests_or_local_credentials(self):
        for operation in ("XMLHttpRequest", "localStorage", "document.cookie", "innerHTML", "eval(", "https://", "http://"):
            self.assertNotIn(operation,self.js)
    def test_snapshot_reference_only_in_session_storage(self):
        self.assertEqual(self.js.count("sessionStorage."),6)
        self.assertIn("sessionStorage.setItem(planResumeKey,turn.resume_plan)",self.js)
        self.assertIn("sessionStorage.getItem(planResumeKey)",self.js)
        self.assertIn("sessionStorage.removeItem(planResumeKey)",self.js)
        self.assertIn("runDirect({resume_plan:ref})",self.js)
        self.assertIn('fetch("/assistant/pending-patrol"',self.js)
        self.assertIn("sessionStorage.getItem(resumeKey)",self.js)
        self.assertIn("sessionStorage.setItem(resumeKey,turn.resume_snapshot)",self.js)
        self.assertIn("sessionStorage.removeItem(resumeKey)",self.js)
        self.assertIn("runDirect({resume_snapshot:token})",self.js)
        self.assertIn("JSON.stringify({...sent,dashboard:true})",self.js)
    def test_safe_text_rendering(self):
        self.assertIn("item.textContent=text",self.js)
        self.assertIn('event.preventDefault()',self.js)
    def test_five_canonical_goal_buttons_dispatch_directly(self):
        import re
        labels=re.findall(r'data-goal="([^"]+)"',self.html)
        self.assertEqual(labels,["巡回","投稿","キャンペーン","集計","メディア"])
        self.assertTrue(all('aria-pressed' not in tag for tag in re.findall(r'<button class="goal"[^>]*>',self.html)))
        self.assertNotIn('id="layout-toggle"',self.html)
        self.assertNotIn('setAdminMode',self.js)
        self.assertIn('id="admin-dashboard" class="admin-dashboard" aria-label="ダッシュボード">',self.html)
        self.assertIn('id="admin-chat-title" class="admin-chat-title">',self.html)
        self.assertNotIn('id="goal-selection"',self.html)
        self.assertNotIn('id="clear-goals"',self.html)
        self.assertNotIn('selectedGoals',self.js)
        self.assertIn('post({message:goal,goals:[goal]},false,true)',self.js)
        self.assertIn('instruction.required=pendingFiles.length===0',self.js)
        self.assertIn('goals:goals,attachments:',self.js)
        self.assertIn('renderPlan(turn)',self.js)
        self.assertIn('turn.choices.slice(0,12)',self.js)
        self.assertIn('request_id:turn.request_id',self.js)
        self.assertNotIn('selected_action:item.action,selected_target:target',self.js)
        self.assertNotIn('plan.recommendations.slice(visibleStart,visibleStart+3)',self.js)
        self.assertNotIn('正式79操作カタログ',self.js)
        self.assertNotIn('画面で入力',self.js)
        self.assertLess(self.html.index('id="messages"'),self.html.index('id="goal-grid"'))
        self.assertLess(self.html.index('id="goal-grid"'),self.html.index('id="chat-form"'))
        self.assertLess(self.html.index('id="chat-panel"'),self.html.index('id="messages"'))
        self.assertLess(self.html.index('id="chat-form"'),self.html.index('id="admin-dashboard"'))
        self.assertIn('.chat-panel{display:flex;flex-direction:column',self.css)
        self.assertIn('grid-template-columns:repeat(3,minmax(0,1fr))',self.css)
        self.assertNotIn('min-height:81px',self.css)
        self.assertNotIn('フォロー・タグ・公開候補を確認',self.html)
        self.assertEqual(self.html.count('class="goal"'),5)

    def test_media_save_history_uses_real_total_and_browsable_page_controls(self):
        self.assertIn('"/media/jobs?offset="+offset+"&limit=100"',self.js)
        self.assertIn('"次の100件"',self.js)
        self.assertIn('"前の100件"',self.js)
        self.assertIn('!data.has_next',self.js)
        self.assertNotIn('MP4保存履歴（最新100件）',self.js)

    def test_bulk_library_gallery_is_paginated_without_silent_200_limit(self):
        self.assertNotIn('found>=200',self.js)
        self.assertIn('references.slice(offset,offset+50)',self.js)
        self.assertIn('position.textContent=',self.js)
        self.assertIn('"/library/selected",{candidate_ids:batch}',self.js)
        self.assertIn('selectedCount.textContent=',self.js)
        self.assertIn('libraryOffset+=50;showLibrary()',self.js)
        self.assertNotIn('libraryOffset+=50;librarySelection.clear()',self.js)

    def test_owner_post_list_has_genuine_next_previous_page_controls(self):
        self.assertIn('view.action==="tumblr.list_posts"',self.js)
        self.assertIn('"next_target","次の投稿20件"',self.js)
        self.assertIn('"prev_target","前の投稿20件"',self.js)
        self.assertIn('selected_action:"tumblr.list_posts",selected_target:target',self.js)
        self.assertIn('view.total_verified===true',self.js)

    def test_published_draft_post_edit_delete_uses_real_owner_list(self):
        self.assertIn('draft.publish_state==="published"?"投稿後編集":"編集する"',self.js)
        self.assertIn('saveDraft.textContent="修正案を保存して確認"',self.js)
        self.assertIn('sourcePost+":"+revision',self.js)
        self.assertIn('savePublishedRevision(sourcePost,value).then',self.js)
        self.assertIn('action:"publisher.04"',self.js)
        self.assertIn('selected_action:"tumblr.edit_post"',self.js)
        self.assertIn('selected_action:"tumblr.delete_post",selected_target:draft.id',self.js)
        self.assertIn('draft.publish_state==="deleted"',self.js)
        self.assertIn('draft.publish_state==="changing"',self.js)
        self.assertIn('selected_action:"tumblr.reconcile_post"',self.js)
        self.assertIn('reconcile.textContent="投稿結果を再照合"',self.js)
        self.assertNotIn('["tumblr.publish_draft","tumblr.edit_post","tumblr.delete_post",',self.js)
        self.assertNotIn('input.placeholder="投稿ID"',self.js)

    def test_discovery_saved_pages_never_hide_rows_beyond_first_hundred(self):
        self.assertIn('view.stored_total',self.js)
        self.assertIn('view.stored_offset',self.js)
        self.assertIn('"stored_next_target","保存済みの次100件"',self.js)
        self.assertIn('"stored_prev_target","保存済みの前100件"',self.js)
        self.assertIn('selected_action:"tumblr.discover",selected_target:target',self.js)

    def test_connected_read_only_tumblr_exposes_write_reauthorization_button(self):
        self.assertIn('if(state.can_publish!==true)',self.js)
        self.assertIn('connect.textContent="投稿権限を追加"',self.js)
        self.assertIn('connect.textContent="Tumblr再連携"',self.js)
        self.assertIn('fetch("/oauth/start"',self.js)
        self.assertIn('url.hostname!=="www.tumblr.com"',self.js)

    def test_chat_first_without_oversized_metadata_or_repeated_explanations(self):
        self.assertNotIn('class="eyebrow"', self.html)
        self.assertNotIn('TGtumbler / Tumblr</span>', self.html)
        self.assertNotIn('Tumblr 操作センター</h1>', self.html)
        self.assertNotIn('分野のボタンを選ばなくても送信できます。', self.html)
        self.assertNotIn('何をしたいかを書いてください。未接続', self.html)
        self.assertNotIn('class="footnote"', self.html)
        self.assertNotIn('class="draft-info"', self.html)
        self.assertIn('id="revision" data-commit="__TUMBLR_COMMIT__" hidden', self.html)
        self.assertIn('id="connection" class="visually-hidden"', self.html)
        self.assertIn('id="messages" class="messages" role="log" aria-live="polite"></div>', self.html)
        self.assertLess(self.html.index('id="selected-title"'), self.html.index('id="messages"'))
        self.assertLess(self.html.index('id="messages"'), self.html.index('id="chat-form"'))
        self.assertIn('min-height:100dvh', self.css)
        self.assertIn('.composer{display:flex', self.css)
        self.assertIn('.messages{flex:1', self.css)
        self.assertNotIn('radial-gradient', self.css)
        self.assertNotIn('min-height:570px', self.css)

    def test_verified_structured_result_renderer(self):
        self.assertIn("function renderView(view)", self.js)
        self.assertIn("renderView(turn.view)", self.js)
        self.assertIn('view.status!=="connected"', self.js)
        self.assertIn('document.createElement("table")', self.js)
        self.assertIn('document.createElement("a")', self.js)
        self.assertIn('link.rel="noopener noreferrer"', self.js)
        self.assertIn('url.protocol!=="https:"', self.js)
        self.assertIn('view.action==="analytics.get_summary"', self.js)
        self.assertIn("Number.isFinite(item.value)", self.js)
        self.assertIn(".result-table", self.css)
        self.assertIn(".result-bar-track", self.css)
        self.assertIn('key==="thumbnail_url"', self.js)
        self.assertIn('host.endsWith(".media.tumblr.com")', self.js)
        self.assertIn('img.referrerPolicy="no-referrer"', self.js)
        self.assertIn(".result-thumbnail", self.css)

    def test_mobile_layout(self):
        self.assertIn("@media(max-width:760px)",self.css)
        self.assertIn('name="viewport"',self.html)

if __name__=="__main__":
    unittest.main()
