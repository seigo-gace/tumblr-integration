"""Bounded live integration acceptance through the existing resident test account.

No public post, real prize, real campaign ledger mutation, new authentication
or arbitrary recipient. The clock is advanced only in the isolated test DB
to exercise draw and claim without waiting for a real deadline.
"""
import argparse
import hashlib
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


def run(gate_root, gate_topic, referrer_id=None, *, notification_only=False):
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
    # The GATE owner chooses its registered topic; Tumblr only uses the
    # authenticated owner contract and never queries the provider database.
    topic=gate_topic
    if not isinstance(topic,str) or not re.fullmatch(r"[1-9][0-9]{0,12}",topic):
        raise ValueError("TEST_GATE_TOPIC_INVALID")
    if notification_only:
        if referrer_id is not None or not bridge.supports_notification_contact(topic):
            raise ValueError("TEST_NOTIFICATION_CONTACT_UNAVAILABLE")
    elif not bridge.campaign_capabilities(topic) or bridge.perform(
            "telegram.check_membership",topic+":"+user,{}).get("verified") is not True:
        raise ValueError("TEST_ACCOUNT_NOT_APPROVED_MEMBER")
    # A referral test needs a distinct actual authorized GATE identity.
    # A made-up referrer must never become evidence of real attribution.
    if referrer_id is not None and (
            not re.fullmatch(r"[1-9][0-9]{0,12}",referrer_id) or referrer_id==user
            or bridge.perform("telegram.check_membership",topic+":"+referrer_id,{}).get("verified") is not True):
        raise ValueError("TEST_REFERRER_NOT_VERIFIED")
    manifest=secret_dir/"tumblr-e2e.json"
    if manifest.exists() or manifest.is_symlink():
        raise ValueError("TEST_MANIFEST_ALREADY_EXISTS")
    def invoke(action):
        result=subprocess.run(["python3","-B",str(gate_root/"scripts/userbot_test_client.py"),action],
            cwd=gate_root,text=True,capture_output=True,timeout=45)
        if result.returncode or "USERBOT_TEST_RESULT=PASS" not in result.stdout:
            code=re.search(r"USERBOT_TEST_ERROR=([A-Z0-9_]+)",result.stdout)
            raise RuntimeError("TEST_RESIDENT_"+(code.group(1) if code else "UNVERIFIED"))
    if notification_only:
        return run_notification_only(bridge,topic,user,manifest,invoke)
    with tempfile.TemporaryDirectory(prefix="tumblr-private-e2e-") as tmp:
        with closing(connect(str(Path(tmp)/"test.sqlite"))) as db:
            campaign="TEST-no-prize-"+secrets.token_hex(6)
            deadline=int(time.time())+120
            contest=CampaignContest(db)
            contest.create(campaign,"検証専用・賞品なし",deadline=deadline,winners=1,
                           claim_seconds=300,gate_topic_id=topic,campaign_title=campaign)
            ref=ReferralManager(db,gate=GateEligibility(db,bridge))
            referrer=referrer_id
            code=None
            if referrer is not None:
                ref.set_tier(campaign,1,"検証専用・特典なし")
                code=ref.issue(campaign,referrer)["referral_code"]
            sync=GateEntry(db,bridge)
            link=sync.prepare(campaign,"referral:"+code if code else "campaign-entry",referral_code=code)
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
                assert db.execute("SELECT applicant_id FROM campaign_entries").fetchall()==[(user,)]
                print("REAL_GATE_ENTRY_EXISTING_MEMBER=PASS",flush=True)
                if referrer is not None:
                    assert db.execute("SELECT member_id,referrer_id FROM memberships").fetchall()==[(user,referrer)]
                    assert db.execute("SELECT COUNT(*) FROM grants").fetchone()[0]==1
                    print("REAL_VERIFIED_REFERRER_ATTRIBUTION=PASS",flush=True)
                else:
                    assert db.execute("SELECT COUNT(*) FROM memberships").fetchone()[0]==0
                    print("REAL_REFERRER_ATTRIBUTION=NOT_VERIFIED_NO_DISTINCT_IDENTITY",flush=True)
                contest.clock=lambda:deadline+1
                result=contest.draw(campaign)
                assert list(result.winners)==[user] and result.participants==1
                event=contest.pending_notifications(campaign)[0]["event_id"]
                # The real notification owner issues the one-time capability.
                # Retain it only in this test process for isolated ledger proof;
                # never issue a second ticket or print the capability.
                from urllib.parse import urlsplit,parse_qs
                issued=[]
                receipt_digests=[]
                send=bridge.winner_dm
                def capture_test_ticket(destination,recipient,operation,text):
                    if (destination,recipient,operation)!=(topic,user,event):
                        raise ValueError("TEST_NOTICE_BINDING_INVALID")
                    url=text.split("受取フォーム：",1)[1]
                    ticket=parse_qs(urlsplit(url).query).get("ticket",[])
                    if len(ticket)!=1:raise ValueError("TEST_CLAIM_LINK_INVALID")
                    issued.append(ticket[0])
                    receipt_digests.append(hashlib.sha256(text.encode("utf-8")).hexdigest())
                    return send(destination,recipient,operation,text)
                bridge.winner_dm=capture_test_ticket
                try:
                    notice=deliver_notice(db,bridge,campaign,event)
                finally:
                    bridge.winner_dm=send
                assert notice["verified"] is True
                message=notice["message_ref"]
                assert isinstance(message,str) and re.fullmatch(r"[1-9][0-9]{0,9}",message)
                item["message_id"]=int(message)
                assert len(receipt_digests)==1
                item["receipt_digest"]=receipt_digests[0]
                with manifest.open("w") as stream:
                    json.dump(item,stream)
                invoke("tumblr_winner_dm_smoke")
                print("REAL_WINNER_DM_RECIPIENT_READBACK=PASS",flush=True)
                repeat=deliver_notice(db,bridge,campaign,event)
                assert repeat["verified"] is True and repeat["message_ref"]==message
                assert contest.notification_history(campaign)[0]["state"]=="verified"
                assert len(issued)==1
                assert contest.redeem_claim_ticket(campaign,user,issued.pop())["status"]=="claimed"
                print("ISOLATED_CLAIM_LEDGER=PASS; CLAIMANT_SIDE_FORM=NOT_VERIFIED",flush=True)
                print("BOUNDED_EXISTING_MEMBER_GATE_AND_DM=PASS",flush=True)
            finally:
                manifest.unlink(missing_ok=True)

