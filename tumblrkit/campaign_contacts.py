"""Private notification contact, separate from lottery eligibility."""
import hashlib
import hmac
import os
import re
import secrets
import smtplib
import ssl
import json
import stat
import subprocess
import time
from email.message import EmailMessage
from pathlib import Path

SENDER="campaign@hentaigay.org"
DOCKER="/usr/bin/docker"
MAIL_CONTAINER="tgtumbler-send-only-mail"
SCHEMA="""
CREATE TABLE IF NOT EXISTS campaign_notice_contacts(
 campaign_id TEXT NOT NULL REFERENCES campaign_contests(campaign_id),
 subject TEXT NOT NULL,
 method TEXT NOT NULL CHECK(method IN ('email','telegram')),
 email TEXT, telegram_user TEXT, telegram_link TEXT UNIQUE,
 verified_at INTEGER, challenge TEXT, expires_at INTEGER,
 attempts INTEGER NOT NULL DEFAULT 0, requested_at INTEGER NOT NULL,
 PRIMARY KEY(campaign_id,subject),
 CHECK(method!='telegram' OR email IS NULL)
);
CREATE TABLE IF NOT EXISTS campaign_mail_receipts(
 event_id TEXT PRIMARY KEY REFERENCES campaign_outcomes(event_id),
 address_digest TEXT NOT NULL,
 message_id TEXT NOT NULL,
 accepted_at INTEGER
);
CREATE TABLE IF NOT EXISTS campaign_email_challenge_limits(
 email_digest TEXT PRIMARY KEY, requested_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_mail_attempts(
 attempt_id INTEGER PRIMARY KEY, reserved_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS campaign_mail_attempt_time ON campaign_mail_attempts(reserved_at);
CREATE TABLE IF NOT EXISTS campaign_mail_quota_hold(
 id INTEGER PRIMARY KEY CHECK(id=1), retry_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_email_wait(
 campaign_id TEXT NOT NULL, subject TEXT NOT NULL, retry_at INTEGER NOT NULL,
 PRIMARY KEY(campaign_id,subject),
 FOREIGN KEY(campaign_id,subject) REFERENCES campaign_notice_contacts(campaign_id,subject)
);
"""

# Conservative rolling windows, independent of the provider's timezone and
# billing cycle. Confirmations and results share the same durable budget.
MAIL_DAILY_LIMIT=200
MAIL_MONTHLY_LIMIT=6000
MAIL_DAY=86400
MAIL_MONTH=31*MAIL_DAY

class MailQuotaDeferred(ValueError):
    def __init__(self,retry_at,provider_rejected=False):
        super().__init__("campaign_mail_quota_wait")
        self.retry_at=int(retry_at)
        self.provider_rejected=provider_rejected

def quota_available_at(db,now):
    hold=db.execute("SELECT retry_at FROM campaign_mail_quota_hold WHERE id=1").fetchone()
    ready=max(now,hold[0] if hold else now)
    for limit,window in ((MAIL_DAILY_LIMIT,MAIL_DAY),(MAIL_MONTHLY_LIMIT,MAIL_MONTH)):
        row=db.execute("SELECT reserved_at FROM campaign_mail_attempts WHERE reserved_at>? ORDER BY reserved_at DESC LIMIT 1 OFFSET ?",
                       (now-window,limit-1)).fetchone()
        if row:ready=max(ready,row[0]+window)
    return ready

def reserve_mail_slot(db,now):
    # Caller owns BEGIN IMMEDIATE; never release an ambiguous attempt.
    if not db.in_transaction:raise ValueError("campaign_mail_quota_transaction_required")
    retry=quota_available_at(db,now)
    if retry>now:raise MailQuotaDeferred(retry)
    db.execute("DELETE FROM campaign_mail_attempts WHERE reserved_at<=?",(now-MAIL_MONTH,))
    db.execute("INSERT INTO campaign_mail_attempts(reserved_at) VALUES(?)",(now,))

def hold_mail_quota(db,retry_at):
    db.execute("INSERT INTO campaign_mail_quota_hold VALUES(1,?) ON CONFLICT(id) DO UPDATE SET retry_at=max(retry_at,excluded.retry_at)",(retry_at,))

