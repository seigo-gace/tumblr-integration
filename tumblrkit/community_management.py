"""Typed community interaction controls using the same durable mutation owner.
The official beta docs do not specify independent reaction/mute readback.
Successful HTTP acknowledgements therefore never authorize a dependent step.
"""
import re
import sqlite3
import unicodedata
from urllib.parse import quote
from tumblrkit.tumblr_read import normalize_blog
from tumblrkit.management_execution import execute

ACTIONS={
    "tumblr_api.community_reaction_add":("コミュニティ投稿にリアクションする",("target","community_post_id","reaction","reaction_kind"),("reaction_kind",)),
    "tumblr_api.community_reaction_remove":("コミュニティ投稿のリアクションを解除する",("target","community_post_id","reaction"),()),
    "tumblr_api.community_mute":("コミュニティをミュートする",("target",),()),
    "tumblr_api.community_unmute":("コミュニティのミュートを解除する",("target",),()),
}

def _community(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}",value):
        raise ValueError("management_community_invalid")
    return value.lower()

def _post(value):
    if type(value) is int:value=str(value)
    if not isinstance(value,str) or not re.fullmatch(r"[1-9][0-9]{0,24}",value):
        raise ValueError("management_post_invalid")
    return value

def _reaction(value):
    if (not isinstance(value,str) or not value or len(value)>100 or value!=value.strip()
            or value in (".","..") or any(ch in value for ch in "/\\%")
            or any(unicodedata.category(ch).startswith("C") and ch!="\u200d" for ch in value)):
        raise ValueError("management_reaction_invalid")
    return value

def prepare(action,payload):
    if action not in ACTIONS or not isinstance(payload,dict):raise ValueError("management_action_invalid")
    name,fields,optional=ACTIONS[action]
    if set(payload)-set(fields) or any(k not in payload for k in fields if k not in optional):
        raise ValueError("management_input_invalid")
    data={"target":_community(payload["target"])}
    if action in ("tumblr_api.community_reaction_add","tumblr_api.community_reaction_remove"):
        data["community_post_id"]=_post(payload["community_post_id"])
        data["reaction"]=_reaction(payload["reaction"])
    if action=="tumblr_api.community_reaction_add":
        kind=payload.get("reaction_kind","grapheme")
        if kind=="slug":
            if not re.fullmatch(r":[A-Za-z0-9_+-]{1,64}:",data["reaction"]):raise ValueError("management_reaction_invalid")
        elif kind=="grapheme":
            if len(data["reaction"])>32 or data["reaction"].isascii():raise ValueError("management_reaction_invalid")
        else:raise ValueError("management_reaction_kind_invalid")
        data["reaction_kind"]=kind
    desc=name+"。対象コミュニティ："+data["target"]+"。"
    if "community_post_id" in data:
        desc+="投稿ID："+data["community_post_id"]+"。リアクション："+data["reaction"]+"。"
    return data,desc

def wire(owner,action,fields):
    community=fields["target"]
    base="/v2/communities/"+quote(community,safe="")
    scope="community:"+community
    if action in ("tumblr_api.community_mute","tumblr_api.community_unmute"):
        return base+"/mute",("PUT" if action.endswith("_mute") else "DELETE"),{},(200,),scope+":mute"
    post=fields["community_post_id"]
    path=base+"/posts/"+post+"/reactions"
    if action=="tumblr_api.community_reaction_add":
        return path,"PUT",{fields["reaction_kind"]:fields["reaction"]},(200,),scope+":reaction:"+post
    if action=="tumblr_api.community_reaction_remove":
        return path+"/"+quote(fields["reaction"],safe=""),"DELETE",{},(200,),scope+":reaction:"+post
    raise ValueError("management_action_invalid")

def perform(adapter,action,payload,drafts,writer,rejected_type):
    try:
        fields,desc=prepare(action,payload)
        if adapter is None or drafts is None:raise ValueError("operation_not_connected")
        owner=normalize_blog(adapter.blog)
        return execute(adapter,owner,action,fields,desc,wire(owner,action,fields),None,drafts,writer,rejected_type)
    except (sqlite3.Error,OSError):
        raise ValueError("management_receipt_unavailable") from None
