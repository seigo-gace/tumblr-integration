"""Actual Chromium against an isolated built release and real local HTTP/SQLite."""
import os
import faulthandler
import base64
import tempfile
import sqlite3
from pathlib import Path
from unittest.mock import patch
from playwright.sync_api import sync_playwright, expect
from tumblrkit.appserve import AppServer, build_release
from tumblrkit.assistant import Assistant
from tumblrkit.bridge import Bridge
from tumblrkit.discovery_store import DiscoveryStore
from tumblrkit.engagement_runtime import EngagementAdapter, RECEIPTS, UNDOS
from tumblrkit.analytics_runtime import AnalyticsAdapter
import csv

def main():
    faulthandler.dump_traceback_later(90, exit=True)
    print("CHROMIUM_ADMIN_START", flush=True)
    with tempfile.TemporaryDirectory() as work:
        root=Path(work)
        home=root/"home"
        home.mkdir()
        (home/".config"/"tgtumbler"/"tumblr-oauth").mkdir(parents=True,mode=0o700)
        with patch.dict(os.environ, {"HOME":str(home), "PLAYWRIGHT_BROWSERS_PATH":os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(Path.home()/".cache/ms-playwright")}):
            release=build_release(Path("app"),root/"dist",os.environ.get("GITHUB_SHA","a"*40))
            token="isolated-browser-test-only"
            store=DiscoveryStore(home/".config"/"tgtumbler"/"tumblr-oauth"/"discovery.sqlite3")
            def no_provider():
                raise AssertionError("browser history must not call provider")
            store.save_page("followers:followers",
                [{"name": "candidate-"+str(i).zfill(3),
                  "url": "https://candidate-"+str(i).zfill(3)+".tumblr.com"} for i in range(1,103)],
                [], 102, True)
            store.save_page("tag:browser-fixture", [],
                [{"candidate_id":"candidate-001:1","blog":"candidate-001","post_id":"1",
                  "url":"https://candidate-001.tumblr.com/post/1","title":"Isolated library test",
                  "type":"image","date":"","thumbnail_url":"","text_excerpt":"",
                  "tags":[],"note_count":0,"media_refs":[{"url":"https://64.media.tumblr.com/fixture-first.png","type":"image"},{"url":"https://64.media.tumblr.com/fixture-second.png","type":"image"},{"url":"https://64.media.tumblr.com/fixture-first.png","type":"image"}]}],1,True)
            adapter=EngagementAdapter("owner",store,no_provider,None,None)
            adapter.history()
            with sqlite3.connect(store.path) as db:
                db.executemany("INSERT INTO engagement_receipts(action,target,state,provider_post_id,updated_at) VALUES(?,?,?,?,?)",
                    [("engagement.like","source:"+str(i),"verified",str(i),i) for i in range(1,103)])
                db.execute("INSERT INTO engagement_undos(action,target,state,updated_at) VALUES(?,?,?,?)",
                           ("engagement.like","source:102","sent",103))
                db.execute("INSERT INTO engagement_undos(action,target,state,updated_at) VALUES(?,?,?,?)",
                           ("engagement.like","source:101","reserved",103))
            analytics=AnalyticsAdapter(store)
            with AppServer(release,token,assistant=Assistant(bridge=Bridge({"engagement":adapter,"analytics":analytics}),providers=[])) as server:
                base=f"http://127.0.0.1:{server.port}"
                with sync_playwright() as pw:
                    browser=pw.chromium.launch()
                    page=browser.new_page(viewport={"width":1280,"height":900})
                    errors=[]
                    page.on("pageerror",lambda error:errors.append(str(error)))
                    # Do not contact external sites even if future UI adds links.
                    pixel=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=")
                    fixture_media={"https://64.media.tumblr.com/fixture-first.png","https://64.media.tumblr.com/fixture-second.png"}
                    def route_request(route):
                        url=route.request.url
                        if url.startswith(base+"/"):route.continue_()
                        elif url in fixture_media:route.fulfill(status=200,content_type="image/png",body=pixel)
                        else:route.abort()
                    page.route("**/*",route_request)
                    # Seed real local records before the initial page load.
                    from tumblrkit.core import connect as dashboard_connect
                    from tumblrkit.campaign_runtime import CampaignContest as DashboardContest
                    from contextlib import closing as dashboard_closing
                    with dashboard_closing(dashboard_connect(str(server.httpd.draft_store.path))) as db:
                        DashboardContest(db).create("dashboard-browser","検証景品",deadline=4_000_000_000,winners=3,campaign_title="ダッシュボード実データ")
                        with db:db.execute("INSERT INTO campaign_entries(campaign_id,applicant_id,entered_at,status) VALUES(?,?,?,?)",
                            ("dashboard-browser","dashboard-applicant",100,"entered"))
                    print("CHROMIUM_ADMIN_LOGIN_START",flush=True)
                    page.goto(base+"/login")
                    page.locator("#token").fill(token)
                    with page.expect_response(lambda res:res.url==base+"/admin/summary"):
                        page.get_by_role("button",name="ログイン").click()
                    expect(page.locator("#chat-form")).to_be_hidden()
                    expect(page.locator("#admin-dashboard")).to_be_visible()
                    expect(page.locator("#dashboard-tools")).to_be_hidden()
                    expect(page.locator(".home-overview")).to_be_visible()
                    expect(page.locator(".home-quick button")).to_have_count(5)
                    expect(page.locator(".home-shipping")).to_be_visible()
                    expect(page.locator(".home-privacy")).to_be_visible()
                    expect(page.locator(".home-notices")).to_be_visible()
                    expect(page.locator(".home-policy")).to_be_visible()
                    expect(page.locator(".home-overview")).to_contain_text("通知待ち")
                    expect(page.locator(".home-overview")).to_contain_text("削除期限")
                    # Validate reference structure at desktop, tablet and phone widths.
                    for width,height in [(1280,900),(1920,1080),(768,1024),(390,844),(320,568)]:
                        page.set_viewport_size({"width":width,"height":height})
                        geometry=page.evaluate("""()=>{const r=s=>document.querySelector(s).getBoundingClientRect();const a=r('.home-overview'),b=r('.home-notices'),c=r('.home-shipping');return {a:a.x,b:b.x,ct:c.top,nt:b.top,overflow:document.documentElement.scrollWidth>innerWidth+1,columns:getComputedStyle(document.querySelector('.home-grid')).gridTemplateColumns}}""")
                        assert not geometry["overflow"],(width,geometry)
                        if width>=1100:
                            expect(page.locator("#admin-nav")).to_be_visible()
                            expect(page.locator("#mobile-nav")).to_be_hidden()
                            assert geometry["b"]>geometry["a"],geometry
                        else:
                            expect(page.locator("#mobile-nav")).to_be_visible()
                            if width<700:assert geometry["nt"]>geometry["ct"] and abs(geometry["a"]-geometry["b"])<1,geometry
                        if width in (1280,390):
                            print("DASHBOARD_REFERENCE_SCREENSHOT_"+str(width)+"="+base64.b64encode(page.screenshot(type="jpeg",quality=50)).decode("ascii"),flush=True)
                    page.set_viewport_size({"width":1280,"height":900})
                    page.locator('#admin-nav [data-admin="operations"]').click()
                    expect(page.locator("#dashboard-tools")).to_be_visible()
                    # Use the actual authenticated browser origin (Chromium
                    # permits the Secure session cookie on local HTTP).
                    schema_response=page.evaluate("""async()=>{const r=await fetch('/dashboard/operations',{credentials:'same-origin'});return {status:r.status,body:await r.text()}}""")
                    assert schema_response["status"]==200,schema_response
                    import json
                    schema=json.loads(schema_response["body"])
                    from tumblrkit.action_catalog import CATALOG
                    assert {item.action_id for item in CATALOG}<={item["id"] for item in schema["actions"]}
                    page.locator("#dashboard-area").select_option("publisher")
                    page.locator("#dashboard-action").select_option("publisher.01")
                    page.locator('#dashboard-fields [name="text"]').fill("AI未使用の直接入力試験")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as direct_saved:
                        page.locator("#dashboard-run").click()
                    assert direct_saved.value.request.post_data_json["dashboard"] is True
                    assert direct_saved.value.json()["state"]=="completed",direct_saved.value.json()
                    assert any(d["text"]=="AI未使用の直接入力試験" for d in server.httpd.draft_store.list())
                    expect(page.locator("#dashboard-run")).to_be_enabled()
                    expect(page.locator("#chat-form")).to_be_hidden()
                    page.locator('#admin-nav [data-admin="home"]').click()
                    page.locator("#ai-toggle").click()
                    expect(page.locator("#chat-form")).to_be_visible()
                    expect(page.locator("#dashboard-tools")).to_be_hidden()
                    expect(page.locator("#admin-content")).to_contain_text("ダッシュボード実データ")
                    expect(page.locator("#admin-content")).to_contain_text("dashboard-applicant")
                    assert page.url==base+"/"
                    assert page.locator("#messages").bounding_box()["x"]>page.locator("#admin-dashboard").bounding_box()["x"]
                    assert page.locator("#messages").bounding_box()["width"]>=700
                    assert page.locator("#messages").bounding_box()["height"]>=450
                    assert page.locator("#layout-toggle").count()==0
                    def assert_layout(page,width,height):
                        page.set_viewport_size({"width":width,"height":height})
                        # Check geometry rather than Playwright visibility (which permits overlapping controls).
                        info=page.evaluate("""() => {
                          const rect=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,b:r.bottom,t:r.top,l:r.left,r:r.right}};
                          const order=['#admin-chat-title','#messages','.goals','#assist','#chat-form'].map(s=>document.querySelector(s)).filter(e=>e.getClientRects().length);
                          const overlaps=[];
                          for(let i=1;i<order.length;i++)if(rect(order[i-1]).b>rect(order[i]).t+1)overlaps.push([order[i-1].id||order[i-1].className,order[i].id||order[i].className]);
                          const nav=document.querySelector('#admin-nav'),n=rect(nav);
                          const clipped=[...nav.querySelectorAll('button,a')].filter(e=>e.getClientRects().length).filter(e=>{const r=rect(e);return r.l<n.l-1||r.r>n.r+1||(innerWidth<1100&&(r.t<n.t-1||r.b>n.b+1))}).map(e=>e.textContent);
                          const form=rect(document.querySelector('#chat-form')),panel=rect(document.querySelector('#chat-panel'));
                          return {overlaps,clipped,formContained:form.b<=panel.b+1&&form.l>=panel.l-1&&form.r<=panel.r+1,overflow:document.documentElement.scrollWidth>innerWidth+1};
                        }""")
                        assert not info["overlaps"] and not info["clipped"] and info["formContained"] and not info["overflow"],(width,height,info)
                        for selector in ('[data-goal="巡回"]','#send'):
                            control=page.locator(selector)
                            control.scroll_into_view_if_needed()
                            assert control.evaluate("""e=>{const r=e.getBoundingClientRect(),hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return e.contains(hit)}"""),(width,height,selector)
                    for width,height in [(320,568),(375,812),(390,844),(650,600),(660,610),(680,610),(740,360),(768,1024),(1024,600),(1100,700),(1280,900),(1920,1080)]:
                        assert_layout(page,width,height)
                    page.set_viewport_size({"width":1280,"height":900})
                    print("CHROMIUM_NONOVERLAPPING_CONTROLS=PASS",flush=True)
                    print("CHROMIUM_ADMIN_LOGIN_READY",flush=True)
                    # Both legacy URLs resolve to the same authenticated page.
                    for alias in ("/admin","/admin/"):
                        page.goto(base+alias)
                        expect(page.locator("#admin-content")).to_contain_text("ダッシュボード実データ")
                        expect(page.locator("#chat-form")).to_be_hidden()
                        page.locator("#ai-toggle").click()
                        expect(page.locator("#chat-form")).to_be_visible()
                    page.goto(base+"/")
                    expect(page.locator("#admin-content")).to_contain_text("dashboard-applicant")
                    page.locator("#ai-toggle").click()
                    page.locator("#instruction").fill("管理メニュー操作前の入力を保持")
                    page.evaluate("window.savedChatNode=document.getElementById('messages')")
                    page.locator('#admin-nav [data-admin="entries"]').click()
                    expect(page.locator("#admin-content")).to_contain_text("dashboard-applicant")
                    expect(page.locator(".entry-filter-tabs button")).to_have_count(3)
                    page.locator(".entry-filter-tabs").get_by_role("button",name="当選",exact=True).click()
                    expect(page.locator(".entry-filter-list")).to_contain_text("条件に一致する応募者はいません。")
                    page.locator(".entry-filter-tabs").get_by_role("button",name="すべて",exact=True).click()
                    expect(page.locator(".entry-filter-list")).to_contain_text("dashboard-applicant")
                    page.get_by_role("searchbox",name="応募者検索").fill("no-matching-applicant")
                    expect(page.locator(".entry-filter-list")).to_contain_text("条件に一致する応募者はいません。")
                    page.get_by_role("searchbox",name="応募者検索").fill("dashboard-applicant")
                    expect(page.locator(".entry-filter-list")).to_contain_text("dashboard-applicant")
                    for tab,heading in [("shipping","当選・発送状況"),("mail","結果通知・メール"),("privacy","個人情報保護"),("settings","接続・運営設定"),("logs","操作履歴")]:
                        page.locator('#admin-nav [data-admin="'+tab+'"]').click()
                        expect(page.locator("#admin-content")).to_contain_text(heading)
                    page.locator('#admin-nav [data-admin="campaign"]').click()
                    expect(page.locator(".campaign-reference-stats .campaign-reference-stat")).to_have_count(4)
                    expect(page.locator(".campaign-reference-current")).to_be_visible()
                    expect(page.locator(".campaign-reference-quick button")).to_have_count(4)
                    expect(page.locator(".campaign-reference-recent")).to_contain_text("dashboard-applicant")
                    expect(page.locator(".campaign-reference-memo")).to_be_visible()
                    page.locator("#admin-content").get_by_role("button",name="新規企画を作る").click()
                    expect(page.locator("#chat-form")).to_be_hidden()
                    expect(page.locator("#dashboard-action")).to_have_value("campaign.01")
                    expect(page.locator('#dashboard-fields [name="campaign_id"]')).to_be_visible()
                    expect(page.locator('#dashboard-fields [name="campaign_id"]')).to_have_value("")
                    expect(page.locator("#dashboard-feedback")).not_to_contain_text("AI応答")
                    page.locator('#admin-nav [data-admin="home"]').click()
                    expect(page.locator("#admin-dashboard")).to_be_visible()
                    page.locator("#ai-toggle").click()
                    expect(page.locator("#instruction")).to_have_value("管理メニュー操作前の入力を保持")
                    assert page.evaluate("window.savedChatNode===document.getElementById('messages')")
                    assert page.url==base+"/"
                    expect(page.locator("#send")).to_be_enabled()
                    page.locator("#instruction").fill("")
                    for width,height in [(320,568),(390,844),(768,1024),(1280,900)]:
                        page.set_viewport_size({"width":width,"height":height})
                        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1"),(width,height)
                        expect(page.locator("#tools-toggle")).to_be_visible()
                        expect(page.locator("#chat-form")).to_be_visible()
                        expect(page.locator("#admin-dashboard")).to_be_visible()
                    page.set_viewport_size({"width":390,"height":844})
                    page.locator("#nav-toggle").click()
                    page.locator('#admin-nav [data-admin="entries"]').click()
                    expect(page.locator("#admin-title")).to_be_in_viewport()
                    expect(page.locator("#admin-content")).to_contain_text("dashboard-applicant")
                    page.locator("#nav-toggle").click()
                    page.locator('#admin-nav [data-admin="home"]').click()
                    page.locator("#send").scroll_into_view_if_needed()
                    expect(page.locator("#send")).to_be_in_viewport()
                    page.set_viewport_size({"width":1280,"height":900})
                    # A failed summary must not disable chat; refresh recovers without reload.
                    page.route("**/admin/summary",lambda route:route.fulfill(status=503,content_type="application/json",body='{"error":"fixture"}'))
                    page.reload()
                    expect(page.locator("#admin-updated")).to_contain_text("取得失敗")
                    expect(page.locator("#chat-form")).to_be_hidden()
                    page.locator("#ai-toggle").click()
                    expect(page.locator("#chat-form")).to_be_visible()
                    expect(page.locator("#send")).to_be_enabled()
                    page.unroute("**/admin/summary")
                    page.locator("#admin-refresh").click()
                    expect(page.locator("#admin-content")).to_contain_text("dashboard-applicant")
                    print("CHROMIUM_UNIFIED_DASHBOARD_ENTRY_AND_CONTINUATION=PASS",flush=True)
                    # Real authenticated upload and actual assistant proposal, not mocked HTTP.
                    page.set_viewport_size({"width":390,"height":844})
                    page.locator("#attach-open").scroll_into_view_if_needed()
                    expect(page.locator("#attach-open")).to_be_visible()
                    with page.expect_file_chooser() as chooser:
                        page.locator("#attach-open").click()
                    chooser.value.set_files({"name":"phone.png","mimeType":"image/png","buffer":pixel})
                    expect(page.locator("#attachment-list")).to_contain_text("phone.png")
                    expect(page.locator("#chat-media-post")).to_be_visible()
                    page.locator("#instruction").fill("この画像を投稿して")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        page.locator("#send").click()
                    data=reply.value.json()
                    assert data["state"]=="confirmation_required" and data["action"]=="tumblr_api.post_npf_create",data
                    assert data["executed"] is False
                    expect(page.locator("#messages")).to_contain_text("phone.png")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as aborted:
                        page.locator("#abort").click()
                    assert aborted.value.json()["state"]=="aborted"
                    expect(page.locator("#send")).to_be_enabled()
                    expect(page.locator("#attachment-list")).to_contain_text("phone.png")
                    expect(page.locator("#instruction")).to_have_value("この画像を投稿して")
                    page.locator("#chat-media-state").select_option("queue")
                    expect(page.locator("#chat-media-schedule")).to_be_visible()
                    page.locator("#chat-media-schedule").fill("2099-01-02T12:00")
                    page.locator("#instruction").fill("予約する本文")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as scheduled:
                        page.locator("#chat-media-post").click()
                    schedule_result=scheduled.value.json()
                    assert schedule_result["state"]=="confirmation_required",schedule_result
                    assert schedule_result["executed"] is False
                    assert "publish_on" in schedule_result["text"]
                    with page.expect_response(lambda res:res.url==base+"/assistant") as cancelled:
                        page.locator("#abort").click()
                    assert cancelled.value.json()["state"]=="aborted"
                    expect(page.locator("#chat-media-schedule")).to_have_value("2099-01-02T12:00")
                    page.locator("#attachment-list button").click()
                    page.locator("#instruction").fill("")
                    page.set_viewport_size({"width":1280,"height":900})
                    print("CHROMIUM_MOBILE_ATTACHMENT_TO_POST_PROPOSAL=PASS",flush=True)
                    # An API acknowledgement does not establish its actual effect.
                    def acknowledge(route):
                        import json
                        route.fulfill(status=200,content_type="application/json",body=json.dumps({
                            "state":"completed","text":"公式API応答のみ確認","executed":True,
                            "effect_verification":"acknowledged","provider":"conversation"}))
                    page.route("**/assistant",acknowledge)
                    page.locator("#instruction").fill("結果表示の隔離検証")
                    with page.expect_response(lambda res:res.url==base+"/assistant"):
                        page.locator("#send").click()
                    expect(page.locator("#operation-status")).to_have_text("結果未確認")
                    expect(page.locator("#messages")).to_contain_text("公式API応答のみ確認")
                    page.unroute("**/assistant",acknowledge)
                    print("CHROMIUM_ACKNOWLEDGEMENT_NOT_VERIFIED_EFFECT=PASS",flush=True)
                    # The owner-only invitation secret is never a chat message or stored token.
                    page.locator("#instruction").fill("招待コードでコミュニティに参加したい")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        page.locator("#send").click()
                    assert reply.value.json()["secure_invite_input"] is True
                    invite=page.locator("[data-secure-invite]")
                    expect(invite).to_be_visible()
                    expect(invite.get_by_label("招待コード",exact=True)).to_have_attribute("type","password")
                    invite.get_by_label("招待先コミュニティ名").fill("example")
                    invite.get_by_label("招待コード",exact=True).fill("PrivateBrowserFixture123")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        invite.get_by_role("button",name="参加内容を確認").click()
                    assert reply.value.json()["state"]=="confirmation_required"
                    assert "PrivateBrowserFixture123" not in reply.value.text()
                    expect(page.locator("#messages")).not_to_contain_text("PrivateBrowserFixture123")
                    expect(page.locator("[data-secure-invite]")).to_have_count(0)
                    assert not page.evaluate("Object.values(sessionStorage).concat(Object.values(localStorage)).some(v=>v.includes('PrivateBrowserFixture123'))")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        page.locator("#abort").click()
                    assert reply.value.json()["state"]=="aborted"
                    print("CHROMIUM_SECURE_INVITE_INPUT_NO_SECRET_ECHO=PASS",flush=True)
                    page.locator("#ai-toggle").click()
                    page.locator('#admin-nav [data-admin="settings"]').click()
                    page.locator("#admin-content").get_by_role("button",name="招待コードで参加",exact=True).click()
                    invite=page.locator("#dashboard-results [data-secure-invite]")
                    expect(invite).to_be_visible()
                    expect(page.locator("#chat-form")).to_be_hidden()
                    invite.get_by_label("招待先コミュニティ名").fill("example")
                    invite.get_by_label("招待コード",exact=True).fill("PrivateDirectFixture456")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as proposal:
                        invite.get_by_role("button",name="参加内容を確認").click()
                    assert proposal.value.request.post_data_json["dashboard"] is True
                    assert proposal.value.json()["state"]=="confirmation_required"
                    assert "PrivateDirectFixture456" not in proposal.value.text()
                    expect(page.locator("#dashboard-results")).not_to_contain_text("PrivateDirectFixture456")
                    expect(page.locator("#dashboard-confirm")).to_be_enabled()
                    with page.expect_response(lambda res:res.url==base+"/assistant") as cancelled:
                        page.locator("#dashboard-cancel").click()
                    assert cancelled.value.json()["state"]=="aborted"
                    expect(page.locator("#dashboard-run")).to_be_enabled()
                    page.locator('#admin-nav [data-admin="home"]').click()
                    page.locator("#ai-toggle").click()
                    print("CHROMIUM_DIRECT_SECURE_INVITE_INPUT=PASS",flush=True)
                    # Validate the actual rendered schema and exact next-page payload.
                    def official_query(route):
                        import json
                        body=route.request.post_data_json
                        if body.get("catalog_action")=="tumblr_api.blog_posts":
                            assert body["catalog_payload"]=={"target":"source","post_type":"photo","offset":"1","limit":"1"}
                            view={"kind":"records","status":"connected","title":"条件指定投稿の次ページ","columns":["name","title"],"rows":[{"name":"124","title":"次の投稿"}],"total":1}
                        else:
                            view={"kind":"records","status":"connected","title":"公式取得UI検証","columns":["name","uuid"],"rows":[{"name":"example","uuid":"t:AbCd123"}],"total":1,"api_page":True,"operation_id":"tumblr_api.blog_posts","next_fields":{"target":"source","post_type":"photo","offset":"1","limit":"1"}}
                        route.fulfill(status=200,content_type="application/json",body=json.dumps({"state":"completed","text":"公式取得の隔離表示","view":view,"executed":True}))
                    page.route("**/assistant",official_query)
                    page.locator("#instruction").fill("公式取得の隔離表示")
                    with page.expect_response(lambda res:res.url==base+"/assistant"):
                        page.locator("#send").click()
                    expect(page.locator("#messages")).to_contain_text("t:AbCd123")
                    # Responsive record cards intentionally hide table headers.
                    # Verify the actual UUID-labelled cell in both layouts.
                    uuid_cell=page.locator('#messages td[data-label="UUID"]').filter(has_text="t:AbCd123")
                    expect(uuid_cell).to_be_visible()
                    expect(uuid_cell).to_have_text("t:AbCd123")
                    page.set_viewport_size({"width":390,"height":844})
                    expect(uuid_cell).to_be_visible()
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
                    page.set_viewport_size({"width":1280,"height":900})
                    with page.expect_response(lambda res:res.url==base+"/assistant"):
                        page.get_by_role("button",name="公式APIから次のページを取得").last.click()
                    expect(page.locator("#messages")).to_contain_text("次の投稿")
                    page.unroute("**/assistant",official_query)
                    print("CHROMIUM_UUID_AND_EXACT_QUERY_CONTINUATION=PASS",flush=True)
                    tags=["検証"+str(i)+"日"*50 for i in range(220)]
                    data="\n".join(tags)
                    assert len(data)>2000 and len(data.encode("utf-8"))>32768
                    page.locator("#instruction").fill("登録タグを追加")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        page.locator("#send").click()
                    assert reply.value.json()["tag_import_pending"] is True
                    page.locator("#instruction").fill(data)
                    expect(page.locator("#instruction")).to_have_value(data)
                    with page.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        page.locator("#send").click()
                    turn=reply.value.json()
                    assert turn["state"]=="completed",turn
                    assert set(tags)<=set(server.httpd.discovery_store.registered_tags())
                    rendered={r["name"] for v in turn["views"] for r in v["rows"]}
                    assert {"#"+tag for tag in tags}<=rendered
                    print("CHROMIUM_LONG_TAG_INPUT_ALL_RECORDS=PASS",flush=True)
                    server.httpd.discovery_store.set_registered_tags(tags,False)
                    page.reload()
                    expect(page.locator("#chat-form")).to_be_hidden()
                    page.locator("#ai-toggle").click()
                    expect(page.locator("#chat-form")).to_be_visible()
                    expect(page.locator("#goal-grid button")).to_have_count(5)
                    assert page.locator("#messages").bounding_box()["width"]>=420
                    assert page.locator("#messages").bounding_box()["x"]>page.locator("#admin-dashboard").bounding_box()["x"]
                    assert page.locator("#chat-form").bounding_box()["y"]+page.locator("#chat-form").bounding_box()["height"]<=901
                    expect(page.locator("#owner-tools")).to_be_hidden()
                    page.locator("#tools-toggle").click()
                    expect(page.locator("#owner-tools")).to_be_visible()
                    page.locator("#tools-close").click()
                    print("CHROMIUM_DESKTOP_ASSISTANT_LAYOUT=PASS",flush=True)
                    # Resize the same authenticated browser, preserving the real input and selected goals.
                    page.locator("#instruction").fill("幅変更で入力を保持")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as shortcut:
                        page.locator('[data-goal="巡回"]').click()
                    assert shortcut.value.json()["state"]=="input_required"
                    expect(page.locator("#messages")).to_contain_text("巡回を実行します")
                    expect(page.locator("#instruction")).to_have_value("幅変更で入力を保持")
                    for width,height in [(320,568),(390,844),(599,650),(600,650),(660,610),(680,610),(768,1024),(900,700),(1024,600),(1099,700),(1100,700),(1366,768),(1920,1080),(740,360),(320,300)]:
                        page.set_viewport_size({"width":width,"height":height})
                        expect(page.locator("#instruction")).to_have_value("幅変更で入力を保持")
                        expect(page.locator("#messages")).to_contain_text("巡回を実行します")
                        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"), (width,height,"root overflow")
                        assert page.locator("#messages").bounding_box()["width"]>=min(width-32,420), (width,height,"chat too narrow")
                        assert_layout(page,width,height)
                        expect(page.locator("#send")).to_be_in_viewport()
                        page.locator("#tools-toggle").click()
                        expect(page.locator("#owner-tools")).to_be_visible()
                        expect(page.locator("#show-library")).to_be_visible()
                        page.locator("#tools-close").click()
                        expect(page.locator("#owner-tools")).to_be_hidden()
                        expect(page.locator("#admin-dashboard")).to_be_visible()
                        assert page.locator("#goal-grid button").count()==5
                    page.set_viewport_size({"width":1280,"height":900})
                    with page.expect_response(lambda res:res.url==base+"/assistant"):
                        page.locator("#abort").click()
                    expect(page.locator("#operation-status")).to_have_text("中断")
                    expect(page.locator("#send")).to_be_enabled()
                    page.locator("#instruction").fill("")
                    print("CHROMIUM_RESPONSIVE_SPLIT_TABLET_BREAKPOINTS=PASS",flush=True)
                    page.locator("#instruction").fill("実ブラウザの保存試験")
                    page.locator("#tools-toggle").click()
                    page.locator("#save-draft").click()
                    expect(page.locator("#draft-list")).to_contain_text("実ブラウザの保存試験")
                    page.locator("#draft-list .draft-item").filter(has_text="実ブラウザの保存試験").get_by_role("button",name="プレビュー",exact=True).click()
                    page.locator("#tools-close").click()
                    expect(page.locator("#messages")).to_contain_text("実ブラウザの保存試験")
                    assert any(d["text"]=="実ブラウザの保存試験" for d in server.httpd.draft_store.list())
                    # The actual assistant result includes the complete persisted body and editing controls.
                    print("CHROMIUM_ADMIN_LONG_DRAFT_START",flush=True)
                    body="長文表示の検証"+"あ"*1700+"末尾確認"
                    page.locator("#instruction").fill("投稿文をゼロから作る\n本文: "+body)
                    with page.expect_response(lambda res:res.url==base+"/assistant") as authored:
                        page.locator("#send").click()
                    print("CHROMIUM_ADMIN_LONG_DRAFT_RESPONSE",flush=True)
                    data=authored.value.json()
                    assert data["state"]=="completed",data
                    expect(page.locator(".draft-result").last.locator(".draft-result-text")).to_have_text(body)
                    print("CHROMIUM_ADMIN_DRAFT_EDIT_START",flush=True)
                    page.locator(".draft-result").last.get_by_role("button",name="編集する").click()
                    expect(page.locator("#instruction")).to_have_value(body)
                    # Cancel editing via original reset path before the existing browser checks.
                    page.locator("#instruction").fill("")
                    print("CHROMIUM_ADMIN_RELOAD_START",flush=True)
                    page.reload()
                    expect(page.locator("#chat-form")).to_be_hidden()
                    page.locator("#ai-toggle").click()
                    expect(page.locator("#chat-form")).to_be_visible()
                    faulthandler.cancel_dump_traceback_later()
                    print("CHROMIUM_COMPLETE_DRAFT_RESULT=PASS",flush=True)
                    with page.expect_response(lambda res: "/library?" in res.url) as lib:
                        page.locator("#tools-toggle").click()
                        page.locator("#show-library").click()
                    assert lib.value.status==200, f"library HTTP {lib.value.status}"
                    assert lib.value.json()["verified"] is True
                    expect(page.locator(".library-panel").first).to_be_visible()
                    assert server.httpd.library.resume_item() is None
                    page.locator("#instruction").fill("画像・動画を開く\n候補ID: candidate-001:1")
                    with page.expect_response(lambda res:res.url==base+"/library/progress") as saved:
                        page.locator("#send").click()
                    assert saved.value.json()["verified"] is True
                    viewer=page.locator(".library-viewer").last
                    expect(viewer).to_contain_text("1 / 2")
                    assert lib.value.json()["items"][0]["media_display_indices"]==[0,1]
                    print("CHROMIUM_CACHED_DUPLICATE_MEDIA_HIDDEN=PASS",flush=True)
                    with page.expect_response(lambda res:res.url==base+"/library/progress") as saved:
                        viewer.get_by_role("button",name="次へ",exact=True).click()
                    assert saved.value.json()["verified"] is True
                    expect(viewer).to_contain_text("2 / 2")
                    assert server.httpd.library.resume_item()["last_media_index"]==1
                    # A fresh page loses browser-side state; the DB remains authoritative.
                    page.reload()
                    expect(page.locator("#chat-form")).to_be_hidden()
                    page.locator("#ai-toggle").click()
                    expect(page.locator("#chat-form")).to_be_visible()
                    page.locator("#instruction").fill("前回の続きから見る")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        page.locator("#send").click()
                    result=reply.value.json()
                    assert result["action"]=="library.06" and result["view"]["index"]==1
                    viewer=page.locator(".library-viewer").last
                    expect(viewer).to_contain_text("2 / 2")
                    expect(viewer.locator("img")).to_have_attribute("src","https://64.media.tumblr.com/fixture-second.png")
                    follow=page.locator(".next-actions")
                    with page.expect_response(lambda res: res.url==base+"/assistant") as selected:
                        follow.get_by_role("link",name="お気に入りに登録",exact=True).click()
                    selected_turn=selected.value.json()
                    assert selected_turn["state"]=="completed" and selected_turn["action"]=="library.04",selected_turn
                    assert server.httpd.library.selected(["candidate-001:1"])["items"][0]["favorite"] is True
                    print("CHROMIUM_LIBRARY_RESUME=PASS",flush=True)
                    # Real browser -> owner HTTP -> existing MediaSave/SQLite.
                    # Network bytes are an isolated image fixture, not Tumblr evidence.
                    from tumblrkit.media_save import MediaError
                    class FixtureImage:
                        def __init__(self):self.calls=[];self.fail=True
                        def probe(self,url):
                            assert url in fixture_media
                            self.calls.append(("HEAD",url))
                            return len(pixel)
                        def fetch(self,url,path,size):
                            assert size==len(pixel)
                            self.calls.append(("GET",url))
                            if self.fail:raise MediaError("MEDIA_SIZE_CHANGED")
                            path.write_bytes(pixel)
                            return size
                    downloader=FixtureImage()
                    server.httpd.media_save.image_downloader=downloader
                    page.once("dialog",lambda d:d.dismiss())
                    viewer.get_by_role("button",name="画像保存",exact=True).click()
                    assert downloader.calls==[]
                    page.once("dialog",lambda d:d.accept())
                    with page.expect_response(lambda res:res.url==base+"/media/save") as failed:
                        viewer.get_by_role("button",name="画像保存",exact=True).click()
                    assert failed.value.status==422
                    job=server.httpd.media_save.list()["jobs"][0]
                    assert job["state"]=="failed" and job["media_index"]==1
                    downloader.fail=False
                    page.locator("#instruction").fill("保存状況を見る")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as history:
                        page.locator("#send").click()
                    assert history.value.json()["action"]=="media.04"
                    retry=page.get_by_role("button",name="保存失敗を再試行",exact=True)
                    expect(retry).to_be_visible()
                    page.once("dialog",lambda d:d.accept())
                    with page.expect_response(lambda res:res.url==base+"/media/save") as retried:
                        retry.click()
                    assert retried.value.status==200 and retried.value.json()["job_id"]==job["id"]
                    assert retried.value.request.post_data_json["retry_job_id"]==job["id"]
                    assert server.httpd.media_save.list()["total"]==1
                    assert server.httpd.media_save.file(job["id"]).read_bytes()==pixel
                    print("CHROMIUM_MEDIA_HISTORY_EXACT_RETRY=PASS",flush=True)
                    # A generated offline video exercises the actual FFmpeg
                    # conversion, the natural-language media.02 route, saved
                    # ledger, and Chromium's authenticated download.
                    import subprocess,shutil,hashlib
                    from tumblrkit.media_save import Transcoder
                    ffmpeg=shutil.which("ffmpeg")
                    ffprobe=shutil.which("ffprobe")
                    assert ffmpeg and ffprobe
                    original=root/"fixture-video.mkv"
                    subprocess.run([ffmpeg,"-hide_banner","-loglevel","error","-nostdin",
                        "-f","lavfi","-i","color=c=blue:s=160x90:r=10:d=1",
                        "-c:v","mpeg4","-pix_fmt","yuv420p",str(original)],
                        capture_output=True,check=True,timeout=20)
                    video_bytes=original.read_bytes()
                    video_url="https://64.media.tumblr.com/fixture-video.mp4"
                    store.save_page("tag:video-fixture",[],[
                        {"candidate_id":"video-fixture:2","blog":"video-fixture","post_id":"2",
                         "url":"https://video-fixture.tumblr.com/post/2","title":"Offline conversion",
                         "type":"video","date":"","thumbnail_url":"","text_excerpt":"","tags":[],
                         "note_count":0,"media_refs":[{"url":video_url,"type":"video"}]}],1,True)
                    class FixtureVideo:
                        def __init__(self):self.calls=[]
                        def probe(self,url):
                            assert url==video_url
                            self.calls.append("HEAD")
                            return len(video_bytes)
                        def fetch(self,url,path,size):
                            assert url==video_url and size==len(video_bytes)
                            self.calls.append("GET")
                            path.write_bytes(video_bytes)
                            return size
                    video_downloader=FixtureVideo()
                    server.httpd.media_save.downloader=video_downloader
                    converter=Transcoder(ffprobe,ffmpeg)
                    assert converter._probe(original)["video"]=="mpeg4"
                    server.httpd.media_save.transcoder=converter
                    command="動画をMP4で保存\n候補ID: video-fixture:2\nメディア番号: 0\n権利: 承諾"
                    for _ in range(2):
                        page.locator("#instruction").fill(command)
                        with page.expect_response(lambda res:res.url==base+"/assistant") as saved:
                            page.locator("#send").click()
                        result=saved.value.json()
                        assert result["state"]=="completed" and result["action"]=="media.02",result
                        video_job=result["view"]["id"]
                        assert video_job==server.httpd.media_save.list(candidate_id="video-fixture:2")["jobs"][0]["id"]
                    assert video_downloader.calls==["HEAD","GET"]
                    target=server.httpd.media_save.file(video_job)
                    assert converter._probe(target)["video"]=="h264"
                    link=page.get_by_role("link",name="保存済みファイルを取得").last
                    expect(link).to_be_visible()
                    with page.expect_download() as downloaded:
                        link.click()
                    raw=downloaded.value.path().read_bytes()
                    assert raw==target.read_bytes() and b"ftyp" in raw[:32]
                    with sqlite3.connect(store.path) as db:
                        row=db.execute("SELECT state,sha256,output_bytes FROM media_save_jobs WHERE id=?",(video_job,)).fetchone()
                    assert row==("completed",hashlib.sha256(raw).hexdigest(),len(raw))
                    print("CHROMIUM_MEDIA_MP4_CONVERSION_DOWNLOAD=PASS",flush=True)
                    # Actual contextual link -> existing assistant, no new model invocation.
                    follow=page.locator(".next-actions")
                    expect(follow.get_by_role("link",name="保存状況を見る")).to_be_visible()
                    with page.expect_response(lambda res:res.url==base+"/assistant") as next_result:
                        follow.get_by_role("link",name="保存状況を見る").click()
                    assert next_result.value.json()["action"]=="media.04"
                    # Search scope is exact and includes already saved files; cache must not redownload.
                    page.locator("#instruction").fill("検索する\n検索語: candidate-001")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as found:
                        page.locator("#send").click()
                    assert found.value.json()["action"]=="library.07"
                    panel=page.locator(".library-panel").last
                    expect(panel.get_by_role("button",name="画像保存 1",exact=True)).to_be_visible()
                    expect(panel.get_by_role("button",name="画像保存 2",exact=True)).to_be_visible()
                    panel.get_by_role("button",name="表示中をすべて選択").click()
                    expect(panel.get_by_role("checkbox").first).to_be_checked()
                    panel.get_by_role("button",name="表示中の選択を解除").click()
                    expect(panel.get_by_role("checkbox").first).not_to_be_checked()
                    bulk_button=panel.get_by_role("button",name="検索・絞り込み全件を一括保存")
                    dialogs=[]
                    def bulk_dialog(d):
                        dialogs.append(d.message)
                        if len(dialogs)==1:d.dismiss()
                        else:d.accept()
                    page.on("dialog",bulk_dialog)
                    before=server.httpd.media_save.list()["total"]
                    bulk_button.click()
                    expect(bulk_button).to_be_enabled()
                    assert len(dialogs)==1 and server.httpd.media_save.list()["total"]==before
                    bulk_button.click()
                    expect(page.locator(".media-batch").last).to_contain_text("全2件：保存確認 2件／失敗 0件／結果未確認 0件／未実行 0件")
                    page.remove_listener("dialog",bulk_dialog)
                    assert len(dialogs)==2
                    assert server.httpd.media_save.list(candidate_id="candidate-001:1")["total"]==2
                    assert downloader.calls.count(("GET","https://64.media.tumblr.com/fixture-second.png"))==2
                    print("CHROMIUM_CONTEXTUAL_LINK_AND_ALL_MEDIA_SAVE=PASS",flush=True)
                    with page.expect_response(lambda res:res.url==base+"/assistant") as shortcut:
                        page.locator('[data-goal="投稿"]').click()
                    assert shortcut.value.json()["state"]=="input_required"
                    expect(page.locator(".assistant-choices")).to_be_visible()
                    with page.expect_response(lambda res:res.url==base+"/assistant") as picked:
                        page.locator(".assistant-choices").get_by_role("button",name="新規投稿文").click()
                    assert picked.value.json()["state"]=="input_required"
                    expect(page.locator("#messages")).to_contain_text("投稿する本文")
                    with page.expect_response(lambda res:res.url==base+"/assistant"):
                        page.locator("#abort").click()
                    expect(page.locator("#operation-status")).to_have_text("中断")
                    expect(page.locator("#send")).to_be_enabled()
                    print("CHROMIUM_DIRECT_SHORTCUT=PASS",flush=True)
                    page.locator("#instruction").fill("交流履歴を見る")
                    page.locator("#send").click()
                    expect(page.get_by_role("heading",name="交流履歴",exact=True)).to_be_visible()
                    expect(page.get_by_role("button",name="交流履歴の全件・操作詳細")).to_be_visible()
                    page.get_by_role("button",name="交流履歴の全件・操作詳細").click()
                    history=page.locator(".result-view").filter(has=page.get_by_role("heading",name="交流履歴（保存済みの操作記録）"))
                    expect(history).to_contain_text("取消送信済み・未確認")
                    expect(history).to_contain_text("取消結果不明・再送不可")
                    expect(history.get_by_role("button",name="取り消し結果を確認")).to_have_count(1)
                    expect(history.get_by_role("button",name="次へ")).to_be_enabled()
                    history.get_by_role("button",name="次へ").click()
                    expect(history).to_contain_text("source:52")
                    history.get_by_role("button",name="次へ").click()
                    expect(history).to_contain_text("source:1")
                    expect(history.get_by_role("button",name="次へ")).to_be_disabled()
                    page.locator("#instruction").fill("フォロー候補を見る")
                    page.locator("#send").click()
                    candidates=page.locator(".result-view").filter(has=page.get_by_role("heading",name="保存済みのブログ候補（フォロー未実施）"))
                    expect(candidates).to_contain_text("全102件")
                    expect(candidates).to_contain_text("candidate-001")
                    expect(candidates.get_by_role("button",name="フォロー",exact=True)).to_have_count(50)
                    candidates.get_by_role("button",name="次へ").click()
                    expect(candidates).to_contain_text("candidate-051")
                    candidates.get_by_role("button",name="次へ").click()
                    expect(candidates).to_contain_text("candidate-102")
                    expect(candidates.get_by_role("button",name="フォロー",exact=True)).to_have_count(2)
                    expect(candidates.get_by_role("button",name="次へ")).to_be_disabled()
                    # Click the actual auxiliary follow button through the authenticated
                    # HTTP assistant and inspect the exact fake adapter invocation.
                    class FollowProbe:
                        def __init__(self):
                            self.calls=[]
                        def preview(self,action,target):
                            return {"blog":target,"title":target}
                        def perform(self,action,target,payload):
                            self.calls.append((action,target,payload))
                            return {"verified":True,"rows":[]}
                    probe=FollowProbe()
                    server.httpd.assistant.bridge.adapters["engagement"]=probe
                    try:
                        with page.expect_response(lambda res: res.url==base+"/assistant") as reply:
                            candidates.get_by_role("button",name="フォロー",exact=True).last.click()
                        turn=reply.value.json()
                        assert turn["state"]=="completed",turn
                        assert probe.calls==[("engagement.follow","candidate-102",{"explicit_target":True})],probe.calls
                        expect(page.locator("#messages")).to_contain_text("candidate-102 のフォロー状態を公式APIで確認しました。")
                        expect(page.locator("#messages")).to_contain_text("操作を受け付けました。結果を確認しています。")
                        expect(page.locator("#send")).to_be_enabled()
                        candidates.get_by_role("button",name="表示中を全選択").click()
                        expect(candidates.locator(".follow-count")).to_have_text("2ブログ選択中（最大50件）")
                        with page.expect_response(lambda res:res.url==base+"/assistant") as proposal:
                            candidates.get_by_role("button",name="選択したブログを一括フォロー").click()
                        assert proposal.value.json()["state"]=="confirmation_required"
                        assert len(probe.calls)==1
                        page.locator("#confirm").click()
                        expect(page.locator("#messages")).to_contain_text("確認済み 2/2件")
                        expect(page.locator("#send")).to_be_enabled()
                        assert probe.calls[1:]==[("engagement.follow","candidate-101",{}),("engagement.follow","candidate-102",{})],probe.calls
                        expect(candidates.locator(".follow-count")).to_have_text("0ブログ選択中（最大50件）")
                        print("CHROMIUM_SELECTED_BULK_FOLLOW_ONE_CONFIRMATION=PASS",flush=True)
                        # Explicit chat instruction uses the identical selected snapshot.
                        candidates.get_by_role("button",name="表示中を全選択").click()
                        page.locator("#instruction").fill("選択したブログをまとめてフォローして")
                        with page.expect_response(lambda res:res.url==base+"/assistant") as chat_proposal:
                            page.locator("#send").click()
                        assert chat_proposal.value.json()["state"]=="confirmation_required"
                        assert len(probe.calls)==3
                        page.locator("#confirm").click()
                        expect(page.locator("#send")).to_be_enabled()
                        assert probe.calls[3:]==[("engagement.follow","candidate-101",{}),("engagement.follow","candidate-102",{})],probe.calls
                        expect(candidates.locator(".follow-count")).to_have_text("0ブログ選択中（最大50件）")
                        print("CHROMIUM_CHAT_SELECTED_BULK_FOLLOW=PASS",flush=True)
                    finally:
                        server.httpd.assistant.bridge.adapters["engagement"]=adapter
                    print("CHROMIUM_AUXILIARY_FOLLOW_BUTTON_DISPATCH=PASS",flush=True)
                    # Real HTTP/browser patrol with three isolated provider pages.
                    # No real Tumblr requests or external writes are made by this fixture.
                    class PatrolProbe:
                        def __init__(self):self.calls=[]
                        def perform(self,action,target,payload):
                            self.calls.append(target)
                            start=(len(self.calls)-1)*20
                            count=10 if start==40 else 20
                            assert start<=40
                            rows=[{"blog":"candidate-"+str(i).zfill(3),"candidate_id":"candidate-"+str(i).zfill(3)+":1",
                                   "title":"Patrol "+str(i),"type":"image","url":"https://candidate-"+str(i).zfill(3)+".tumblr.com/post/1"}
                                  for i in range(start+1,start+count+1)]
                            return {"verified":True,"rows":rows,"page_rows":rows,"page_count":count,
                                    "complete":start==40,"next_target":"tag:patrol-browser"}
                    patrol=PatrolProbe()
                    bulk=FollowProbe()
                    assistant=server.httpd.assistant
                    prior_tumblr=assistant.bridge.adapters.get("tumblr")
                    prior_catalog=assistant.catalog_perform
                    assistant.bridge.adapters["tumblr"]=patrol
                    assistant.bridge.adapters["engagement"]=bulk
                    assistant.catalog_perform=lambda action,payload:({"verified":True,"tags":["patrol-browser"]}
                        if action=="discovery.registered_tags" else prior_catalog(action,payload))
                    try:
                        # Direct button dispatches typed owner operation with no AI message.
                        page.locator("#ai-toggle").click()
                        expect(page.locator("#chat-form")).to_be_hidden()
                        page.locator('#admin-nav [data-admin="operations"]').click()
                        if page.locator("#direct-patrol").get_attribute("open") is None:
                            page.locator("#direct-patrol summary").click()
                        with page.expect_response(lambda res:res.url==base+"/assistant") as direct:
                            page.locator("#direct-patrol-all").click()
                        assert direct.value.request.post_data_json=={"catalog_action":"discovery.registered_patrol","catalog_payload":{},"dashboard":True}
                        assert direct.value.json()["state"]=="completed",direct.value.json()
                        direct_results=page.locator("#dashboard-results .discovery-results").filter(has=page.get_by_role("heading",name="#patrol-browser の巡回結果"))
                        expect(direct_results.locator("tbody tr")).to_have_count(50)
                        direct_results.get_by_role("button",name="表示中を全選択").click()
                        with page.expect_response(lambda res:res.url==base+"/assistant") as direct_proposal:
                            direct_results.get_by_role("button",name="選択したブログを一括フォロー").click()
                        assert direct_proposal.value.json()["state"]=="confirmation_required",direct_proposal.value.json()
                        assert direct_proposal.value.request.post_data_json["dashboard"] is True
                        assert bulk.calls==[]
                        page.locator("#dashboard-confirm").click()
                        expect(page.locator("#dashboard-feedback")).to_contain_text("確認済み 50/50件",timeout=30000)
                        assert len(bulk.calls)==50,bulk.calls
                        expect(page.locator("#dashboard-run")).to_be_enabled()
                        print("CHROMIUM_DIRECT_DASHBOARD_PATROL_FIFTY_BULK_FOLLOW=PASS",flush=True)
                        patrol.calls.clear();bulk.calls.clear()
                        page.locator("#ai-toggle").click()
                        expect(page.locator("#chat-form")).to_be_visible()
                        page.locator("#instruction").fill("登録済みのタグすべてを巡回して")
                        with page.expect_response(lambda res:res.url==base+"/assistant") as ai_patrol:
                            page.locator("#send").click()
                        assert ai_patrol.value.json()["state"]=="completed",ai_patrol.value.json()
                        results=page.locator("#messages .discovery-results").filter(has=page.get_by_role("heading",name="#patrol-browser の巡回結果"))
                        expect(results).to_have_count(1)
                        expect(results.locator("tbody tr")).to_have_count(50)
                        expect(page.locator("#send")).to_be_enabled()
                        assert patrol.calls==["refresh:tag:patrol-browser","tag:patrol-browser","tag:patrol-browser"],patrol.calls
                        results.get_by_role("button",name="表示中を全選択").click()
                        expect(results.locator(".follow-count")).to_have_text("50ブログ選択中（最大50件）")
                        expect(results.locator('input[type="checkbox"]:checked')).to_have_count(50)
                        results.get_by_role("button",name="選択解除").click()
                        expect(results.locator(".follow-count")).to_have_text("0ブログ選択中（最大50件）")
                        page.locator("#instruction").fill("この巡回結果を全部フォローして")
                        with page.expect_response(lambda res:res.url==base+"/assistant") as proposed:
                            page.locator("#send").click()
                        assert proposed.value.json()["state"]=="confirmation_required"
                        assert bulk.calls==[]
                        page.locator("#confirm").click()
                        expect(page.locator("#messages")).to_contain_text("確認済み 50/50件",timeout=30000)
                        expect(page.locator("#send")).to_be_enabled()
                        assert bulk.calls==[("engagement.follow","candidate-"+str(i).zfill(3),{}) for i in range(1,51)],bulk.calls
                        expect(results.locator(".follow-count")).to_have_text("0ブログ選択中（最大50件）")
                        print("CHROMIUM_PATROL_FIFTY_AND_BULK_FOLLOW=PASS",flush=True)
                        print("CHROMIUM_CHAT_PATROL_FIFTY_BULK_FOLLOW=PASS",flush=True)
                        # Filtered result selection must not import an unrelated
                        # selection from the original patrol panel.
                        results.locator('input[type="checkbox"]').first.check()
                        page.locator("#instruction").fill("その中から先頭2件のフォロー候補を見せて")
                        page.locator("#send").click()
                        filtered=page.locator(".discovery-results").filter(has=page.get_by_role("heading",name="取得済み結果からの操作候補",exact=True)).last
                        expect(filtered).to_be_visible()
                        expect(filtered.locator(".follow-count")).to_have_text("0ブログ選択中（最大50件）")
                        # Select a different blog from this panel; exact payload
                        # must exclude the still-selected original first blog.
                        filtered.locator('input[type="checkbox"]').nth(1).check()
                        page.locator("#instruction").fill("選択したブログをまとめてフォローして")
                        with page.expect_response(lambda res:res.url==base+"/assistant") as scoped:
                            page.locator("#send").click()
                        proposal=scoped.value.json()
                        assert proposal["state"]=="confirmation_required",proposal
                        assert scoped.value.request.post_data_json["message"]=="一括フォロー\ncandidate-002"
                        assert len(bulk.calls)==50
                        page.locator("#confirm").click()
                        expect(page.locator("#send")).to_be_enabled()
                        assert bulk.calls[-1]==("engagement.follow","candidate-002",{}) and len(bulk.calls)==51,bulk.calls
                        expect(filtered.locator(".follow-count")).to_have_text("0ブログ選択中（最大50件）")
                        expect(results.locator(".follow-count")).to_have_text("1ブログ選択中（最大50件）")
                        results.get_by_role("button",name="選択解除").click()
                        print("CHROMIUM_FILTERED_FOLLOW_SELECTION_SCOPE=PASS",flush=True)
                    finally:
                        assistant.catalog_perform=prior_catalog
                        assistant.bridge.adapters["engagement"]=adapter
                        if prior_tumblr is None:assistant.bridge.adapters.pop("tumblr",None)
                        else:assistant.bridge.adapters["tumblr"]=prior_tumblr
                    for command, field in (("既読にする","seen"),("お気に入りに登録","favorite"),
                                           ("あとで見るに登録","watch_later")):
                        page.locator("#instruction").fill(command+"\n候補ID: candidate-001:1")
                        with page.expect_response(lambda res: res.url==base+"/assistant") as reply:
                            page.locator("#send").click()
                        assert reply.value.json()["state"]=="completed"
                        assert server.httpd.library.selected(["candidate-001:1"])["items"][0][field] is True
                    page.locator("#instruction").fill("登録を解除\n候補ID: candidate-001:1")
                    with page.expect_response(lambda res: res.url==base+"/assistant") as reply:
                        page.locator("#send").click()
                    assert reply.value.json()["state"]=="completed"
                    item=server.httpd.library.selected(["candidate-001:1"])["items"][0]
                    assert item["seen"] and not item["favorite"] and not item["watch_later"]
                    page.locator("#instruction").fill("今週の集計")
                    with page.expect_response(lambda res: res.url==base+"/assistant") as reply:
                        page.locator("#send").click()
                    turn=reply.value.json()
                    assert turn["next_action_id"]=="analytics.02" and turn["next_context"]=={"period":"week"},turn
                    follow=page.locator(".next-actions")
                    expect(follow.get_by_role("link",name="今月の集計",exact=True)).to_be_visible()
                    expect(follow.get_by_role("link",name="今週の集計",exact=True)).to_have_count(0)
                    with page.expect_response(lambda res: res.url==base+"/assistant") as reply:
                        follow.get_by_role("link",name="レポートを出す",exact=True).click()
                    turn=reply.value.json()
                    assert turn["action"]=="analytics.11" and turn["view"]["period"]=="week",turn
                    report=page.get_by_role("link",name="CSVレポートを取得")
                    expect(report).to_be_visible()
                    with page.expect_download() as downloaded:
                        report.click()
                    with downloaded.value.path().open(encoding="utf-8-sig",newline="") as stream:
                        actual=list(csv.reader(stream))
                    expected=list(csv.reader(analytics.report_csv("week").lstrip("\ufeff").splitlines()))
                    assert actual==expected and actual[0]==["metric","value","period","basis"], actual
                    # Real Assistant result view, exact owner-authorized deletion,
                    # confirmation cancellation and database readback; synthetic data only.
                    from contextlib import closing
                    from tumblrkit.core import connect
                    from tumblrkit.campaign_runtime import CampaignContest
                    from tumblrkit.campaign_participant import _reveal,submit_shipping
                    from tumblrkit import campaign_channels
                    import time
                    moment=int(time.time())
                    with closing(connect(str(server.httpd.draft_store.path))) as db:
                        contest=CampaignContest(db,clock=lambda:moment-100)
                        contest.create("retention-browser","Fixture prize",deadline=moment-10,winners=1,
                            gate_topic_id="101",entry_mode="channels",owner_blog="owner",
                            channel_counts={"tumblr":1,"telegram":0,"both":0},result_mode="self_check")
                        subject="t:RetentionBrowser01"
                        assert campaign_channels.record_tumblr(db,"retention-browser",{"subject":subject,"blog_name":"fixture","followed":True,"earliest_follow_at":moment-99,"observed_at":moment-99},moment-99)["qualified"]
                        winner=CampaignContest(db,clock=lambda:moment).draw("retention-browser").winners[0]
                        _reveal(db,"retention-browser",winner,moment)
                        submit_shipping(db,"retention-browser",winner,{"consent":"yes","recipient":"Fixture private recipient","postal_code":"1234567","address":"Fixture private address"},moment)
                    page.locator("#instruction").fill("企画結果を見る\n企画ID: retention-browser")
                    with page.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        page.locator("#send").click()
                    result=reply.value.json()
                    assert result["state"]=="completed" and result["action"]=="campaign.12",result
                    assert "Fixture private" not in str(result)
                    shipping=page.locator(".result-view").filter(has=page.get_by_role("heading",name="企画結果",exact=True))
                    button=shipping.get_by_role("button",name="発送済み・削除",exact=True)
                    expect(button).to_be_visible()
                    assert "Fixture private" not in shipping.inner_text()
                    page.once("dialog",lambda dialog:dialog.dismiss())
                    button.click()
                    with closing(connect(str(server.httpd.draft_store.path))) as db:
                        assert db.execute("SELECT COUNT(*) FROM campaign_shipping_claims WHERE campaign_id='retention-browser'").fetchone()[0]==1
                    page.once("dialog",lambda dialog:dialog.accept())
                    with page.expect_response(lambda res:res.url==base+"/campaigns" and res.request.method=="POST") as deleted:
                        button.click()
                    assert deleted.value.json()=={"deleted":True}
                    expect(shipping).to_contain_text("発送済み・発送先削除済み")
                    with closing(connect(str(server.httpd.draft_store.path))) as db:
                        assert db.execute("SELECT COUNT(*) FROM campaign_shipping_claims WHERE campaign_id='retention-browser'").fetchone()[0]==0
                        assert db.execute("SELECT status FROM campaign_entries WHERE campaign_id='retention-browser'").fetchone()[0]=="claimed"
                    print("CHROMIUM_ADMIN_SHIPPING_DELETE=PASS",flush=True)
                    assert not errors, errors
                    # Original design also requires smartphone operation, not
                    # only a desktop Chromium viewport. This is mobile emulation,
                    # with model inference and outside service traffic isolated.
                    from tumblrkit.assistant import ScriptedProvider
                    import time
                    provider=ScriptedProvider("openrouter",{"action":"library.04","fields":{"candidate_id":"candidate-001:1"}},paid=False)
                    server.assistant.providers=[provider]
                    mobile=browser.new_page(viewport={"width":375,"height":812},
                                            is_mobile=True,has_touch=True,device_scale_factor=2)
                    mobile_errors=[]
                    mobile.on("pageerror",lambda error:mobile_errors.append(str(error)))
                    mobile.route("**/*",route_request)
                    mobile.goto(base+"/login")
                    mobile.locator("#token").fill(token)
                    mobile.get_by_role("button",name="ログイン").tap()
                    expect(mobile.locator("#chat-form")).to_be_hidden()
                    expect(mobile.locator("#dashboard-tools")).to_be_hidden()
                    expect(mobile.locator("#mobile-nav")).to_be_visible()
                    mobile.locator("#nav-toggle").tap()
                    mobile.locator('#admin-nav [data-admin="operations"]').tap()
                    expect(mobile.locator("#dashboard-tools")).to_be_visible()
                    mobile.locator("#ai-toggle").tap()
                    expect(mobile.locator("#chat-form")).to_be_visible()
                    expect(mobile.locator("#goal-grid button")).to_have_count(5)
                    expect(mobile.locator("#owner-tools")).to_be_hidden()
                    mobile.locator("#tools-toggle").tap()
                    expect(mobile.locator("#owner-tools")).to_be_visible()
                    expect(mobile.locator("#show-library")).to_be_visible()
                    expect(mobile.locator("#save-draft")).to_be_visible()
                    mobile.locator("#tools-toggle").tap()
                    expect(mobile.locator("#owner-tools")).to_be_hidden()
                    boxes=[b.bounding_box() for b in mobile.locator("#goal-grid button").all()]
                    assert all(abs(b["y"]-boxes[0]["y"])<1 and b["height"]>=44 for b in boxes)
                    assert_layout(mobile,375,812)
                    print("CHROMIUM_ANDROID_ASSISTANT_LAYOUT=PASS",flush=True)
                    assert mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), "mobile root overflows"
                    mobile.locator("#instruction").fill("アプリ内の好みの印を付けてください。\n候補ID: candidate-001:1")
                    with mobile.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        mobile.locator("#send").tap()
                    result=reply.value.json()
                    assert result["state"]=="completed" and result["action"]=="library.04" and result["provider"]=="openrouter",result
                    expect(mobile.locator("#messages")).to_contain_text("閲覧状態を保存しました")
                    expect(mobile.locator("#send")).to_be_enabled()
                    assert server.httpd.library.selected(["candidate-001:1"])["items"][0]["favorite"] is True
                    assert len(provider.prompts)==1
                    draft=next(x for x in server.httpd.draft_store.list() if x["text"]=="実ブラウザの保存試験")
                    provider.payload={"action":"publisher.08","fields":{"draft_id":draft["id"],"publish_at":int(time.time())+3600}}
                    before=server.httpd.scheduler.list()
                    mobile.locator("#instruction").fill("この保存済みの文章を一時間後に公開するよう設定して。")
                    with mobile.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        mobile.locator("#send").tap()
                    result=reply.value.json()
                    assert result["state"]=="confirmation_required",result
                    expect(mobile.locator("#confirm")).to_be_visible()
                    expect(mobile.locator("#messages")).to_contain_text(draft["text"])
                    expect(mobile.locator("#send")).to_be_enabled()
                    assert server.httpd.scheduler.list()==before
                    # Rotate/resize with a pending confirmation; do not submit twice.
                    for width,height in [(680,610),(768,1024),(740,360),(375,812)]:
                        mobile.set_viewport_size({"width":width,"height":height})
                        expect(mobile.locator("#confirm")).to_be_visible()
                        assert_layout(mobile,width,height)
                        expect(mobile.locator("#messages")).to_contain_text(draft["text"])
                        assert mobile.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                        assert server.httpd.scheduler.list()==before
                    print("CHROMIUM_PENDING_CONFIRMATION_RESIZE=PASS",flush=True)
                    with mobile.expect_response(lambda res:res.url==base+"/assistant") as reply:
                        mobile.locator("#abort").tap()
                    assert reply.value.json()["state"]=="aborted"
                    expect(mobile.locator("#confirm")).to_be_hidden()
                    assert server.httpd.scheduler.list()==before
                    assert mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"),"mobile results overflow"
                    assert not mobile_errors,mobile_errors
                    mobile.close()
                    print("CHROMIUM_MOBILE_ASSISTANT_SELECTION_CONFIRM_ABORT=PASS",flush=True)
                    browser.close()
    print("CHROMIUM_LOGIN_DRAFT_PREVIEW_LIBRARY_GOALS=PASS\nCHROMIUM_ENGAGEMENT_HISTORY_PAGINATION=PASS\nCHROMIUM_FOLLOW_CANDIDATES_PAGINATION=PASS\nCHROMIUM_ANALYTICS_CSV_DOWNLOAD=PASS\nCHROMIUM_LIBRARY_REGISTRATION=PASS")
if __name__=="__main__":
    main()