def _quota_rejection(code,detail):
    # Explicit negative provider reply only; no mailbox-quota or lost-response retry.
    if not isinstance(code,int) or not 400<=code<600 or not isinstance(detail,bytes):return False
    return any(term in detail.lower() for term in (b"daily sending limit",b"daily send limit",b"monthly sending limit",b"monthly send limit"))

def _raise_known_quota(host,code,detail):
    if host=="in-v3.mailjet.com" and _quota_rejection(code,detail):
        raise MailQuotaDeferred(int(time.time())+MAIL_DAY,True)


def normalize_email(value):
    if not isinstance(value,str):raise ValueError("campaign_email_invalid")
    value=value.strip()
    if len(value)>254 or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,187}[A-Za-z0-9])?\.[A-Za-z]{2,63}",value):
        raise ValueError("campaign_email_invalid")
    local,domain=value.rsplit("@",1)
    if local.startswith(".") or local.endswith(".") or ".." in value:raise ValueError("campaign_email_invalid")
    if any(x.startswith("-") or x.endswith("-") for x in domain.split(".")):raise ValueError("campaign_email_invalid")
    return local+"@"+domain.lower()

PUBLIC_PRIVACY_URL="https://tumblr.hentaigay.org/privacy"

def approved_privacy_text(env=None):
    """Only an explicitly installed, owner-controlled public policy is served."""
    env=os.environ if env is None else env
    path=Path(env.get("HOME",str(Path.home())))/".config/tgtumbler/tumblr-operation-app/campaign-privacy-policy.txt"
    try:
        parent=path.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=os.getuid() or parent.st_mode&0o077:
            return None
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o600 or not 1<=info.st_size<=32768:
                return None
            raw=stream.read(32769)
        if len(raw)>32768:return None
        text=raw.decode("utf-8").strip()
        if not text or any(ord(ch)<32 and ch not in "\n\r\t" for ch in text):
            return None
        return text
    except (OSError,UnicodeError,ValueError):
        return None

def _local_mail_config(env):
    # Owner-only opt-in. No environment credentials, arbitrary executable or
    # public relay listener. The app submits to the host's local MTA queue.
    path=Path(env.get("HOME",str(Path.home())))/".config/tgtumbler/tumblr-operation-app/mail-runtime.json"
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:return False
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        parent=path.parent.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o600 or not 1<=info.st_size<=1024 or parent.st_uid!=os.getuid() or parent.st_mode&0o077:
            raise ValueError("campaign_mail_config_unsafe")
        data=json.loads(stream.read(1025))
    if isinstance(data,dict) and data.get("transport")=="smtp_ssl":
        # Explicit private opt-in only. Use the already implemented authenticated
        # SMTP submission path; fixed official endpoints, no arbitrary hosts.
        hosts={"mailjet":"in-v3.mailjet.com","brevo":"smtp-relay.brevo.com"}
        if set(data)!={"transport","sender","provider","username","password","privacy_url"} or data.get("sender")!=SENDER:
            raise ValueError("campaign_mail_config_invalid")
        provider=data.get("provider");user=data.get("username");password=data.get("password");privacy=data.get("privacy_url")
        if (not isinstance(provider,str) or provider not in hosts
                or not isinstance(user,str) or not 1<=len(user)<=256 or any(ch.isspace() or ord(ch)<33 or ord(ch)>126 for ch in user)
                or not isinstance(password,str) or not 1<=len(password)<=512 or any(ch.isspace() or ord(ch)<33 or ord(ch)>126 for ch in password)
                or not isinstance(privacy,str) or not 1<=len(privacy)<=256):
            raise ValueError("campaign_mail_config_invalid")
        from urllib.parse import urlsplit
        parsed=urlsplit(privacy)
        if (parsed.scheme!="https" or parsed.netloc not in ("hentaigay.org","tumblr.hentaigay.org") or not parsed.path.startswith("/") or parsed.path=="/"
                or parsed.query or parsed.fragment or any(ch.isspace() or ord(ch)<32 for ch in privacy)):
            raise ValueError("campaign_mail_privacy_url_invalid")
        if privacy==PUBLIC_PRIVACY_URL and approved_privacy_text(env) is None:
            raise ValueError("campaign_mail_privacy_unpublished")
        return {"host":hosts[provider],"user":user,"password":password,"privacy_url":privacy}
    if data=={"transport":"docker_sendmail","sender":SENDER}:
        # Existing Gserver account already owns Docker access. No Docker socket
        # is mounted into the mail service; no new host privilege is granted.
        try:
            result=subprocess.run([DOCKER,"inspect","--format",
                '{{.State.Health.Status}} {{index .Config.Labels "com.gace.role"}}',
                MAIL_CONTAINER],capture_output=True,text=True,timeout=5,check=True)
            if result.stdout.strip()!="healthy tgtumbler-send-only-mail":
                raise ValueError("campaign_mail_not_connected")
        except (OSError,subprocess.SubprocessError):
            raise ValueError("campaign_mail_not_connected") from None
        return "docker_sendmail"
    if data!={"transport":"local_sendmail","sender":SENDER}:raise ValueError("campaign_mail_config_invalid")
    executable=Path("/usr/sbin/sendmail")
    if not executable.is_file() or not os.access(executable,os.X_OK):raise ValueError("campaign_mail_not_connected")
    return True

