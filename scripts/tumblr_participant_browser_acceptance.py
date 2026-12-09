"""Real Chromium, HTTP and private SQLite; provider responses are isolated fixtures.
No actual OAuth, Telegram, prize, public campaign, or external service call.
"""
import os
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPConnection
import tempfile
import time
import secrets
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit, urlencode
from unittest.mock import patch
from playwright.sync_api import sync_playwright, expect
from tumblrkit.appserve import AppServer, build_release
from tumblrkit.assistant import Assistant
from tumblrkit.bridge import Bridge
from tumblrkit.campaign_runtime import CampaignContest
from tumblrkit.campaign_participant import public_url, COOKIE
from tumblrkit.core import connect
from tumblrkit.gate_entry_runtime import GateEntry, deliver_notice
from tumblrkit.oauth import AuthorizationStart
from tumblrkit import campaign_channels as channels

class ProviderFixture:
    def __init__(self):
        self.subject = "t:BrowserFixture001"
        self.calls = 0
    def get(self, path, bearer):
        assert bearer == "isolated-participant-token"
        self.calls += 1
        if path == "/v2/user/info":
            if getattr(self,"fail_identity_once",False):
                self.fail_identity_once=False
                raise ValueError("tumblr_unavailable")
            return {"meta":{"status":200},"response":{"user":{"blogs":[
                {"name":"fixture","primary":True,"uuid":self.subject}]}}}
        if path.startswith("/v2/blog/owner.tumblr.com/notes?"):
            params=parse_qs(urlsplit(path).query)
            target=params["id"][0]
            assert target in ("123","124") and params["mode"]==["reblogs_with_tags"]
            expected_target="124" if getattr(self,"related_notice",False) and self.subject in ("t:BrowserConfirm002","t:BrowserConfirm003") else "123"
            ident={"t:BrowserFixture001":"456","t:BrowserFixture002":"789","t:BrowserFixture003":"790",
                   "t:BrowserConfirm001":"801","t:BrowserConfirm002":"802","t:BrowserConfirm003":"803",
                   "t:BrowserConfirm004":"804"}[self.subject]
            notes=[] if getattr(self,"missing_reblog",False) or target!=expected_target else [{"type":"reblog","blog_uuid":self.subject,"post_id":ident,"timestamp":int(time.time())}]
            return {"meta":{"status":200},"response":{"notes":notes}}
        if path.startswith("/v2/blog/"+self.subject+"/posts?"):
            ident=parse_qs(urlsplit(path).query)["id"][0]
            return {"meta":{"status":200},"response":{"blog":{"uuid":self.subject},"posts":[{"id_string":ident,"state":"published","timestamp":int(time.time())}]}}
        assert path.startswith("/v2/blog/owner.tumblr.com/info?")
        return {"meta":{"status":200},"response":{"blog":{
            "name":"owner","uuid":"t:BrowserOwner001","followed":True,"duration_following_blog":1}}}

class OAuthFixture:
    def __init__(self,base):
        self.base=base
    def begin(self, scopes):
        assert scopes == ("basic",)
        state=secrets.token_urlsafe(32)
        # Simulate the provider's final redirect on loopback. The real OAuth
        # authorization URL is covered by the existing HTTP contract test.
        # The browser never navigates to an external host in this fixture.
        return AuthorizationStart(self.base+"/oauth/callback?state="+state+"&code=isolated",state)
    def exchange(self, query, state):
        assert parse_qs(query)=={"state":[state],"code":["isolated"]}
        return SimpleNamespace(access_token="isolated-participant-token")

class GateFixture:
    def __init__(self):
        self.events={}
        self.joined={}
        self.offers=[]
        self.notices={}
        self.statuses={}
    def supports_notification_contact(self,topic):return topic=="100"
    def prepare_notification(self,topic,link):
        self.notification_link=link
        return {"verified":True,"public_url":"https://t.me/GayBBS_bot?start=tc_"+link}
    def notification_contact(self,topic,link):
        return {"verified":True,"recipient":{"user_id":"77","opened_at":self.notification_opened_at}} if link==getattr(self,"notification_link",None) and getattr(self,"notification_opened_at",None) else {"verified":False}
    def campaign_capabilities(self,topic):return topic=="100"
    def supports_account_link(self,topic):return topic=="100"
    def supports_campaign_status(self,topic):return topic=="100"
    def campaign_status_dm(self,topic,user,event,text,url):
        self.statuses[event]=(user,text,url)
        return {"verified":True,"message_id":"101"}
    def prepare_entry(self,topic,link):
        assert topic=="100"
        return {"verified":True,"public_url":"https://t.me/GayBBS_bot?start=tc_"+link}
    def entry_events(self,topic,link,after):
        return {"verified":True,"events":[v for v in self.events.get(link,[]) if int(v["seq"])>after]}
    def perform(self,action,target,payload):
        assert action=="telegram.check_membership"
        return {"verified":target.split(":")[1] in self.joined}
    def entry_join_status(self,topic,link,user):
        joined=self.joined.get(user)
        return {"verified":True,"join_status":"verified","joined_at":joined[1]} if joined and joined[0]==link else {"verified":False}
    def offer_account_link(self,topic,user,event,url):
        self.offers.append((user,url))
        return {"verified":True}
    def winner_dm(self,topic,user,event,text):
        self.notices[event]=text
        return {"verified":True,"message_id":"100"}
    def winner_readback(self,topic,user,event,reference=None):
        return {"verified":event in self.notices,"message_id":"100"}

def local_url(base,url):
    parts=urlsplit(url)
    return base+parts.path+("?"+parts.query if parts.query else "")

