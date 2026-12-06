"""Bounded public avatar retrieval. No OAuth credentials are sent.

Official API documents an unsigned PNG response and may redirect to an image.
Only Tumblr's fixed CDN hosts are permitted; raw image bytes are not sent to AI.
"""
import re
import struct
from urllib.error import HTTPError,URLError
from urllib.parse import urlsplit,quote
from urllib.request import Request,build_opener,HTTPRedirectHandler
from tumblrkit.tumblr_read import API,normalize_blog,MAX_REPLY

SIZES=frozenset((16,24,30,40,48,64,96,128,512))
PNG=b"\x89PNG\r\n\x1a\n"


def size_value(value):
    if isinstance(value,str) and re.fullmatch(r"[0-9]{1,3}",value):
        value=int(value)
    if type(value) is not int or value not in SIZES:
        raise ValueError("tumblr_avatar_size_invalid")
    return value


def safe_image_url(value,allow_api=False):
    try:
        u=urlsplit(value)
        host=u.hostname or ""
        return (u.scheme=="https" and not u.username and not u.password and u.port is None
                and (host=="media.tumblr.com" or host.endswith(".media.tumblr.com")
                     or host in ("assets.tumblr.com","static.tumblr.com")
                     or allow_api and host=="api.tumblr.com"))
    except (TypeError,ValueError):
        return False


class AvatarRedirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not safe_image_url(newurl):
            raise ValueError("tumblr_avatar_redirect_refused")
        return super().redirect_request(req,fp,code,msg,headers,newurl)


class AvatarTransport:
    def get(self,blog,size):
        blog=normalize_blog(blog)
        size=size_value(size)
        url=API+"/v2/blog/"+quote(blog+".tumblr.com",safe="")+"/avatar/"+str(size)
        req=Request(url,headers={"Accept":"image/png","User-Agent":"TGtumbler-Operation-Assistant/1.0"},method="GET")
        try:
            with build_opener(AvatarRedirect()).open(req,timeout=12) as response:
                if response.status!=200:raise ValueError("tumblr_avatar_unavailable")
                final=response.geturl()
                data=response.read(MAX_REPLY+1)
                content_type=response.headers.get_content_type()
        except HTTPError as exc:
            if exc.code==429:raise ValueError("tumblr_rate_limited") from None
            raise ValueError("tumblr_avatar_unavailable") from None
        except (URLError,OSError,TimeoutError):
            raise ValueError("tumblr_avatar_unavailable") from None
        if (not safe_image_url(final,allow_api=True) or content_type!="image/png"
                or not 33<=len(data)<=MAX_REPLY or data[:8]!=PNG or data[12:16]!=b"IHDR"):
            raise ValueError("tumblr_avatar_response_invalid")
        width,height=struct.unpack(">II",data[16:24])
        if width!=size or height!=size:
            raise ValueError("tumblr_avatar_size_unverified")
        return final


def perform(adapter,payload):
    if not isinstance(payload,dict) or set(payload)-{"target","size"} or "target" not in payload:
        raise ValueError("tumblr_avatar_input_invalid")
    target=normalize_blog(payload["target"])
    size=size_value(payload.get("size",64))
    if adapter is None:raise ValueError("operation_not_connected")
    budget=getattr(adapter.transport,"budget",None)
    if not callable(getattr(budget,"reserve",None)):
        raise ValueError("tumblr_budget_unavailable")
    budget.reserve(1)
    transport=getattr(adapter,"avatar_transport",None) or AvatarTransport()
    try:
        final=transport.get(target,size)
    except ValueError as exc:
        if str(exc)=="tumblr_rate_limited":
            budget.pause_after_limit()
        raise
    if not safe_image_url(final,allow_api=True):
        raise ValueError("tumblr_avatar_response_invalid")
    row={"name":target,"value":str(size)+"×"+str(size),"url":final}
    if (urlsplit(final).hostname or "").endswith(".media.tumblr.com"):
        row["thumbnail_url"]=final
    return {"verified":True,"external":True,"summary":"公開アバター画像の取得を確認しました。",
            "view":{"kind":"records","status":"connected","title":"ブログのアバター",
                    "columns":["name","value","thumbnail_url","url"],"rows":[row],"total":1}}
