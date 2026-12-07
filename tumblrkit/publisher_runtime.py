"""Owner-confirmed, at-most-once Tumblr NPF publication.

No background worker, automatic retries, extra databases, or provider calls in
tests/deploy. A locally saved immutable draft ID is required. The exact owner
blog and official API hostname are fixed in the existing OAuth config.
"""
import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler

from tumblrkit.drafts import DraftStore
from tumblrkit.tumblr_read import API, OfficialTransport, normalize_blog

MIME_EXT={"image/jpeg":".jpg","image/png":".png","image/gif":".gif",
          "image/webp":".webp","video/mp4":".mp4","audio/mpeg":".mp3"}
POST_ID = re.compile(r"[0-9]{1,25}\Z")
PUBLISH_SCHEMA = """
CREATE TABLE IF NOT EXISTS tumblr_publish_receipts(
 draft_id TEXT PRIMARY KEY,
 digest TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('reserved','sent','verified')),
 post_id TEXT,
 media_signature TEXT,
 updated_at INTEGER NOT NULL
);
"""


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError("tumblr_publish_redirect_refused")


class PostTransport:
    """One bounded official NPF POST; never follow a Bearer-bearing redirect."""
    def post_json(self, path, bearer, body, budget):
        if not re.fullmatch(r"/v2/blog/[a-z0-9-]+\.tumblr\.com/posts", path):
            raise ValueError("tumblr_publish_path_invalid")
        return self._post(path,bearer,json.dumps(body,ensure_ascii=False).encode("utf-8"),
                          "application/json",budget)

    def post_media(self,path,bearer,body,files,budget):
        data,content_type=self._multipart(body,files)
        return self._post(path,bearer,data,content_type,budget)

    def mutate_media(self,path,bearer,body,files,budget):
        data,content_type=self._multipart(body,files)
        return self._mutate("PUT",path,bearer,data,content_type,budget)

    @staticmethod
    def _multipart(body,files):
        boundary="Tumblr"+uuid.uuid4().hex
        parts=[("--"+boundary+'\r\nContent-Disposition: form-data; name="json"\r\n'
                "Content-Type: application/json\r\n\r\n").encode("ascii"),
               json.dumps(body,ensure_ascii=False).encode("utf-8"),b"\r\n"]
        for name,mime,data in files:
            if not re.fullmatch(r"media[0-9]+",name) or mime not in MIME_EXT:
                raise ValueError("tumblr_publish_media_invalid")
            parts.extend([("--"+boundary+'\r\nContent-Disposition: form-data; name="'+name+
                           '"; filename="'+name+MIME_EXT[mime]+'"\r\nContent-Type: '+mime+
                           "\r\n\r\n").encode("ascii"),data,b"\r\n"])
        parts.append(("--"+boundary+"--\r\n").encode("ascii"))
        return b"".join(parts),"multipart/form-data; boundary="+boundary

    def _post(self,path,bearer,data,content_type,budget):
        if not re.fullmatch(r"/v2/blog/[a-z0-9-]+\.tumblr\.com/posts",path):
            raise ValueError("tumblr_publish_path_invalid")
        request=Request(API+path,data=data,
            headers={"Authorization":"Bearer "+bearer,
                     "User-Agent":"TGtumbler-Operation-Assistant/1.0",
                     "Content-Type":content_type,
                     "Accept":"application/json"},method="POST")
        try:
            with build_opener(RejectRedirects()).open(request,timeout=15) as response:
                status=response.status
                raw=response.read(1024*1024+1)
        except HTTPError as exc:
            if exc.code==429:
                budget.pause_after_limit()
                raise ValueError("tumblr_rate_limited") from None
            if exc.code==401:raise ValueError("tumblr_auth_expired") from None
            if exc.code==403:raise ValueError("tumblr_permission_denied") from None
            if exc.code==400:raise ValueError("tumblr_publish_rejected") from None
            # HTTP 5xx can be uncertain after a remote state transition.
            raise ValueError("tumblr_publish_uncertain") from None
        except (URLError,OSError,TimeoutError):
            raise ValueError("tumblr_publish_uncertain") from None
        if status!=201 or len(raw)>1024*1024:
            raise ValueError("tumblr_publish_uncertain")
        try:
            payload=json.loads(raw.decode("utf-8"))
        except (UnicodeError,ValueError):
            raise ValueError("tumblr_publish_uncertain") from None
        return payload


    def mutate_json(self, method, path, bearer, body, budget):
        """Official, single-attempt owner post edit/delete. No redirects/retry."""
        return self._mutate(method,path,bearer,json.dumps(body,ensure_ascii=False).encode("utf-8"),
                            "application/json",budget)

    def _mutate(self,method,path,bearer,data,content_type,budget):
        edit=bool(method=="PUT" and re.fullmatch(
            r"/v2/blog/[a-z0-9-]+\.tumblr\.com/posts/[0-9]{1,25}",path))
        delete=bool(method=="POST" and re.fullmatch(
            r"/v2/blog/[a-z0-9-]+\.tumblr\.com/post/delete",path))
        if not edit and not delete:
            raise ValueError("tumblr_mutation_path_invalid")
        request=Request(API+path,data=data,
            headers={"Authorization":"Bearer "+bearer,
                     "User-Agent":"TGtumbler-Operation-Assistant/1.0",
                     "Content-Type":content_type,
                     "Accept":"application/json"},method=method)
        try:
            with build_opener(RejectRedirects()).open(request,timeout=15) as response:
                status=response.status
                raw=response.read(1024*1024+1)
        except HTTPError as exc:
            if exc.code==429:
                budget.pause_after_limit()
                raise ValueError("tumblr_rate_limited") from None
            if exc.code==401:raise ValueError("tumblr_auth_expired") from None
            if exc.code==403:raise ValueError("tumblr_permission_denied") from None
            if exc.code in (400,404,422):
                raise ValueError("tumblr_mutation_rejected") from None
            raise ValueError("tumblr_mutation_uncertain") from None
        except (URLError,OSError,TimeoutError):
            raise ValueError("tumblr_mutation_uncertain") from None
        if status!=200 or len(raw)>1024*1024:
            raise ValueError("tumblr_mutation_uncertain")
        try:
            payload=json.loads(raw.decode("utf-8"))
        except (ValueError,UnicodeError):
            raise ValueError("tumblr_mutation_uncertain") from None
        if (not isinstance(payload,dict) or not isinstance(payload.get("meta"),dict)
                or payload["meta"].get("status")!=200):
            raise ValueError("tumblr_mutation_uncertain")
        return payload


