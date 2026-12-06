"""Typed owner-confirmed blog management routes.

Provider acknowledgement is distinct from independent state readback.
Unknown writes are recorded before sending and must never be replayed.
"""
import re
import sqlite3
import time
from urllib.parse import quote

from tumblrkit.tumblr_read import normalize_blog
from tumblrkit.official_operations import _response
from tumblrkit.management_execution import execute

ACTIONS={
    "tumblr_api.block_add":("指定ブログをブロックする",("target",),()),
    "tumblr_api.block_anonymous":("匿名投稿者をブロックする",("target",),()),
    "tumblr_api.block_bulk":("指定ブログをまとめてブロックする",("target",),()),
    "tumblr_api.block_remove":("指定ブログのブロックを解除する",("target",),()),
    "tumblr_api.block_anonymous_clear":("匿名ブロックをすべて解除する",(),()),
    "tumblr_api.queue_reorder":("Tumblr予約投稿の順番を変更する",("target","insert_after"),("insert_after",)),
    "tumblr_api.queue_shuffle":("Tumblr予約投稿の順番をシャッフルする",(),()),
    "tumblr_api.post_mute":("指定投稿の通知をミュートする",("target","mute_seconds"),("mute_seconds",)),
    "tumblr_api.post_unmute":("指定投稿の通知ミュートを解除する",("target",),()),
}


def _post(value,zero=False):
    if type(value) is int:value=str(value)
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{1,25}",value):
        raise ValueError("management_post_invalid")
    if value.startswith("0") and (not zero or value!="0"):
        raise ValueError("management_post_invalid")
    return value


def prepare(action,payload):
    if action not in ACTIONS or not isinstance(payload,dict):
        raise ValueError("management_action_invalid")
    name,fields,optional=ACTIONS[action]
    if set(payload)-set(fields) or any(k not in payload for k in fields if k not in optional):
        raise ValueError("management_input_invalid")
    key=action.removeprefix("tumblr_api.")
    data={}
    if key in ("block_add","block_remove"):
        data["target"]=normalize_blog(payload["target"])
    elif key=="block_bulk":
        raw=payload["target"]
        if not isinstance(raw,str) or len(raw)>2000:
            raise ValueError("management_input_invalid")
        targets=[normalize_blog(x.strip()) for x in raw.split(",")]
        if not targets or len(set(targets))!=len(targets):
            raise ValueError("management_duplicate_target")
        data["target"]=",".join(targets)
    elif key in ("block_anonymous","queue_reorder","post_mute","post_unmute"):
        data["target"]=_post(payload["target"])
    if key=="queue_reorder":
        data["insert_after"]=_post(payload.get("insert_after","0"),zero=True)
        if data["target"]==data["insert_after"]:raise ValueError("management_same_post")
    if key=="post_mute":
        seconds=payload.get("mute_seconds","0")
        if type(seconds) is int:seconds=str(seconds)
        if not isinstance(seconds,str) or not re.fullmatch(r"0|[1-9][0-9]{0,9}",seconds) or int(seconds)>2147483647:
            raise ValueError("management_mute_duration_invalid")
        data["mute_seconds"]=seconds
    desc=name+"。対象は認証済みの自ブログ。"
    if "target" in data:desc+="指定対象: "+data["target"]+"。"
    if key=="queue_reorder":desc+="移動先: "+("先頭" if data["insert_after"]=="0" else data["insert_after"]+" の直後")+"。"
    if key=="post_mute":desc+="期間: "+("解除まで" if data["mute_seconds"]=="0" else data["mute_seconds"]+"秒")+"。"
    if key=="block_bulk":desc+="サブスクリプション強制解除は行いません。"
    return data,desc


def wire(owner,action,fields):
    base="/v2/blog/"+quote(owner+".tumblr.com",safe="")
    key=action.removeprefix("tumblr_api.")
    target=fields.get("target")
    if key=="block_add":return base+"/blocks","POST",{"blocked_tumblelog":target},(201,),"blocks"
    if key=="block_anonymous":return base+"/blocks","POST",{"post_id":target},(201,),"blocks"
    if key=="block_bulk":return base+"/blocks/bulk","POST",{"blocked_tumblelogs":target,"force":False},(200,),"blocks"
    if key=="block_remove":return base+"/blocks","DELETE",{"blocked_tumblelog":target},(200,),"blocks"
    if key=="block_anonymous_clear":return base+"/blocks","DELETE",{"anonymous_only":True},(200,),"blocks"
    if key=="queue_reorder":return base+"/posts/queue/reorder","POST",{"post_id":target,"insert_after":fields["insert_after"]},(200,201),"queue"
    if key=="queue_shuffle":return base+"/posts/queue/shuffle","POST",{},(200,201),"queue"
    if key=="post_mute":return base+"/posts/"+target+"/mute","POST",{"mute_length_seconds":int(fields["mute_seconds"])},(200,),"mute:"+target
    if key=="post_unmute":return base+"/posts/"+target+"/mute","DELETE",{},(200,),"mute:"+target
    raise ValueError("management_action_invalid")