class SMTPMail:
    """Self-hosted MTA queue or legacy authenticated TLS. Acceptance != delivery."""
    def __init__(self,env=None):
        self.env=os.environ if env is None else env
    def _settings(self):
        host=self.env.get("TUMBLR_MAIL_SMTP_HOST","").strip()
        user=self.env.get("TUMBLR_MAIL_SMTP_USER","").strip()
        path=self.env.get("TUMBLR_MAIL_SMTP_PASSWORD_FILE","").strip()
        if not host or not user or not path:raise ValueError("campaign_mail_not_connected")
        p=Path(path).expanduser()
        if p.is_symlink() or not p.is_file() or p.stat().st_mode&0o077:raise ValueError("campaign_mail_not_connected")
        password=p.read_text().strip()
        if not password:raise ValueError("campaign_mail_not_connected")
        return host,user,password
    def ready(self):
        try:
            if _local_mail_config(self.env):return True
            self._settings();return True
        except (ValueError,OSError):return False
    def send(self,address,subject,text,message_id):
        local=_local_mail_config(self.env)
        msg=EmailMessage()
        msg["From"]=SENDER;msg["To"]=normalize_email(address)
        msg["Subject"]=subject;msg["Message-ID"]=message_id
        relay=local if isinstance(local,dict) else None
        if relay:
            text=text+"\n\nプライバシーポリシー："+relay["privacy_url"]
        msg.set_content(text)
        if local and not relay:
            # Fixed binary and envelope sender; no shell, no user-controlled args.
            # Return code 0 means local queue acceptance, not remote delivery.
            command=["/usr/sbin/sendmail","-i","-f",SENDER,"--",normalize_email(address)]
            if local=="docker_sendmail":
                command=[DOCKER,"exec","-i","--user","nobody:nogroup",MAIL_CONTAINER,*command]
            try:
                subprocess.run(command,input=msg.as_bytes(),stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,timeout=15,check=True)
            except (OSError,subprocess.SubprocessError):raise OSError("campaign_mail_not_accepted") from None
            return
        host,user,password=(relay["host"],relay["user"],relay["password"]) if relay else self._settings()
        with smtplib.SMTP_SSL(host,465,timeout=10,context=ssl.create_default_context()) as smtp:
            smtp.login(user,password)
            try:
                rejected=smtp.send_message(msg)
            except smtplib.SMTPRecipientsRefused as exc:
                if len(exc.recipients)==1 and msg["To"] in exc.recipients:
                    _raise_known_quota(host,*exc.recipients[msg["To"]])
                raise
            except (smtplib.SMTPDataError,smtplib.SMTPSenderRefused) as exc:
                _raise_known_quota(host,exc.smtp_code,exc.smtp_error)
                raise
            if rejected:
                if len(rejected)==1 and msg["To"] in rejected:
                    _raise_known_quota(host,*rejected[msg["To"]])
                raise OSError("campaign_mail_not_accepted")

    def lookup_queued(self,address,message_id):
        """Confirm only a unique, exact, still-observable local queue acceptance."""
        if not isinstance(message_id,str) or not re.fullmatch(r"<result-[0-9a-f]{64}@hentaigay\.org>",message_id):return False
        try:
            address=normalize_email(address)
            if _local_mail_config(self.env)!="docker_sendmail":return False
            import time
            deadline=time.monotonic()+10
            prefix=[DOCKER,"exec",MAIL_CONTAINER]
            def read(args):
                remaining=deadline-time.monotonic()
                if remaining<=0:raise TimeoutError
                return subprocess.run(prefix+args,capture_output=True,timeout=remaining,check=True).stdout
            output=read(["/usr/sbin/postqueue","-j"])
            if len(output)>4*1024*1024:return False
            matched=0
            seen=set()
            for line in output.splitlines():
                row=json.loads(line)
                if not isinstance(row,dict):return False
                if row.get("sender")!=SENDER:continue
                recipients=row.get("recipients")
                if not isinstance(recipients,list):return False
                if len(recipients)!=1 or not isinstance(recipients[0],dict) or recipients[0].get("address")!=address:continue
                qid=row.get("queue_id")
                if not isinstance(qid,str) or not re.fullmatch(r"[A-Za-z0-9]{5,64}",qid) or qid in seen:return False
                seen.add(qid)
                headers=read(["/usr/sbin/postcat","-q","-h",qid])
                if len(headers)>65536:return False
                lines=headers.splitlines()
                values=[]
                for i,header in enumerate(lines):
                    if header.lower().startswith(b"message-id:"):
                        parts=[header.split(b":",1)[1].strip()]
                        for continuation in lines[i+1:]:
                            if not continuation.startswith((b" ",b"\t")):break
                            parts.append(continuation.strip())
                        values.append(b" ".join(parts).strip())
                if values==[message_id.encode("ascii")]:matched+=1
                elif message_id.encode("ascii") in values:return False
                if matched>1:return False
            return matched==1
        except (OSError,subprocess.SubprocessError,ValueError,TypeError):return False