def run_notification_only(bridge,topic,user,manifest,invoke):
    from tumblrkit import campaign_channels as channels, campaign_contacts as contacts
    from tumblrkit.gate_entry_runtime import deliver_authorized_notice
    # Synthetic Tumblr identity is used only in this disposable local database.
    # It is not proof of real Tumblr OAuth/following or an actual prize.
    with tempfile.TemporaryDirectory(prefix="tumblr-private-notice-e2e-") as tmp:
        with closing(connect(str(Path(tmp)/"test.sqlite"))) as db:
            campaign="TEST-no-prize-"+secrets.token_hex(6)
            now=int(time.time())
            deadline=now+120
            contest=CampaignContest(db,clock=lambda:now)
            contest.create(campaign,"検証専用・賞品なし",deadline=deadline,winners=1,
                claim_seconds=300,gate_topic_id=topic,campaign_title=campaign,
                entry_mode="channels",owner_blog="owner",result_mode="self_check",
                channel_counts={"tumblr":1,"telegram":0,"both":0})
            from tumblrkit.campaign_participant import public_url
            public_url(db,campaign)  # create the isolated campaign link before notice construction
            subject="t:ContactFixture001"
            applicant="tumblr:"+subject
            if channels.record_tumblr(db,campaign,{"subject":subject,"blog_name":"example",
                "followed":True,"earliest_follow_at":now,"observed_at":now},now)["qualified"] is not True:
                raise ValueError("TEST_FIXTURE_ENTRY_INVALID")
            url=contacts.choose_telegram(db,campaign,subject,now,bridge)
            contact=contacts.get(db,campaign,subject)
            link=contact["telegram_link"]
            if url!="https://t.me/GayBBS_bot?start=tc_"+link:
                raise ValueError("TEST_NOTIFICATION_LINK_INVALID")
            item={"link":link,"campaign":campaign,"expires":int(time.time())+300,
                "message_id":0,"notification_only":True}
            fd=os.open(manifest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            try:
                with os.fdopen(fd,"w") as stream:
                    json.dump(item,stream)
                invoke("tumblr_gate_entry_smoke")
                for _ in range(10):
                    if contacts.confirm_telegram(db,campaign,subject,int(time.time()),bridge):
                        break
                    time.sleep(1)
                contact=contacts.get(db,campaign,subject)
                if contact["verified_at"] is None or contact["telegram_user"]!=user:
                    raise ValueError("TEST_NOTIFICATION_RECIPIENT_MISMATCH")
                assert channels.cohort(db,campaign,applicant)=="tumblr"
                assert db.execute("SELECT applicant_id FROM campaign_entries").fetchall()==[(applicant,)]
                print("REAL_TELEGRAM_NOTIFICATION_CONTACT=PASS; ISOLATED_ELIGIBILITY_UNCHANGED=PASS",flush=True)
                contest.clock=lambda:deadline+1
                assert list(contest.draw(campaign).winners)==[applicant]
                ids=contest.winner_notice_preview(campaign)["notice_ids"]
                assert len(ids)==1
                contest.authorize_winner_notices(campaign,ids)
                notice=deliver_authorized_notice(db,bridge)
                assert notice and notice["verified"] is True
                message=notice["message_ref"]
                assert isinstance(message,str) and re.fullmatch(r"[1-9][0-9]{0,9}",message)
                item["message_id"]=int(message)
                item["receipt_digest"]=hashlib.sha256(contacts.neutral_message(db,campaign).encode()).hexdigest()
                with manifest.open("w") as stream:
                    json.dump(item,stream)
                invoke("tumblr_winner_dm_smoke")
                assert deliver_authorized_notice(db,bridge) is None
                assert deliver_notice(db,bridge,campaign,ids[0])["message_ref"]==message
                print("REAL_NEUTRAL_TELEGRAM_DM_RECIPIENT_READBACK=PASS; DEDUP=PASS",flush=True)
                print("TUMBLR_PROVIDER=FIXTURE_ONLY; PUBLICATION=ZERO; REAL_PRIZE=ZERO",flush=True)
            finally:
                manifest.unlink(missing_ok=True)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--gate-root",required=True)
    parser.add_argument("--gate-topic",required=True)
    parser.add_argument("--referrer-id")
    parser.add_argument("--notification-only",action="store_true")
    args=parser.parse_args()
    try:
        run(args.gate_root,args.gate_topic,args.referrer_id,notification_only=args.notification_only)
    except (OSError,ValueError,RuntimeError,AssertionError,sqlite3.Error) as error:
        safe=str(error)
        print("LIVE_GATE_ACCEPTANCE=FAIL reason="+(safe if re.fullmatch(r"[A-Z0-9_]{1,120}",safe) else type(error).__name__))
        raise SystemExit(1) from None
