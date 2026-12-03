"""Isolated HTTP acceptance of real app owners, not routing-only probes.
External OAuth/Tumblr/Telegram/AI responses are explicitly fixtures.
"""
import json
import os
import tempfile
import time
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar
from unittest.mock import patch
from tumblrkit.action_catalog import BY_ID,BRIDGE_ROUTES
from tumblrkit.conversation import LABELS,LOCAL_CONFIRM
from tumblrkit.appserve import AppServer,build_release
from tumblrkit.assistant import Assistant,HttpProvider
from tumblrkit.bridge import Bridge
from tumblrkit.analytics_runtime import AnalyticsAdapter
from tests.test_app_serve import APP,SHA_A,TOKEN,fetch

@contextmanager
def app(adapters=None,providers=(),setup=None):
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        home=root/"home"
        home.mkdir()
        with patch.dict(os.environ,{"HOME":str(home)}):
            oauth=home/".config"/"tgtumbler"/"tumblr-oauth"
            oauth.mkdir(parents=True,mode=0o700)
            release=build_release(APP,root/"dist",SHA_A)
            assistant=Assistant(bridge=Bridge(dict(adapters or {})),providers=list(providers))
            with AppServer(release,TOKEN,assistant=assistant) as server:
                server.scheduler_stop.set()
                server.scheduler_thread.join(timeout=3)
                server.assistant.bridge.adapters["analytics"]=AnalyticsAdapter(
                    server.httpd.discovery_store,campaign_db_path=server.httpd.draft_store.path,
                    owner_blog=getattr(server.assistant.bridge.adapters.get("tumblr"),"blog",None))
                if setup:setup(server,root,oauth)
                yield server,root,oauth

def request(server,timeout=5,**payload):
    status,raw,_=fetch("http://127.0.0.1:"+str(server.port)+"/assistant",TOKEN,
        method="POST",data=json.dumps(payload,ensure_ascii=False).encode(),
        headers={"Content-Type":"application/json"},timeout=timeout)
    assert status==200,(status,raw[:300])
    return json.loads(raw)

_model_route=ContextVar("model_route",default=None)

@contextmanager
def model_route():
    """Inject only the external model's JSON response; exercise real parsing and dispatch."""
    seen=set()
    token=_model_route.set(seen)
    try:
        yield seen
    finally:
        _model_route.reset(token)

def operation(server,action,**fields):
    labels={key:label for label,key in LABELS}
    seen=_model_route.get()
    if seen is None:
        msg="\n".join([BY_ID[action].name]+[labels[k]+": "+str(v) for k,v in fields.items()])
        return request(server,message=msg)
    previous=server.assistant.providers
    class ModelTransport:
        calls=0
        def post(self,url,headers,body):
            self.calls+=1
            prompt=json.loads(body)["messages"][0]["content"]
            if self.calls==1:
                assert action+"(" in prompt
                plan={"action":action,"fields":fields}
            else:
                assert "文章生成だけ" in prompt and previous
                plan=previous[0].complete(prompt)
            return 200,{"choices":[{"message":{"content":json.dumps(plan,ensure_ascii=False)}}]}
    transport=ModelTransport()
    server.assistant.providers=[HttpProvider("openrouter","https://openrouter.ai/api/v1/chat/completions",{},False,transport,model="openrouter/free")]
    try:
        # No official operation name: local exact-name parsing cannot satisfy this request.
        msg="\n".join(["この処理を希望します。"]+[labels[k]+": "+str(v) for k,v in fields.items()])
        result=request(server,message=msg)
        assert transport.calls>=1,(action,result)
        assert result["provider"]=="openrouter",(action,result)
        seen.add(action)
        return result
    finally:
        server.assistant.providers=previous

def execute(test,server,action,**fields):
    result=operation(server,action,**fields)
    if result["state"]=="confirmation_required":
        test.assertFalse(result["executed"],action)
        result=request(server,confirm=True,request_id=result["request_id"])
    test.assertEqual(result["state"],"completed",(action,result))
    test.assertEqual(result["action"],BRIDGE_ROUTES.get(action,(action,))[0],result)
    return result

def candidate(store,blog="source",post="123",media=(),title="art fixture"):
    store.save_page("tag:art",[{"name":blog,"url":"https://"+blog+".tumblr.com"}],[
        {"candidate_id":blog+":"+post,"blog":blog,"post_id":post,
         "url":"https://"+blog+".tumblr.com/post/"+post,"title":title,
         "type":"image" if media else "text","date":"2026-12-03","thumbnail_url":"",
         "text_excerpt":"art","tags":["art","night"],"note_count":7,"media_refs":list(media)}],1,True)