def get(db,campaign,subject):
    row=db.execute("SELECT method,email,telegram_user,telegram_link,verified_at,challenge,expires_at,attempts,requested_at FROM campaign_notice_contacts WHERE campaign_id=? AND subject=?",(campaign,subject)).fetchone()
    return dict(zip(("method","email","telegram_user","telegram_link","verified_at","challenge","expires_at","attempts","requested_at"),row)) if row else None

def for_applicant(db,campaign,applicant):
    row=db.execute("SELECT subject FROM campaign_channel_evidence WHERE campaign_id=? AND applicant_id=? AND channel='tumblr'",(campaign,applicant)).fetchone()
    return get(db,campaign,row[0]) if row else None

def uses_contact_choice(db,campaign,applicant):
    """Legacy Telegram applicants keep their direct DM; new duals choose."""
    from tumblrkit import campaign_channels as c
    if applicant.startswith("tumblr:"):return True
    return c.confirmed_flow(db,campaign) and c.cohort(db,campaign,applicant)=="both"


def _editable(db,campaign,subject):
    from tumblrkit import campaign_channels as c
    from tumblrkit.campaign_runtime import result_mode
    from tumblrkit.campaign_retention import closed_for_contacts
    if closed_for_contacts(db,campaign):raise ValueError("campaign_contact_locked")
    applicant=c.applicant_for_tumblr(db,campaign,subject)
    row=db.execute("SELECT state FROM campaign_contests WHERE campaign_id=?",(campaign,)).fetchone()
    if not applicant or not row or row[0]=="closed" or result_mode(db,campaign)!="self_check" or c.cohort(db,campaign,applicant)!=("both" if c.confirmed_flow(db,campaign) else "tumblr"):
        raise ValueError("campaign_contact_not_available")
    if db.execute("SELECT 1 FROM campaign_notification_authorizations a JOIN campaign_outcomes o ON o.event_id=a.event_id WHERE o.campaign_id=? AND o.applicant_id=?",(campaign,applicant)).fetchone() or db.execute("SELECT 1 FROM campaign_notifications n JOIN campaign_outcomes o ON o.event_id=n.event_id WHERE o.campaign_id=? AND o.applicant_id=? AND n.state!='pending'",(campaign,applicant)).fetchone():
        raise ValueError("campaign_contact_locked")
    return applicant

def _challenge(db,campaign,subject,code):
    key=db.execute("SELECT result_secret FROM campaign_result_modes WHERE campaign_id=?",(campaign,)).fetchone()[0]
    return hmac.new(bytes.fromhex(key),(subject+":"+code).encode(),hashlib.sha256).hexdigest()

