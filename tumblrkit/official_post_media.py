"""Bind immutable owner-local media references to official multipart fields.

No file bytes or provider upload keys are accepted from model output.
The existing attachment and saved-media owners resolve all bytes locally.
"""
import copy
import re
import uuid
from urllib.parse import urlsplit

REF_KEYS={"attachment_id","media_job_id"}

def reference(obj):
    if not isinstance(obj,dict):return None
    keys=REF_KEYS&set(obj)
    if not keys:return None
    if len(keys)!=1:raise ValueError("official_post_media_ref_invalid")
    key=next(iter(keys));ident=obj[key]
    if not isinstance(ident,str) or not re.fullmatch(r"[0-9a-f]{32}",ident):
        raise ValueError("official_post_media_ref_invalid")
    return key,ident

def has_uploads(body):
    if "upload_refs" in body:return True
    for block in body.get("content",[]):
        if not isinstance(block,dict):continue
        media=block.get("media")
        if any(reference(obj) for obj in (media if isinstance(media,list) else [media])):return True
    return False

def read_ref(publisher,ref):
    from tumblrkit.attachments import MAX_CHAT_MEDIA_BYTES,MAX_CHAT_IMAGE_BYTES,sniff_type
    from tumblrkit.media_save import MAX_OUTPUT_BYTES,MAX_IMAGE_BYTES
    from tumblrkit.publisher_runtime import MIME_EXT
    key,ident=ref
    if key=="attachment_id":
        if publisher.attachments is None:raise ValueError("tumblr_publish_media_not_connected")
        item=publisher.attachments.get(ident)
        if not item:raise ValueError("tumblr_publish_media_missing")
        mime,data=item["media_type"],item["data"]
        limit=MAX_CHAT_IMAGE_BYTES if mime.startswith("image/") else MAX_CHAT_MEDIA_BYTES
        if not isinstance(data,bytes) or not 0<len(data)<=limit or sniff_type(data,item["name"])!=mime:
            raise ValueError("tumblr_publish_media_invalid")
    else:
        if publisher.media is None:raise ValueError("tumblr_publish_media_not_connected")
        path=publisher.media.file(ident)
        mime=next((k for k,v in MIME_EXT.items() if v==path.suffix),None)
        size=path.stat().st_size
        if mime is None or not 0<size<=MAX_OUTPUT_BYTES or (mime.startswith("image/") and size>MAX_IMAGE_BYTES):
            raise ValueError("tumblr_publish_media_invalid")
        with path.open("rb") as stream:data=stream.read(size+1)
        if len(data)!=size:raise ValueError("tumblr_publish_media_invalid")
    if mime not in MIME_EXT:raise ValueError("tumblr_publish_media_invalid")
    return mime,data

def bind_uploads(publisher,body,legacy):
    from tumblrkit.media_save import MAX_OUTPUT_BYTES
    body=copy.deepcopy(body);files=[];total=0
    def bind(obj,kind):
        nonlocal total
        ref=reference(obj)
        if not ref:return obj
        mime,data=read_ref(publisher,ref)
        if not mime.startswith(kind+"/") or ("type" in obj and obj["type"]!=mime):
            raise ValueError("tumblr_publish_media_invalid")
        total+=len(data)
        if total>MAX_OUTPUT_BYTES:raise ValueError("tumblr_publish_media_invalid")
        if legacy and kind in ("image","audio") and len(data)>10*1024*1024:
            raise ValueError("tumblr_publish_media_invalid")
        name="media"+str(len(files))
        files.append((name,mime,data))
        return {**{k:v for k,v in obj.items() if k not in REF_KEYS},"identifier":name,"type":mime}
    if legacy:
        kind={"photo":"image","audio":"audio","video":"video"}[body["type"]]
        for ref in body.pop("upload_refs"):bind(ref,kind)
    else:
        for block in body.get("content",[]):
            media=block.get("media")
            if isinstance(media,list):block["media"]=[bind(obj,block["type"]) for obj in media]
            elif isinstance(media,dict):
                block["media"]=bind(media,block["type"])
                if reference(media):block.setdefault("provider","tumblr")
    return body,files

def verify_uploaded_content(expected,actual,subset):
    if not isinstance(actual,list) or len(actual)!=len(expected):return False
    def check(obj,observed,kind):
        if not reference(obj):return subset(obj,observed)
        if not isinstance(observed,dict) or not isinstance(observed.get("url"),str):return False
        try:
            u=urlsplit(observed["url"])
            if u.scheme!="https" or not u.hostname or u.username or u.password:return False
        except ValueError:return False
        mime=observed.get("type")
        return isinstance(mime,str) and mime.startswith(kind+"/")
    for want,got in zip(expected,actual):
        if not isinstance(got,dict):return False
        media=want.get("media")
        refs=media if isinstance(media,list) else [media]
        if not any(reference(x) for x in refs):
            if not subset(want,got):return False
            continue
        if not subset({k:v for k,v in want.items() if k!="media"},got):return False
        observed=got.get("media")
        if isinstance(media,list):
            if not isinstance(observed,list) or len(observed)<len(media):return False
            if not all(check(x,y,want["type"]) for x,y in zip(media,observed)):return False
        elif not check(media,observed,want["type"]):return False
    return True

def legacy_multipart(body,files):
    # Tumblr's official PyTumblr client uses data[N] for photo arrays
    # and data for one binary file. Encode only fixed fields and local bytes.
    from tumblrkit.publisher_runtime import MIME_EXT
    boundary="Tumblr"+uuid.uuid4().hex
    parts=[]
    for key,value in body.items():
        if not re.fullmatch(r"[a-z_]+",key):raise ValueError("management_wire_invalid")
        value=str(value).lower() if type(value) is bool else str(value)
        parts.extend([("--"+boundary+'\r\nContent-Disposition: form-data; name="'+key+'"\r\n\r\n').encode("ascii"),value.encode("utf-8"),b"\r\n"])
    for i,(_,mime,data) in enumerate(files):
        field="data["+str(i)+"]" if len(files)>1 else "data"
        parts.extend([("--"+boundary+'\r\nContent-Disposition: form-data; name="'+field+'"; filename="media'+str(i)+MIME_EXT[mime]+'"\r\nContent-Type: '+mime+'\r\n\r\n').encode("ascii"),data,b"\r\n"])
    parts.append(("--"+boundary+"--\r\n").encode("ascii"))
    return b"".join(parts),"multipart/form-data; boundary="+boundary

class BoundWriter:
    def __init__(self,writer,legacy=False):
        self.writer=writer;self.legacy=legacy;self.files=[]
    def send(self,path,method,body,status,bearer,budget):
        if self.legacy:return self.writer.send_legacy(path,method,body,self.files,status,bearer,budget)
        if self.files:return self.writer.send_npf_media(path,method,body,self.files,status,bearer,budget)
        return self.writer.send(path,method,body,status,bearer,budget)
