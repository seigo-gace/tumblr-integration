"""Owner-scoped, resumable, non-mutating Tumblr Discovery.

One explicit source/page per action: following, followers, tag or related posts.
Uses only published official GET endpoints. No scheduler, follow/like/reblog,
bulk crawl, scraping, speculative pagination, or automatic retry.
"""
import re
from urllib.parse import urlencode, urlsplit

from tumblrkit.tumblr_read import normalize_blog, media_thumbnail, discovery_media_refs, OfficialTransport
from tumblrkit.discovery_store import DiscoveryStore

SOURCE_LIMIT=10
TAG_PAGE_LIMIT=20
TAG_INVALID=re.compile(r"[\x00-\x1f\x7f/?#&=<>]")

class DiscoveryEngine:
    def __init__(self, owner_blog, token_file, transport, token_provider=None):
        from pathlib import Path
        self.blog=normalize_blog(owner_blog)
        self.token_file=Path(token_file).expanduser()
        self.transport=transport
        self.token_provider=token_provider
        self.store=DiscoveryStore(self.token_file.parent/"discovery.sqlite3")

    @staticmethod
    def source_spec(target):
        if not isinstance(target,str):
            raise ValueError("discovery_target_invalid")
        target=target.strip()
        if target in ("following","フォロー先"):
            return "following","following"
        if target in ("followers","フォロワー"):
            return "followers","followers"
        if target.startswith(("tag:","related:","blog:")):
            mode,term=target.split(":",1)
        else:
            mode,term="tag",target
        term=term.strip()
        if mode=="blog":
            return mode,normalize_blog(term)
        if not term or len(term)>64 or TAG_INVALID.search(term):
            raise ValueError("discovery_tag_invalid")
        return mode,term

    @staticmethod
    def _post(item,blocked):
        if not isinstance(item,dict):
            return None
        blog_value=item.get("blog_name")
        raw_id=item.get("id_string") or item.get("id")
        raw_url=item.get("post_url")
        if not isinstance(blog_value,str):
            return None
        post_id=str(raw_id)
        if not post_id.isascii() or not post_id.isdecimal() or len(post_id)>25:
            return None
        try:
            blog=normalize_blog(blog_value)
        except (TypeError,ValueError):
            return None
        # The official Tumblr response may advertise a custom-domain
        # permalink or omit it. Candidate identity comes from the verified
        # Tumblr blog + post ID, not a third-party link hostname. Preserve the
        # item with a canonical first-party permalink instead of dropping it.
        canonical="https://"+blog+".tumblr.com/post/"+post_id
        if not isinstance(raw_url,str) or len(raw_url)>500:
            raw_url=canonical
        try:
            parsed=urlsplit(raw_url)
            if (parsed.scheme!="https" or parsed.username or parsed.password
                    or not parsed.netloc or parsed.hostname not in
                    (blog+".tumblr.com","www.tumblr.com","tumblr.com")):
                raw_url=canonical
        except (TypeError,ValueError):
            raw_url=canonical
        if blog in blocked:
            return None
        thumbnail,media_type=media_thumbnail(item)
        media_refs=discovery_media_refs(item)
        # NPF Tumblr posts frequently report type="text" even when the
        # content blocks include playable video. Preserve the actual media
        # nature so Media Save's post-level fallback can be reached.
        blocks=item.get("content")
        has_video=isinstance(blocks,list) and any(
            isinstance(block,dict) and block.get("type")=="video" for block in blocks)
        if has_video or item.get("type")=="video":
            media_type="video"
        if not thumbnail:
            previews=discovery_media_refs({"thumbnail_url":item.get("thumbnail_url")})
            if previews:
                thumbnail=previews[0]["url"]
            else:
                thumbnail=next((ref["url"] for ref in media_refs if ref["type"]=="image"),"")
        tags=item.get("tags")
        if not isinstance(tags,list):
            tags=[]
        # Do not silently omit the 31st tag: Related recommendations
        # must be based on the full bounded official response.
        tags=[t for t in tags if isinstance(t,str)]
        text=item.get("summary") or item.get("title") or ""
        if not isinstance(text,str):
            text=""
        body=item.get("body")
        if not isinstance(body,str):
            body=""
        notes=item.get("note_count")
        if isinstance(notes,bool) or not isinstance(notes,int) or notes<0:
            notes=0
        return {
            "candidate_id":blog+":"+post_id,
            "blog":blog,"post_id":post_id,"url":raw_url,
            "title":text[:200] or "(タイトルなし)",
            "type":str(media_type or item.get("type") or "")[:40],
            "date":str(item.get("date") or "")[:60],
            "thumbnail_url":thumbnail,
            "text_excerpt":body[:8000] or text[:8000],
            "tags":tags,"note_count":notes,"media_refs":media_refs,
        }

    @staticmethod
    def _blog(item,blocked):
        if not isinstance(item,dict):
            return None
        name=item.get("name")
        if not isinstance(name,str):
            return None
        try:
            blog=normalize_blog(name)
        except ValueError:
            return None
        if blog in blocked:
            return None
        # Do not trust a blog-supplied URL as an HTTP destination.
        return {"name":blog,"url":"https://"+blog+".tumblr.com"}

    def scan(self,target,payload=None):
        if payload not in ({},None):
            raise ValueError("discovery_payload_unsupported")
        if isinstance(target,str) and target.startswith("saved:"):
            # Explicitly page the already-stored source without another
            # provider request, shared quota reservation or cursor mutation.
            parts=target.split(":",2)
            if (len(parts)!=3 or not re.fullmatch(r"(0|[1-9][0-9]{0,8})",parts[1])):
                raise ValueError("discovery_saved_page_invalid")
            offset=int(parts[1])
            if offset%100:
                raise ValueError("discovery_saved_page_invalid")
            raw_source=parts[2]
            if raw_source in ("following:following","followers:followers"):
                mode,term=raw_source.split(":",1)
            elif raw_source.startswith(("tag:","related:","blog:")):
                mode,term=self.source_spec(raw_source)
            else:
                raise ValueError("discovery_saved_page_invalid")
            source=mode+":"+term
            if mode=="blog" and not self.store.is_selected_blog(term):
                raise ValueError("discovery_blog_not_selected")
            return self._result(source,mode,self.store.checkpoint(source),
                                from_cache=True,offset=offset)
        refresh=isinstance(target,str) and target.startswith("refresh:")
        mode,term=self.source_spec(target[8:] if refresh else target)
        source=mode+":"+term
        page_limit=TAG_PAGE_LIMIT if mode in ("tag","related") else SOURCE_LIMIT
        checkpoint=self.store.checkpoint(source)
        if checkpoint["complete"] and not refresh:
            return self._result(source,mode,checkpoint,from_cache=True)
        # The old cursor remains committed on network/permission/rate failure.
        offset=0 if refresh else checkpoint["cursor"]
        if mode=="blog":
            # The owner must have explicitly discovered this blog in a
            # following/followers source, not typed an arbitrary target.
            if not self.store.is_selected_blog(term):
                raise ValueError("discovery_blog_not_selected")
        if mode=="following":
            path="/v2/user/following?"+urlencode({"limit":page_limit,"offset":offset})
        elif mode=="followers":
            path="/v2/blog/"+self.blog+".tumblr.com/followers?"+urlencode({
                "limit":page_limit,"offset":offset})
        elif mode=="blog":
            # Blog posts officially support integer offset. A timestamp-based
            # cursor could drop posts that share the same publication second.
            # Preserve old persisted timestamp checkpoints until an explicit
            # refresh, rather than silently treating seconds as an offset.
            legacy_cursor=(not refresh and self.store.blog_cursor_kind(source)=="timestamp")
            args={"limit":page_limit,"npf":"true"}
            if legacy_cursor:
                args["before"]=offset
            else:
                args["offset"]=offset
            path="/v2/blog/"+term+".tumblr.com/posts?"+urlencode(args)
        else:
            args={"tag":term,"limit":page_limit,"filter":"text"}
            if offset>0: args["before"]=offset
            path="/v2/tagged?"+urlencode(args)
        # Shared provider-call budget is reserved before every read, even on error.
        if isinstance(self.transport,OfficialTransport):
            self.transport.budget.reserve(1)
        from tumblrkit.tumblr_read import token_from_file
        bearer=self.token_provider() if self.token_provider else token_from_file(self.token_file)
        result=self.transport.get(path,bearer)
        if (not isinstance(result,dict)
                or not isinstance(result.get("meta"),dict)
                or result["meta"].get("status")!=200):
            raise ValueError("discovery_response_unverified")
        payload=result.get("response")
        if mode in ("following","followers"):
            if not isinstance(payload,dict):
                raise ValueError("discovery_response_unverified")
            key="blogs" if mode=="following" else "users"
            count_key="total_blogs" if mode=="following" else "total_users"
            records=payload.get(key)
            count=payload.get(count_key)
            if not isinstance(records,list) or len(records)>page_limit:
                raise ValueError("discovery_response_unverified")
            if not isinstance(count,int) or isinstance(count,bool) or count<0:
                raise ValueError("discovery_response_unverified")
            # A provider page reporting no entries while its verified total
            # still indicates unseen entries is not evidence of completion.
            # Preserve the checkpoint so a later explicit action can retry.
            if not records and offset<count:
                raise ValueError("discovery_page_incomplete")
            blocked=self.store.excluded_blogs()
            unique={}
            for item in records[:page_limit]:
                row=self._blog(item,blocked)
                if row is None:
                    # An explicit local exclusion may discard a valid blog.
                    # Malformed provider records may not silently consume a
                    # cursor position and lose a still-unseen followed blog.
                    if not isinstance(item,dict) or not isinstance(item.get("name"),str):
                        raise ValueError("discovery_page_blog_unverified")
                    try:
                        candidate_name=normalize_blog(item["name"])
                    except (TypeError,ValueError):
                        raise ValueError("discovery_page_blog_unverified") from None
                    if candidate_name not in blocked:
                        raise ValueError("discovery_page_blog_unverified")
                    continue
                unique[row["name"]]=row
            next_cursor=offset+len(records[:page_limit])
            complete=next_cursor>=count or not records
            self.store.save_page(source,list(unique.values()),[],next_cursor,
                                 complete=complete,watermark=str(count))
        else:
            if mode=="blog":
                if not isinstance(payload,dict):
                    raise ValueError("discovery_response_unverified")
                blog_info=payload.get("blog")
                if not isinstance(blog_info,dict) or normalize_blog(blog_info.get("name",""))!=term:
                    raise ValueError("discovery_blog_identity_unverified")
                payload=payload.get("posts")
            if not isinstance(payload,list) or len(payload)>page_limit:
                raise ValueError("discovery_response_unverified")
            blocked=self.store.excluded_blogs()
            unique={}
            for item in payload[:page_limit]:
                post=self._post(item,blocked)
                if post is None:
                    if not isinstance(item,dict):
                        raise ValueError("discovery_page_post_unverified")
                    try:
                        rejected_blog=normalize_blog(item.get("blog_name"))
                    except (TypeError,ValueError):
                        raise ValueError("discovery_page_post_unverified") from None
                    if rejected_blog not in blocked:
                        # Only an explicit owner blocklist may remove a valid
                        # candidate from this page. Bad API entries never
                        # advance a cursor and silently skip unseen posts.
                        raise ValueError("discovery_page_post_unverified")
                    continue
                if mode=="blog" and post["blog"]!=term:
                    raise ValueError("discovery_blog_post_mismatch")
                unique[post["candidate_id"]]=post
            timestamps=[]
            for item in payload[:page_limit]:
                if not isinstance(item,dict):
                    raise ValueError("discovery_page_timestamp_invalid")
                featured=item.get("featured_timestamp")
                when=featured if isinstance(featured,int) and not isinstance(featured,bool) and featured>0 else item.get("timestamp")
                if not isinstance(when,int) or isinstance(when,bool) or when<=0:
                    if len(payload)>=page_limit and (mode!="blog" or legacy_cursor):
                        raise ValueError("discovery_page_timestamp_invalid")
                    continue
                timestamps.append(when)
            before=min(timestamps) if timestamps else 0
            if mode=="blog" and not legacy_cursor:
                # For /blog/posts, offset is an officially supported cursor and
                # does not skip same-second posts. A verified empty page ends it.
                # Check the response length, not filtered candidate count.
                next_cursor=offset+len(payload)
                complete=len(payload)<page_limit
                self.store.save_page(source,
                                     [{"name":p["blog"],"url":"https://"+p["blog"]+".tumblr.com"}
                                      for p in unique.values()],list(unique.values()),
                                     next_cursor,complete=complete,
                                     watermark=str(max(timestamps)) if timestamps else checkpoint["watermark"],
                                     cursor_kind="offset" if refresh else None)
                return self._result(source,mode,self.store.checkpoint(source))
            if len(payload)>=page_limit:
                # The 'before' cursor is seconds-based and exclusive.
                # A full page with a tied oldest timestamp may have unseen
                # posts in that same second; never claim exhaustive coverage.
                if timestamps.count(before)>1:
                    raise ValueError("discovery_pagination_boundary_ambiguous")
                if offset and before>=offset:
                    raise ValueError("discovery_pagination_not_advancing")
            advance=bool(timestamps and before<offset) if offset else bool(timestamps)
            complete=len(payload)<page_limit
            next_cursor=before if advance else offset
            self.store.save_page(source,
                                 [{"name":p["blog"],"url":"https://"+p["blog"]+".tumblr.com"}
                                  for p in unique.values()],list(unique.values()),
                                 next_cursor,complete=complete,
                                 watermark=str(max(timestamps)) if timestamps else checkpoint["watermark"])
        result=self._result(source,mode,self.store.checkpoint(source))
        if mode in ("tag","related"):
            # Every visible blog on this verified provider page, including
            # previously saved posts. Distinguish observed from newly saved.
            result["page_blogs"]=list(dict.fromkeys(
                p["blog"] for p in unique.values() if p["blog"]!=self.blog))
            result["page_rows"]=[{k:p[k] for k in ("blog","candidate_id","title","type","date","thumbnail_url","url")} for p in unique.values()]
            result["page_count"]=len(payload)
        return result

    def _result(self,source,mode,checkpoint,from_cache=False,offset=0):
        if mode in ("following","followers"):
            stored_total=self.store.count_blogs(source)
            entries=self.store.read_blogs(source,limit=100,offset=offset)
            rows=[{"blog":entry["name"],"title":entry["name"],"type":"blog","date":"",
                   "thumbnail_url":"","url":entry["url"]} for entry in entries]
        else:
            stored_total=self.store.count_candidates(source)
            posts=self.store.read_candidates(source,limit=100,offset=offset)
            rows=[{"blog":p["blog"],"candidate_id":p["candidate_id"],"title":p["title"],"type":p["type"],"date":p["date"],
                   "thumbnail_url":p["thumbnail_url"],"url":p["url"]} for p in posts]
        next_target = mode if mode in ("following","followers") else source
        result={"verified":True,"rows":rows,"total":stored_total,
                "stored_total":stored_total,"stored_offset":offset,
                "stored_next_target":("saved:"+str(offset+100)+":"+source)
                                      if offset+100<stored_total else None,
                "stored_prev_target":("saved:"+str(offset-100)+":"+source)
                                      if offset>=100 else None,
                "source":source,"cursor":checkpoint["cursor"],
                "next_target":next_target,
                "complete":checkpoint["complete"],"from_cache":from_cache}
        if not from_cache:
            delta=self.store.last_delta(source)
            if delta is not None:
                result["fresh_blogs"]=list(dict.fromkeys(
                    row["blog"] for row in delta["rows"] if row.get("blog")))
                result["new_count"]=delta["new_count"]
        if mode=="related":
            # Related discovery is not a second /tagged alias. Rank only
            # distinct co-occurring tags actually found in saved official
            # posts. No inferred identities or automatic followup requests.
            counts=self.store.tag_frequencies(source)
            measured=((tag,count) for tag,count in counts.items()
                      if len(tag)<=64 and not TAG_INVALID.search(tag)
                      and tag.casefold()!=source[8:].casefold())
            result["related_tags"]=[
                {"tag":tag,"count":count,"target":"tag:"+tag}
                for tag,count in sorted(measured,key=lambda item:(-item[1],item[0]))
            ]
            result["related_basis"]="observed_cooccurring_tags"
        return result

    def recheck_candidate(self,candidate_id,include_content=False,explicit=False):
        """Explicit one-post inspection only; never periodic availability probing.

        404 from the official exact-id endpoint may mean deleted or non-public.
        Network failures and 403 are not deletion evidence.
        """
        try:
            record=self.store.candidate(candidate_id)
        except ValueError as exc:
            if (not explicit or str(exc)!="discovery_candidate_not_found"
                    or not isinstance(candidate_id,str)
                    or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}",candidate_id)):
                raise
            blog,post_id=candidate_id.split(":")
            record={"blog":blog,"post_id":post_id,"title":candidate_id}
        blog=normalize_blog(record["blog"])
        post_id=record["post_id"]
        if not post_id.isascii() or not post_id.isdecimal():
            raise ValueError("discovery_candidate_id_invalid")
        if isinstance(self.transport,OfficialTransport):
            self.transport.budget.reserve(1)
        from tumblrkit.tumblr_read import token_from_file
        bearer=self.token_provider() if self.token_provider else token_from_file(self.token_file)
        path="/v2/blog/"+blog+".tumblr.com/posts?"+urlencode({
            "id":post_id,"npf":"true","limit":1})
        try:
            result=self.transport.get(path,bearer)
        except ValueError as exc:
            if str(exc)=="tumblr_post_unavailable":
                self.store.mark_unavailable(candidate_id)
                return {"verified":True,"candidate_id":candidate_id,"state":"unavailable"}
            raise
        if (not isinstance(result,dict) or not isinstance(result.get("meta"),dict)
                or result["meta"].get("status")!=200):
            raise ValueError("discovery_candidate_check_unverified")
        response=result.get("response")
        posts=response.get("posts") if isinstance(response,dict) else None
        if not isinstance(posts,list):
            raise ValueError("discovery_candidate_check_unverified")
        # A 200 with no matching post can be incomplete, stale, or unrelated.
        # Only the verified exact-ID 404 branch above permits marking it
        # unavailable; never turn an ambiguous success into a deletion.
        matched=None
        for item in posts:
            if not isinstance(item,dict):
                raise ValueError("discovery_candidate_check_unverified")
            if str(item.get("id_string") or item.get("id"))!=post_id:
                continue
            if normalize_blog(item.get("blog_name"))!=blog:
                raise ValueError("discovery_candidate_check_unverified")
            matched=item
        if matched is None:
            raise ValueError("discovery_candidate_check_unverified")
        if matched.get("state") in ("private","draft","queued"):
            self.store.mark_unavailable(candidate_id)
            return {"verified":True,"candidate_id":candidate_id,"state":"unavailable"}
        # Direct read is read-only; it does not manufacture a discovery
        # receipt or make an unsaved post eligible for automatic engagement.
        result={"verified":True,"candidate_id":candidate_id,"state":"visible"}
        if include_content:
            # Use the actual exact-ID response, never the discovery summary.
            blocks=matched.get("content")
            if isinstance(blocks,list):
                texts=[b["text"] for b in blocks if isinstance(b,dict)
                       and b.get("type")=="text" and isinstance(b.get("text"),str)]
                result["body"]="\n".join(texts)
                result["body_format"]="npf_text"
            elif isinstance(matched.get("body"),str):
                from html.parser import HTMLParser
                class PlainText(HTMLParser):
                    def __init__(self):
                        super().__init__(convert_charrefs=True)
                        self.parts=[]
                    def handle_data(self,data):
                        self.parts.append(data)
                    def handle_starttag(self,tag,attrs):
                        if tag in ("p","br","div","li","blockquote"):
                            self.parts.append("\n")
                parser=PlainText()
                parser.feed(matched["body"])
                parser.close()
                result["body"]="".join(parser.parts).strip()
                result["body_format"]="legacy_text"
            else:
                result["body"]=None
                result["body_format"]="unavailable"
            result["media_refs"]=discovery_media_refs(matched)
            result["title"]=matched.get("title") if isinstance(matched.get("title"),str) else record["title"]
        return result