def choose_email(db,campaign,subject,email,now,mail,*,expected_wait=None):
    email=normalize_email(email)
    code=secrets.token_urlsafe(9)
    deferred=None
    with db:
        db.execute("BEGIN IMMEDIATE")
        old=get(db,campaign,subject)
        wait=db.execute("SELECT retry_at FROM campaign_email_wait WHERE campaign_id=? AND subject=?",(campaign,subject)).fetchone()
        if expected_wait is not None:
            if not old or old["method"]!="email" or old["email"]!=email or old["requested_at"]!=expected_wait[0] or not wait or wait[0]!=expected_wait[1]:
                return "stale"
            if wait[0]>now:return "quota_wait"
            try:_editable(db,campaign,subject)
            except ValueError:
                db.execute("DELETE FROM campaign_email_wait WHERE campaign_id=? AND subject=?",(campaign,subject))
                return "stale"
        else:
            _editable(db,campaign,subject)
        if old and old["method"]=="email" and old["email"]==email and old["verified_at"] is not None:return "verified"
        if expected_wait is None and wait and wait[0]>now and old and old["method"]=="email" and old["email"]==email:return "quota_wait"
        if expected_wait is None and old and now-old["requested_at"]<60:raise ValueError("campaign_contact_rate_limit")
        ready=mail.ready()
        if expected_wait is not None and not ready:return "unconfigured"
        digest=hashlib.sha256(email.casefold().encode()).hexdigest()
        if ready:
            previous=db.execute("SELECT requested_at FROM campaign_email_challenge_limits WHERE email_digest=?",(digest,)).fetchone()
            if previous and now-previous[0]<120:
                if expected_wait is None:raise ValueError("campaign_contact_rate_limit")
                db.execute("UPDATE campaign_email_wait SET retry_at=? WHERE campaign_id=? AND subject=?",(previous[0]+120,campaign,subject))
                return "quota_wait"
            try:reserve_mail_slot(db,now)
            except MailQuotaDeferred as exc:deferred=exc.retry_at
            if deferred is None:
                db.execute("INSERT INTO campaign_email_challenge_limits VALUES(?,?) ON CONFLICT(email_digest) DO UPDATE SET requested_at=excluded.requested_at",(digest,now))
        challenge=_challenge(db,campaign,subject,code) if ready and deferred is None else None
        db.execute("INSERT INTO campaign_notice_contacts(campaign_id,subject,method,email,challenge,expires_at,requested_at) VALUES(?,?,'email',?,?,?,?) ON CONFLICT(campaign_id,subject) DO UPDATE SET method='email',email=excluded.email,telegram_user=NULL,telegram_link=NULL,verified_at=NULL,challenge=excluded.challenge,expires_at=excluded.expires_at,attempts=0,requested_at=excluded.requested_at",(campaign,subject,email,challenge,now+600 if challenge else None,now))
        db.execute("DELETE FROM campaign_email_wait WHERE campaign_id=? AND subject=?",(campaign,subject))
        if deferred is not None:
            db.execute("INSERT INTO campaign_email_wait VALUES(?,?,?)",(campaign,subject,deferred))
    if deferred is not None:return "quota_wait"
    if not ready:return "unconfigured"
    try:mail.send(email,"メール通知先の確認","確認コード："+code+"\n10分以内に応募ページへ入力してください。",f"<verify-{secrets.token_hex(16)}@hentaigay.org>")
    except MailQuotaDeferred as exc:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if exc.provider_rejected:hold_mail_quota(db,exc.retry_at)
            changed=db.execute("UPDATE campaign_notice_contacts SET challenge=NULL,expires_at=NULL WHERE campaign_id=? AND subject=? AND method='email' AND email=? AND challenge=? AND verified_at IS NULL",(campaign,subject,email,challenge)).rowcount
            if changed:db.execute("INSERT INTO campaign_email_wait VALUES(?,?,?) ON CONFLICT(campaign_id,subject) DO UPDATE SET retry_at=excluded.retry_at",(campaign,subject,exc.retry_at))
        return "quota_wait"
    except (OSError,smtplib.SMTPException,ValueError):return "send_unknown"
    return "code_sent"

