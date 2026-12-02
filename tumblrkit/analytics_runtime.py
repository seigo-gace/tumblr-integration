"""Real owner-only analytics over the *existing* Discovery/Library SQLite state.

Follower observations are read exclusively from persisted OAuth-confirmed snapshots;
never infer Tumblr follower counts or GATE conversion.
Only observed, already persisted candidate and Library state is reported.
"""
import time
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from contextlib import closing

from tumblrkit.library import Library


class AnalyticsAdapter:
    PERIODS = {
        "all": (None, "全期間"),
        "today": (86400, "過去24時間"),
        "week": (7 * 86400, "過去7日間"),
        "month": (30 * 86400, "過去30日間"),
    }

    def __init__(self, discovery_store, clock=None, campaign_db=None, campaign_db_path=None, owner_blog=None):
        self.store = discovery_store
        self.clock = clock or time.time
        # Explicit owner-owned campaign ledger only. Without this injection
        # campaign totals remain unmeasured, never guessed from Discovery.
        if campaign_db is not None and campaign_db_path is not None:
            raise ValueError('analytics_campaign_source_ambiguous')
        self.owner_blog = owner_blog
        self.campaign_db = campaign_db
        self.campaign_db_path = Path(campaign_db_path) if campaign_db_path is not None else None

    def compare(self, period="week"):
        """Compare two disjoint, equal UTC-second windows of observed local events.

        This is not Tumblr's total impressions or external conversion.
        Current Library flags are intentionally excluded: their current state
        cannot be reconstructed at historical cutoff times.
        """
        if period not in ("today","week","month"):
            raise ValueError("analytics_comparison_period_invalid")
        seconds,label=self.PERIODS[period]
        # Half-open windows include events observed in the current second.
        end=int(self.clock())+1
        middle=end-seconds
        start=middle-seconds
        with closing(self.store._open()) as db:
            entries=db.execute(
                "SELECT "
                "COALESCE(SUM(CASE WHEN p.first_seen>=? AND p.first_seen<? THEN 1 ELSE 0 END),0), "
                "COALESCE(SUM(CASE WHEN p.first_seen>=? AND p.first_seen<? THEN 1 ELSE 0 END),0) "
                "FROM discovery_posts p LEFT JOIN discovery_blogs b ON b.name=p.blog "
                "WHERE p.state='visible' AND COALESCE(b.blocked,0)=0",
                (middle,end,start,middle)).fetchone()
            table=db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='engagement_receipts'").fetchone()
            if table:
                reactions=db.execute(
                    "SELECT "
                    "COALESCE(SUM(CASE WHEN updated_at>=? AND updated_at<? THEN 1 ELSE 0 END),0), "
                    "COALESCE(SUM(CASE WHEN updated_at>=? AND updated_at<? THEN 1 ELSE 0 END),0) "
                    "FROM engagement_receipts WHERE state='verified'",
                    (middle,end,start,middle)).fetchone()
            else:
                reactions=(0,0)
        return {"verified":True,"period":period,"period_label":label,
                "basis":"observed_local_discovery_and_verified_engagement",
                "current":{"from":middle,"to":end,
                           "new_candidates":int(entries[0]),
                           "verified_engagements":int(reactions[0])},
                "previous":{"from":start,"to":middle,
                            "new_candidates":int(entries[1]),
                            "verified_engagements":int(reactions[1])},
                "not_measured":["Tumblr表示回数","Telegram転換","過去時点のお気に入り状態"]}

    def post_reactions(self,candidate_id):
        """Recorded Tumblr notes and this app's own verified interactions.

        Notes are an observed mixed Tumblr count, not like-only impressions.
        """
        from tumblrkit.library import IDENT
        if not isinstance(candidate_id,str) or not IDENT.fullmatch(candidate_id):
            raise ValueError("analytics_candidate_invalid")
        with closing(self.store._open()) as db:
            row=db.execute(
                "SELECT p.title,p.blog,p.post_id,p.note_count,p.last_seen,p.state,"
                "COALESCE(b.blocked,0) FROM discovery_posts p "
                "LEFT JOIN discovery_blogs b ON b.name=p.blog "
                "WHERE p.candidate_id=?",(candidate_id,)).fetchone()
            if row is None or row[5]!="visible" or row[6]:
                raise ValueError("analytics_candidate_unavailable")
            title,blog,post_id,notes,last_seen,_,_=row
            actions=[]
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='engagement_receipts'").fetchone():
                actions=[{"action":a,"observed_at":at}
                         for a,at in db.execute(
                             "SELECT action,updated_at FROM engagement_receipts "
                             "WHERE target=? AND state='verified' "
                             "ORDER BY updated_at DESC,action",
                             (candidate_id,)).fetchall()]
        if type(notes) is not int or notes<0:
            raise ValueError("analytics_notes_unavailable")
        return {"verified":True,"basis":"last_saved_tumblr_discovery_snapshot",
                "candidate_id":candidate_id,"blog":blog,"post_id":post_id,
                "title":title,"observed_notes":notes,"observed_at":last_seen,
                "confirmed_own_actions":actions,
                "not_measured":["Tumblr投稿表示回数","スキのみの総数","返信のみの総数"]}

    def report_csv(self, period="month"):
        """Download measured owner-only summary rows, never estimated metrics."""
        import csv
        import io
        summary=self.perform("analytics.get_summary",period,{})
        if summary.get("verified") is not True:
            raise ValueError("analytics_report_unverified")
        stream=io.StringIO(newline="")
        writer=csv.writer(stream,lineterminator=chr(13)+chr(10))
        writer.writerow(("metric","value","period","basis"))
        for record in summary["rows"]:
            label=record["label"]
            count=record["value"]
            if not isinstance(label,str) or type(count) is not int or count<0:
                raise ValueError("analytics_report_invalid")
            # Excel interprets leading =,+,-,@ as formulas; labels are
            # server-owned fixed strings, but still fail closed if changed.
            if label.startswith(("=","+","-","@")):
                raise ValueError("analytics_report_invalid")
            if label.startswith(("アプリ記録済み","MPB結果照合済み",
                                 "キャンペーン","抽選・繰上り")):
                basis=summary["campaign_basis"]
            elif label.startswith("Tumblr認証済み"):
                basis="official_oauth_follower_snapshot"
            elif label.startswith("本アプリから確認済み"):
                basis=summary["engagement_basis"]
            else:
                basis=summary["basis"]
            writer.writerow((label,count,record["period"],basis))
        writer.writerow(("UNMEASURED","",summary["period"],
                         " / ".join(summary.get("not_measured",[]))))
        return chr(0xfeff)+stream.getvalue()

    def perform(self, action, target, payload):
        if action != "analytics.get_summary":
            raise ValueError("analytics_action_unlisted")
        if payload not in ({}, None):
            raise ValueError("analytics_payload_unsupported")
        if not isinstance(target, str) or target not in self.PERIODS:
            raise ValueError("analytics_period_invalid")
        seconds, period = self.PERIODS[target]
        # Same half-open finite window as compare(): include the current
        # observed second, exclude future timestamps and the prior window.
        end = int(self.clock()) + 1
        cutoff = None if seconds is None else end - seconds
        # Library._open initializes its own existing table in the same private
        # Discovery DB; no separate database, provider or fake metrics.
        with closing(Library(self.store)._open()) as db:
            where = "p.state='visible' AND COALESCE(b.blocked,0)=0"
            params = ()
            if cutoff is not None:
                where += " AND p.first_seen>=? AND p.first_seen<?"
                params = (cutoff,end)
            row = db.execute(
                "SELECT COUNT(*), "
                "COALESCE(SUM(CASE WHEN s.seen=1 THEN 1 ELSE 0 END),0), "
                "COALESCE(SUM(CASE WHEN s.favorite=1 THEN 1 ELSE 0 END),0), "
                "COALESCE(SUM(CASE WHEN s.watch_later=1 THEN 1 ELSE 0 END),0), "
                "COALESCE(SUM(CASE WHEN p.post_type='video' THEN 1 ELSE 0 END),0) "
                "FROM discovery_posts p "
                "LEFT JOIN discovery_blogs b ON b.name=p.blog "
                "LEFT JOIN library_state s ON s.candidate_id=p.candidate_id "
                "WHERE " + where, params,
            ).fetchone()
            # The engagement module shares this exact private SQLite file.
            # A missing table means no confirmed activity has been recorded,
            # not simulated engagement; reserved/sent/uncertain are excluded.
            table=db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='engagement_receipts'").fetchone()
            engagement=[]
            for kind in ("engagement.like","engagement.reblog","engagement.follow"):
                if not table:
                    engagement.append(0)
                    continue
                statement=("SELECT COUNT(*) FROM engagement_receipts "
                           "WHERE action=? AND state='verified'")
                if cutoff is None:
                    observed=db.execute(statement,(kind,)).fetchone()[0]
                else:
                    observed=db.execute(
                        statement+" AND updated_at>=? AND updated_at<?",(kind,cutoff,end)).fetchone()[0]
                engagement.append(observed)
        follower_rows=[]
        if self.owner_blog:
            with closing(self.store._open()) as db:
                exists=db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='analytics_follower_snapshots'").fetchone()
                if exists:
                    query=("SELECT followers,day,observed_at FROM analytics_follower_snapshots "
                           "WHERE blog=?")
                    params=(self.owner_blog,)
                    if cutoff is not None:
                        query+=" AND observed_at>=? AND observed_at<?"
                        params+=(cutoff,end)
                    query+=" ORDER BY observed_at DESC LIMIT 1"
                    latest=db.execute(query,params).fetchone()
                    if latest:
                        follower_rows=[{"label":"Tumblr認証済みフォロワー数（最終観測）",
                                        "value":latest[0],
                                        "period":latest[1],
                                        "url":""}]
        campaign_rows=[]
        campaign_db = self.campaign_db
        opened = None
        if self.campaign_db_path is not None:
            if not self.campaign_db_path.is_file():
                raise ValueError("analytics_campaign_source_unavailable")
            opened = sqlite3.connect(
                "file:" + str(self.campaign_db_path.resolve()) + "?mode=ro",
                uri=True)
            campaign_db = opened
        try:
            if campaign_db is not None:
                db=campaign_db
                required={"campaign_links","events","memberships","grants",
                          "announcement_receipts"}
                present={row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if not required.issubset(present):
                    raise ValueError("analytics_campaign_source_unavailable")
                since=None if cutoff is None else datetime.fromtimestamp(
                    cutoff, timezone.utc).isoformat()
                until=datetime.fromtimestamp(end, timezone.utc).isoformat()
                window="" if since is None else " AND {column}>=? AND {column}<?"
                args=() if since is None else (since,until)
                clicks=db.execute(
                    "SELECT COUNT(*) FROM events e JOIN campaign_links l "
                    "ON l.link_id=e.source WHERE e.kind='entry'"+
                    window.format(column="e.at"),args).fetchone()[0]
                members=db.execute(
                    "SELECT COUNT(*) FROM memberships WHERE 1=1"+
                    window.format(column="verified_at"),args).fetchone()[0]
                tiers=db.execute(
                    "SELECT COUNT(*) FROM grants WHERE 1=1"+
                    window.format(column="awarded_at"),args).fetchone()[0]
                announcements=db.execute(
                    "SELECT COUNT(*) FROM announcement_receipts "
                    "WHERE state='verified'"+window.format(column="updated_at"),
                    args).fetchone()[0]
                campaign_rows=[{"label":label,"value":count,"period":period,"url":""}
                               for label,count in zip((
                                   "アプリ記録済み紹介クリック数",
                                   "アプリ記録済みGATE参加確認レコード数",
                                   "アプリ記録済み特典付与レコード数",
                                   "MPB結果照合済み告知レコード数",
                               ),(clicks,members,tiers,announcements))]
                # Campaign application/draw/claim events are local outcomes;
                # a recorded lottery result is not a delivered notification.
                if {"campaign_entries","campaign_outcomes"}.issubset(present):
                    period_clause="" if cutoff is None else " AND {column}>=? AND {column}<?"
                    period_args=() if cutoff is None else (cutoff,end)
                    entered=db.execute(
                        "SELECT COUNT(*) FROM campaign_entries WHERE 1=1"+
                        period_clause.format(column="entered_at"),period_args).fetchone()[0]
                    winners=db.execute(
                        "SELECT COUNT(*) FROM campaign_outcomes WHERE state='winner'"+
                        period_clause.format(column="created_at"),period_args).fetchone()[0]
                    claimed=db.execute(
                        "SELECT COUNT(*) FROM campaign_outcomes WHERE state='claimed'"+
                        period_clause.format(column="created_at"),period_args).fetchone()[0]
                    campaign_rows.extend([
                        {"label":label,"value":count,"period":period,"url":""}
                        for label,count in zip((
                            "キャンペーン応募台帳件数",
                            "抽選・繰上り当選判定件数（通知未確認）",
                            "キャンペーン受取済み件数",
                        ),(entered,winners,claimed))
                    ])
        finally:
            if opened is not None:
                opened.close()
        labels = (
            "確認済み候補数",
            "閲覧済み候補数",
            "お気に入り候補数",
            "あとで見る候補数",
            "動画分類の候補数",
            "本アプリから確認済みのいいね操作数",
            "本アプリから確認済みのリブログ操作数",
            "本アプリから確認済みのフォロー操作数",
        )
        return {
            "verified": True,
            "period": period,
            "basis": "owner_private_discovery_library",
            "rows": [
                {"label": label, "value": count, "period": period, "url": ""}
                for label, count in zip(labels, (*row,*engagement))
            ] + campaign_rows + follower_rows,
            "campaign_basis": ("local_campaign_records_not_external_conversion"
                               if (self.campaign_db is not None or self.campaign_db_path is not None) else "not_connected"),
            "engagement_basis":"official_oauth_readback_receipts",
            "not_measured": [
                *(["Tumblrフォロワー数"] if not follower_rows else []),
                "Tumblr反応総数", "Telegram参加転換率", "キャンペーン成果",
            ],
        }

    def inflow(self, kind):
        """Group recorded events into Telegram paths or still-unclassified sources.

        A campaign link id is classified as linked, not as Telegram and not as
        unclassified. Counts are ledger rows only; they are not conversions.
        """
        if kind not in ("telegram","unclassified"):
            raise ValueError("analytics_inflow_kind_invalid")
        empty={"verified":True,"kind":kind,"total":0,"items":[],
               "basis":"owner_private_event_ledger",
               "not_measured":["転換率","表示回数","未計測の外部流入"]}
        db=self.campaign_db
        opened=None
        if db is None and self.campaign_db_path is not None:
            opened=sqlite3.connect(str(self.campaign_db_path))
            db=opened
        if db is None:
            empty["basis"]="campaign_ledger_not_connected"
            return empty
        try:
            present=db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'"
            ).fetchone()
            if not present:
                return empty
            rows=db.execute(
                "SELECT e.source,e.kind,COUNT(*),"
                "(SELECT l.source_post_id FROM campaign_links l "
                "WHERE l.link_id=e.source) "
                "FROM events e GROUP BY e.source,e.kind "
                "ORDER BY e.source,e.kind").fetchall()
        finally:
            if opened is not None:
                opened.close()
        items=[]
        for source,event_kind,count,source_post in rows:
            channel=self._inflow_channel(source,source_post)
            if kind=="telegram" and channel!="telegram":
                continue
            if kind=="unclassified" and channel!="unclassified":
                continue
            items.append({"source":source,"kind":event_kind,"count":count,
                          "channel":channel,
                          "linked_post":source_post or ""})
        return {"verified":True,"kind":kind,"total":sum(item["count"] for item in items),
                "items":items[:100],"basis":"owner_private_event_ledger",
                "not_measured":["転換率","表示回数","未計測の外部流入"]}

    @staticmethod
    def _inflow_channel(source, source_post):
        if not isinstance(source,str) or not source:
            return "unclassified"
        if source=="telegram" or source.startswith("telegram:"):
            return "telegram"
        if isinstance(source_post,str) and (source_post=="telegram" or source_post.startswith("telegram:")):
            return "telegram"
        if source=="tumblr" or source.startswith("tumblr:"):
            return "tumblr"
        if source=="gate" or source.startswith("gate:"):
            return "gate"
        if isinstance(source_post,str) and source_post:
            return "linked"
        return "unclassified"
