"""Durable Discovery candidates and cursor store. Never contains OAuth credentials or media bytes.

Owned by the existing TGtumbler discovery module. Separate concerns:
- API safety budget counts attempts before provider calls.
- This store commits page/cursor only after verified response processing.
- Library, Viewer and Analytics may read its stable IDs in later modules.
"""
import json
import os
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS discovery_sources(
  source_key TEXT PRIMARY KEY,
  cursor INTEGER NOT NULL DEFAULT 0,
  watermark TEXT NOT NULL DEFAULT '',
  complete INTEGER NOT NULL DEFAULT 0,
  cursor_kind TEXT NOT NULL DEFAULT 'offset',
  updated_at INTEGER NOT NULL DEFAULT 0,
  last_delta_json TEXT
);
CREATE TABLE IF NOT EXISTS discovery_tag_registration(
  tag TEXT PRIMARY KEY,
  enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS discovery_blogs(
  name TEXT PRIMARY KEY,
  url TEXT NOT NULL,
  source TEXT NOT NULL,
  blocked INTEGER NOT NULL DEFAULT 0,
  first_seen INTEGER NOT NULL,
  last_seen INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS discovery_posts(
  candidate_id TEXT PRIMARY KEY,
  blog TEXT NOT NULL,
  post_id TEXT NOT NULL,
  source TEXT NOT NULL,
  url TEXT NOT NULL,
  title TEXT NOT NULL,
  post_type TEXT NOT NULL,
  posted_at TEXT NOT NULL,
  thumbnail_url TEXT NOT NULL,
  text_excerpt TEXT NOT NULL,
  tags_json TEXT NOT NULL,
  media_json TEXT NOT NULL DEFAULT '[]',
  note_count INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'visible',
  first_seen INTEGER NOT NULL,
  last_seen INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS discovery_blog_sources(
  name TEXT NOT NULL, source TEXT NOT NULL, last_seen INTEGER NOT NULL,
  PRIMARY KEY(name,source)
);
CREATE TABLE IF NOT EXISTS discovery_post_sources(
  candidate_id TEXT NOT NULL, source TEXT NOT NULL, last_seen INTEGER NOT NULL,
  PRIMARY KEY(candidate_id,source)
);
CREATE INDEX IF NOT EXISTS discovery_posts_by_source
ON discovery_posts(source,last_seen);
"""

class DiscoveryStore:
    def __init__(self, path, clock=None):
        self.path=Path(path).expanduser()
        self.clock=clock or time.time

    def _open(self):
        folder=self.path.parent
        if (not folder.is_dir() or folder.is_symlink()
                or folder.stat().st_uid!=os.getuid() or folder.stat().st_mode & 0o077):
            raise ValueError("discovery_directory_unsafe")
        if self.path.is_symlink():
            raise ValueError("discovery_store_symlink")
        if not self.path.exists():
            try:
                fd=os.open(self.path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|
                           getattr(os,"O_NOFOLLOW",0),0o600)
                os.close(fd)
            except FileExistsError:
                pass
        info=self.path.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                or info.st_mode & 0o077):
            raise ValueError("discovery_store_unsafe")
        db=sqlite3.connect(self.path,timeout=4,isolation_level=None)
        db.execute("PRAGMA busy_timeout=4000")
        db.execute("PRAGMA journal_mode=DELETE")
        db.executescript(SCHEMA)
        source_columns={row[1] for row in db.execute("PRAGMA table_info(discovery_sources)")}
        if "cursor_kind" not in source_columns:
            # Only existing timestamp-based blog checkpoints need preserving.
            # New offset cursors must never be guessed from their magnitude.
            db.execute("ALTER TABLE discovery_sources ADD COLUMN cursor_kind TEXT NOT NULL DEFAULT 'offset'")
            db.execute("UPDATE discovery_sources SET cursor_kind='timestamp' "
                       "WHERE source_key LIKE 'blog:%' AND cursor>100000")
        if "last_delta_json" not in source_columns:
            db.execute("ALTER TABLE discovery_sources ADD COLUMN last_delta_json TEXT")
        columns={row[1] for row in db.execute("PRAGMA table_info(discovery_posts)")}
        if "media_json" not in columns:
            db.execute("ALTER TABLE discovery_posts ADD COLUMN media_json TEXT NOT NULL DEFAULT '[]'")
        return db

    def registered_tags(self, limit=None):
        """All registered tag checkpoints, in deterministic order."""
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 20):
            raise ValueError("discovery_limit_invalid")
        with closing(self._open()) as db:
            # Legacy saved tags remain included unless the owner explicitly removes them.
            # An explicit registration is independent of successful provider retrieval.
            sql = ("SELECT tag,updated_at FROM discovery_tag_registration WHERE enabled=1 "
                   "UNION ALL SELECT substr(source_key,5),updated_at FROM discovery_sources "
                   "WHERE source_key LIKE 'tag:%' AND substr(source_key,5) NOT IN "
                   "(SELECT tag FROM discovery_tag_registration) ORDER BY updated_at DESC,tag ASC")
            rows = db.execute("SELECT tag FROM ("+sql+")"+("" if limit is None else " LIMIT ?"),
                              () if limit is None else (limit,)).fetchall()
        tags = []
        for (name,) in rows:
            if name and len(name) <= 64 and name not in tags:
                tags.append(name)
        return tags

    def set_registered_tags(self, tags, enabled):
        from tumblrkit.discovery import DiscoveryEngine
        if not isinstance(tags,list) or not tags or type(enabled) is not bool:
            raise ValueError("discovery_tag_invalid")
        clean=[]
        for raw in tags:
            if not isinstance(raw,str):
                raise ValueError("discovery_tag_invalid")
            mode,tag=DiscoveryEngine.source_spec("tag:"+raw)
            if mode!="tag":
                raise ValueError("discovery_tag_invalid")
            if tag not in clean:
                clean.append(tag)
        with closing(self._open()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.executemany("INSERT INTO discovery_tag_registration(tag,enabled,updated_at) VALUES(?,?,?) "
                               "ON CONFLICT(tag) DO UPDATE SET enabled=excluded.enabled,updated_at=excluded.updated_at",
                               [(tag,int(enabled),int(self.clock())) for tag in clean])
                db.commit()
            except BaseException:
                db.rollback()
                raise
        return self.registered_tags()

    def saved_checkpoint(self, source):
        """Return the actual saved checkpoint, or None if no scan was recorded."""
        with closing(self._open()) as db:
            row=db.execute("SELECT cursor,watermark,complete FROM discovery_sources WHERE source_key=?",
                           (source,)).fetchone()
        return {"cursor":row[0],"watermark":row[1],"complete":bool(row[2])} if row else None

    def checkpoint(self,source):
        point = self.saved_checkpoint(source)
        return point if point is not None else {
            "cursor":0,"watermark":"","complete":False}

    def last_delta(self, source):
        """New source memberships from the last committed page, not provider removals.

        Legacy checkpoints lack a receipt; they must not appear as zero changes.
        Only currently visible/unblocked records can be presented.
        """
        with closing(self._open()) as db:
            db.execute("BEGIN")
            saved = db.execute("SELECT last_delta_json,updated_at FROM discovery_sources WHERE source_key=?",
                               (source,)).fetchone()
            if not saved or saved[0] is None:
                return None
            record = json.loads(saved[0])
            ids = record["ids"]
            rows = []
            for ident in ids[:100]:
                if record["kind"] == "blogs":
                    item = db.execute("SELECT b.name,b.url FROM discovery_blogs b "
                                      "JOIN discovery_blog_sources s ON s.name=b.name "
                                      "WHERE s.source=? AND b.name=? AND b.blocked=0",
                                      (source,ident)).fetchone()
                    if item:
                        rows.append({"title":item[0],"url":item[1],"type":"blog"})
                else:
                    item = db.execute("SELECT p.title,p.url,p.post_type,p.posted_at,p.thumbnail_url,p.blog,p.candidate_id "
                                      "FROM discovery_posts p JOIN discovery_post_sources s "
                                      "ON s.candidate_id=p.candidate_id WHERE s.source=? "
                                      "AND p.candidate_id=? AND p.state='visible' AND p.blog NOT IN "
                                      "(SELECT name FROM discovery_blogs WHERE blocked=1)",
                                      (source,ident)).fetchone()
                    if item:
                        rows.append(dict(zip(("title","url","type","date","thumbnail_url","blog","candidate_id"),item)))
            db.execute("COMMIT")
        return {"initial":record["initial"],"new_count":len(ids),"rows":rows,
                "observed_at":saved[1],"truncated":len(ids)>100}

    def blog_cursor_kind(self, source):
        with closing(self._open()) as db:
            row=db.execute("SELECT cursor_kind FROM discovery_sources WHERE source_key=?",
                           (source,)).fetchone()
        kind=row[0] if row else "offset"
        if kind not in ("offset", "timestamp"):
            raise ValueError("discovery_cursor_kind_invalid")
        return kind

    def save_page(self,source,blogs,posts,next_cursor,complete=False,watermark="",cursor_kind=None):
        if (not isinstance(next_cursor,int) or isinstance(next_cursor,bool)
                or next_cursor<0 or next_cursor>253402300799):
            raise ValueError("discovery_cursor_invalid")
        if cursor_kind not in (None, "offset", "timestamp"):
            raise ValueError("discovery_cursor_kind_invalid")
        now=int(self.clock())
        with closing(self._open()) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                initial = db.execute("SELECT 1 FROM discovery_sources WHERE source_key=?",
                                     (source,)).fetchone() is None
                blog_source = source.startswith(("following:", "followers:"))
                added = []
                for blog in blogs:
                    if blog_source and not db.execute(
                            "SELECT 1 FROM discovery_blog_sources WHERE name=? AND source=?",
                            (blog["name"],source)).fetchone():
                        blocked = db.execute("SELECT blocked FROM discovery_blogs WHERE name=?",
                                             (blog["name"],)).fetchone()
                        if not blocked or not blocked[0]:
                            added.append(blog["name"])
                    db.execute("INSERT INTO discovery_blogs(name,url,source,first_seen,last_seen)"
                               " VALUES(?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET"
                               " last_seen=excluded.last_seen,url=excluded.url,source=excluded.source",
                               (blog["name"],blog["url"],source,now,now))
                    db.execute("INSERT INTO discovery_blog_sources(name,source,last_seen) VALUES(?,?,?) "
                               "ON CONFLICT(name,source) DO UPDATE SET last_seen=excluded.last_seen",
                               (blog["name"],source,now))
                for post in posts:
                    # Once the owner excludes a blog, never create more candidates for it.
                    blocked=db.execute("SELECT blocked FROM discovery_blogs WHERE name=?",
                                       (post["blog"],)).fetchone()
                    if blocked and blocked[0]:
                        continue
                    if not blog_source and not db.execute(
                            "SELECT 1 FROM discovery_post_sources WHERE candidate_id=? AND source=?",
                            (post["candidate_id"],source)).fetchone():
                        added.append(post["candidate_id"])
                    db.execute("INSERT INTO discovery_posts(candidate_id,blog,post_id,source,url,title,"
                               "post_type,posted_at,thumbnail_url,text_excerpt,tags_json,media_json,note_count,first_seen,last_seen)"
                               " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(candidate_id) DO UPDATE SET"
                               " last_seen=excluded.last_seen,url=excluded.url,title=excluded.title,"
                               " post_type=excluded.post_type,posted_at=excluded.posted_at,"
                               " thumbnail_url=excluded.thumbnail_url,text_excerpt=excluded.text_excerpt,"
                               " tags_json=excluded.tags_json,media_json=excluded.media_json,"
                               " note_count=excluded.note_count,state='visible'",
                               (post["candidate_id"],post["blog"],post["post_id"],source,post["url"],
                                post["title"],post["type"],post["date"],post["thumbnail_url"],
                                post["text_excerpt"],json.dumps(post["tags"],ensure_ascii=False),
                                json.dumps(post.get("media_refs",[]),ensure_ascii=False),
                                post["note_count"],now,now))
                    db.execute("INSERT INTO discovery_post_sources(candidate_id,source,last_seen) VALUES(?,?,?) "
                               "ON CONFLICT(candidate_id,source) DO UPDATE SET last_seen=excluded.last_seen",
                               (post["candidate_id"],source,now))
                delta = json.dumps({"initial":initial,"kind":"blogs" if blog_source else "posts",
                                    "ids":list(dict.fromkeys(added))},ensure_ascii=False)
                db.execute("INSERT INTO discovery_sources(source_key,cursor,watermark,complete,updated_at,cursor_kind,last_delta_json)"
                           " VALUES(?,?,?,?,?,?,?) ON CONFLICT(source_key) DO UPDATE SET"
                           " cursor=excluded.cursor,watermark=excluded.watermark,"
                           " complete=excluded.complete,updated_at=excluded.updated_at,"
                           " last_delta_json=excluded.last_delta_json,"
                           " cursor_kind=CASE WHEN ? THEN excluded.cursor_kind ELSE discovery_sources.cursor_kind END",
                           (source,next_cursor,watermark,int(bool(complete)),now,
                            cursor_kind or "offset",delta,cursor_kind is not None))
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise

    def exclude_blog(self,name):
        from tumblrkit.tumblr_read import normalize_blog
        blog=normalize_blog(name)
        now=int(self.clock())
        with closing(self._open()) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                db.execute("INSERT INTO discovery_blogs(name,url,source,blocked,first_seen,last_seen)"
                           " VALUES(?,?,?,1,?,?) ON CONFLICT(name) DO UPDATE SET blocked=1",
                           (blog,"https://"+blog+".tumblr.com","excluded",now,now))
                # Preserve provider-verified unavailable state. Exclusion
                # hides visible candidates without rewriting provider evidence.
                db.execute("UPDATE discovery_posts SET state='excluded' "
                           "WHERE blog=? AND state='visible'",(blog,))
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise

    def include_blog(self,name):
        """Re-enable the selected blog without reviving stale excluded posts.

        Excluded posts become visible only after a new official observation,
        rather than pretending an old/deleted item is still public.
        """
        from tumblrkit.tumblr_read import normalize_blog
        blog=normalize_blog(name)
        with closing(self._open()) as db:
            with db:
                changed=db.execute(
                    "UPDATE discovery_blogs SET blocked=0 WHERE name=? AND blocked=1",
                    (blog,)).rowcount
        if changed!=1:
            raise ValueError("discovery_blog_not_excluded")
        return {"blog":blog,"included":True,"refresh_required":True}

    def read_candidates(self,source=None,limit=100,offset=0):
        if not 1<=limit<=100 or type(offset) is not int or offset<0:
            raise ValueError("discovery_limit_invalid")
        with closing(self._open()) as db:
            if source:
                posts=db.execute("SELECT candidate_id,blog,post_id,url,title,post_type,posted_at,"
                                 "thumbnail_url,text_excerpt,tags_json,media_json,note_count,state FROM discovery_posts"
                                 " WHERE candidate_id IN (SELECT candidate_id FROM discovery_post_sources WHERE source=?)"
                                 " AND state='visible' AND blog NOT IN"
                                 " (SELECT name FROM discovery_blogs WHERE blocked=1)"
                                 " ORDER BY last_seen DESC,candidate_id ASC LIMIT ? OFFSET ?",(source,limit,offset)).fetchall()
            else:
                posts=db.execute("SELECT candidate_id,blog,post_id,url,title,post_type,posted_at,"
                                 "thumbnail_url,text_excerpt,tags_json,media_json,note_count,state FROM discovery_posts"
                                 " WHERE state='visible' AND blog NOT IN"
                                 " (SELECT name FROM discovery_blogs WHERE blocked=1)"
                                 " ORDER BY last_seen DESC,candidate_id ASC LIMIT ? OFFSET ?",(limit,offset)).fetchall()
        columns=("candidate_id","blog","post_id","url","title","type","date",
                 "thumbnail_url","text_excerpt","tags_json","media_json","note_count","state")
        return [dict(zip(columns,item)) for item in posts]

    def mark_unavailable(self,candidate_id):
        # Only when the official API explicitly reports deletion/non-public state
        # for this exact post; absence on a partial page is not evidence.
        with closing(self._open()) as db:
            db.execute("UPDATE discovery_posts SET state='unavailable' WHERE candidate_id=?",
                       (candidate_id,))

    def excluded_blogs(self):
        with closing(self._open()) as db:
            rows=db.execute("SELECT name FROM discovery_blogs WHERE blocked=1").fetchall()
        return {row[0] for row in rows}

    def read_blogs(self,source=None,limit=100,offset=0):
        if not 1<=limit<=100 or type(offset) is not int or offset<0:
            raise ValueError("discovery_limit_invalid")
        with closing(self._open()) as db:
            if source:
                rows=db.execute("SELECT b.name,b.url,? FROM discovery_blogs b"
                                " WHERE b.name IN (SELECT name FROM discovery_blog_sources WHERE source=?)"
                                " AND b.blocked=0 ORDER BY b.last_seen DESC,b.name ASC LIMIT ? OFFSET ?",
                                (source,source,limit,offset)).fetchall()
            else:
                rows=db.execute("SELECT name,url,source FROM discovery_blogs WHERE blocked=0"
                                " ORDER BY last_seen DESC,name ASC LIMIT ? OFFSET ?",(limit,offset)).fetchall()
        return [{"name":name,"url":url,"source":src} for name,url,src in rows]

    def count_candidates(self,source=None):
        """Count all visible, unblocked persisted candidates, not first 100."""
        with closing(self._open()) as db:
            if source is not None:
                row=db.execute(
                    "SELECT COUNT(*) FROM discovery_posts WHERE "
                    "candidate_id IN (SELECT candidate_id FROM discovery_post_sources WHERE source=?) "
                    "AND state='visible' AND blog NOT IN "
                    "(SELECT name FROM discovery_blogs WHERE blocked=1)",
                    (source,)).fetchone()
            else:
                row=db.execute(
                    "SELECT COUNT(*) FROM discovery_posts WHERE state='visible' "
                    "AND blog NOT IN (SELECT name FROM discovery_blogs WHERE blocked=1)"
                ).fetchone()
        return row[0]

    def count_blogs(self,source=None):
        """Count the entire selected source, excluding owner-blocked blogs."""
        with closing(self._open()) as db:
            if source is not None:
                row=db.execute(
                    "SELECT COUNT(*) FROM discovery_blogs b WHERE "
                    "b.name IN (SELECT name FROM discovery_blog_sources WHERE source=?) "
                    "AND b.blocked=0",(source,)).fetchone()
            else:
                row=db.execute("SELECT COUNT(*) FROM discovery_blogs WHERE blocked=0").fetchone()
        return row[0]

    def tag_frequencies(self,source):
        """Count distinct observed tags from *every* visible source post.

        Do not use the 100-row UI page as the evidence universe for related
        recommendations. Stream the private query; don't load every post.
        """
        from collections import Counter
        counts=Counter()
        with closing(self._open()) as db:
            rows=db.execute(
                "SELECT p.tags_json FROM discovery_posts p "
                "JOIN discovery_post_sources x ON x.candidate_id=p.candidate_id "
                "WHERE x.source=? AND p.state='visible' AND p.blog NOT IN "
                "(SELECT name FROM discovery_blogs WHERE blocked=1)",(source,))
            for (raw,) in rows:
                try:
                    found=json.loads(raw)
                except (TypeError,ValueError):
                    continue
                if not isinstance(found,list):
                    continue
                distinct={tag.strip() for tag in found
                          if isinstance(tag,str) and tag.strip()}
                counts.update(distinct)
        return counts

    def suggest_tags(self, text, limit=8):
        """Rank tags already stored on visible posts. Never invents a tag."""
        if not isinstance(text,str) or not text.strip() or len(text)>2000:
            raise ValueError("tag_text_invalid")
        if type(limit) is not int or not 1<=limit<=20:
            raise ValueError("tag_limit_invalid")
        from collections import Counter
        counts=Counter()
        with closing(self._open()) as db:
            rows=db.execute(
                "SELECT p.tags_json FROM discovery_posts p "
                "LEFT JOIN discovery_blogs b ON b.name=p.blog "
                "WHERE p.state='visible' AND COALESCE(b.blocked,0)=0")
            for (raw,) in rows:
                try:
                    found=json.loads(raw)
                except (TypeError,ValueError):
                    continue
                if not isinstance(found,list):
                    continue
                distinct={tag.strip() for tag in found
                          if isinstance(tag,str) and tag.strip() and len(tag.strip())<=64}
                counts.update(distinct)
        folded=text.casefold()
        matched,rest=[],[]
        for tag,count in counts.items():
            (matched if tag.casefold() in folded else rest).append((-count,tag))
        matched.sort()
        rest.sort()
        ordered=[tag for _,tag in matched]
        ordered.extend(tag for _,tag in rest if tag not in ordered)
        return ordered[:limit]

    def is_selected_blog(self,name):
        """Check all durable following/follower links, not only UI page 1."""
        from tumblrkit.tumblr_read import normalize_blog
        name=normalize_blog(name)
        with closing(self._open()) as db:
            row=db.execute(
                "SELECT EXISTS(SELECT 1 FROM discovery_blogs b "
                "JOIN discovery_blog_sources s ON s.name=b.name "
                "WHERE b.name=? AND b.blocked=0 "
                "AND s.source IN ('following:following','followers:followers'))",
                (name,)).fetchone()
        return bool(row[0])

    def candidate(self,candidate_id):
        if not isinstance(candidate_id,str) or len(candidate_id)>100:
            raise ValueError("discovery_candidate_id_invalid")
        with closing(self._open()) as db:
            row=db.execute("SELECT candidate_id,blog,post_id,url,title,state "
                           "FROM discovery_posts WHERE candidate_id=?",
                           (candidate_id,)).fetchone()
        if row is None:
            raise ValueError("discovery_candidate_not_found")
        return dict(zip(("candidate_id","blog","post_id","url","title","state"),row))
