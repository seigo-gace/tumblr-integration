"""Read-only Tumblr post adapter for the existing Assistant bridge.

It uses a separate owner-approved OAuth token file, never the operation-app login
secret. Unconfigured access fails closed. All API destinations are fixed.
"""
import json
import os
import re
import stat
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit, urlencode
from urllib.request import Request, urlopen
from tumblrkit.api_safety import TumblrReadBudget

BLOG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}(?:\.tumblr\.com)?$", re.I)
API = "https://api.tumblr.com"
MAX_REPLY = 1024 * 1024
# The official transport caps each JSON reply by MAX_REPLY. Do not add an
# unrelated arbitrary per-post media-count ceiling: every safe distinct URL
# within the bounded official response must remain selectable.


def normalize_blog(value):
    if not isinstance(value, str):
        raise ValueError("blog_invalid")
    blog = value.strip().lower()
    if not BLOG.fullmatch(blog):
        raise ValueError("blog_invalid")
    return blog.removesuffix(".tumblr.com")


def token_from_file(path_value):
    path = Path(path_value).expanduser()
    if path.is_symlink() or not path.is_file():
        raise ValueError("oauth_token_file_unavailable")
    mode = path.stat().st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ValueError("oauth_token_permissions")
    token = path.read_text(encoding="utf-8").strip()
    if not 12 <= len(token) <= 4096 or any(char.isspace() for char in token):
        raise ValueError("oauth_token_invalid")
    return token


class OfficialTransport:
    def __init__(self, budget):
        self.budget = budget

    def get(self, path, bearer):
        if not path.startswith("/v2/") or "//" in path:
            raise ValueError("api_path_invalid")
        request = Request(
            API + path,
            headers={"Authorization": "Bearer " + bearer,
                     "User-Agent": "TGtumbler-Operation-Assistant/1.0",
                     "Accept": "application/json"},
            method="GET",
        )
        try:
            with urlopen(request, timeout=12) as response:
                if response.status != 200:
                    raise ValueError("tumblr_http_status")
                raw = response.read(MAX_REPLY + 1)
        except HTTPError as exc:
            if exc.code == 429:
                self.budget.pause_after_limit()
                raise ValueError("tumblr_rate_limited") from None
            if exc.code == 404:
                raise ValueError("tumblr_post_unavailable") from None
            if exc.code == 401:
                raise ValueError("tumblr_auth_expired") from None
            if exc.code == 403:
                raise ValueError("tumblr_permission_denied") from None
            raise ValueError("tumblr_unavailable") from None
        except (URLError, OSError, TimeoutError):
            raise ValueError("tumblr_unavailable") from None
        if len(raw) > MAX_REPLY:
            raise ValueError("tumblr_response_too_large")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError("tumblr_response_invalid") from None



def media_identity(url,kind):
    """Identity of known Tumblr size variants; unknown URL shapes stay distinct."""
    parsed=urlsplit(url)
    path=parsed.path
    if kind=="image":
        # NPF CDN paths share the asset namespace before the size segment.
        match=re.fullmatch(r"(/[^/]+/[^/]+)/s[0-9]+x[0-9]+(?:_[^/]+)?/[^/]+",path)
        if match:
            return (kind,"npf",match.group(1))
        # Legacy Tumblr filenames share the asset stem across size classes.
        match=re.fullmatch(r"(.*/tumblr_[A-Za-z0-9_]+)_(?:[0-9]+|raw)(\.[A-Za-z0-9]+)",path)
        if match:
            return (kind,"legacy",match.group(1),match.group(2).lower())
    return (kind,url)


def discovery_media_refs(post):
    """One safe representative per NPF media block, not per size variant."""
    if not isinstance(post,dict):
        return []
    found,seen=[],set()
    def accept(url,kind):
        if not isinstance(url,str) or len(url)>500:
            return False
        try:
            parsed=urlsplit(url)
            host=(parsed.hostname or "").lower()
            if (parsed.scheme!="https" or parsed.username or parsed.password or parsed.port is not None
                    or not (host=="media.tumblr.com" or host.endswith(".media.tumblr.com"))):
                return False
            key=media_identity(url,kind)
        except ValueError:
            return False
        if key not in seen:
            seen.add(key)
            found.append({"url":url,"type":kind})
        return True

    def first_safe(variants,kind):
        if isinstance(variants,dict):
            variants=[variants]
        if isinstance(variants,list):
            # NPF specifies widest-first for image sizes.
            for entry in variants:
                if isinstance(entry,dict) and accept(entry.get("url"),kind):
                    return True
        return False

    has_image=False
    has_video=False
    for block in post.get("content",[]) if isinstance(post.get("content"),list) else []:
        if not isinstance(block,dict) or block.get("type") not in ("image","video"):
            continue
        kind=block["type"]
        if kind=="image":
            has_image=first_safe(block.get("media"),"image") or has_image
        else:
            direct=first_safe(block.get("media"),"video")
            has_video=direct or has_video
            if not direct:
                first_safe(block.get("poster"),"image")
    # Legacy fields may mirror NPF. Use them only as a fallback for that type.
    photos=post.get("photos")
    if not has_image and isinstance(photos,list):
        for photo in photos:
            if not isinstance(photo,dict):
                continue
            if not first_safe(photo.get("original_size"),"image"):
                first_safe(photo.get("alt_sizes"),"image")
    if not has_video:
        accept(post.get("video_url"),"video")
    # A preview is not another attachment.
    if not found:
        accept(post.get("thumbnail_url"),"image")
    return found


