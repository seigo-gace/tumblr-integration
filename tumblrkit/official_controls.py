"""Owner-confirmed filter settings, with fixed API routes and readback.

The access token is obtained through the existing write-consent boundary.
No user-provided HTTP method, host, authorization or arbitrary JSON.
"""
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote,urlencode
from urllib.request import Request,build_opener,HTTPRedirectHandler
from tumblrkit.tumblr_read import API,MAX_REPLY,OfficialTransport
from tumblrkit.official_operations import _owner_identity,_response

CONTROLS={
    "tumblr_api.filter_tag_add":("Tumblrのタグフィルターを追加する","filtered_tags",True),
    "tumblr_api.filter_tag_remove":("Tumblrのタグフィルターを解除する","filtered_tags",False),
    "tumblr_api.filter_content_add":("Tumblrの内容フィルターを追加する","filtered_content",True),
    "tumblr_api.filter_content_remove":("Tumblrの内容フィルターを解除する","filtered_content",False),
}
FIELDS={key:("target",) for key in CONTROLS}


def target_value(payload):
    if not isinstance(payload,dict) or set(payload)!={"target"}:
        raise ValueError("filter_input_invalid")
    value=payload["target"]
    if not isinstance(value,str) or not value.strip() or len(value)>250 or re.search(r"[\x00-\x1f\x7f]",value) or value in (".",".."):
        raise ValueError("filter_input_invalid")
    return value.strip()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError("filter_write_uncertain")


class FilterWriter:
    def change(self,key,value,add,bearer,budget):
        if key not in ("filtered_tags","filtered_content"):
            raise ValueError("filter_key_invalid")
        path="/v2/user/"+key
        data=None
        if add:
            data=json.dumps({key:[value]},ensure_ascii=False).encode("utf-8")
        elif key=="filtered_tags":
            path+="/"+quote(value,safe="")
        else:
            path+="?"+urlencode({key:value})
        request=Request(API+path,data=data,method="POST" if add else "DELETE",
            headers={"Authorization":"Bearer "+bearer,"Content-Type":"application/json",
            "Accept":"application/json","User-Agent":"TGtumbler-Operation-Assistant/1.0"})
        try:
            with build_opener(NoRedirect()).open(request,timeout=15) as response:
                status=response.status
                raw=response.read(MAX_REPLY+1)
        except HTTPError as exc:
            if exc.code==429:
                budget.pause_after_limit()
                raise ValueError("tumblr_rate_limited") from None
            if exc.code in (400,401,403,404,409):
                raise ValueError("filter_provider_refused") from None
            raise ValueError("filter_write_uncertain") from None
        except (URLError,OSError,TimeoutError):
            raise ValueError("filter_write_uncertain") from None
        try:
            result=json.loads(raw)
        except (ValueError,UnicodeError):
            raise ValueError("filter_write_uncertain") from None
        if len(raw)>MAX_REPLY or status!=(201 if add else 200) or not isinstance(result,dict) or not isinstance(result.get("meta"),dict) or result["meta"].get("status")!=status:
            raise ValueError("filter_write_uncertain")


def perform(adapter,action,payload):
    if action not in CONTROLS:raise ValueError("filter_action_invalid")
    name,key,add=CONTROLS[action]
    value=target_value(payload)
    publisher=getattr(adapter,"publisher",None)
    token_provider=getattr(publisher,"token_provider",None)
    if not callable(token_provider):raise ValueError("tumblr_write_not_connected")
    reader=adapter.transport
    budget=reader.budget
    # Identity + change + readback, atomically reserved by shared budget.
    budget.reserve(3)
    bearer=token_provider()
    _owner_identity(adapter,bearer)
    writer=getattr(adapter,"filter_writer",None) or FilterWriter()
    writer.change(key,value,add,bearer,budget)
    data=_response(adapter,"/v2/user/"+key,bearer)
    values=data.get(key) if isinstance(data,dict) else None
    if not isinstance(values,list) or any(not isinstance(v,str) for v in values):
        raise ValueError("filter_write_uncertain")
    contains=any(v.casefold()==value.casefold() for v in values)
    if contains!=add:raise ValueError("filter_readback_mismatch")
    return {"verified":True,"external":True,"summary":name+"："+value+"。公式APIの状態を照合しました。",
        "view":{"kind":"records","status":"connected","title":name,"columns":["name"],"rows":[{"name":v} for v in values],"total":len(values)}}
