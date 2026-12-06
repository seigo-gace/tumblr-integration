"""Explicit owner-confirmed community operations (Tumblr beta API).

Known acknowledgements and independently observed state are distinguished.
No raw URLs, arbitrary provider bodies, bulk invitations, or silent role edits.
"""
import json
import re
from urllib.parse import quote,urlsplit

from tumblrkit.tumblr_read import normalize_blog
from tumblrkit.official_operations import _response
from tumblrkit.blog_management import _post

ACTIONS={
    "tumblr_api.community_edit":("コミュニティの設定を変更する",("target","setting","setting_value"),()),
    "tumblr_api.community_join":("コミュニティに参加する",("target","invite_hash"),("invite_hash",)),
    "tumblr_api.community_leave":("コミュニティから退出する",("target","reason","note"),("note",)),
    "tumblr_api.community_remove_member":("コミュニティのメンバーを除名する",("target","member_blog","reason","note","ban_user"),("note","ban_user")),
    "tumblr_api.community_role":("コミュニティのメンバー権限を変更する",("target","member_blog","role"),()),
    "tumblr_api.community_invite":("コミュニティに指定ブログを招待する",("target","member_blog","invite_message"),("invite_message",)),
    "tumblr_api.community_cancel_invite":("コミュニティの招待を取り消す",("target","member_blog","do_not_invite"),("do_not_invite",)),
    "tumblr_api.community_regenerate_invite":("コミュニティの招待リンクを再生成する",("target",),()),
    "tumblr_api.community_reaction_add":("コミュニティ投稿にリアクションを付ける",("target","post_id","reaction","reaction_mode"),("reaction_mode",)),
    "tumblr_api.community_reaction_remove":("コミュニティ投稿のリアクションを解除する",("target","post_id","reaction"),()),
    "tumblr_api.community_mute":("コミュニティをミュートする",("target",),()),
    "tumblr_api.community_unmute":("コミュニティのミュートを解除する",("target",),()),
}

REASONS=("community_guidelines","off_topic","spam","inappropriate_behavior","tumblr_guidelines","other")


def _text(value,limit,empty=False):
    if not isinstance(value,str) or len(value)>limit or (not empty and not value.strip()) or re.search(r"[\x00-\x08\x0b-\x1f\x7f]",value):
        raise ValueError("community_input_invalid")
    return value


def _handle(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}",value):
        raise ValueError("community_handle_invalid")
    return value


def _enum(value,values):
    if not isinstance(value,str) or value not in values:raise ValueError("community_input_invalid")
    return value


def _boolean(value):
    if type(value) is bool:return "true" if value else "false"
    return _enum(value,("true","false"))


def _setting(name,value):
    if name=="handle":return _handle(value)
    if name=="privacy":return _enum(value,("public","private"))
    if name=="invite_links_enabled":return _boolean(value)
    if name=="join_type":return _enum(value,("free","invite"))
    if name in ("title","description","about"):return _text(value,2000,empty=name!="title")
    if name in ("tags","guidelines"):
        try:values=json.loads(value) if isinstance(value,str) else None
        except ValueError:raise ValueError("community_array_invalid") from None
        if not isinstance(values,list) or any(not isinstance(x,str) for x in values):raise ValueError("community_array_invalid")
        for x in values:_text(x,1000)
        result=json.dumps(values,ensure_ascii=False,separators=(",",":"))
        if len(result)>2000:raise ValueError("community_array_invalid")
        return result
    raise ValueError("community_setting_invalid")


def prepare(action,payload):
    if action not in ACTIONS or not isinstance(payload,dict):raise ValueError("community_action_invalid")
    name,fields,optional=ACTIONS[action]
    if set(payload)-set(fields) or any(k not in payload for k in fields if k not in optional):
        raise ValueError("community_input_invalid")
    key=action.removeprefix("tumblr_api.community_")
    data={"target":_handle(payload["target"])}
    if "member_blog" in fields:data["member_blog"]=normalize_blog(payload["member_blog"])
    if key=="edit":
        data["setting"]=_text(payload["setting"],40)
        data["setting_value"]=_setting(data["setting"],payload["setting_value"])
    if key=="join" and "invite_hash" in payload:
        value=_text(payload["invite_hash"],250)
        if not re.fullmatch(r"[A-Za-z0-9_-]+",value):raise ValueError("community_invite_code_invalid")
        data["invite_hash"]=value
    if key in ("leave","remove_member"):
        data["reason"]=_enum(payload["reason"],REASONS)
        if "note" in payload:data["note"]=_text(payload["note"],1000)
        if data["reason"]=="other" and "note" not in data:raise ValueError("community_reason_note_required")
        if key=="remove_member":data["ban_user"]=_boolean(payload.get("ban_user","false"))
    if key=="role":data["role"]=_enum(payload["role"],("member","moderator","admin"))
    if key=="invite" and "invite_message" in payload:data["invite_message"]=_text(payload["invite_message"],100,empty=True)
    if key=="cancel_invite":data["do_not_invite"]=_boolean(payload.get("do_not_invite","false"))
    if key in ("reaction_add","reaction_remove"):
        data["post_id"]=_post(payload["post_id"])
        value=_text(payload["reaction"],128)
        if value.strip() in (".",".."):raise ValueError("community_reaction_invalid")
        data["reaction"]=value
        if key=="reaction_add":
            mode=_enum(payload.get("reaction_mode","grapheme"),("slug","grapheme"))
            if mode=="slug" and not re.fullmatch(r":[A-Za-z0-9_+-]{1,64}:",value):raise ValueError("community_reaction_invalid")
            data["reaction_mode"]=mode
    desc=name+"。コミュニティ: "+data["target"]+"。"
    for k,v in data.items():
        if k not in ("target","invite_hash"):desc+=k+": "+v+"。"
    if "invite_hash" in data:desc+="指定された招待コードを使用します。"
    if key=="edit" and data["setting"]=="handle":desc+="以前のURLが無効になります。"
    if key=="regenerate_invite":desc+="以前の招待リンクが無効になります。"
    if key=="remove_member" and data["ban_user"]=="true":desc+="再参加を永久に禁止します。"
    if key=="mute":desc+="未読件数の表示を隠す操作です。"
    return data,desc


