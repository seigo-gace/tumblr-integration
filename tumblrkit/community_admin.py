"""Community administration contracts for official beta methods.
The same owner-confirmed durable writer is used for all mutations.
No invitation hash is placed in AI prompts or durable plan fields.
"""
import json
import re
import sqlite3
from urllib.parse import quote,urlsplit
from tumblrkit.tumblr_read import normalize_blog
from tumblrkit.official_operations import _response
from tumblrkit.community_management import _community,_target,community_resolver
from tumblrkit.management_execution import execute

ACTIONS={
    "tumblr_api.community_settings":("コミュニティの設定を変更する",("target","community_setting","community_value"),()),
    "tumblr_api.community_join":("コミュニティに参加する",("target",),()),
    "tumblr_api.community_leave":("コミュニティから退出する",("target",),()),
    "tumblr_api.community_member_remove":("コミュニティのメンバーを除外する",("target","member_blog","removal_reason","removal_note","ban_user"),("removal_note","ban_user")),
    "tumblr_api.community_member_role":("コミュニティのメンバー役割を変更する",("target","member_blog","member_role"),()),
    "tumblr_api.community_invite":("コミュニティにメンバーを招待する",("target","member_blog","invite_message"),("invite_message",)),
    "tumblr_api.community_invite_cancel":("コミュニティの招待を取り消す",("target","member_blog"),()),
    "tumblr_api.community_invite_decline":("コミュニティへの招待を辞退する",("target","do_not_invite"),("do_not_invite",)),
    "tumblr_api.community_invite_regenerate":("コミュニティの招待リンクを再発行する",("target",),()),
}
SETTINGS=frozenset(("title","description","handle","privacy","tags","about","guidelines","invite_links_enabled","join_type"))
REASONS=frozenset(("community_guidelines","off_topic","spam","inappropriate_behavior","tumblr_guidelines","other"))
ROLES=frozenset(("member","moderator","admin"))

def _text(value,limit,empty=False):
    if (not isinstance(value,str) or len(value)>limit or (not empty and not value.strip())
            or any(ord(ch)<32 and ch not in "\n\t" or ord(ch)==127 for ch in value)):
        raise ValueError("management_text_invalid")
    return value

def _bool(value):
    if type(value) is bool:return "true" if value else "false"
    if isinstance(value,str) and value.lower() in ("true","false"):return value.lower()
    raise ValueError("management_boolean_invalid")

def _setting_value(setting,value):
    if setting=="handle":return _community(value)
    if setting=="privacy":
        if type(value) is int:value=str(value)
        if not isinstance(value,str) or value not in ("public","private","0","1"):
            raise ValueError("management_privacy_invalid")
        return "0" if value in ("public","0") else "1"
    if setting=="invite_links_enabled":return _bool(value)
    if setting=="join_type":
        if not isinstance(value,str) or value not in ("free","invite"):raise ValueError("management_join_type_invalid")
        return value
    if setting in ("tags","guidelines"):
        try:items=json.loads(value) if isinstance(value,str) else value
        except (ValueError,TypeError):raise ValueError("management_array_invalid") from None
        if not isinstance(items,list) or len(items)>100:raise ValueError("management_array_invalid")
        items=[_text(x,1000 if setting=="guidelines" else 250) for x in items]
        canonical=json.dumps(items,ensure_ascii=False,separators=(",",":"))
        return _text(canonical,2000)
    return _text(value,2000,empty=setting!="title")

def _typed(setting,value):
    if setting=="privacy":return int(value)
    if setting=="invite_links_enabled":return value=="true"
    if setting in ("tags","guidelines"):return json.loads(value)
    return value

