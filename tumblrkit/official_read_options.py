"""Typed optional query fields for existing official read routes.

Only documented fields, fixed routes, bounded pages and numeric continuation.
Never follow provider URLs or use a post's publish timestamp as a liked timestamp.
"""
import json
from tumblrkit.official_posts import number, boolean, TYPES

LIKES=frozenset(("tumblr_api.blog_likes","tumblr_api.user_likes"))
NOTES="tumblr_api.notes"
OFFSET_LIMIT=LIKES|frozenset(("tumblr_api.queue","tumblr_api.blocks","tumblr_api.blog_following","tumblr_api.dashboard","tumblr_api.blog_followers","tumblr_api.user_following"))
NOTE_MODES=frozenset(("all","likes","conversation","rollup","reblogs_with_tags"))
NOTIFICATION_TYPES=frozenset(("like","reply","follow","mention_in_reply","mention_in_post","reblog_naked","reblog_with_content","ask","answered_ask","new_group_blog_member","post_attribution","post_flagged","post_appeal_accepted","post_appeal_rejected","what_you_missed","conversational_note"))

def array(value,maximum):
    if not isinstance(value,str) or len(value)>2000:raise ValueError("tumblr_api_array_invalid")
    try:items=json.loads(value)
    except (ValueError,TypeError):raise ValueError("tumblr_api_array_invalid") from None
    if not isinstance(items,list) or not 1<=len(items)<=maximum or any(not isinstance(x,str) for x in items) or len(set(items))!=len(items):
        raise ValueError("tumblr_api_array_invalid")
    return items

def apply_options(action,args,params):
    params=dict(params)
    if action in OFFSET_LIMIT:params["limit"]=number(args.get("limit",20),1,20)
    if action in LIKES:
        cursors=set(args)&{"before","after","offset"}
        if len(cursors)>1:raise ValueError("tumblr_api_cursor_conflict")
        if "before" in args or "after" in args:
            params.pop("offset",None)
            key="before" if "before" in args else "after"
            params[key]=number(args[key],1,253402300799)
    if action in ("tumblr_api.queue","tumblr_api.drafts","tumblr_api.submissions") and "post_filter" in args:
        if args["post_filter"] not in ("text","raw"):raise ValueError("tumblr_api_post_filter_invalid")
        params["filter"]=args["post_filter"]
    if action=="tumblr_api.dashboard":
        if "post_type" in args:
            if not isinstance(args["post_type"],str) or args["post_type"] not in TYPES:raise ValueError("tumblr_api_post_type_invalid")
            params["type"]=args["post_type"]
        if "since_id" in args:params["since_id"]=number(args["since_id"],0,10**25-1)
        for key in ("reblog_info","notes_info"):
            if key in args:params[key]=boolean(args[key])
        if "post_format" in args:
            if args["post_format"] not in ("npf","legacy"):raise ValueError("tumblr_api_post_format_invalid")
            params["npf"]="true" if args["post_format"]=="npf" else "false"
    if action=="tumblr_api.post" and "post_format" in args:
        if args["post_format"] not in ("npf","legacy"):raise ValueError("tumblr_api_post_format_invalid")
        params["post_format"]=args["post_format"]
    if action==NOTES:
        mode=args.get("notes_mode","all")
        if not isinstance(mode,str) or mode not in NOTE_MODES:raise ValueError("tumblr_api_notes_mode_invalid")
        params["mode"]=mode
    if action=="tumblr_api.notifications":
        if "rollups" in args:params["rollups"]=boolean(args["rollups"])
        if "notification_types" in args:
            items=array(args["notification_types"],len(NOTIFICATION_TYPES))
            if any(x not in NOTIFICATION_TYPES for x in items):raise ValueError("tumblr_api_notification_type_invalid")
            for i,item in enumerate(items):params["types["+str(i)+"]"]=item
        if "omit_post_ids" in args:
            items=array(args["omit_post_ids"],50)
            for i,item in enumerate(items):params["omit_post_ids["+str(i)+"]"]=number(item,1,10**25-1)
    return params

def next_cursor(data,key,previous,ascending=False,maximum=10**12):
    links=data.get("_links")
    nxt=links.get("next") if isinstance(links,dict) else None
    values=nxt.get("query_params") if isinstance(nxt,dict) else None
    if not isinstance(values,dict) or key not in values:return None
    try:
        cursor=number(values[key],1,maximum)
        if previous is not None:
            prior=number(previous,1,maximum)
            if (cursor<=prior if ascending else cursor>=prior):return None
        return cursor
    except ValueError:return None