class LoopbackTLS:
    """Fixture-only HTTPS reverse proxy; real browser Secure cookies and Origin."""
    def __init__(self, root, port):
        cert=root/"fixture-cert.pem"
        key=root/"fixture-key.pem"
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes",
                        "-keyout",str(key),"-out",str(cert),"-days","1",
                        "-subj","/CN=127.0.0.1","-addext","subjectAltName=IP:127.0.0.1"],
                       check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        class Proxy(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def forward(self):
                length=int(self.headers.get("Content-Length","0"))
                body=self.rfile.read(length) if length else None
                headers={k:v for k,v in self.headers.items() if k.lower() not in ("connection","host","origin")}
                headers["Host"]="127.0.0.1:"+str(port)
                # Translate only the fixture's exact TLS origin into the existing
                # loopback app origin. Unknown origins stay unchanged/rejected.
                origin=self.headers.get("Origin")
                if origin:
                    headers["Origin"]="http://127.0.0.1:"+str(port) if origin==self.server.fixture_origin else origin
                conn=HTTPConnection("127.0.0.1",port,timeout=10)
                try:
                    conn.request(self.command,self.path,body,headers)
                    resp=conn.getresponse()
                    data=resp.read()
                    self.send_response(resp.status)
                    for k,v in resp.getheaders():
                        if k.lower() not in ("server","date","connection","transfer-encoding","content-length"):
                            self.send_header(k,v)
                    self.send_header("Content-Length",str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    conn.close()
            do_GET=do_POST=forward
        self.server=ThreadingHTTPServer(("127.0.0.1",0),Proxy)
        self.base="https://127.0.0.1:"+str(self.server.server_address[1])
        self.server.fixture_origin=self.base
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert,key)
        self.server.socket=context.wrap_socket(self.server.socket,server_side=True)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

def main():
    with tempfile.TemporaryDirectory() as work:
        root=Path(work)
        home=root/"home"
        home.mkdir()
        (home/".config"/"tgtumbler"/"tumblr-oauth").mkdir(parents=True,mode=0o700)
        with patch.dict(os.environ,{"HOME":str(home),"PLAYWRIGHT_BROWSERS_PATH":os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(Path.home()/".cache/ms-playwright")}):
            release=build_release(Path("app"),root/"dist",os.environ.get("GITHUB_SHA","a"*40))
            provider=ProviderFixture()
            gate=GateFixture()
            reader=SimpleNamespace(blog="owner",transport=provider,publisher=None)
            assistant=Assistant(bridge=Bridge({"tumblr":reader,"telegram":gate}),providers=[])
            with AppServer(release,"isolated-browser-test-only",assistant=assistant) as server:
                # Manual fixture event advancement below, no scheduler races.
                server.scheduler_stop.set()
                server.scheduler_thread.join(timeout=3)
                tls=LoopbackTLS(root,server.port)
                base=tls.base
                server.httpd.owner_oauth=SimpleNamespace(_client=lambda:OAuthFixture(base),callback=lambda query:None)
                dbpath=str(server.httpd.draft_store.path)
                now=int(time.time())
                with closing(connect(dbpath)) as db:
                    owner=CampaignContest(db,clock=lambda:now-10)
                    for name in ("forward","reverse"):
                        owner.create(name,"検証専用",deadline=now+180,winners=1,claim_seconds=180,gate_topic_id="100",
                          entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":0,"telegram":0,"both":1},
                          channel_quantities={"tumblr":1,"telegram":1,"both":2},reblog_post_id="123")
                    owner.create("bonus","検証専用",deadline=now+180,winners=2,claim_seconds=180,gate_topic_id="100",
                        entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":1,"telegram":1,"both":0},
                        channel_draw_mode="channel_bonus",channel_quantities={"tumblr":1,"telegram":1,"both":2},reblog_post_id="123")
                    owner.create("self-check","検証専用",deadline=now+180,winners=1,claim_seconds=180,gate_topic_id="100",
                        entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":0,"telegram":1,"both":0},
                        result_mode="self_check")
                    public_url(db,"self-check")
                    self_link=GateEntry(db,gate).prepare("self-check","campaign-entry")["link_id"]
                    public_url(db,"bonus")
                    bonus_entry=GateEntry(db,gate).prepare("bonus","campaign-entry")["link_id"]
                    forward=local_url(base,public_url(db,"forward"))
                    public_url(db,"reverse")
                    reverse_entry=GateEntry(db,gate).prepare("reverse","campaign-entry")["link_id"]
                def entry(name,link,user):
                    moment=int(time.time())
                    gate.events[link]=[{"seq":"1","user_id":user,"opened_at":moment,"username":"FixtureUser"}]
                    gate.joined[user]=(link,moment)
                    with closing(connect(dbpath)) as db:
                        sync=GateEntry(db,gate)
                        sync._receive(link,"100",0)
                        sync._admit((link,1,user,"100",None,name),moment)
                        assert db.execute("SELECT state FROM gate_entry_inbox WHERE link_id=?",(link,)).fetchone()==("verified",)
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(channel=os.environ.get("PARTICIPANT_BROWSER_CHANNEL") or None,args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
                    def context():
                        # Only this ephemeral loopback fixture uses a self-signed cert.
                        ctx=browser.new_context(ignore_https_errors=True,viewport={"width":390,"height":844})
                        def route(req):
                            url=req.request.url
                            if url.startswith(base+"/"):
                                req.continue_()
                            else:
                                req.abort()
                        ctx.route("**/*",route)
                        return ctx
                    # New privacy UI: real browser form and owner-only reply, isolated policy and DB.
                    with patch("tumblrkit.campaign_contacts.approved_privacy_text",return_value="検証専用ポリシー\n改行確認"),patch("tumblrkit.privacy_requests.approved_privacy_text",return_value="検証専用ポリシー"):
                        privacy=context()
                        p=privacy.new_page()
                        p.set_viewport_size({"width":320,"height":720})
                        p.goto(base+"/privacy")
                        expect(p.locator(".policy-text")).to_be_visible()
                        assert p.locator(".policy-text").evaluate("(node)=>getComputedStyle(node).whiteSpace")=="pre-wrap"
                        p.get_by_role("link",name="個人情報に関する法定請求・苦情の受付").click()
                        expect(p.get_by_role("heading",name="個人情報に関する請求・苦情の受付")).to_be_visible()
                        p.get_by_label("請求の種類").select_option("disclosure")
                        p.get_by_label("請求内容").fill("synthetic "+("x"*200))
                        p.get_by_role("button",name="受け付ける").click()
                        expect(p.get_by_role("heading",name="受け付けました")).to_be_visible()
                        receipt=p.locator("code").inner_text()
                        assert len(receipt)==43
                        p.get_by_role("link",name="回答確認ページ").click()
                        p.get_by_label("受付コード").fill(receipt)
                        p.get_by_role("button",name="確認する").click()
                        expect(p.get_by_text("確認中です。")).to_be_visible()
                        assert p.goto(base+"/privacy/requests").status==401
                        owner_ctx=context()
                        owner_ctx.set_extra_http_headers({"Authorization":"Bearer isolated-browser-test-only"})
                        op=owner_ctx.new_page()
                        assert op.goto(base+"/privacy/requests").status==200
                        op.set_viewport_size({"width":320,"height":720})
                        assert op.evaluate("document.documentElement.scrollWidth <= innerWidth")
                        op.get_by_role("link",name="未対応 1").click()
                        expect(op.locator(".request-badge")).to_have_text("未対応")
                        op.get_by_role("button",name="対応を開始").click()
                        op.get_by_role("link",name="対応中 1").click()
                        expect(op.locator(".request-badge")).to_have_text("対応中")
                        op.reload()
                        expect(op.locator(".request-badge")).to_have_text("対応中")
                        op.get_by_label("回答").fill("synthetic answer")
                        op.get_by_role("button",name="回答を保存").click()
                        op.get_by_role("link",name="対応済み 1").click()
                        expect(op.locator(".request-badge")).to_have_text("対応済み")
                        p.goto(base+"/privacy/request")
                        p.get_by_label("受付コード").fill(receipt)
                        p.get_by_role("button",name="確認する").click()
                        expect(p.get_by_text("synthetic answer")).to_be_visible()
                        op.get_by_role("checkbox").check()
                        op.get_by_role("button",name="削除する").click()
                        expect(op.get_by_text("受付はありません。")).to_be_visible()
                        owner_ctx.close()
                        privacy.close()
                        print("CHROMIUM_PRIVACY_REQUEST_RECEIPT_OWNER_REPLY_DELETE=PASS",flush=True)
                    ctx=context()
                    page=ctx.new_page()
                    page.goto(forward)
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    assert page.locator("button").first.bounding_box()["height"]>=44
                    expect(page.get_by_role("link",name="対象投稿のリブログ")).to_be_visible()
                    provider.missing_reblog=True
                    expect(page.locator('input[name="reblog"]')).to_have_count(0)
                    page.get_by_role("checkbox").check()
                    page.get_by_role("button",name="Tumblrで応募・結果確認").click()
                    expect(page.get_by_text("対象投稿のリブログを確認できません。",exact=False)).to_be_visible()
                    expect(page.get_by_text("あなたの結果：応募済み")).to_have_count(0)
                    with closing(connect(dbpath)) as db:
                        assert CampaignContest(db).entries("forward")==[]
                    assert provider.calls==3
                    provider.missing_reblog=False
                    expect(page.locator('input[name="reblog"]')).to_have_count(0)
                    page.get_by_role("checkbox").check()
                    print("CHROMIUM_PARTICIPANT_MISSING_REBLOG_RETRY=PASS",flush=True)
                    with page.expect_response(lambda response: response.url==base+"/participate/start" and response.request.method=="POST") as submitted:
                        page.get_by_role("button",name="Tumblrで応募・結果確認").click()
                    assert submitted.value.status==303, ("participant start",submitted.value.status,submitted.value.request.headers.get("origin"))
                    assert provider.calls==7, ("callback not exchanged",provider.calls,urlsplit(page.url).path,page.locator("main").inner_text()[:160])
                    expect(page.get_by_text("あなたの結果：応募済み")).to_be_visible()
                    expect(page.get_by_text("応募条件：Tumblr")).to_be_visible()
                    cookies=ctx.cookies()
                    cookie=next(x for x in cookies if x["name"]==COOKIE)
                    assert cookie["secure"] and cookie["httpOnly"] and cookie["sameSite"]=="Lax"
                    page.get_by_role("checkbox").first.check()
                    with page.expect_response(lambda response: response.url==base+"/participate/link" and response.request.method=="POST") as linked:
                        page.get_by_role("button",name="Telegram新規参加へ").click()
                    assert linked.value.status==200, ("participant link",linked.value.status)
                    href=page.get_by_role("link",name="Telegramへ").get_attribute("href")
                    link=parse_qs(urlsplit(href).query)["start"][0][3:]
                    entry("forward",link,"41")
                    page.goto(forward)
                    expect(page.get_by_text("応募条件：両方")).to_be_visible()
                    with closing(connect(dbpath)) as db:
                        assert [(x["applicant_id"],x["cohort"]) for x in CampaignContest(db).entries("forward")]==[("41","both")]
                    print("CHROMIUM_PARTICIPANT_FORWARD_CONSENT=PASS",flush=True)
                    entry("reverse",reverse_entry,"42")
                    with closing(connect(dbpath)) as db:
                        GateEntry(db,gate)._offer_reverse_link(int(time.time()))
                    assert len(gate.offers)==1 and gate.offers[0][0]=="42"
                    reverse=local_url(base,gate.offers[0][1])
                    second=context()
                    p2=second.new_page()
                    provider.subject="t:BrowserFixture002"
                    p2.goto(reverse)
                    expect(p2.locator('input[name="reblog"]')).to_have_count(0)
                    p2.get_by_role("checkbox").check()
                    with p2.expect_response(lambda response: response.url==base+"/participate/start" and response.request.method=="POST") as submitted:
                        p2.get_by_role("button",name="Tumblrで応募する").click()
                    assert submitted.value.status==303, ("reverse start",submitted.value.status)
                    expect(p2.get_by_text("応募条件：両方")).to_be_visible()
                    with closing(connect(dbpath)) as db:
                        assert [(x["applicant_id"],x["cohort"]) for x in CampaignContest(db).entries("reverse")]==[("42","both")]
                    assert p2.request.get(reverse).status==400
                    print("CHROMIUM_PARTICIPANT_REVERSE_CONSENT=PASS",flush=True)
                    entry("bonus",bonus_entry,"43")
                    with closing(connect(dbpath)) as db:
                        sync=GateEntry(db,gate)
                        moment=int(time.time())
                        sync._offer_reverse_link(moment-61)
                        original=local_url(base,gate.offers[-1][1])
                        assert gate.offers[-1][0]=="43"
                        gate.events[bonus_entry].append({"seq":"2","user_id":"43","opened_at":moment,"revisit":True})
                        sync._receive(bonus_entry,"100",1)
                        sync._process_reverse_revisit(moment)
                        rotated=local_url(base,gate.offers[-1][1])
                        assert rotated!=original and gate.offers[-1][0]=="43"
                    bonus=context()
                    p4=bonus.new_page()
                    assert p4.request.get(original).status==400
                    provider.subject="t:BrowserFixture003"
                    p4.goto(rotated)
                    expect(p4.locator('input[name="reblog"]')).to_have_count(0)
                    p4.get_by_role("checkbox").check()
                    with p4.expect_response(lambda response: response.url==base+"/participate/start" and response.request.method=="POST") as submitted:
                        p4.get_by_role("button",name="Tumblrで応募する").click()
                    assert submitted.value.status==303
                    expect(p4.get_by_text("応募条件：両方")).to_be_visible()
                    with closing(connect(dbpath)) as db:
                        sync=GateEntry(db,gate)
                        sync._notify_reverse_completion(moment+61)
                        assert [(x["applicant_id"],x["cohort"]) for x in CampaignContest(db).entries("bonus")]==[("43","both")]
                        assert len(gate.statuses)==1
                        status=next(iter(gate.statuses.values()))
                        assert status[0]=="43" and "合計2点" in status[1]
                        sync._notify_reverse_completion(moment+62)
                        assert len(gate.statuses)==1
                    assert p4.request.get(rotated).status==400
                    print("CHROMIUM_PARTICIPANT_REISSUE_BONUS_STATUS=PASS",flush=True)
                    with closing(connect(dbpath)) as db:
                        contest=CampaignContest(db,clock=lambda:now+181)
                        assert list(contest.draw("forward").winners)==["41"]
                        event=next(x["event_id"] for x in contest.pending_notifications("forward"))
                        assert deliver_notice(db,gate,"forward",event)["verified"]
                        text=gate.notices[event]
                        assert "2点" in text
                        claim=local_url(base,text.split("受取フォーム：")[1])
                    # A separate recipient browser uses the existing private claim capability.
                    recipient=context()
                    p3=recipient.new_page()
                    p3.goto(claim)
                    assert p3.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    p3.get_by_label("お届け先氏名").fill("Fixture recipient")
                    p3.get_by_label("郵便番号").fill("000-0000")
                    p3.get_by_label("住所").fill("Fixture address")
                    p3.get_by_role("checkbox").check()
                    with p3.expect_response(lambda response: response.url==base+"/participate/claim" and response.request.method=="POST") as claimed:
                        p3.get_by_role("button",name="受取手続きを確定").click()
                    assert claimed.value.status==200, ("claim",claimed.value.status)
                    expect(p3.get_by_text("受取手続きが完了しました")).to_be_visible()
                    assert p3.request.get(claim).status==400
                    assert p3.request.get(base+"/campaigns/shipping?campaign=forward").status==401
                    with closing(connect(dbpath)) as db:
                        assert db.execute("SELECT status FROM campaign_entries WHERE campaign_id='forward' AND applicant_id='41'").fetchone()==("claimed",)
                        assert db.execute("SELECT recipient FROM campaign_shipping_claims WHERE campaign_id='forward'").fetchall()==[("Fixture recipient",)]
                    print("CHROMIUM_PARTICIPANT_CLAIM=PASS",flush=True)
                    assert provider.calls==15, ("automatic verification: one missing and three verified reblogs",provider.calls)
                    # Same actual draw engine; only the presentation differs.
                    entry("self-check",self_link,"51")
                    with closing(connect(dbpath)) as db:
                        other_link=GateEntry(db,gate).prepare("self-check","campaign-second")["link_id"]
                    entry("self-check",other_link,"52")
                    with closing(connect(dbpath)) as db:
                        moment=int(time.time())
                        db.execute("UPDATE campaign_contests SET deadline=? WHERE campaign_id='self-check'",(moment-1,));db.commit()
                        contest=CampaignContest(db)
                        winners=contest.draw("self-check").winners
                        assert len(winners)==1
                        preview=contest.winner_notice_preview("self-check")
                        assert len(preview["notice_ids"])==2
                        links={}
                        for item in preview["items"]:
                            assert deliver_notice(db,gate,"self-check",item["event_id"])["verified"]
                            from tumblrkit.campaign_runtime import result_token
                            links[item["applicant_id"]]=local_url(base,gate.notices[item["event_id"]].split("本人専用リンク（共有しないでください）：")[1])
                            assert "当選" not in gate.notices[item["event_id"]] and "はずれ" not in gate.notices[item["event_id"]]
                            assert links[item["applicant_id"]].endswith(result_token(db,"self-check",item["applicant_id"]))
                    for user,link in links.items():
                        mobile=context()
                        mobile_page=mobile.new_page()
                        mobile_page.set_viewport_size({"width":320,"height":720})
                        mobile_page.goto(link)
                        expect(mobile_page.get_by_role("button",name="抽選結果を確認する")).to_be_visible()
                        expect(mobile_page.locator("video")).to_have_count(0)
                        expect(mobile_page.get_by_text("当選です",exact=False)).to_have_count(0)
                        expect(mobile_page.get_by_text("はずれ",exact=False)).to_have_count(0)
                        assert mobile_page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                        assert mobile_page.locator("button").first.bounding_box()["height"]>=44
                        mobile_page.get_by_role("button",name="抽選結果を確認する").click()
                        clip=mobile_page.locator("video")
                        expect(clip).to_be_visible()
                        expected_clip="win" if user in winners else "lose"
                        expect(clip).to_have_attribute("src","/participate/animation/"+expected_clip+".mp4")
                        expect(clip).to_have_attribute("autoplay","")
                        expect(clip).to_have_attribute("playsinline","")
                        # Keep the production CSP; inspect native media state via the test driver.
                        deadline=time.monotonic()+10
                        while not clip.evaluate("(v) => v.readyState >= 2 && v.currentTime > 0"):
                            if time.monotonic()>=deadline:
                                raise AssertionError(clip.evaluate("(v) => ({ready:v.readyState,time:v.currentTime,error:v.error?.code,paused:v.paused})"))
                            time.sleep(0.1)
                        assert abs(clip.evaluate("(v) => v.duration")-5)<0.1
                        assert clip.bounding_box()["width"]<=320
                        if user in winners:
                            expect(mobile_page.get_by_text("当選です",exact=False)).to_be_visible()
                            expect(mobile_page.get_by_label("住所")).to_be_visible()
                        else:
                            expect(mobile_page.get_by_text("はずれ",exact=False)).to_be_visible()
                            expect(mobile_page.get_by_label("住所")).to_have_count(0)
                        mobile_page.goto(link)
                        assert mobile_page.locator("video").get_attribute("autoplay") is None
                        expect(mobile_page.get_by_text("当選です" if user in winners else "はずれ",exact=False)).to_be_visible()
                        assert mobile_page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                        # A blocked or unsupported clip must not gate the already-fixed outcome or claim.
                        mobile_page.route("**/participate/animation/*.mp4",lambda route:route.abort())
                        mobile_page.reload()
                        broken=mobile_page.locator("video")
                        broken.evaluate("(v) => {v.preload='auto'; v.load();}")
                        deadline=time.monotonic()+10
                        while not broken.evaluate("(v) => v.error !== null"):
                            if time.monotonic()>=deadline:raise AssertionError("blocked video did not report error")
                            time.sleep(0.1)
                        expect(mobile_page.get_by_text("当選です" if user in winners else "はずれ",exact=False)).to_be_visible()
                        if user in winners:
                            mobile_page.get_by_label("お届け先氏名").fill("Fixture Telegram recipient")
                            mobile_page.get_by_label("郵便番号").fill("000-0000")
                            mobile_page.get_by_label("住所").fill("Fixture address")
                            mobile_page.get_by_role("checkbox").first.check()
                            mobile_page.get_by_role("button",name="受取手続きを確定").click()
                            expect(mobile_page.get_by_text("受取手続きが完了しました")).to_be_visible()
                            with closing(connect(dbpath)) as db:
                                assert db.execute("SELECT status FROM campaign_entries WHERE campaign_id=? AND applicant_id=?",("self-check",user)).fetchone()==("claimed",)
                        else:
                            expect(mobile_page.get_by_label("住所")).to_have_count(0)
                        mobile.close()
                    print("CHROMIUM_RESULT_VIDEO_FAILURE_FALLBACK=PASS",flush=True)
                    print("CHROMIUM_MOBILE_SELF_CHECK=PASS",flush=True)
                    print("CHROMIUM_RESULT_VIDEO_WIN_LOSE_PLAYBACK=PASS",flush=True)
                    # An isolated Tumblr-only entrant uses OAuth identity, not a Telegram ticket.
                    provider.subject="t:BrowserFixture004"
                    with closing(connect(dbpath)) as db:
                        moment=int(time.time())
                        owner=CampaignContest(db,clock=lambda:moment-10)
                        owner.create("self-tumblr","検証専用",deadline=moment+180,winners=1,claim_seconds=180,gate_topic_id="100",
                            entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":1,"telegram":0,"both":0},result_mode="self_check")
                        tumblr_result=local_url(base,public_url(db,"self-tumblr"))
                        evidence={"subject":provider.subject,"blog_name":"fixture","followed":True,"earliest_follow_at":moment,"observed_at":moment}
                        assert channels.record_tumblr(db,"self-tumblr",evidence,moment)["qualified"]
                        db.execute("UPDATE campaign_contests SET deadline=? WHERE campaign_id='self-tumblr'",(moment-1,));db.commit()
                        assert len(CampaignContest(db).draw("self-tumblr").winners)==1
                    tumblr_mobile=context()
                    tpage=tumblr_mobile.new_page()
                    tpage.goto(tumblr_result)
                    expect(tpage.get_by_role("button",name="抽選結果を確認する")).to_have_count(0)
                    assert tpage.request.post(base+"/participate/result",form={"link":parse_qs(urlsplit(tumblr_result).query)["link"][0]},headers={"Origin":base}).status==400
                    tpage.get_by_role("checkbox").check()
                    tpage.get_by_role("button",name="Tumblrで応募・結果確認").click()
                    expect(tpage.get_by_role("button",name="抽選結果を確認する")).to_be_visible()
                    expect(tpage.get_by_text("当選です",exact=False)).to_have_count(0)
                    tpage.route("**/participate/animation/*.mp4",lambda route:route.abort())
                    tpage.get_by_role("button",name="抽選結果を確認する").click()
                    expect(tpage.locator("video")).to_have_attribute("src","/participate/animation/win.mp4")
                    deadline=time.monotonic()+10
                    while not tpage.locator("video").evaluate("(v) => v.error !== null"):
                        if time.monotonic()>=deadline:raise AssertionError("blocked Tumblr video did not report error")
                        time.sleep(0.1)
                    expect(tpage.get_by_text("当選です",exact=False)).to_be_visible()
                    assert tpage.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    tpage.get_by_label("お届け先氏名").fill("Fixture Tumblr recipient")
                    tpage.get_by_label("郵便番号").fill("000-0000")
                    tpage.get_by_label("住所").fill("Fixture address")
                    tpage.get_by_role("checkbox").first.check()
                    tpage.get_by_role("button",name="受取手続きを確定").click()
                    expect(tpage.get_by_text("受取手続きが完了しました")).to_be_visible()
                    tpage.goto(tumblr_result)
                    expect(tpage.get_by_text("受取手続き済みです。")).to_be_visible()
                    expect(tpage.get_by_label("住所")).to_have_count(0)
                    assert provider.calls==16
                    tumblr_mobile.close()
                    print("CHROMIUM_MOBILE_TUMBLR_SELF_CHECK=PASS",flush=True)
                    print("CHROMIUM_TUMBLR_VIDEO_FAILURE_CLAIM=PASS",flush=True)
                    # Notification form on an existing authenticated Tumblr-only entry.
                    class LocalMail:
                        def __init__(self):self.sent=[]
                        def ready(self):return True
                        def send(self,address,subject,text,message_id):self.sent.append((address,subject,text,message_id))
                    mail=LocalMail();server.httpd.campaign_mail=mail
                    moment=int(time.time())
                    with closing(connect(dbpath)) as db:
                        owner=CampaignContest(db,clock=lambda:moment-10)
                        owner.create("contact-ui","通知検証",deadline=moment+180,winners=1,claim_seconds=180,gate_topic_id="100",
                            entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":1,"telegram":0,"both":0},result_mode="self_check")
                        contact_url=local_url(base,public_url(db,"contact-ui"))
                        for sub in ("t:BrowserContact001","t:BrowserContact002"):
                            assert channels.record_tumblr(db,"contact-ui",{"subject":sub,"blog_name":"fixture","followed":True,"earliest_follow_at":moment-1,"observed_at":moment},moment)["qualified"]
                    for sub,method in (("t:BrowserContact001","email"),("t:BrowserContact002","telegram")):
                        provider.subject=sub
                        ctx=context();p=ctx.new_page();p.set_viewport_size({"width":320,"height":720});p.goto(contact_url)
                        p.get_by_role("checkbox").check()
                        p.get_by_role("button",name="Tumblrで応募・結果確認").click()
                        expect(p.get_by_role("radio",name="メールで受け取る")).to_be_visible()
                        expect(p.get_by_label("メールアドレス")).to_be_hidden()
                        assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
                        if method=="email":
                            p.get_by_role("radio",name="メールで受け取る").check()
                            expect(p.get_by_label("メールアドレス")).to_be_visible()
                            p.get_by_role("radio",name="Telegramで受け取る").check()
                            expect(p.get_by_label("メールアドレス")).to_be_hidden()
                            p.get_by_role("radio",name="メールで受け取る").check()
                            p.get_by_label("メールアドレス").fill("fixture@example.com")
                            p.get_by_role("button",name="通知方法を登録する").click()
                            expect(p.get_by_text("確認メールを送信サーバーが受け付けました（到達未確認）。届いた確認コードを入力してください。",exact=True)).to_be_visible()
                            code=mail.sent[0][2].split("確認コード：")[1].splitlines()[0]
                            p.get_by_label("メール確認コード").fill(code)
                            p.get_by_role("button",name="メール通知先を確認する").click()
                            expect(p.get_by_text("メール通知先を確認しました。",exact=True)).to_be_visible()
                        else:
                            p.get_by_role("radio",name="Telegramで受け取る").check()
                            p.get_by_role("button",name="通知方法を登録する").click()
                            expect(p.get_by_role("link",name="Telegramで連携する")).to_have_attribute("href","https://t.me/GayBBS_bot?start=tc_"+gate.notification_link)
                            p.get_by_role("button",name="Telegram連携を確認する").click()
                            expect(p.get_by_text("Telegram連携が未確認です。",exact=False)).to_be_visible()
                            gate.notification_opened_at=int(time.time())
                            p.get_by_role("button",name="Telegram連携を確認する").click()
                            expect(p.get_by_text("Telegram通知先を連携しました。",exact=True)).to_be_visible()
                        ctx.close()
                    with closing(connect(dbpath)) as db:
                        assert all(channels.cohort(db,"contact-ui","tumblr:"+sub)=="tumblr" for sub in ("t:BrowserContact001","t:BrowserContact002"))
                    print("CHROMIUM_NOTIFICATION_RADIO_EMAIL_TELEGRAM=PASS",flush=True)
                    # Adopted production-style campaign: explicit confirmation,
                    # both application directions, selectable dual notifications.
                    moment=int(time.time())
                    with closing(connect(dbpath)) as db:
                        owner=CampaignContest(db,clock=lambda:moment-10)
                        owner.create("confirmed-ui","検証用賞品",deadline=moment+180,winners=2,claim_seconds=180,gate_topic_id="100",
                            entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":1,"telegram":1,"both":0},
                            channel_draw_mode="channel_bonus",result_mode="self_check",reblog_post_id="123")
                        canonical=public_url(db,"confirmed-ui")
                        confirmed_url=local_url(base,canonical)
                        apply_link=GateEntry(db,gate).prepare("confirmed-ui","campaign-apply",local_only=False)["link_id"]
                        from tumblrkit.campaign_publication import register_related_notice
                        from tumblrkit.publisher_runtime import PUBLISH_SCHEMA
                        from tumblrkit.drafts import DraftStore
                        db.executescript(PUBLISH_SCHEMA)
                        body="お詫びと再応募のお願い\n"+canonical
                        with db:
                            db.execute("INSERT INTO operation_drafts(id,text,updated,meta) VALUES(?,?,?,'')",("related-fixture-draft",body,moment))
                            db.execute("INSERT INTO tumblr_publish_receipts(draft_id,digest,state,post_id,updated_at) VALUES(?,?,'verified',?,?)",
                                ("related-fixture-draft",DraftStore.publication_digest(body,""),"124",moment))
                        register_related_notice(db,"confirmed-ui","related-fixture-draft","apology","owner",moment)
                    provider.related_notice=True
                    solo=context();sp=solo.new_page()
                    provider.subject="t:BrowserConfirm001"
                    sp.goto(confirmed_url)
                    expect(sp.get_by_text("Tumblrにログインして、フォロー・リブログを自動確認します。",exact=True)).to_be_visible()
                    expect(sp.get_by_role("link",name="関連告知投稿 1")).to_have_attribute("href","https://owner.tumblr.com/post/124")
                    expect(sp.get_by_text("本人認証",exact=False)).to_have_count(0)
                    expect(sp.get_by_text("本人承認",exact=False)).to_have_count(0)
                    expect(sp.get_by_text("URL入力",exact=False)).to_have_count(0)
                    expect(sp.get_by_text("投稿URLの入力",exact=False)).to_have_count(0)
                    sp.get_by_role("button",name="Tumblrにログインして応募する",exact=True).click()
                    expect(sp.get_by_text("応募条件を確認しました！")).to_be_visible()
                    expect(sp.get_by_role("button",name="応募を完了する",exact=True)).to_be_visible()
                    expect(sp.get_by_role("button",name="🎁 ダブルチャンスに応募する")).to_be_visible()
                    with closing(connect(dbpath)) as db:assert CampaignContest(db).entries("confirmed-ui")==[]
                    sp.get_by_role("button",name="応募を完了する",exact=True).click()
                    expect(sp.get_by_text("Tumblr応募が完了しました！",exact=False)).to_be_visible()
                    expect(sp.get_by_label("メールアドレス")).to_have_count(0)
                    expect(sp.get_by_role("radio")).to_have_count(0)
                    with closing(connect(dbpath)) as db:
                        assert len(CampaignContest(db).entries("confirmed-ui"))==1
                    sp.reload()
                    expect(sp.get_by_text("あなたの結果：応募済み")).to_be_visible()
                    existing_ctx=context();ep=existing_ctx.new_page()
                    provider.missing_reblog=True
                    before=provider.calls
                    ep.goto(confirmed_url)
                    ep.get_by_role("button",name="Tumblrにログインして応募する",exact=True).click()
                    expect(ep.get_by_text("あなたの結果：応募済み")).to_be_visible()
                    expect(ep.get_by_role("button",name="🎁 ダブルチャンスに応募する")).to_be_visible()
                    assert provider.calls==before+1
                    provider.missing_reblog=False
                    existing_ctx.close()
                    print("CHROMIUM_CONFIRMED_SOLO_NO_EMAIL=PASS",flush=True)
                    forward_ctx=context();fp=forward_ctx.new_page();provider.subject="t:BrowserConfirm002"
                    fp.goto(confirmed_url)
                    fp.get_by_role("button",name="Tumblrにログインして応募する",exact=True).click()
                    expect(fp.get_by_text("応募条件を確認しました！")).to_be_visible()
                    fp.get_by_role("button",name="🎁 ダブルチャンスに応募する").click()
                    href=fp.get_by_role("link",name="Telegramへ").get_attribute("href")
                    link=parse_qs(urlsplit(href).query)["start"][0][3:]
                    entry("confirmed-ui",link,"61")
                    fp.goto(confirmed_url)
                    expect(fp.get_by_text("ダブルチャンス応募完了！",exact=False)).to_be_visible()
                    fp.get_by_role("radio",name="Telegramで受け取る").check()
                    expect(fp.get_by_label("メールアドレス")).to_be_hidden()
                    fp.get_by_role("button",name="通知方法を登録する").click()
                    expect(fp.get_by_text("Telegram通知先連携済みです。",exact=True)).to_be_visible()
                    with closing(connect(dbpath)) as db:
                        from tumblrkit.campaign_contacts import get
                        assert get(db,"confirmed-ui",provider.subject)["telegram_user"]=="61"
                        assert channels.cohort(db,"confirmed-ui","61")=="both"
                        assert db.execute("SELECT target_post_id FROM campaign_reblog_evidence WHERE campaign_id='confirmed-ui' AND subject=?",(provider.subject,)).fetchone()==("124",)
                    print("CHROMIUM_CONFIRMED_FORWARD_DIRECT_TELEGRAM=PASS",flush=True)
                    print("CHROMIUM_RELATED_NOTICE_FORWARD=PASS",flush=True)
                    # Genuine GATE fixture admission first, then the existing
                    # recipient-bound reverse capability, no duplicate applicant.
                    entry("confirmed-ui",apply_link,"62")
                    reverse_token=secrets.token_urlsafe(32)
                    with closing(connect(dbpath)) as db:
                        with db:
                            db.execute("INSERT INTO campaign_reverse_links(token_digest,campaign_id,telegram_user,expires_at,used_subject,delivery_state,checked_at,issued_at) VALUES(?,?,?, ?,NULL,'sent',0,?)",
                                (channels.digest(reverse_token),"confirmed-ui","62",moment+180,moment))
                    reverse_ctx=context();rp=reverse_ctx.new_page();provider.subject="t:BrowserConfirm003"
                    rp.goto(base+"/participate?"+urlencode({"reverse":reverse_token}))
                    expect(rp.get_by_text("Tumblrにログインすると、Telegramの応募と自動で連携します。",exact=True)).to_be_visible()
                    expect(rp.get_by_text("本人認証",exact=False)).to_have_count(0)
                    expect(rp.get_by_text("本人承認",exact=False)).to_have_count(0)
                    expect(rp.get_by_text("URL入力",exact=False)).to_have_count(0)
                    expect(rp.get_by_text("投稿URLの入力",exact=False)).to_have_count(0)
                    # A transient missing reblog must not drop the original
                    # recipient-bound reverse link on a second OAuth attempt.
                    provider.missing_reblog=True
                    provider.fail_identity_once=True
                    rp.get_by_role("button",name="Tumblrにログインして応募する").click()
                    expect(rp.get_by_text("Tumblrアカウントの確認を完了できませんでした。")).to_be_visible()
                    rp.get_by_role("button",name="Tumblrにログインしてダブルチャンスを再確認する").click()
                    expect(rp.get_by_text("ダブルチャンスの応募はまだ完了していません")).to_be_visible()
                    expect(rp.get_by_text("対象投稿のリブログを確認できません。",exact=True)).to_be_visible()
                    with closing(connect(dbpath)) as db:
                        assert channels.cohort(db,"confirmed-ui","62")=="telegram"
                        assert channels.applicant_for_tumblr(db,"confirmed-ui",provider.subject) is None
                    provider.missing_reblog=False
                    rp.get_by_role("button",name="Tumblrにログインしてダブルチャンスを再確認する").click()
                    expect(rp.get_by_role("button",name="ダブルチャンス応募を完了する")).to_be_visible()
                    with closing(connect(dbpath)) as db:assert channels.cohort(db,"confirmed-ui","62")=="telegram"
                    rp.get_by_role("button",name="ダブルチャンス応募を完了する").click()
                    expect(rp.get_by_text("ダブルチャンス応募完了！",exact=False)).to_be_visible()
                    rp.get_by_role("radio",name="メールで受け取る").check()
                    expect(rp.get_by_label("メールアドレス")).to_be_visible()
                    rp.get_by_label("メールアドレス").fill("confirmed@example.com")
                    rp.get_by_role("button",name="通知方法を登録する").click()
                    expect(rp.get_by_label("メール確認コード")).to_be_visible()
                    code=mail.sent[-1][2].split("確認コード：")[1].splitlines()[0]
                    rp.get_by_label("メール確認コード").fill(code)
                    rp.get_by_role("button",name="メール通知先を確認する").click()
                    expect(rp.get_by_text("メール通知先を確認しました。",exact=True)).to_be_visible()
                    with closing(connect(dbpath)) as db:
                        assert channels.cohort(db,"confirmed-ui","62")=="both"
                        assert db.execute("SELECT target_post_id FROM campaign_reblog_evidence WHERE campaign_id='confirmed-ui' AND subject=?",(provider.subject,)).fetchone()==("124",)
                        assert get(db,"confirmed-ui",provider.subject)["verified_at"] is not None
                        assert len(CampaignContest(db).entries("confirmed-ui"))==3
                        db.execute("UPDATE campaign_contests SET deadline=? WHERE campaign_id='confirmed-ui'",(int(time.time())-1,));db.commit()
                        draw=CampaignContest(db).draw("confirmed-ui")
                    print("CHROMIUM_CONFIRMED_REVERSE_EMAIL=PASS",flush=True)
                    print("CHROMIUM_RELATED_NOTICE_REVERSE=PASS",flush=True)
                    # Public result link identifies existing session, then reveals
                    # the fixed outcome without another OAuth request.
                    calls=provider.calls
                    for browser_page,applicant in ((sp,"tumblr:t:BrowserConfirm001"),(fp,"61"),(rp,"62")):
                        browser_page.goto(confirmed_url)
                        expect(browser_page.get_by_role("button",name="抽選結果を確認する",exact=True)).to_be_visible()
                        expect(browser_page.locator("video")).to_have_count(0)
                        browser_page.get_by_role("button",name="抽選結果を確認する",exact=True).click()
                        expect(browser_page.locator("video")).to_have_attribute("src","/participate/animation/"+("win" if applicant in draw.winners else "lose")+".mp4")
                        if applicant in draw.winners:
                            expect(browser_page.get_by_label("住所")).to_be_visible()
                        else:expect(browser_page.get_by_label("住所")).to_have_count(0)
                        browser_page.reload()
                        expect(browser_page.locator("video")).to_have_attribute("src","/participate/animation/"+("win" if applicant in draw.winners else "lose")+".mp4")
                    assert provider.calls==calls
                    non=context();np=non.new_page();provider.subject="t:BrowserConfirm004"
                    np.goto(confirmed_url)
                    np.get_by_role("button",name="Tumblrにログインして結果を確認する").click()
                    expect(np.get_by_text("応募記録が確認できませんでした。",exact=False)).to_be_visible()
                    expect(np.locator("video")).to_have_count(0)
                    print("CHROMIUM_CONFIRMED_PUBLIC_RESULT_IDENTITY_REUSE=PASS",flush=True)
                    # Owner-restored Tumblr receipt plus actual fixture GATE
                    # entry: reverse login needs identity only, explicit confirm
                    # still merges two legitimate receipts into one applicant.
                    moment=int(time.time())
                    provider.subject="t:BrowserConfirm001"
                    with closing(connect(dbpath)) as db:
                        owner=CampaignContest(db,clock=lambda:moment-10)
                        owner.create("accepted-reverse-ui","検証専用賞品",deadline=moment+180,winners=2,
                            claim_seconds=180,gate_topic_id="100",entry_mode="channels",owner_blog="owner",
                            channel_counts={"tumblr":1,"telegram":1,"both":0},channel_draw_mode="channel_bonus",
                            result_mode="self_check",reblog_post_id="123")
                        public_url(db,"accepted-reverse-ui")
                        recovered_apply=GateEntry(db,gate).prepare("accepted-reverse-ui","campaign-apply",local_only=False)["link_id"]
                        proof={"subject":provider.subject,"blog_name":"fixture","followed":True,"earliest_follow_at":None,
                               "observed_at":moment,"reblog_target":"123","reblog_id":"801","reblog_at":moment}
                        assert channels.record_tumblr(db,"accepted-reverse-ui",proof,moment)["qualified"]
                    entry("accepted-reverse-ui",recovered_apply,"63")
                    reverse_token=secrets.token_urlsafe(32)
                    with closing(connect(dbpath)) as db:
                        with db:
                            db.execute("INSERT INTO campaign_reverse_links(token_digest,campaign_id,telegram_user,expires_at,used_subject,delivery_state,checked_at,issued_at) VALUES(?,?,?, ?,NULL,'sent',0,?)",
                                       (channels.digest(reverse_token),"accepted-reverse-ui","63",moment+180,moment))
                        assert len(CampaignContest(db).entries("accepted-reverse-ui"))==2
                    recovered_ctx=context();ap=recovered_ctx.new_page()
                    provider.missing_reblog=True
                    before=provider.calls
                    ap.goto(base+"/participate?"+urlencode({"reverse":reverse_token}))
                    ap.get_by_role("button",name="Tumblrにログインして応募する").click()
                    expect(ap.get_by_role("button",name="ダブルチャンス応募を完了する")).to_be_visible()
                    assert provider.calls==before+1
                    with closing(connect(dbpath)) as db:
                        assert len(CampaignContest(db).entries("accepted-reverse-ui"))==2
                    ap.get_by_role("button",name="ダブルチャンス応募を完了する").click()
                    expect(ap.get_by_text("ダブルチャンス応募完了！",exact=False)).to_be_visible()
                    with closing(connect(dbpath)) as db:
                        assert channels.cohort(db,"accepted-reverse-ui","63")=="both"
                        assert len(CampaignContest(db).entries("accepted-reverse-ui"))==1
                    assert provider.calls==before+1
                    print("CHROMIUM_ACCEPTED_REVERSE_NO_REQUALIFICATION=PASS",flush=True)
                    browser.close()
                tls.close()
if __name__=="__main__":
    main()