def deliver_waiting_confirmation(db,mail,now=None):
    """One previously requested confirmation; issue the code only at send time."""
    now=int(time.time()) if now is None else int(now)
    # Old campaigns retained automatic Telegram routing after a merge; new
    # confirmed-flow dual applicants may expressly select email.
    with db:
        db.execute("DELETE FROM campaign_email_wait WHERE EXISTS(SELECT 1 FROM campaign_channel_evidence v WHERE v.campaign_id=campaign_email_wait.campaign_id AND v.subject=campaign_email_wait.subject AND v.channel='tumblr' AND v.applicant_id NOT LIKE 'tumblr:%' AND NOT EXISTS(SELECT 1 FROM campaign_channel_draw_modes m JOIN campaign_result_modes r ON r.campaign_id=m.campaign_id WHERE m.campaign_id=v.campaign_id AND m.mode='channel_bonus' AND r.mode='self_check'))")
    if quota_available_at(db,now)>now:return None
    row=db.execute("SELECT w.campaign_id,w.subject,c.email,c.requested_at,w.retry_at FROM campaign_email_wait w JOIN campaign_notice_contacts c ON c.campaign_id=w.campaign_id AND c.subject=w.subject WHERE w.retry_at<=? AND c.method='email' AND c.verified_at IS NULL ORDER BY w.retry_at,c.requested_at,w.campaign_id,w.subject LIMIT 1",(now,)).fetchone()
    if row is None:return None
    campaign,subject,email,requested,retry_at=row
    return choose_email(db,campaign,subject,email,now,mail,expected_wait=(requested,retry_at))

def confirm_email(db,campaign,subject,code,now):
    if not isinstance(code,str) or not re.fullmatch(r"[A-Za-z0-9_-]{12}",code):return False
    with db:
        db.execute("BEGIN IMMEDIATE");_editable(db,campaign,subject)
        old=get(db,campaign,subject)
        if not old or old["method"]!="email" or not old["challenge"] or old["expires_at"]<=now or old["attempts"]>=5:return False
        db.execute("UPDATE campaign_notice_contacts SET attempts=attempts+1 WHERE campaign_id=? AND subject=?",(campaign,subject))
        if not hmac.compare_digest(old["challenge"],_challenge(db,campaign,subject,code)):return False
        db.execute("UPDATE campaign_notice_contacts SET verified_at=?,challenge=NULL,expires_at=NULL WHERE campaign_id=? AND subject=?",(now,campaign,subject))
        return True

def choose_telegram(db,campaign,subject,now,telegram):
    from tumblrkit.gate_entry_runtime import campaign_topic
    topic=campaign_topic(db,campaign)
    with db:
        db.execute("BEGIN IMMEDIATE");applicant=_editable(db,campaign,subject)
        old=get(db,campaign,subject)
        db.execute("DELETE FROM campaign_email_wait WHERE campaign_id=? AND subject=?",(campaign,subject))
        from tumblrkit import campaign_channels as c
        if c.confirmed_flow(db,campaign) and c.cohort(db,campaign,applicant)=="both":
            # The linked Telegram account already has verified membership and
            # identity. No redundant Bot linking or email is necessary.
            db.execute("INSERT INTO campaign_notice_contacts(campaign_id,subject,method,telegram_user,verified_at,requested_at) VALUES(?,?,'telegram',?,?,?) ON CONFLICT(campaign_id,subject) DO UPDATE SET method='telegram',telegram_user=excluded.telegram_user,verified_at=excluded.verified_at,requested_at=excluded.requested_at,email=NULL,telegram_link=NULL,challenge=NULL,expires_at=NULL,attempts=0",(campaign,subject,applicant,now,now))
            return None
        if old and old["method"]=="telegram" and old["verified_at"] is not None:return None
        if old and old["method"]=="telegram" and old["telegram_link"] and now<old["expires_at"]:
            link=old["telegram_link"]
        else:
            if old and now-old["requested_at"]<60:raise ValueError("campaign_contact_rate_limit")
            link=secrets.token_urlsafe(18)
            db.execute("INSERT INTO campaign_notice_contacts(campaign_id,subject,method,telegram_link,expires_at,requested_at) VALUES(?,?,'telegram',?,?,?) ON CONFLICT(campaign_id,subject) DO UPDATE SET method='telegram',email=NULL,telegram_user=NULL,telegram_link=excluded.telegram_link,verified_at=NULL,challenge=NULL,expires_at=excluded.expires_at,attempts=0,requested_at=excluded.requested_at",(campaign,subject,link,now+600,now))
        from tumblrkit.campaign_retention import remember_bridge_link
        remember_bridge_link(db,campaign,topic,link)
    if not callable(getattr(telegram,"supports_notification_contact",None)) or not telegram.supports_notification_contact(topic):return ""
    reply=telegram.prepare_notification(topic,link)
    url="https://t.me/GayBBS_bot?start=tc_"+link
    if not isinstance(reply,dict) or reply.get("verified") is not True or reply.get("public_url")!=url:raise ValueError("campaign_notification_link_unverified")
    return url