def _observe(adapter,owner,action,fields,bearer,started=None):
    base="/v2/blog/"+quote(owner+".tumblr.com",safe="")
    key=action.removeprefix("tumblr_api.")
    if key in ("block_add","block_remove","block_bulk"):
        data=_response(adapter,base+"/blocks?offset=0&limit=20",bearer)
        values=data.get("blocked_tumblelogs") if isinstance(data,dict) else None
        if not isinstance(values,list) or len(values)>20 or any(not isinstance(x,dict) or not isinstance(x.get("name"),str) for x in values):
            raise ValueError("management_readback_invalid")
        names={normalize_blog(x["name"]) for x in values}
        targets=set(fields["target"].split(","))
        if key!="block_remove" and targets<=names:return True
        if key=="block_remove" and targets & names:return False
        links=data.get("_links")
        if len(values)>=20 or not isinstance(links,dict) or ("next" in links and links["next"] is not None):
            return None
        return key=="block_remove"
    if key in ("post_mute","post_unmute"):
        # The documented blog posts endpoint exposes muted and mute_end_timestamp.
        # The separate single-post NPF endpoint does not promise these fields.
        data=_response(adapter,base+"/posts?id="+fields["target"]+"&npf=true",bearer)
        values=data.get("posts") if isinstance(data,dict) else None
        info=data.get("blog") if isinstance(data,dict) else None
        if (not isinstance(info,dict) or normalize_blog(info.get("name"))!=owner
                or not isinstance(values,list) or len(values)!=1 or not isinstance(values[0],dict)):
            raise ValueError("management_readback_invalid")
        item=values[0]
        if _post(item.get("id_string",item.get("id")))!=fields["target"]:
            raise ValueError("management_readback_invalid")
        if type(item.get("muted")) is not bool:return None
        if key=="post_unmute":return item["muted"] is False
        if not item["muted"]:return False
        expiry=item.get("mute_end_timestamp")
        if type(expiry) is not int:return None
        duration=int(fields["mute_seconds"])
        if duration==0:return expiry==0
        # Timed effects must still be active, and their end must agree with
        # the original send window (including bounded clock/network skew).
        # Unknown legacy send time, expired state and mismatches are not proof.
        if type(started) is not int:return None
        return expiry>int(time.time()) and started+duration-5<=expiry<=started+duration+15
    if key=="queue_reorder":
        data=_response(adapter,base+"/posts/queue?offset=0&limit=20",bearer)
        values=data.get("posts") if isinstance(data,dict) else None
        if not isinstance(values,list):raise ValueError("management_readback_invalid")
        ids=[_post(x.get("id_string",x.get("id"))) if isinstance(x,dict) else None for x in values]
        if any(x is None for x in ids) or len(set(ids))!=len(ids):raise ValueError("management_readback_invalid")
        target=fields["target"]; after=fields["insert_after"]
        if after=="0":return bool(ids and ids[0]==target)
        if after in ids and ids.index(after)+1<len(ids):
            return ids[ids.index(after)+1]==target
        return None
    return None


def _perform(adapter,action,payload,drafts,writer,rejected_type):
    fields,desc=prepare(action,payload)
    if adapter is None or drafts is None:raise ValueError("operation_not_connected")
    owner=normalize_blog(adapter.blog)
    path,method,body,status,scope=wire(owner,action,fields)
    if action in ("tumblr_api.block_add","tumblr_api.block_bulk") and owner in fields["target"].split(","):
        raise ValueError("management_self_block")
    timed_observer=action in ("tumblr_api.post_mute","tumblr_api.post_unmute")
    observer=_observe if timed_observer or action in ("tumblr_api.block_add","tumblr_api.block_remove","tumblr_api.block_bulk","tumblr_api.queue_reorder") else None
    return execute(adapter,owner,action,fields,desc,(path,method,body,status,scope),observer,drafts,writer,rejected_type,observe_started=timed_observer)


def perform(adapter,action,payload,drafts,writer,rejected_type):
    try:return _perform(adapter,action,payload,drafts,writer,rejected_type)
    except (sqlite3.Error,OSError):
        raise ValueError("management_receipt_unavailable") from None
