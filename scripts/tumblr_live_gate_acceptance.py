"""Bounded live integration acceptance through the existing resident test account.

No public post, real prize, real campaign ledger mutation, new authentication
or arbitrary recipient. The clock is advanced only in the isolated test DB
to exercise draw and claim without waiting for a real deadline.
"""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing

from tumblrkit.core import connect
from tumblrkit.campaign_runtime import CampaignContest, GateEligibility
from tumblrkit.gate_entry_runtime import GateEntry, deliver_notice
from tumblrkit.referral_runtime import ReferralManager
from tumblrkit.telegram_bridge_client import telegram_owner_from_env


def run(gate_root):
    gate_root=Path(gate_root).resolve()
    expected=(Path.home()/"Project/Gserver/projects/TGtumbler/GateApp-Bot").resolve()
    if gate_root!=expected:
        raise ValueError("TEST_OWNER_PATH_INVALID")
    secret_dir=gate_root/"deploy/secrets"
    account_file=secret_dir/"bug_report_userbot_account.txt"
    if account_file.is_symlink():
        raise ValueError("TEST_ACCOUNT_PATH_INVALID")
    user=account_file.read_text().strip()
    if not re.fullmatch(r"[1-9][0-9]{0,12}",user):
        raise ValueError("TEST_ACCOUNT_INVALID")
    bridge=telegram_owner_from_env()
    if bridge is None:
        raise ValueError("TEST_BRIDGE_NOT_CONNECTED")
    sql=("SELECT DISTINCT p.topic_id FROM posting_topics p JOIN targets t "
         "ON t.chat_id=p.chat_id WHERE p.purpose='announcement' AND p.enabled "
         "AND p.verified_at IS NOT NULL AND p.verified_by IS NOT NULL "
         "AND t.target_type='entry_group' ORDER BY p.topic_id")
    topics=subprocess.check_output(["docker","exec","deploy-postgres-1","psql",
        "-U","gace","-d","gaybbs","-At","-c",sql],text=True,timeout=20).splitlines()
    topic=None
    for candidate in topics:
        if not re.fullmatch(r"[1-9][0-9]{0,12}",candidate):
            continue
        if bridge.campaign_capabilities(candidate) and bridge.perform(
                "telegram.check_membership",candidate+":"+user,{}).get("verified") is True:
            topic=candidate
            break
    if topic is None:
        raise ValueError("TEST_ACCOUNT_NOT_APPROVED_MEMBER")
    manifest=secret_dir/"tumblr-e2e.json"
    if manifest.exists() or manifest.is_symlink():
        raise ValueError("TEST_MANIFEST_ALREADY_EXISTS")
    def invoke(action):
        result=subprocess.run(["python3","-B",str(gate_root/"scripts/userbot_test_client.py"),action],
            cwd=gate_root,text=True,capture_output=True,timeout=45)
        if result.returncode or "USERBOT_TEST_RESULT=PASS" not in result.stdout:
            code=re.search(r"USERBOT_TEST_ERROR=([A-Z0-9_]+)",result.stdout)
            raise RuntimeError("TEST_RESIDENT_"+(code.group(1) if code else "UNVERIFIED"))
    with tempfile.TemporaryDirectory(prefix="tumblr-private-e2e-") as tmp:
        with closing(connect(str(Path(tmp)/"test.sqlite"))) as db:
            campaign="TEST-no-prize-"+secrets.token_hex(6)
            deadline=int(time.time())+120
            contest=CampaignContest(db)
            contest.create(campaign,"検証専用・賞品なし",deadline=deadline,winners=1,
                           claim_seconds=300,gate_topic_id=topic)
            ref=ReferralManager(db,gate=GateEligibility(db,bridge))
            # Synthetic referrer in isolated test ledger, not a real reward account.
            referrer="test-referrer"
            ref.set_tier(campaign,1,"検証専用・特典なし")
            code=ref.issue(campaign,referrer)["referral_code"]
            sync=GateEntry(db,bridge)
            link=sync.prepare(campaign,"referral:"+code,referral_code=code)
            if not link["public_url"]:
                raise ValueError("TEST_PUBLIC_LINK_UNVERIFIED")
            item={"link":link["link_id"],"campaign":campaign,"expires":int(time.time())+300,"message_id":0}
            fd=os.open(manifest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            try:
                with os.fdopen(fd,"w") as stream:
                    json.dump(item,stream)
                invoke("tumblr_gate_entry_smoke")
                print("REAL_TELEGRAM_START_RECEIPT=PASS",flush=True)
                for _ in range(10):
                    sync.sync_once()
                    if db.execute("SELECT COUNT(*) FROM gate_entry_inbox WHERE state='verified'").fetchone()[0]==1:
                        break
                    time.sleep(1)
                assert db.execute("SELECT member_id,referrer_id FROM memberships").fetchall()==[(user,referrer)]
                assert db.execute("SELECT COUNT(*) FROM grants").fetchone()[0]==1
                assert db.execute("SELECT applicant_id FROM campaign_entries").fetchall()==[(user,)]
                print("REAL_GATE_ENTRY_AND_REFERRAL_ATTRIBUTION=PASS",flush=True)
                contest.clock=lambda:deadline+1
                result=contest.draw(campaign)
                assert list(result.winners)==[user] and result.participants==1
                event=contest.pending_notifications(campaign)[0]["event_id"]
                notice=deliver_notice(db,bridge,campaign,event)
                assert notice["verified"] is True
                message=notice["message_ref"]
                assert isinstance(message,str) and re.fullmatch(r"[1-9][0-9]{0,9}",message)
                item["message_id"]=int(message)
                with manifest.open("w") as stream:
                    json.dump(item,stream)
                invoke("tumblr_winner_dm_smoke")
                print("REAL_WINNER_DM_RECIPIENT_READBACK=PASS",flush=True)
                repeat=deliver_notice(db,bridge,campaign,event)
                assert repeat["verified"] is True and repeat["message_ref"]==message
                assert contest.notification_history(campaign)[0]["state"]=="verified"
                ticket=contest.issue_claim_ticket(campaign,user)
                assert contest.redeem_claim_ticket(campaign,user,ticket["claim_ticket"])["status"]=="claimed"
                print("ISOLATED_CLAIM_LEDGER=PASS",flush=True)
                print("LIVE_GATE_ACCEPTANCE=PASS",flush=True)
            finally:
                manifest.unlink(missing_ok=True)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--gate-root",required=True)
    args=parser.parse_args()
    try:
        run(args.gate_root)
    except (OSError,ValueError,RuntimeError,AssertionError,sqlite3.Error) as error:
        safe=str(error)
        print("LIVE_GATE_ACCEPTANCE=FAIL reason="+(safe if re.fullmatch(r"[A-Z0-9_]{1,120}",safe) else type(error).__name__))
        raise SystemExit(1) from None