class PublisherAdapter:
    def __init__(self, owner_blog, draft_store, token_provider,
                 read_transport=None, write_transport=None, budget=None, attachments=None, media=None):
        self.blog=normalize_blog(owner_blog)
        self.drafts=draft_store
        self.token_provider=token_provider
        if budget is None:
            raise ValueError("tumblr_shared_api_budget_required")
        self.budget=budget
        self.reader=read_transport or OfficialTransport(self.budget)
        self.writer=write_transport or PostTransport()
        self.attachments=attachments
        self.media=media
        from tumblrkit.post_lifecycle import PublishedPostLifecycle
        self.lifecycle=PublishedPostLifecycle(self)

    @staticmethod
    def ensure_schema(db):
        db.execute(PUBLISH_SCHEMA)
        if "media_signature" not in {row[1] for row in db.execute("PRAGMA table_info(tumblr_publish_receipts)")}:
            try:
                db.execute("ALTER TABLE tumblr_publish_receipts ADD COLUMN media_signature TEXT")
                db.commit()
            except sqlite3.OperationalError:
                if "media_signature" not in {row[1] for row in db.execute("PRAGMA table_info(tumblr_publish_receipts)")}:
                    raise

    def _claim(self, draft_id, digest):
        with closing(self.drafts._connect()) as db:
            self.ensure_schema(db)
            db.execute("BEGIN IMMEDIATE")
            try:
                # Atomically bind the approval to the actual draft bytes
                # before reserving the receipt. DraftStore.update uses the
                # same BEGIN IMMEDIATE lock, so edits cannot sneak in between
                # final verification and external posting.
                original=db.execute("SELECT text,meta FROM operation_drafts WHERE id=?",
                                    (draft_id,)).fetchone()
                if not original or DraftStore.publication_digest(*original)!=digest:
                    raise ValueError("tumblr_publish_draft_changed")
                from tumblrkit.campaign_publication import validate_original_publication,validate_result_publication
                validate_original_publication(db,draft_id,original[0],original[1],self.blog)
                validate_result_publication(db,draft_id,original[0],original[1],self.blog)
                row=db.execute("SELECT digest,state,post_id FROM tumblr_publish_receipts "
                               "WHERE draft_id=?",(draft_id,)).fetchone()
                if not row:
                    db.execute("INSERT INTO tumblr_publish_receipts "
                               "(draft_id,digest,state,updated_at) VALUES(?,?,'reserved',?)",
                               (draft_id,digest,int(time.time())))
                    state,post_id="reserved_new",None
                else:
                    if row[0]!=digest:
                        raise ValueError("tumblr_publish_draft_changed")
                    state,post_id=row[1],row[2]
                db.commit()
                return state,post_id,original[0]
            except Exception:
                db.rollback()
                raise

    def _set_state(self,draft_id,state,post_id=None,signature=None):
        with closing(self.drafts._connect()) as db:
            self.ensure_schema(db)
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT post_id,state FROM tumblr_publish_receipts "
                           "WHERE draft_id=?",(draft_id,)).fetchone()
            if not row:
                db.rollback()
                raise ValueError("tumblr_publish_receipt_missing")
            if row[0] and post_id and row[0]!=post_id:
                db.rollback()
                raise ValueError("tumblr_publish_post_mismatch")
            db.execute("UPDATE tumblr_publish_receipts SET state=?,post_id=?,updated_at=?,"
                       "media_signature=COALESCE(?,media_signature) WHERE draft_id=?",
                       (state,post_id or row[0],int(time.time()),
                        json.dumps(signature,ensure_ascii=False,sort_keys=True) if signature is not None else None,draft_id))
            if state=="verified":
                from tumblrkit.campaign_publication import bind_original_post
                bind_original_post(db,draft_id,post_id or row[0],self.blog)
            db.commit()

    def _media_parts(self,draft):
        from tumblrkit.media_save import MAX_OUTPUT_BYTES, MAX_IMAGE_BYTES
        from tumblrkit.attachments import MAX_CHAT_IMAGE_BYTES, MAX_CHAT_MEDIA_BYTES
        refs=draft["attachment_ids"]+draft["media_job_ids"]
        if len(refs)>5 or len(set(refs))!=len(refs):
            raise ValueError("tumblr_publish_media_invalid")
        files=[]
        blocks=[]
        total=0
        for i,ident in enumerate(refs):
            if not re.fullmatch(r"[0-9a-f]{32}",ident):
                raise ValueError("tumblr_publish_media_invalid")
            if i<len(draft["attachment_ids"]):
                if self.attachments is None:
                    raise ValueError("tumblr_publish_media_not_connected")
                item=self.attachments.get(ident)
                if not item or item.get("media_type") not in MIME_EXT:
                    raise ValueError("tumblr_publish_media_missing")
                mime,data=item["media_type"],item["data"]
                limit=MAX_CHAT_IMAGE_BYTES if mime.startswith("image/") else MAX_CHAT_MEDIA_BYTES
                if len(data)>limit:
                    raise ValueError("tumblr_publish_media_invalid")
            else:
                if self.media is None:
                    raise ValueError("tumblr_publish_media_not_connected")
                path=self.media.file(ident)
                mime=next((k for k,v in MIME_EXT.items() if v==path.suffix),None)
                size=path.stat().st_size
                if mime is None or not 0<size<=MAX_OUTPUT_BYTES or total+size>MAX_OUTPUT_BYTES:
                    raise ValueError("tumblr_publish_media_invalid")
                if mime.startswith("image/") and size>MAX_IMAGE_BYTES:
                    raise ValueError("tumblr_publish_media_invalid")
                with path.open("rb") as stream:
                    data=stream.read(size+1)
                if len(data)!=size:
                    raise ValueError("tumblr_publish_media_invalid")
            total+=len(data)
            if mime not in MIME_EXT or not data or total>MAX_OUTPUT_BYTES:
                raise ValueError("tumblr_publish_media_invalid")
            name="media"+str(i)
            kind=mime.split("/",1)[0]
            if kind=="video" and any(block["type"]=="video" for block in blocks):
                raise ValueError("tumblr_publish_media_invalid")
            media={"type":mime,"identifier":name}
            block={"type":kind,"media":[media] if kind=="image" else media}
            if kind in ("video","audio"):
                block["provider"]="tumblr"
            blocks.append(block)
            files.append((name,mime,data))
        return blocks,files

    @staticmethod
    def media_signature(post):
        blocks=post.get("content")
        tags=post.get("tags",[])
        if (not isinstance(blocks,list) or not isinstance(tags,list)
                or not all(isinstance(t,str) for t in tags)):
            raise ValueError("tumblr_publish_readback_unverified")
        assets=[]
        for block in blocks[1:]:
            if not isinstance(block,dict) or block.get("type") not in ("image","video","audio"):
                raise ValueError("tumblr_publish_readback_unverified")
            media=block.get("media")
            entries=media if isinstance(media,list) else [media]
            if (not entries or not all(isinstance(item,dict)
                    and isinstance(item.get("url"),str) and item["url"].startswith("https://")
                    for item in entries)):
                raise ValueError("tumblr_publish_readback_unverified")
            assets.append([block["type"],entries[0]["url"]])
        return {"assets":assets,"tags":sorted(set(tags))}

    def _readback(self,post_id,text,bearer,tags=(),kinds=(),formatting=()):
        if not isinstance(post_id,str) or not POST_ID.fullmatch(post_id):
            raise ValueError("tumblr_publish_post_id_invalid")
        raw=self.reader.get(
            "/v2/blog/"+self.blog+".tumblr.com/posts/"+post_id+"?post_format=npf",
            bearer)
        if (not isinstance(raw,dict) or not isinstance(raw.get("meta"),dict)
                or raw["meta"].get("status")!=200
                or not isinstance(raw.get("response"),dict)):
            raise ValueError("tumblr_publish_readback_unverified")
        post=raw["response"]
        ident=str(post.get("id_string") or post.get("id") or "")
        blocks=post.get("content")
        owner=post.get("blog_name")
        if not owner and isinstance(post.get("blog"),dict):
            owner=post["blog"].get("name")
        if (ident!=post_id or owner!=self.blog
                or post.get("state")!="published"
                or not isinstance(blocks,list)
                or not blocks or not isinstance(blocks[0],dict)
                or blocks[0].get("type")!="text" or blocks[0].get("text")!=text):
            raise ValueError("tumblr_publish_readback_unverified")
        # NPF permits a provider security redirect. Accept only the exact
        # known destination or its href.li wrapper; never follow a remote URL.
        if formatting:
            from urllib.parse import urlsplit,unquote
            actual=blocks[0].get("formatting",[])
            if not isinstance(actual,list):raise ValueError("tumblr_publish_readback_unverified")
            def matches(item,expected):
                if not isinstance(item,dict) or any(item.get(k)!=expected[k] for k in ("type","start","end")):return False
                url=item.get("url")
                if url==expected["url"]:return True
                if not isinstance(url,str):return False
                parts=urlsplit(url)
                return parts.scheme=="https" and parts.netloc=="href.li" and parts.path=="/" and not parts.fragment and unquote(parts.query)==expected["url"]
            if not all(any(matches(item,expected) for item in actual) for expected in formatting):
                raise ValueError("tumblr_publish_readback_unverified")
        signature=self.media_signature(post)
        if (signature["tags"]!=sorted(set(tags)) or
                [asset[0] for asset in signature["assets"]]!=list(kinds)):
            raise ValueError("tumblr_publish_readback_unverified")
        return {
            "verified":True, "provider_post_id":post_id, "media_signature":signature,
            "rows":[{"title":text[:100], "status":"published",
                     "date":str(post.get("date") or "")[:50],
                     "url":"https://"+self.blog+".tumblr.com/post/"+post_id}],
        }

    def reconcile_published_draft(self, draft_id):
        """Owner-initiated readback ONLY; never repeats an uncertain POST.

        A reserved receipt without a provider post ID cannot safely be
        resolved by guessing or another publication attempt.
        """
        draft=self.drafts.preview(draft_id)
        digest=draft["publish_digest"]
        with closing(self.drafts._connect()) as db:
            self.ensure_schema(db)
            row=db.execute(
                "SELECT digest,state,post_id FROM tumblr_publish_receipts "
                "WHERE draft_id=?",(draft_id,)).fetchone()
        if not row or row[0]!=digest:
            raise ValueError("tumblr_publish_reconcile_missing")
        _,state,post_id=row
        if state not in ("sent","verified") or not post_id:
            raise ValueError("tumblr_publish_reconcile_required")
        # Exactly one read request through the already adopted provider
        # budget and owner-scoped token; no write or retry.
        self.budget.reserve(1)
        bearer=self.token_provider()
        blocks,_=self._media_parts(draft)
        from tumblrkit.campaign_publication import result_announcement_formatting
        formatting=result_announcement_formatting(draft["text"],self.drafts.meta_of(draft_id))
        result=self._readback(post_id,draft["text"],bearer,draft["tags"],[b["type"] for b in blocks],formatting)
        self._set_state(draft_id,"verified",post_id,result["media_signature"])
        return result

    def perform(self,action,target,payload):
        if action!="tumblr.publish_draft":
            raise ValueError("tumblr_publish_action_invalid")
        if payload is None:
            payload={}
        if not isinstance(payload,dict) or set(payload)-{"expected_digest"}:
            raise ValueError("tumblr_publish_payload_unsupported")
        approved_digest=payload.get("expected_digest")
        if approved_digest is not None and (not isinstance(approved_digest,str)
                or not re.fullmatch(r"[0-9a-f]{64}",approved_digest)):
            raise ValueError("tumblr_publish_payload_unsupported")
        draft=self.drafts.preview(target)
        meta=self.drafts.meta_of(target)
        if meta.get("destination")=="telegram":
            raise ValueError("tumblr_publish_wrong_destination")
        content=draft["text"]
        if not content or len(content)>2000:
            raise ValueError("tumblr_publish_text_invalid")
        digest=draft["publish_digest"]
        if approved_digest is not None and approved_digest!=digest:
            raise ValueError("tumblr_publish_draft_changed")
        if any("," in tag or "\n" in tag or "\r" in tag for tag in draft["tags"]):
            raise ValueError("tumblr_publish_tags_invalid")
        from tumblrkit.campaign_publication import result_announcement_formatting
        formatting=result_announcement_formatting(content,meta)
        blocks,files=self._media_parts(draft)
        if files and not callable(getattr(self.writer,"post_media",None)):
            raise ValueError("tumblr_publish_media_not_connected")
        # Reserve for both official calls up front, even if a later response
        # fails. The safe durable state is committed before any POST attempt.
        with closing(self.drafts._connect()) as db:
            self.ensure_schema(db)
            existing=db.execute("SELECT state FROM tumblr_publish_receipts "
                                "WHERE draft_id=?",(target,)).fetchone()
        self.budget.reserve(1 if existing else 2)
        bearer=self.token_provider()
        state,post_id,content=self._claim(target,digest)
        if state=="reserved":
            raise ValueError("tumblr_publish_reconcile_required")
        if state=="reserved_new":
            text_block={"type":"text","text":content}
            if formatting:text_block["formatting"]=formatting
            body={"state":"published","content":[text_block]+blocks,"send_to_twitter":False}
            if draft["tags"]:
                body["tags"]=",".join(draft["tags"])
            try:
                path="/v2/blog/"+self.blog+".tumblr.com/posts"
                response=(self.writer.post_media(path,bearer,body,files,self.budget)
                          if files else self.writer.post_json(path,bearer,body,self.budget))
            except ValueError as exc:
                # Explicit HTTP 4xx rejection means no post was created.
                if str(exc) in ("tumblr_rate_limited","tumblr_auth_expired",
                                "tumblr_permission_denied","tumblr_publish_rejected"):
                    with closing(self.drafts._connect()) as db:
                        db.execute("DELETE FROM tumblr_publish_receipts "
                                   "WHERE draft_id=? AND state='reserved'",(target,))
                        db.commit()
                raise
            post=response.get("response") if isinstance(response,dict) else None
            raw_id=post.get("id") if isinstance(post,dict) else None
            post_id=str(raw_id) if isinstance(raw_id,(str,int)) and not isinstance(raw_id,bool) else None
            if (not isinstance(response,dict)
                    or not isinstance(response.get("meta"),dict)
                    or response["meta"].get("status")!=201
                    or not isinstance(post_id,str) or not POST_ID.fullmatch(post_id)):
                raise ValueError("tumblr_publish_uncertain")
            self._set_state(target,"sent",post_id)
        outcome=self._readback(post_id,content,bearer,draft["tags"],[b["type"] for b in blocks],formatting)
        self._set_state(target,"verified",post_id,outcome["media_signature"])
        return outcome