def media_thumbnail(post):
    """Extract a Tumblr-hosted preview from NPF image/video blocks, if present."""
    blocks = post.get("content") if isinstance(post, dict) else None
    if not isinstance(blocks, list):
        return "", ""
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") not in ("image", "video"):
            continue
        kind = block["type"]
        media = block.get("poster") if kind == "video" else block.get("media")
        if isinstance(media, dict):
            media = [media]
        if not isinstance(media, list):
            continue
        for item in media:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not isinstance(url, str) or len(url) > 500:
                continue
            parsed = urlsplit(url)
            hostname = (parsed.hostname or "").lower()
            if parsed.scheme == "https" and not parsed.username and not parsed.password and (
                hostname == "media.tumblr.com" or hostname.endswith(".media.tumblr.com")
            ):
                return url, kind
    return "", ""


class TumblrReadAdapter:
    def __init__(self, owner_blog, token_file, transport=None, token_provider=None):
        self.blog = normalize_blog(owner_blog)
        self.token_file = token_file
        self.transport = transport or OfficialTransport(
            TumblrReadBudget(Path(token_file).expanduser().parent / "tumblr-api-budget.sqlite3"))
        self.token_provider = token_provider
        self.publisher = None

    def perform(self, action, target, payload):
        if action=="tumblr.reconcile_post":
            if self.publisher is None:
                raise ValueError("tumblr_publish_unavailable")
            if payload not in ({},None):
                raise ValueError("tumblr_post_payload_unsupported")
            return self.publisher.lifecycle.result(target)
        if action in ("tumblr.edit_post","tumblr.delete_post"):
            if self.publisher is None:
                raise ValueError("tumblr_publish_unavailable")
            return self.publisher.lifecycle.perform(action,target,payload)
        if action == "tumblr.publish_draft":
            if self.publisher is None:
                raise ValueError("tumblr_publish_unavailable")
            return self.publisher.perform(action,target,payload)
        if action == "tumblr.discover":
            return self._discover(target, payload)
        if action != "tumblr.list_posts":
            raise ValueError("read_action_not_connected")
        # Explicit page targets are bound to *this* verified owner only.
        # Do not accept arbitrary remote blogs, offsets with leading zero,
        # or invisible page-1-only success reports.
        offset=0
        if isinstance(target,str) and target.startswith("posts:"):
            raw=target[6:]
            if (not re.fullmatch(r"(0|[1-9][0-9]{0,13})",raw)
                    or int(raw)%20):
                raise ValueError("tumblr_posts_offset_invalid")
            offset=int(raw)
        elif normalize_blog(target)!=self.blog:
            raise ValueError("non_owner_blog")
        if isinstance(self.transport, OfficialTransport):
            self.transport.budget.reserve(2)
        bearer = self.token_provider() if self.token_provider else token_from_file(self.token_file)
        identity = self.transport.get("/v2/user/info", bearer)
        user = identity.get("response", {}).get("user") if isinstance(identity, dict) else None
        blogs = user.get("blogs") if isinstance(user, dict) else None
        if not isinstance(blogs, list) or not any(
            isinstance(blog, dict) and normalize_blog(blog.get("name", "")) == self.blog
            for blog in blogs
        ):
            raise ValueError("oauth_owner_not_verified")
        path = ("/v2/blog/" + quote(self.blog + ".tumblr.com", safe="") +
                "/posts?npf=true&limit=20&offset="+str(offset))
        response = self.transport.get(path, bearer)
        if not isinstance(response, dict) or response.get("meta", {}).get("status") != 200:
            raise ValueError("tumblr_posts_unverified")
        data = response.get("response")
        posts = data.get("posts") if isinstance(data, dict) else None
        blog_info = data.get("blog") if isinstance(data, dict) else None
        if (not isinstance(posts,list) or len(posts)>20
                or not isinstance(blog_info,dict)
                or normalize_blog(blog_info.get("name",""))!=self.blog):
            raise ValueError("tumblr_posts_unverified")
        raw_total=data.get("total_posts")
        total=raw_total if type(raw_total) is int and raw_total>=0 else None
        rows=[]
        for item in posts:
            if not isinstance(item,dict):
                raise ValueError("tumblr_posts_unverified")
            raw_url = item.get("post_url")
            url = raw_url if isinstance(raw_url, str) and raw_url.startswith("https://") else ""
            name = item.get("summary") or item.get("title") or "(タイトルなし)"
            thumbnail, npf_type = media_thumbnail(item)
            rows.append({
                "title": str(name)[:200],
                "type": str(npf_type or item.get("type") or "")[:40],
                "date": str(item.get("date") or "")[:60],
                "thumbnail_url": thumbnail,
                "url": url[:500],
            })
        # Count comes from the official API; unknown is not quietly
        # misreported as the first page length. Next only when present.
        has_next=(offset+len(posts)<total) if total is not None else len(posts)==20
        return {"verified":True,"rows":rows,"total":total,
                "page_offset":offset,"page_size":len(rows),
                "next_target":"posts:"+str(offset+20) if has_next and posts else None,
                "prev_target":"posts:"+str(max(0,offset-20)) if offset else None,
                "owner_blog":self.blog}


    def _discover(self, tag, payload):
        from tumblrkit.discovery import DiscoveryEngine
        return DiscoveryEngine(
            self.blog, self.token_file, self.transport,
            token_provider=self.token_provider).scan(tag, payload)


def adapter_from_env(env=None):
    env = env if env is not None else os.environ
    owner = env.get("TUMBLR_OWNER_BLOG", "").strip()
    token_file = env.get("TUMBLR_OAUTH_ACCESS_TOKEN_FILE", "").strip()
    if not owner or not token_file:
        return None
    try:
        token_from_file(token_file)
        return TumblrReadAdapter(owner, token_file)
    except (ValueError, OSError):
        return None