def prepare(action,payload):
    if action not in ACTIONS or not isinstance(payload,dict):raise ValueError("management_action_invalid")
    name,fields,optional=ACTIONS[action]
    allowed=set(fields)|({"invite_hash"} if action=="tumblr_api.community_join" else set())
    if set(payload)-allowed or any(k not in payload for k in fields if k not in optional):
        raise ValueError("management_input_invalid")
    data={"target":_target(payload["target"])}
    key=action.removeprefix("tumblr_api.community_")
    if "member_blog" in fields:data["member_blog"]=normalize_blog(payload["member_blog"])
    if key=="join" and "invite_hash" in payload:
        secret=payload["invite_hash"]
        if not isinstance(secret,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}",secret):
            raise ValueError("management_invite_hash_invalid")
        data["invite_hash"]=secret
    if key=="settings":
        setting=payload["community_setting"]
        if not isinstance(setting,str) or setting not in SETTINGS:raise ValueError("management_setting_invalid")
        data.update(community_setting=setting,community_value=_setting_value(setting,payload["community_value"]))
    elif key=="member_remove":
        reason=payload["removal_reason"]
        if not isinstance(reason,str) or reason not in REASONS:raise ValueError("management_removal_reason_invalid")
        data["removal_reason"]=reason
        note=payload.get("removal_note","")
        if reason=="other" and not note:raise ValueError("management_removal_note_required")
        if note:data["removal_note"]=_text(note,1000)
        data["ban_user"]=_bool(payload.get("ban_user","false"))
    elif key=="member_role":
        role=payload["member_role"]
        if not isinstance(role,str) or role not in ROLES:raise ValueError("management_role_invalid")
        data["member_role"]=role
    elif key=="invite" and "invite_message" in payload:
        data["invite_message"]=_text(payload["invite_message"],100,empty=True)
    elif key=="invite_decline":
        data["do_not_invite"]=_bool(payload.get("do_not_invite","false"))
    desc=name+"。対象コミュニティ："+data["target"]+"。"
    if "member_blog" in data:desc+="対象ブログ："+data["member_blog"]+"。"
    if key=="settings":
        desc+="設定："+data["community_setting"]+" → "+data["community_value"]+"。"
        if data["community_setting"]=="handle":desc+="旧URLは無効になります。"
        if data["community_setting"]=="privacy":desc+="コミュニティの公開範囲を変更します。"
    if key=="member_remove":
        desc+="理由："+data["removal_reason"]+"。"
        if data.get("removal_note"):desc+="補足："+data["removal_note"]+"。"
        desc+="永久参加禁止："+("行う" if data["ban_user"]=="true" else "行わない")+"。"
    if key=="member_role":desc+="新しい役割："+data["member_role"]+"。"
    if key=="invite" and data.get("invite_message"):desc+="招待文："+data["invite_message"]+"。"
    if key=="invite_decline":desc+="今後の招待拒否："+("行う" if data["do_not_invite"]=="true" else "行わない")+"。"
    if key=="join" and "invite_hash" in data:desc+="招待コードを指定しました（非表示）。"
    if key=="invite_regenerate":desc+="既存の招待リンクは無効になります。"
    return data,desc

def wire(owner,action,fields):
    community=fields["target"];base="/v2/communities/"+quote(community,safe="")
    scope="community:"+community
    key=action.removeprefix("tumblr_api.community_")
    member=fields.get("member_blog",owner)
    member_path=base+"/members/"+quote(member+".tumblr.com",safe="")
    invite_path=base+"/invitations/"+quote(member+".tumblr.com",safe="")
    if key=="settings":
        setting=fields["community_setting"]
        # Renaming may change the caller-visible identifier: a single durable rename
        # scope prevents a retry under the new handle after an unknown write.
        receipt_scope="community:rename" if setting=="handle" else scope+":settings"
        return base,"PUT",{setting:_typed(setting,fields["community_value"])},(200,),receipt_scope
    if key=="join":
        body={"invite_hash":fields["invite_hash"]} if "invite_hash" in fields else {}
        return base+"/members","PUT",body,(200,),scope+":membership"
    if key=="leave":
        return member_path,"DELETE",{"reason":"other","note":"自己退出","ban_user":False},(200,),scope+":membership"
    if key=="member_remove":
        body={"reason":fields["removal_reason"],"ban_user":fields["ban_user"]=="true"}
        if fields.get("removal_note"):body["note"]=fields["removal_note"]
        return member_path,"DELETE",body,(200,),scope+(":membership" if member==owner else ":member:"+member)
    if key=="member_role":return member_path,"PUT",{"role":fields["member_role"]},(200,),scope+":member:"+member
    if key=="invite":
        body={"recipient_blog":member+".tumblr.com"}
        if "invite_message" in fields:body["message"]=fields["invite_message"]
        return base+"/invitations","PUT",body,(200,),scope+":invite:"+member
    if key=="invite_cancel":return invite_path,"DELETE",{},(200,),scope+":invite:"+member
    if key=="invite_decline":return invite_path,"DELETE",{"do_not_invite":fields["do_not_invite"]=="true"},(200,),scope+":invite:"+owner
    if key=="invite_regenerate":return base+"/invite_hash","POST",{},(200,),scope+":invite_link"
    raise ValueError("management_action_invalid")

