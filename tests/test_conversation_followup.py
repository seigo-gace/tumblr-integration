"""Regression contract for independent authenticated conversation follow-ups.

Only loopback HTTP and a recording local operation adapter are used.
The tests deliberately exercise the existing /assistant request_id contract.
"""
import json
import tempfile
import unittest
from pathlib import Path

from test_app_serve import APP, SHA_A, TOKEN, fetch
from tumblrkit.appserve import AppServer, build_release
from tumblrkit.assistant import Assistant, ScriptedProvider


class ConversationFollowupTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        release = build_release(APP, Path(work.name), SHA_A)
        self.calls = []
        assistant = Assistant(providers=[])
        self.server = AppServer(release, TOKEN, assistant=assistant)
        self.server.__enter__()
        self.addCleanup(self.server.__exit__, None, None, None)
        assistant.catalog_perform = self.record
        self.base = f"http://127.0.0.1:{self.server.port}"
        self.a = self.login()
        self.b = self.login()
        self.assertNotEqual(self.a, self.b)

    def record(self, action, payload):
        self.calls.append((action, dict(payload)))
        return {"verified": True, "summary": "mock result", "published": False}

    def login(self):
        status, _, headers = fetch(
            self.base + "/session", method="POST",
            data=b"token=" + TOKEN.encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, 204)
        return headers["Set-Cookie"].split(";", 1)[0]

    def turn(self, cookie, **payload):
        status, body, _ = fetch(
            self.base + "/assistant", method="POST",
            data=json.dumps(payload).encode(),
            headers={"Cookie": cookie, "Content-Type": "application/json",
                     "Origin": self.base},
        )
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def ask(self, cookie, message):
        result = self.turn(cookie, message=message)
        self.assertIn(result["state"], ("guidance", "input_required"))
        self.assertFalse(result["executed"])
        self.assertTrue(result.get("request_id"), result)
        return result["request_id"]

    def confirmation(self, cookie, campaign):
        result = self.turn(cookie, message="当選者へ通知\n企画ID: " + campaign
                           + "\n通知ID: event-1")
        self.assertEqual(result["state"], "confirmation_required", result)
        return result["request_id"]

    def test_interleaved_inputs_remain_in_their_own_sessions(self):
        a = self.ask(self.a, "投稿文をゼロから作る")
        b = self.ask(self.b, "投稿文をゼロから作る")
        self.assertNotEqual(a, b)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.turn(self.b, message="Bの本文", request_id=b)["state"],
                         "completed")
        self.assertEqual(self.turn(self.a, message="Aの本文", request_id=a)["state"],
                         "completed")
        self.assertEqual(self.calls, [
            ("publisher.01", {"text": "Bの本文"}),
            ("publisher.01", {"text": "Aの本文"}),
        ])

    def test_foreign_input_id_cannot_complete_or_consume_owner_input(self):
        a = self.ask(self.a, "投稿文をゼロから作る")
        result = self.turn(self.b, message="別セッションの本文", request_id=a)
        self.assertNotEqual(result["state"], "completed")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.turn(self.a, message="本人の本文", request_id=a)["state"],
                         "completed")
        self.assertEqual(self.calls, [("publisher.01", {"text": "本人の本文"})])

    def test_foreign_confirmation_cannot_execute_or_consume_owner_request(self):
        a = self.confirmation(self.a, "campaign-a")
        result = self.turn(self.b, confirm=True, request_id=a)
        self.assertNotEqual(result["state"], "completed")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.turn(self.a, confirm=True, request_id=a)["state"],
                         "completed")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0], "campaign.08")
        self.assertEqual(self.calls[0][1]["campaign_id"], "campaign-a")
        self.turn(self.a, confirm=True, request_id=a)
        self.assertEqual(len(self.calls), 1)

    def test_abort_is_scoped_to_own_conversation(self):
        a = self.ask(self.a, "投稿文をゼロから作る")
        b = self.confirmation(self.b, "campaign-b")
        self.turn(self.a, abort=True, request_id=a)
        result = self.turn(self.a, message="中断済み本文", request_id=a)
        self.assertNotEqual(result["state"], "completed")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.turn(self.b, confirm=True, request_id=b)["state"],
                         "completed")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][1]["campaign_id"], "campaign-b")

    def test_foreign_abort_does_not_clear_owner_confirmation(self):
        a = self.confirmation(self.a, "campaign-a")
        self.turn(self.b, abort=True, request_id=a)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.turn(self.a, confirm=True, request_id=a)["state"],
                         "completed")
        self.assertEqual(len(self.calls), 1)


    def test_same_cookie_interleaved_operation_ids_keep_separate_inputs(self):
        previews = []
        def record(action, payload):
            if action == "campaign.winner_notice_preview":
                campaign = payload["campaign_id"]
                previews.append(campaign)
                return {"verified": True, "notice_ids": [
                    {"campaign-tab-a": "a"*64, "campaign-tab-b": "b"*64}[campaign]]}
            return self.record(action, payload)
        self.server.assistant.catalog_perform = record
        a = self.ask(self.a, "当選者へ通知")
        b = self.ask(self.a, "当選者へ通知")
        self.assertNotEqual(a, b)
        self.assertEqual(self.calls, [])
        second = self.turn(self.a, message="campaign-tab-b", request_id=b)
        self.assertEqual(second["state"], "confirmation_required", second)
        first = self.turn(self.a, message="campaign-tab-a", request_id=a)
        self.assertEqual(first["state"], "confirmation_required", first)
        self.assertNotEqual(first["request_id"], second["request_id"])
        self.assertEqual(previews, ["campaign-tab-b", "campaign-tab-a"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.turn(self.a, confirm=True,
                                  request_id=first["request_id"])["state"], "completed")
        self.assertEqual(self.turn(self.a, confirm=True,
                                  request_id=second["request_id"])["state"], "completed")
        self.assertEqual(self.calls, [
            ("campaign.08", {"campaign_id": "campaign-tab-a", "notice_ids": ["a"*64]}),
            ("campaign.08", {"campaign_id": "campaign-tab-b", "notice_ids": ["b"*64]}),
        ])

    def test_premature_confirmation_preserves_missing_input(self):
        previews = []
        def record(action, payload):
            if action == "campaign.winner_notice_preview":
                previews.append(payload["campaign_id"])
                return {"verified": True, "notice_ids": ["c"*64]}
            return self.record(action, payload)
        self.server.assistant.catalog_perform = record
        operation = self.ask(self.a, "当選者へ通知")
        refused = self.turn(self.a, confirm=True, request_id=operation)
        self.assertNotIn(refused["state"], ("completed", "confirmation_required"))
        self.assertFalse(refused["executed"])
        self.assertEqual(self.calls, [])
        self.assertEqual(previews, [])
        proposed = self.turn(self.a, message="campaign-incomplete", request_id=operation)
        self.assertEqual(proposed["state"], "confirmation_required", proposed)
        self.assertFalse(proposed["executed"])
        self.assertEqual(self.calls, [])
        self.assertEqual(previews, ["campaign-incomplete"])
        completed = self.turn(self.a, confirm=True, request_id=proposed["request_id"])
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(self.calls, [
            ("campaign.08", {"campaign_id": "campaign-incomplete", "notice_ids": ["c"*64]}),
        ])

    def test_client_claimed_session_id_cannot_override_authentication(self):
        claimed = "same-client-supplied-session"
        a = self.turn(self.a, message="投稿文をゼロから作る", session_id=claimed)
        b = self.turn(self.b, message="投稿文をゼロから作る", session_id=claimed)
        for result in (a, b):
            self.assertEqual(result["state"], "input_required", result)
            self.assertFalse(result["executed"])
            self.assertTrue(result.get("request_id"))
        self.assertNotEqual(a["request_id"], b["request_id"])
        refused = self.turn(self.b, message="混入させない本文",
                            request_id=a["request_id"], session_id=claimed)
        self.assertNotEqual(refused["state"], "completed")
        self.assertFalse(refused["executed"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.turn(self.b, message="Bの正しい本文",
                                  request_id=b["request_id"], session_id=claimed)["state"],
                         "completed")
        self.assertEqual(self.turn(self.a, message="Aの正しい本文",
                                  request_id=a["request_id"], session_id=claimed)["state"],
                         "completed")
        self.assertEqual(self.calls, [
            ("publisher.01", {"text": "Bの正しい本文"}),
            ("publisher.01", {"text": "Aの正しい本文"}),
        ])

    def test_bearer_authentication_supports_input_followup(self):
        def bearer_turn(**payload):
            status, body, _ = fetch(
                self.base + "/assistant", token=TOKEN, method="POST",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 200, body)
            return json.loads(body)

        asked = bearer_turn(message="投稿文をゼロから作る")
        self.assertEqual(asked["state"], "input_required", asked)
        self.assertTrue(asked.get("request_id"))
        self.assertFalse(asked["executed"])
        self.assertEqual(self.calls, [])
        completed = bearer_turn(message="Bearerの本文", request_id=asked["request_id"])
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(self.calls, [("publisher.01", {"text": "Bearerの本文"})])

    def test_ai_selected_operation_continues_missing_input_and_goals_over_http(self):
        provider = ScriptedProvider("openrouter", payload={
            "action": "publisher.01", "target": "", "fields": {},
            "question": "本文はどうしますか？", "reply": "",
        }, paid=False)
        self.server.assistant.providers = [provider]
        request = "次に載せる文章を用意したいです"
        goals = ["投稿", "集計"]
        asked = self.turn(self.a, message=request, goals=goals)
        self.assertEqual(asked["state"], "input_required", asked)
        self.assertEqual(asked["action"], "publisher.01")
        self.assertIn("本文", asked["text"])
        self.assertTrue(asked.get("request_id"))
        self.assertFalse(asked["executed"])
        self.assertEqual(asked["plan"]["goals"], goals)
        self.assertEqual(self.calls, [])
        self.assertEqual(len(provider.prompts), 1)
        self.assertIn(request, provider.prompts[0])
        for goal in goals:
            self.assertIn(goal, provider.prompts[0])
        self.assertNotIn(TOKEN, provider.prompts[0])
        self.assertNotIn(self.a.split("=", 1)[1], provider.prompts[0])

        body = "今日は新しい一日を楽しみましょう。"
        completed = self.turn(self.a, message=body, request_id=asked["request_id"])
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(completed["plan"]["goals"], goals)
        self.assertEqual(self.calls, [("publisher.01", {"text": body})])
        self.assertEqual(len(provider.prompts), 1)
        self.assertFalse(completed["executed"])

        replay = self.turn(self.a, message=body, request_id=asked["request_id"])
        self.assertNotEqual(replay["state"], "completed")
        self.assertEqual(self.calls, [("publisher.01", {"text": body})])


class BrowserRetryTests(unittest.TestCase):
    def test_browser_revision_save_binds_selected_files_before_confirmation(self):
        import subprocess
        script = r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const source=fs.readFileSync(process.argv[1],"utf8");
const start=source.indexOf("  async function savePublishedRevision(");
const end=source.indexOf("  saveDraft.addEventListener",start);
assert.ok(start>=0&&end>start);
const file={type:"image/png"}, calls=[];
let fail=true;
const ctx=vm.createContext({
  pendingFiles:[file],pendingRevisionJobs:[{id:"2".repeat(32)}],
  revisionStage:null,revisionUploads:new Map(),
  async draftRequest(path,method,data){
    calls.push([path,method,data]);
    if(path==="/drafts")return {id:"3".repeat(32),text:data.text};
    if(fail){fail=false;throw Error("local attach failed");}
    return {verified:true,draft_id:data.draft_id,published:false,tumblr_upload:false};
  },
  async uploadAttachment(){calls.push(["upload"]);return {id:"1".repeat(32),media_type:"image/png"};}
});
vm.runInContext(source.slice(start,end),ctx);
(async()=>{
  await assert.rejects(ctx.savePublishedRevision("4".repeat(32),"修正"));
  assert.equal(await ctx.savePublishedRevision("4".repeat(32),"修正"),"3".repeat(32));
  assert.equal(calls.filter(x=>x[0]==="/drafts").length,1);
  assert.equal(calls.filter(x=>x[0]==="upload").length,1);
  assert.equal(calls.filter(x=>x[0]==="/catalog-operations").length,2);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1)[2])),{
    action:"publisher.04",draft_id:"3".repeat(32),
    attachment_ids:["1".repeat(32)],media_job_ids:["2".repeat(32)]});
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        result=subprocess.run(["node","-e",script,str(APP/"app.js")],
                              capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_actual_browser_send_and_retry_handlers(self):
        import subprocess

        # Execute the production send/response/form/button block, not a
        # reimplementation of its retry rules. Only DOM and fetch are mocked.
        script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const start = source.indexOf("  let patrolTimer=");
const end = source.indexOf("  // Real app-owned drafts", start);
const scopeStart = source.indexOf("  const followSelection=new Set();");
const scopeEnd = source.indexOf("  async function showFollowCandidates",scopeStart);
assert.ok(scopeStart>=0&&scopeEnd>scopeStart,"production selection block missing");
assert.ok(start >= 0 && end > start, "production send block missing");
function harness() {
  const calls = [], notices = [], replies = [];
  const timers=new Map();let timerID=0;
  const nodes = new Map();
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, {
      handlers: {}, hidden: false, value: "", disabled: false,
      addEventListener(name, fn) { this.handlers[name] = fn; }
    });
    return nodes.get(id);
  }
  const rendered = [];
  const messages = {
    scrollTop: 0, scrollHeight: 0,
    querySelectorAll(selector) {
      assert.equal(selector, ".next-actions");
      return rendered.filter(x => x.className === "next-actions");
    },
    appendChild(child) { rendered.push(child); }
  };
  function element(tag) {
    return {
      tag, children: [], handlers: {},
      setAttribute() {},
      appendChild(child) { this.children.push(child); },
      addEventListener(name, fn) { this.handlers[name] = fn; },
      remove() { const i=rendered.indexOf(this);if(i>=0)rendered.splice(i,1); }
    };
  }
  const context = vm.createContext({
    document: {getElementById: node, createElement: element, querySelectorAll(){return [];}},
    setTimeout(fn,ms){assert.ok(ms>=1100&&ms<=60100);timers.set(++timerID,fn);return timerID;},
    clearTimeout(id){timers.delete(id);},
    messages, aiOpen:true,
    form: node("form"), confirm: node("confirm"), assist: node("assist"),
    connection: node("connection"), instruction: node("instruction"),
    sendButton: node("send"),
    pendingFiles: [], revisionUploads:new Map(), display: text => notices.push(text),
    renderView() {}, renderPlan() {}, resetDraftEdit() {},
    refreshAttachmentList() {}, displayAttachments() {},
    uploadAttachment() { throw Error("unexpected attachment"); },
    fetch(url, options) {
      assert.equal(url, "/assistant");
      assert.equal(options.method, "POST");
      calls.push(JSON.parse(options.body));
      assert.ok(replies.length, "unexpected fetch");
      const reply = replies.shift();
      if (reply === null) return Promise.reject(Error("lost response"));
      return Promise.resolve({ok: true, json: async () => reply});
    }
  });
  const names = ["sending", "lastText", "pending", "pendingState", "tagImportPending",
                 "assistantBusy", "lastRequest", "explicitMediaPost", "recentChatMedia", "pendingChatMedia"];
  const declarations = names.map(name => {
    const line = source.split("\n").find(line => line.trimStart().startsWith("let " + name + "="));
    assert.ok(line, "missing production state: " + name);
    return line;
  }).join("\n");
  vm.runInContext(source.slice(scopeStart,scopeEnd)+"\n"+declarations+"\n"+source.slice(start,end),context);
  async function click(id, event = "click") {
    await node(id).handlers[event]({preventDefault() {}});
    await new Promise(resolve => setImmediate(resolve));
  }
  async function send(message, reply) {
    replies.push(reply);
    node("instruction").value = message;
    await click("form", "submit");
  }
  const waiting = id => ({state: "input_required", request_id: id,
                          text: "本文を書いてください", recovery: true});
  const done = {state: "completed", text: "完了", executed: false};
  async function fireTimers(){
    const callbacks=[...timers.values()];timers.clear();
    for(const callback of callbacks)callback();
    await new Promise(resolve=>setImmediate(resolve));
  }
  return {calls, notices, replies, node, context, click, send, waiting, done, rendered,timers,fireTimers};
}
(async () => {
  {
    const h=harness();
    await h.send("企画を表示",{...h.done,action:"campaign.04",next_context:{campaign_id:"fixture"}});
    assert.equal(h.calls.length,1,"suggestions must not dispatch");
    const nav=h.rendered.find(x=>x.className==="next-actions");
    assert.ok(nav);
    const referral=nav.children.find(x=>x.textContent==="企画の紹介リンクを発行");
    assert.ok(referral,"campaign result must expose the bound referral action");
    const next=nav.children.find(x=>x.textContent==="企画結果を見る");
    assert.ok(next);
    h.replies.push(h.done);
    next.handlers.click({preventDefault(){}});
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(h.calls.length,2);
    assert.deepEqual(h.calls[1],{message:"企画結果を見る\n企画ID: fixture"});
    assert.equal(h.rendered.length,0);
  }
  {
    const h=harness();
    await h.send("タグから探す",{...h.done,action:"tumblr.discover",context_id:"ctx-1",next_context:{target:"tag:cats"}});
    const nav=h.rendered.find(x=>x.className==="next-actions");
    const next=nav.children.find(x=>x.textContent==="差分を見る");
    assert.ok(next);
    h.replies.push(h.done);
    next.handlers.click({preventDefault(){}});
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(h.calls[1].request_id,"ctx-1");
    assert.equal(h.calls[1].message,"差分を見る\n対象: tag:cats");
    vm.runInContext("assistantBusy=true",h.context);
    await h.context.post({selected_action:"engagement.like",selected_target:"demo:1"});
    assert.equal(h.calls.length,2);
    assert.ok(h.notices.some(text=>text.includes("今回の操作はまだ送信していません")));
  }
  {
    const h = harness();
    await h.send("本文付きの初回依頼", null);
    await h.click("retry");
    assert.equal(h.calls.length, 1);
    assert.ok(!("request_id" in h.calls[0]));
    assert.ok(h.notices.some(text => text.includes("再送")));
    assert.equal(h.node("connection").textContent, "外部接続：結果未確認");
  }
  {
    const h = harness();
    await h.send("依頼", h.waiting("id-a"));
    await h.send("回答", null);
    assert.deepEqual(h.calls[1], {message:"回答", goals:[],
                                  attachments:[], request_id:"id-a"});
    h.replies.push(h.done);
    await h.click("retry");
    assert.equal(h.calls.length, 3);
    assert.deepEqual(h.calls[2], h.calls[1]);
    await h.click("retry");
    assert.equal(h.calls.length, 3);
  }
  {
    const h = harness();
    await h.send("依頼", h.waiting("id-a"));
    await h.send("回答", null);
    // Inject a new server response using the real response handler:
    // an old failed payload must not become a reply to a newer operation.
    h.context.apply(h.waiting("id-b"));
    await h.click("retry");
    assert.equal(h.calls.length, 2);
    assert.ok(h.notices.some(text => text.includes("再送")));
  }
  {
    const h=harness();
    await h.send("タグから探す",{...h.done,context_id:"result-context"});
    await h.send("1番をフォローして",h.done);
    assert.deepEqual(h.calls[1],{message:"1番をフォローして",goals:[],attachments:[],request_id:"result-context"});
    await h.send("次の候補",{state:"confirmation_required",request_id:"follow-text",recovery:true,text:"確認"});
    await h.send("フォロして",h.done);
    assert.equal(h.calls.at(-1).request_id,"follow-text");
  }
  {
    const h = harness();
    h.replies.push({...h.waiting("patrol-a"),continue_patrol:true},
                   {...h.waiting("patrol-b"),continue_patrol:true},
                   {state:"confirmation_required",request_id:"follow-c",text:"確認",recovery:true});
    h.node("instruction").value="登録タグを巡回して";
    await h.click("form","submit");
    assert.equal(h.calls.length,3);
    assert.deepEqual(h.calls[1],{message:"続ける",request_id:"patrol-a"});
    assert.deepEqual(h.calls[2],{message:"続ける",request_id:"patrol-b"});
    assert.equal(h.node("confirm").hidden,false);
    assert.ok(!h.calls.some(x=>x.confirm));
  }
  {
    const h = harness();
    await h.send("登録タグを巡回して",{...h.waiting("blocked"),continue_patrol:false});
    assert.equal(h.calls.length,1);
    assert.equal(h.node("confirm").hidden,true);
  }
  {
    const h=harness();
    await h.send("登録タグを巡回して",{...h.waiting("paced"),patrol_resume_after_seconds:59});
    assert.equal(h.calls.length,1);
    assert.equal(h.timers.size,1);
    h.replies.push({state:"confirmation_required",request_id:"follow-paced",recovery:true,text:"確認"});
    await h.fireTimers();
    assert.equal(h.calls.length,2);
    assert.deepEqual(h.calls[1],{message:"続ける",request_id:"paced"});
    h.replies.push({state:"confirmation_required",request_id:"follow-paced",recovery:true,retry_after_seconds:58,text:"待機"});
    await h.click("confirm");
    assert.equal(h.node("confirm").disabled,true);
    await h.click("confirm");
    assert.equal(h.calls.length,3);
    await h.fireTimers();
    assert.equal(h.calls.length,3);
    assert.equal(h.node("confirm").disabled,false);
    h.replies.push(h.done);
    await h.click("confirm");
    assert.deepEqual(h.calls[3],{confirm:true,request_id:"follow-paced"});
  }
  {
    const h=harness();
    await h.send("登録タグを巡回して",{...h.waiting("paced"),patrol_resume_after_seconds:59});
    h.replies.push({state:"aborted",text:"中断"});
    await h.click("abort");
    assert.equal(h.timers.size,0);
    await h.fireTimers();
    assert.equal(h.calls.length,2);
  }
  {
    const h=harness();
    await h.send("demoをフォローして",{...h.waiting("follow-wait"),follow_resume_after_seconds:46});
    h.replies.push(h.done);
    await h.fireTimers();
    assert.deepEqual(h.calls[1],{message:"続ける",request_id:"follow-wait"});
  }
  {
    const h=harness();
    await h.send("フォローする",{state:"confirmation_required",request_id:"approved",recovery:true,text:"確認"});
    h.replies.push({state:"confirmation_required",request_id:"approved",recovery:true,retry_after_seconds:46,follow_resume_after_seconds:46,text:"待機"});
    await h.click("confirm");
    h.replies.push(h.done);
    await h.fireTimers();
    assert.deepEqual(h.calls[2],{confirm:true,request_id:"approved"});
  }
  {
    const h=harness();
    await h.send("投稿",{state:"confirmation_required",request_id:"must-preserve",recovery:true});
    await h.context.post({selected_action:"engagement.like",selected_target:"demo:1"});
    assert.equal(h.calls.length,1);
    assert.ok(h.notices.some(text=>text.includes("今回の操作は送信していません")));
    h.replies.push(h.done);
    await h.click("confirm");
    assert.deepEqual(h.calls[1],{confirm:true,request_id:"must-preserve"});
  }
  {
    const h=harness();
    await h.send("登録タグを巡回して",{...h.waiting("patrol"),patrol_active:true,patrol_resume_after_seconds:46});
    h.replies.push({state:"draft_saved",text:"保存"});
    await h.click("draft");
    assert.equal(h.timers.size,1);
    h.replies.push(h.done);
    await h.fireTimers();
    assert.deepEqual(h.calls[2],{message:"続ける",request_id:"patrol"});
  }
  {
    const h=harness();
    await h.send("巡回",{...h.waiting("patrol"),patrol_active:true,patrol_resume_after_seconds:46});
    h.replies.push({...h.waiting("next"),patrol_active:true});
    await h.context.post({message:"demoをフォローして"},false,true);
    assert.equal(h.calls[1].request_id,"patrol");
  }
  {
    const h=harness();
    await h.send("一括フォロー\nfirst\nsecond",{state:"confirmation_required",request_id:"batch",recovery:true,text:"確認"});
    h.replies.push({...h.waiting("batch-1"),continue_follow_batch:true},
                   {...h.waiting("batch-wait"),follow_resume_after_seconds:39});
    await h.click("confirm");
    assert.deepEqual(h.calls.slice(1),[{confirm:true,request_id:"batch"},{message:"続ける",request_id:"batch-1"}]);
    h.replies.push(h.done);
    await h.fireTimers();
    assert.deepEqual(h.calls[3],{message:"続ける",request_id:"batch-wait"});
  }
  {
    const h=harness();
    await h.send("巡回結果",{...h.done,context_id:"ctx-selected"});
    vm.runInContext('followSelection.add("first");followSelection.add("second");',h.context);
    await h.send("選択したブログをまとめてフォローして",{state:"confirmation_required",request_id:"selected-batch",recovery:true,text:"確認"});
    assert.equal(h.calls[1].message,"一括フォロー\nfirst\nsecond");
    assert.equal(h.calls[1].request_id,"ctx-selected");
    assert.ok(h.notices.includes("選択したブログをまとめてフォローして"));
    h.replies.push(h.done);
    await h.click("confirm");
    assert.deepEqual(h.calls[2],{confirm:true,request_id:"selected-batch"});
  }
  {
    const h=harness();
    await h.send("一括フォローして",h.done);
    assert.equal(h.calls[0].message,"一括フォローして");
  }
  {
    const h=harness();
    await h.send("巡回結果",{...h.done,context_id:"scoped-context"});
    vm.runInContext('followSelection.add("old");activeFollowSelection=new Set(["filtered"]);',h.context);
    await h.send("選択したブログをまとめてフォローして",{state:"confirmation_required",request_id:"scoped-batch",text:"確認",recovery:true});
    assert.equal(h.calls[1].message,"一括フォロー\nfiltered");
    h.replies.push({...h.done,bulk_follow_finished_target:"filtered"});
    await h.click("confirm");
    assert.equal(vm.runInContext("activeFollowSelection.size",h.context),0);
    assert.equal(vm.runInContext('followSelection.has("old")',h.context),true);
  }
  for (const id of ["confirm", "abort", "draft"]) {
    const h = harness();
    const reply = id === "confirm"
      ? {state:"confirmation_required", request_id:"id-c", recovery:true}
      : h.waiting("id-a");
    await h.send("依頼", reply);
    h.replies.push(null);
    await h.click(id);
    assert.equal(h.calls.length, 2, id);
    assert.equal(h.calls[1][id], true, id);
    if (id !== "draft") assert.equal(h.calls[1].request_id, reply.request_id);
    await h.click("retry");
    assert.equal(h.calls.length, 2, id);
  }
  {
    const h = harness();
    await h.send("依頼", h.waiting("id-a"));
    await h.send("回答", h.waiting("id-b"));
    await h.click("retry");
    assert.equal(h.calls.length, 2);
    await h.send("次の回答", h.done);
    assert.equal(h.calls[2].request_id, "id-b");
    await h.click("retry");
    assert.equal(h.calls.length, 3);
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(
            ["node", "-e", script, str(APP / "app.js")],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