def wire(owner,action,fields):
    key=action.removeprefix("tumblr_api.community_")
    target=fields["target"]
    path="/v2/communities/"+quote(target,safe="")
    scope="community:"+target.casefold()
    method="PUT";body={}
    if key=="edit":
        name=fields["setting"];value=fields["setting_value"]
        if name=="privacy":value=0 if value=="public" else 1
        elif name=="invite_links_enabled":value=value=="true"
        elif name in ("tags","guidelines"):value=json.loads(value)
        body={name:value}
    elif key=="join":
        path+="/members"
        if "invite_hash" in fields:body["invite_hash"]=fields["invite_hash"]
    elif key in ("leave","remove_member","role"):
        member=owner if key=="leave" else fields["member_blog"]
        path+="/members/"+quote(member+".tumblr.com",safe="")
        if key=="role":body={"role":fields["role"]}
        else:
            method="DELETE";body={"reason":fields["reason"],"ban_user":fields.get("ban_user")=="true"}
            if "note" in fields:body["note"]=fields["note"]
            # The member removal endpoint documents a DELETE request body.
            body=json.dumps(body,ensure_ascii=False).encode("utf-8")
    elif key=="invite":
        path+="/invitations";body={"recipient_blog":fields["member_blog"]}
        if "invite_message" in fields:body["message"]=fields["invite_message"]
    elif key=="cancel_invite":
        path+="/invitations/"+quote(fields["member_blog"]+".tumblr.com",safe="")
        method="DELETE";body={"do_not_invite":fields["do_not_invite"]}
        if fields["do_not_invite"]=="true" and fields["member_blog"]!=owner:
            raise ValueError("community_decline_owner_required")
    elif key=="regenerate_invite":
        path+="/invite_hash";method="POST"
    elif key in ("reaction_add","reaction_remove"):
        path+="/posts/"+fields["post_id"]+"/reactions"
        if key=="reaction_add":body={fields["reaction_mode"]:fields["reaction"]}
        else:
            method="DELETE";path+="/"+quote(fields["reaction"],safe="")
    elif key in ("mute","unmute"):
        path+="/mute";method="PUT" if key=="mute" else "DELETE"
    else:raise ValueError("community_action_invalid")
    return path,method,body,(200,),scope


def observes(action,fields):
    return action=="tumblr_api.community_join" or action=="tumblr_api.community_edit" and fields["setting"]!="handle"


def observe(adapter,owner,action,fields,bearer):
    path="/v2/communities/"+quote(fields["target"],safe="")
    data=_response(adapter,path+("?context=edit" if action.endswith("_edit") else ""),bearer)
    if not isinstance(data,dict) or data.get("name")!=fields["target"]:
        raise ValueError("community_readback_invalid")
    if action=="tumblr_api.community_join":
        if type(data.get("is_member")) is not bool:raise ValueError("community_readback_invalid")
        return data["is_member"]
    name=fields["setting"];expected=fields["setting_value"]
    if name=="privacy":actual=data.get("visibility")
    elif name=="invite_links_enabled":
        settings=data.get("settings")
        actual=settings.get(name) if isinstance(settings,dict) else None
        expected=expected=="true"
    elif name in ("tags","guidelines"):actual=data.get(name);expected=json.loads(expected)
    else:actual=data.get(name)
    return type(actual) is type(expected) and actual==expected


def acknowledge(action,fields,response):
    # These documented success responses have additional required evidence.
    if action=="tumblr_api.community_regenerate_invite":
        data=response.get("response") if isinstance(response,dict) else None
        link=data.get("invite_link") if isinstance(data,dict) else None
        if not isinstance(link,str) or len(link)>500:
            raise ValueError("community_invite_link_unverified")
        try:u=urlsplit(link)
        except ValueError:raise ValueError("community_invite_link_unverified") from None
        if u.scheme!="https" or u.netloc!="www.tumblr.com" or not re.fullmatch(r"/join/[A-Za-z0-9_-]+",u.path) or u.query or u.fragment:
            raise ValueError("community_invite_link_unverified")
        return {"kind":"records","status":"connected","title":"更新した招待リンク","columns":["url"],"rows":[{"url":link}],"total":1}
    if action=="tumblr_api.community_edit" and fields["setting"]=="handle":
        data=response.get("response") if isinstance(response,dict) else None
        if not isinstance(data,dict) or data.get("name")!=fields["setting_value"]:
            raise ValueError("community_handle_unverified")
    return None