def _community_info(adapter,base,target,bearer,edit=False):
    data=_response(adapter,base+("?context=edit" if edit else ""),bearer)
    if not isinstance(data,dict) or not isinstance(data.get("name"),str):
        raise ValueError("management_readback_invalid")
    identity=data.get("uuid") if target.startswith("t:") else data["name"].lower()
    if identity!=target:raise ValueError("management_readback_invalid")
    return data

def _observe(adapter,owner,action,fields,bearer):
    key=action.removeprefix("tumblr_api.community_")
    target=fields["target"];base="/v2/communities/"+quote(target,safe="")
    if key=="settings":
        data=_community_info(adapter,base,target,bearer,edit=True)
        setting=fields["community_setting"];expected=_typed(setting,fields["community_value"])
        if setting=="privacy":return data.get("visibility")==("private" if expected==1 else "public")
        if setting=="invite_links_enabled":
            settings=data.get("settings")
            return isinstance(settings,dict) and settings.get(setting) is expected
        return data.get(setting)==expected
    if key in ("join","leave") or key=="member_remove" and fields["member_blog"]==owner:
        data=_community_info(adapter,base,target,bearer)
        return data.get("is_member") is (key=="join")
    if key=="member_role":
        data=_response(adapter,base+"/members?page=1&filter=all",bearer)
        values=data.get("members") if isinstance(data,dict) else None
        if not isinstance(values,list):raise ValueError("management_readback_invalid")
        matches=[x for x in values if isinstance(x,dict) and isinstance(x.get("name"),str) and normalize_blog(x["name"])==fields["member_blog"]]
        if len(matches)!=1:return None
        row=matches[0]
        if type(row.get("is_admin")) is not bool or type(row.get("is_moderator")) is not bool:return None
        actual="admin" if row["is_admin"] else "moderator" if row["is_moderator"] else "member"
        return actual==fields["member_role"]
    if key=="invite":
        data=_response(adapter,base+"/invitations",bearer)
        rows=data.get("invitations") if isinstance(data,dict) else None
        if not isinstance(rows,list) or len(rows)>20:raise ValueError("management_readback_invalid")
        for row in rows:
            recipient=row.get("recipient") if isinstance(row,dict) else None
            if isinstance(recipient,dict) and isinstance(recipient.get("name"),str) and normalize_blog(recipient["name"])==fields["member_blog"]:return True
        return None
    return None

def _invite_result(written):
    data=written.get("response") if isinstance(written,dict) else None
    url=data.get("invite_link") if isinstance(data,dict) else None
    if not isinstance(url,str) or len(url)>300:raise ValueError("management_invite_link_invalid")
    parsed=urlsplit(url)
    if (parsed.scheme!="https" or parsed.netloc not in ("www.tumblr.com","tumblr.com") or parsed.query or parsed.fragment
            or not re.fullmatch(r"/join/[A-Za-z0-9_-]{1,200}",parsed.path)):
        raise ValueError("management_invite_link_invalid")
    # Owner-authenticated result only: do not put the link in the summary,
    # plan checkpoint, receipt digest, or subsequent AI inputs.
    return {"view":{"kind":"records","status":"connected","title":"新しい招待リンク",
                    "columns":["name","value"],"rows":[{"name":"招待リンク","value":url,"url":url}],"total":1}}

def perform(adapter,action,payload,drafts,writer,rejected_type):
    try:
        fields,desc=prepare(action,payload)
        if adapter is None or drafts is None:raise ValueError("operation_not_connected")
        owner=normalize_blog(adapter.blog)
        key=action.removeprefix("tumblr_api.community_")
        if key=="member_remove" and fields["member_blog"]==owner and fields["ban_user"]=="true":
            raise ValueError("management_self_ban_invalid")
        observe=(key in ("join","leave","member_role","invite")
                 or key=="settings" and fields["community_setting"]!="handle"
                 or key=="member_remove" and fields["member_blog"]==owner)
        return execute(adapter,owner,action,fields,desc,wire(owner,action,fields),_observe if observe else None,
                       drafts,writer,rejected_type,_invite_result if key=="invite_regenerate" else None,canonicalizer=community_resolver(wire))
    except (sqlite3.Error,OSError):
        raise ValueError("management_receipt_unavailable") from None
