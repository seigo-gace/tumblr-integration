"""Durable, private Referral owner logic backed by the existing campaign ledger.

Click events, confirmed GATE memberships, and rewards remain separate facts.
No public join URLs or GATE callbacks are invented by this module.
"""
import hashlib
import json
import time
from tumblrkit.core import issue_referral, confirm_membership, REFERRAL_REVOCATIONS_SCHEMA

SCHEMA=REFERRAL_REVOCATIONS_SCHEMA


def require_campaign_referral(db, campaign_id):
    """Owner-facing referral actions belong to an existing contest, not a standalone program.

    Preserve historical ledgers and internal reconciliation; never manufacture a contest.
    """
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_contests'").fetchone():
        raise ValueError("referral_campaign_required")
    row=db.execute("SELECT a.name,a.active FROM campaigns a JOIN campaign_contests c ON c.campaign_id=a.id WHERE a.id=?", (campaign_id,)).fetchone()
    if row is None:
        raise ValueError("referral_campaign_required")
    return {"campaign_id":campaign_id,"name":row[0],"active":bool(row[1])}

class ReferralManager:
    def __init__(self, db, *, gate=None, clock=None):
        self.db=db
        self.gate=gate
        self.clock=clock or time.time
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.executescript(SCHEMA)

    @staticmethod
    def _ident(value):
        if (not isinstance(value,str) or not 1<=len(value)<=100
            or any(ord(c)<33 for c in value)):
            raise ValueError("referral_identifier_invalid")
        return value

    def set_tier(self,campaign_id,threshold,reward):
        """Configure the existing reward-tier table before referrals begin.

        Terms are frozen after the first referral code or verified member.
        This is a ledger mutation only; it never sends or grants a prize.
        """
        self._ident(campaign_id)
        if (type(threshold) is not int or not 1<=threshold<=10000 or
                not isinstance(reward,str) or not 1<=len(reward.strip())<=150):
            raise ValueError("referral_tier_invalid")
        with self.db:
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            campaign=self.db.execute(
                "SELECT active FROM campaigns WHERE id=?",
                (campaign_id,)).fetchone()
            if not campaign or campaign[0]!=1:
                raise ValueError("referral_campaign_missing")
            touched=self.db.execute(
                "SELECT (SELECT COUNT(*) FROM referrals WHERE campaign_id=?) + "
                "(SELECT COUNT(*) FROM memberships WHERE campaign_id=?) + "
                "(SELECT COUNT(*) FROM grants WHERE campaign_id=?)",
                (campaign_id,campaign_id,campaign_id)).fetchone()[0]
            if touched:
                raise ValueError("referral_tiers_locked")
            self.db.execute(
                "INSERT INTO tiers(campaign_id,threshold,reward) VALUES(?,?,?) "
                "ON CONFLICT(campaign_id,threshold) DO UPDATE SET reward=excluded.reward",
                (campaign_id,threshold,reward.strip()))
        return {"campaign_id":campaign_id,"threshold":threshold,
                "reward":reward.strip(),"state":"configured",
                "grants_issued":False}

    def issue(self,campaign_id,referrer_id):
        self._ident(campaign_id)
        self._ident(referrer_id)
        code=issue_referral(self.db,campaign_id,referrer_id)
        # An opaque internal code is not a public invitation URL.
        return {"campaign_id":campaign_id,"referrer_id":referrer_id,
                "referral_code":code,"status":"active"}

    def revoke(self,campaign_id,referrer_id):
        self._ident(campaign_id)
        self._ident(referrer_id)
        with self.db:
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            exists=self.db.execute(
                "SELECT 1 FROM referrals WHERE campaign_id=? AND referrer_id=?",
                (campaign_id,referrer_id)).fetchone()
            if not exists:
                raise ValueError("referral_not_found")
            created=self.db.execute(
                "INSERT OR IGNORE INTO referral_revocations VALUES(?,?,?)",
                (campaign_id,referrer_id,int(self.clock()))).rowcount
        return "revoked" if created else "already_revoked"

    def confirm(self,campaign_id,member_id,referral_code=None):
        """Only trusted GATE adapter can confirm a real member and grant rewards."""
        self._ident(campaign_id)
        self._ident(member_id)
        if self.gate is None:
            raise PermissionError("referral_gate_not_connected")
        if self.gate(campaign_id,member_id) is not True:
            raise PermissionError("referral_gate_not_verified")
        grants=confirm_membership(
            self.db,campaign_id,member_id,gate_verified=True,
            referral_code=referral_code)
        return {"state":"verified","new_rewards":grants}

    def check_attribution(self,campaign_id,member_id):
        """Owner lookup, not a new referral claim or uncredited membership."""
        self._ident(campaign_id)
        self._ident(member_id)
        if self.gate is None:
            raise PermissionError("referral_gate_not_connected")
        if self.gate(campaign_id,member_id) is not True:
            raise PermissionError("referral_gate_not_verified")
        row=self.db.execute(
            "SELECT referrer_id FROM memberships WHERE campaign_id=? AND member_id=?",
            (campaign_id,member_id)).fetchone()
        return {"state":"attributed" if row and row[0] is not None else "not_attributed",
                "membership_verified":True,"attribution_verified":bool(row and row[0] is not None)}

    def report(self,campaign_id):
        """Observed click/verified member/claimed tier counts only, no estimates."""
        self._ident(campaign_id)
        exists=self.db.execute("SELECT 1 FROM campaigns WHERE id=?",
                               (campaign_id,)).fetchone()
        if not exists:
            raise ValueError("referral_campaign_missing")
        rows=self.db.execute(
            "SELECT r.referrer_id, r.code, (v.revoked_at IS NOT NULL),"
            "(SELECT COUNT(*) FROM memberships m WHERE m.campaign_id=r.campaign_id "
            "AND m.referrer_id=r.referrer_id),"
            "(SELECT COUNT(*) FROM grants g WHERE g.campaign_id=r.campaign_id "
            "AND g.referrer_id=r.referrer_id) "
            "FROM referrals r LEFT JOIN referral_revocations v "
            "ON v.campaign_id=r.campaign_id AND v.referrer_id=r.referrer_id "
            "WHERE r.campaign_id=? ORDER BY r.referrer_id",(campaign_id,)).fetchall()
        tiers=self.db.execute(
            "SELECT threshold,reward FROM tiers WHERE campaign_id=? ORDER BY threshold",
            (campaign_id,)).fetchall()
        granted=self.db.execute(
            "SELECT referrer_id,threshold,awarded_at FROM grants WHERE campaign_id=?",
            (campaign_id,)).fetchall()
        granted_at={(person,threshold):at for person,threshold,at in granted}
        return {"campaign_id":campaign_id,"referrers":[
            {"referrer_id":r[0],"referral_code":r[1],
             "status":"revoked" if r[2] else "active",
             "verified_members":r[3],"awarded_tiers":r[4],
             "tier_progress":[
                 {"threshold":threshold,"reward":reward,
                  "verified_members":r[3],
                  "remaining":max(0,threshold-r[3]),
                  "awarded":(r[0],threshold) in granted_at,
                  "awarded_at":granted_at.get((r[0],threshold))}
                 for threshold,reward in tiers]
            } for r in rows],
            "basis":"owner_private_gate_verified_ledger",
            "clicks_are_not_memberships":True}