def confirm_telegram(db,campaign,subject,now,telegram):
    from tumblrkit.gate_entry_runtime import campaign_topic
    from tumblrkit.campaign_channels import USER
    old=get(db,campaign,subject)
    if not old or old["method"]!="telegram" or not old["telegram_link"]:return False
    if old["verified_at"] is not None:return True
    if now>=old["expires_at"]:return False
    topic=campaign_topic(db,campaign)
    if not callable(getattr(telegram,"notification_contact",None)):return False
    result=telegram.notification_contact(topic,old["telegram_link"])
    row=result.get("recipient") if isinstance(result,dict) and result.get("verified") is True else None
    if not isinstance(row,dict) or not isinstance(row.get("user_id"),str) or not USER.fullmatch(row["user_id"]) or type(row.get("opened_at")) is not int or not old["requested_at"]<=row["opened_at"]<old["expires_at"]:return False
    with db:
        db.execute("BEGIN IMMEDIATE");_editable(db,campaign,subject)
        changed=db.execute("UPDATE campaign_notice_contacts SET telegram_user=?,verified_at=? WHERE campaign_id=? AND subject=? AND method='telegram' AND telegram_link=? AND verified_at IS NULL",(row["user_id"],now,campaign,subject,old["telegram_link"])).rowcount
        return changed==1

def neutral_message(db,campaign):
    from tumblrkit.campaign_participant import ORIGIN,_public_link
    from urllib.parse import urlencode
    title=db.execute("SELECT name FROM campaigns WHERE id=?",(campaign,)).fetchone()[0]
    return "企画「"+title+"」の抽選結果を確認できます。\nTumblrにログインして、抽選結果をご確認ください。\n"+ORIGIN+"/participate?"+urlencode({"link":_public_link(db,campaign)})

class EmailResultNotice:
    def __init__(self,db,mail,address):
        self.db,self.mail,self.address=db,mail,address
        self.digest=hashlib.sha256(address.encode()).hexdigest()
    def publish(self,event,campaign,user,outcome):
        if outcome!="result":raise ValueError("campaign_notice_invalid")
        message_id="<result-"+event+"@hentaigay.org>"
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            existing=self.db.execute("SELECT 1 FROM campaign_mail_receipts WHERE event_id=?",(event,)).fetchone()
            if existing is None:
                reserve_mail_slot(self.db,int(time.time()))
                self.db.execute("INSERT INTO campaign_mail_receipts VALUES(?,?,?,NULL)",(event,self.digest,message_id))
        if existing is not None:return {"message_ref":self.lookup(event)}
        self.mail.send(self.address,"プレゼントキャンペーン抽選結果のお知らせ",neutral_message(self.db,campaign),message_id)
        with self.db:self.db.execute("UPDATE campaign_mail_receipts SET accepted_at=? WHERE event_id=? AND address_digest=?",(int(time.time()),event,self.digest))
        return {"message_ref":message_id}
    def lookup(self,event):
        row=self.db.execute("SELECT message_id,accepted_at FROM campaign_mail_receipts WHERE event_id=? AND address_digest=?",(event,self.digest)).fetchone()
        if not row:return None
        message_id,accepted=row
        if accepted is not None:return message_id
        # A lost submit response is not permission to send again. Confirm only
        # an exact existing Postfix entry; absence never proves non-delivery.
        lookup=getattr(self.mail,"lookup_queued",None)
        if not callable(lookup) or lookup(self.address,message_id) is not True:return None
        import time
        with self.db:
            self.db.execute("UPDATE campaign_mail_receipts SET accepted_at=? WHERE event_id=? AND address_digest=? AND message_id=? AND accepted_at IS NULL",(int(time.time()),event,self.digest,message_id))
        row=self.db.execute("SELECT message_id FROM campaign_mail_receipts WHERE event_id=? AND address_digest=? AND accepted_at IS NOT NULL",(event,self.digest)).fetchone()
        return row[0] if row else None
    def readback(self,event,reference):return self.lookup(event)==reference
