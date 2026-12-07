import tempfile
import unittest
from pathlib import Path
from tumblrkit.core import connect
from tumblrkit.campaign_runtime import CampaignContest
from tumblrkit import campaign_channels as c, campaign_contacts as contacts
from tumblrkit.campaign_participant import public_url,_contact_panel
from tumblrkit.gate_entry_runtime import deliver_notice,deliver_authorized_notice

class MailFixture:
    def __init__(self,ready=True):self.connected=ready;self.sent=[]
    def ready(self):return self.connected
    def send(self,address,subject,text,message_id):self.sent.append((address,subject,text,message_id))

class TelegramFixture:
    def __init__(self):self.link=None;self.user=None;self.sent={}
    def supports_notification_contact(self,topic):return topic=="100"
    def prepare_notification(self,topic,link):
        self.link=link;return {"verified":True,"public_url":"https://t.me/GayBBS_bot?start=tc_"+link}
    def notification_contact(self,topic,link):
        return {"verified":True,"recipient":{"user_id":self.user,"opened_at":1002}} if self.user and link==self.link else {"verified":False}
    def notification_dm(self,topic,user,link,event,text):
        assert user==self.user and link==self.link and event not in self.sent
        self.sent[event]=text
        return {"verified":True,"message_id":"101"}
    def winner_readback(self,topic,user,event,reference=None):
        return {"verified":event in self.sent,"message_id":"101"}

class ContactTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=connect(str(Path(self.tmp.name)/"ledger.sqlite"));self.addCleanup(self.db.close)
        self.now=1000
        self.owner=CampaignContest(self.db,clock=lambda:self.now)
        self.owner.create("test","賞品",deadline=1100,winners=1,claim_seconds=60,gate_topic_id="100",
             entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":1,"telegram":0,"both":0},result_mode="self_check")
        self.url=public_url(self.db,"test")
        self.subjects=["t:ContactFixture001","t:ContactFixture002"]
        for subject in self.subjects:
            self.assertTrue(c.record_tumblr(self.db,"test",{"subject":subject,"blog_name":"example","followed":True,"earliest_follow_at":1000,"observed_at":1001},1001)["qualified"])
    def test_email_telegram_choices_and_all_result_notices(self):
        email,telegram=self.subjects
        mail=MailFixture();tg=TelegramFixture()
        self.assertIn('type="radio"',_contact_panel(self.db,"test",email,self.url[-24:],1001))
        self.assertEqual(contacts.choose_email(self.db,"test",email,"fixture@example.com",1001,mail),"code_sent")
        code=mail.sent[0][2].split("確認コード：")[1].splitlines()[0]
        self.assertFalse(contacts.confirm_email(self.db,"test",email,"a"*12,1002))
        self.assertTrue(contacts.confirm_email(self.db,"test",email,code,1003))
        self.assertTrue(contacts.choose_telegram(self.db,"test",telegram,1001,tg).startswith("https://t.me/"))
        self.assertFalse(contacts.confirm_telegram(self.db,"test",telegram,1002,tg))
        tg.user="42"
        self.assertTrue(contacts.confirm_telegram(self.db,"test",telegram,1003,tg))
        for subject in self.subjects:self.assertEqual(c.cohort(self.db,"test","tumblr:"+subject),"tumblr")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM campaign_entries").fetchone()[0],2)
        self.now=1101
        self.owner.draw("test")
        preview=self.owner.winner_notice_preview("test",mail=mail)
        self.assertEqual(len(preview["notice_ids"]),2)
        self.owner.authorize_winner_notices("test",preview["notice_ids"],mail=mail)
        for _ in range(2):self.assertTrue(deliver_authorized_notice(self.db,tg,mail=mail)["verified"])
        self.assertIsNone(deliver_authorized_notice(self.db,tg,mail=mail))
        self.assertEqual(len(mail.sent),2)
        self.assertEqual(len(tg.sent),1)
        self.assertEqual(mail.sent[-1][2],next(iter(tg.sent.values())))
        self.assertIn(self.url,mail.sent[-1][2]);self.assertNotIn("当選",mail.sent[-1][2])
        self.assertIn("Tumblrにログインして、抽選結果をご確認ください。",mail.sent[-1][2])
        self.assertNotIn("本人認証",mail.sent[-1][2])
        self.assertNotIn("本人承認",mail.sent[-1][2])
        self.assertIn("メールサーバー受付済み（到達未確認）",[x["label"] for x in self.owner.winner_notice_preview("test",mail=mail)["items"]])
        for event in preview["notice_ids"]:self.assertTrue(deliver_notice(self.db,tg,"test",event,mail=mail)["verified"])
        self.assertEqual(len(mail.sent),2);self.assertEqual(len(tg.sent),1)
    def test_mail_readiness_checked_once_per_preview_and_no_false_delivery(self):
        from unittest.mock import Mock
        mail=MailFixture()
        for index,subject in enumerate(self.subjects):
            self.assertEqual(contacts.choose_email(self.db,"test",subject,f"fixture{index}@example.com",1001,mail),"code_sent")
            code=mail.sent[-1][2].split("確認コード：")[1].splitlines()[0]
            self.assertTrue(contacts.confirm_email(self.db,"test",subject,code,1003))
        self.now=1101
        self.owner.draw("test")
        mail.ready=Mock(return_value=False)
        preview=self.owner.winner_notice_preview("test",mail=mail)
        self.assertEqual(preview["notice_ids"],[])
        self.assertEqual([x["label"] for x in preview["items"]],["メール送信基盤未接続"]*2)
        mail.ready.assert_called_once_with()
        mail.ready=Mock(return_value=True)
        preview=self.owner.winner_notice_preview("test",mail=mail)
        self.assertEqual(len(preview["notice_ids"]),2)
        mail.ready.assert_called_once_with()
        self.assertTrue(all(x["state"]=="pending" for x in preview["items"]))

    def test_unconfigured_mail_never_claims_verification(self):
        mail=MailFixture(False);subject=self.subjects[0]
        self.assertEqual(contacts.choose_email(self.db,"test",subject,"fixture@example.com",1001,mail),"unconfigured")
        self.assertEqual(mail.sent,[])
        self.assertIsNone(contacts.get(self.db,"test",subject)["verified_at"])
        self.now=1101;self.owner.draw("test")
        self.assertEqual(self.owner.winner_notice_preview("test",mail=mail)["notice_ids"],[])
    def test_self_hosted_mail_queue_uses_fixed_domain_and_no_shell(self):
        from unittest.mock import patch
        from email import message_from_bytes
        from subprocess import CalledProcessError
        with patch("tumblrkit.campaign_contacts._local_mail_config",return_value=True),patch("tumblrkit.campaign_contacts.subprocess.run") as run:
            mail=contacts.SMTPMail({})
            self.assertTrue(mail.ready())
            mail.send("fixture@example.com","通知","結果案内","<fixture@hentaigay.org>")
            args,kw=run.call_args
            self.assertEqual(args[0],["/usr/sbin/sendmail","-i","-f","campaign@hentaigay.org","--","fixture@example.com"])
            self.assertTrue(kw["check"])
            self.assertNotIn("shell",kw)
            msg=message_from_bytes(kw["input"])
            self.assertEqual(msg["From"],"campaign@hentaigay.org")
            self.assertEqual(msg["To"],"fixture@example.com")
            run.side_effect=CalledProcessError(1,args[0])
            with self.assertRaises(OSError):mail.send("fixture@example.com","通知","結果案内","<fixture@hentaigay.org>")

    def test_docker_send_only_uses_fixed_container_and_unprivileged_submitter(self):
        from unittest.mock import patch
        from email import message_from_bytes
        with patch("tumblrkit.campaign_contacts._local_mail_config",return_value="docker_sendmail"),patch("tumblrkit.campaign_contacts.subprocess.run") as run:
            mail=contacts.SMTPMail({})
            mail.send("fixture@example.com","通知","結果案内","<fixture@hentaigay.org>")
            args,kw=run.call_args
            self.assertEqual(args[0],["/usr/bin/docker","exec","-i","--user","nobody:nogroup","tgtumbler-send-only-mail","/usr/sbin/sendmail","-i","-f","campaign@hentaigay.org","--","fixture@example.com"])
            self.assertNotIn("shell",kw)
            self.assertEqual(message_from_bytes(kw["input"])["From"],contacts.SENDER)
            run.side_effect=OSError("docker absent")
            with self.assertRaises(OSError):mail.send("fixture@example.com","通知","結果案内","<fixture@hentaigay.org>")

    def test_docker_config_fail_closed_on_unhealthy_or_wrong_service(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from subprocess import CalledProcessError
        import json,os
        with tempfile.TemporaryDirectory() as folder:
            parent=Path(folder)/".config/tgtumbler/tumblr-operation-app"
            parent.mkdir(parents=True,mode=0o700)
            config=parent/"mail-runtime.json"
            config.write_text(json.dumps({"transport":"docker_sendmail","sender":contacts.SENDER}))
            config.chmod(0o600)
            env={"HOME":folder}
            with patch("tumblrkit.campaign_contacts.subprocess.run") as run:
                for value in ("unhealthy tgtumbler-send-only-mail","healthy wrong-service","starting tgtumbler-send-only-mail"):
                    run.return_value=SimpleNamespace(stdout=value)
                    self.assertFalse(contacts.SMTPMail(env).ready())
                run.return_value=SimpleNamespace(stdout="healthy tgtumbler-send-only-mail")
                self.assertTrue(contacts.SMTPMail(env).ready())
                run.side_effect=CalledProcessError(1,["docker"])
                self.assertFalse(contacts.SMTPMail(env).ready())
                config.chmod(0o644)
                self.assertFalse(contacts.SMTPMail(env).ready())

    def test_invalid_email_rejected(self):
        for value in ("name\\n@example.com","name@","a..b@example.com","a@example..com"):
            with self.assertRaises(ValueError):contacts.normalize_email(value)


    def test_exact_queue_lookup_and_ambiguous_or_missing_receipt(self):
        import json
        from types import SimpleNamespace
        from unittest.mock import patch
        address="fixture@example.com"
        mid="<result-"+("a"*64)+"@hentaigay.org>"
        row={"sender":contacts.SENDER,"recipients":[{"address":address}],"queue_id":"ABCDEF123"}
        good=b"*** MESSAGE CONTENTS ***\nMessage-ID:\n "+mid.encode()+b"\n"
        def output(value):return SimpleNamespace(stdout=value)
        cases=[
            ([row],[good],True),
            ([dict(row,recipients=[{"address":"other@example.com"}])],[],False),
            ([dict(row,sender="other@example.com")],[],False),
            ([row],[b"Message-ID: <other@example.com>\n"],False),
            ([row,dict(row,queue_id="ABCDEF456")],[good,good],False),
            ([row],[good+b"Message-ID: <other@example.com>\n"],False),
            ([],[],False),
            ([dict(row,queue_id="--bad")],[],False),
        ]
        for rows,headers,expected in cases:
            with self.subTest(rows=rows,expected=expected),patch("tumblrkit.campaign_contacts._local_mail_config",return_value="docker_sendmail"),patch("tumblrkit.campaign_contacts.subprocess.run") as run:
                run.side_effect=[output(b"\n".join(json.dumps(v).encode() for v in rows))]+[output(h) for h in headers]
                self.assertIs(contacts.SMTPMail({}).lookup_queued(address,mid),expected)
                self.assertEqual(run.call_args_list[0].args[0],["/usr/bin/docker","exec",contacts.MAIL_CONTAINER,"/usr/sbin/postqueue","-j"])
                for call in run.call_args_list[1:]:
                    self.assertEqual(call.args[0][:6],["/usr/bin/docker","exec",contacts.MAIL_CONTAINER,"/usr/sbin/postcat","-q","-h"])
                    self.assertNotIn("shell",call.kwargs)
        with patch("tumblrkit.campaign_contacts._local_mail_config",return_value="docker_sendmail"),patch("tumblrkit.campaign_contacts.subprocess.run",side_effect=OSError("unavailable")):
            self.assertFalse(contacts.SMTPMail({}).lookup_queued(address,mid))

    def test_ambiguous_send_recovers_exact_queue_without_resending(self):
        from unittest.mock import Mock
        mail=MailFixture()
        subject=self.subjects[0]
        self.assertEqual(contacts.choose_email(self.db,"test",subject,"fixture@example.com",1001,mail),"code_sent")
        code=mail.sent[-1][2].split("確認コード：")[1].splitlines()[0]
        self.assertTrue(contacts.confirm_email(self.db,"test",subject,code,1003))
        self.now=1101
        self.owner.draw("test")
        ids=self.owner.winner_notice_preview("test",mail=mail)["notice_ids"]
        self.assertEqual(len(ids),1)
        event=ids[0]
        self.owner.authorize_winner_notices("test",ids,mail=mail)
        mail.send=Mock(side_effect=OSError("lost submit result"))
        mail.lookup_queued=Mock(return_value=False)
        self.assertEqual(deliver_notice(self.db,None,"test",event,mail=mail)["state"],"needs_reconcile")
        self.assertEqual(deliver_notice(self.db,None,"test",event,mail=mail)["state"],"needs_reconcile")
        mail.send.assert_called_once()
        self.assertIsNone(self.db.execute("SELECT accepted_at FROM campaign_mail_receipts WHERE event_id=?",(event,)).fetchone()[0])
        mail.lookup_queued.return_value=True
        result=deliver_notice(self.db,None,"test",event,mail=mail)
        self.assertTrue(result["verified"])
        self.assertEqual(result["message_ref"],"<result-"+event+"@hentaigay.org>")
        mail.lookup_queued.assert_called_with("fixture@example.com",result["message_ref"])
        mail.send.assert_called_once()
        self.assertIsNotNone(self.db.execute("SELECT accepted_at FROM campaign_mail_receipts WHERE event_id=?",(event,)).fetchone()[0])
        self.assertIn("メールサーバー受付済み（到達未確認）",[v["label"] for v in self.owner.winner_notice_preview("test",mail=mail)["items"]])


    def test_owner_private_free_relay_reuses_authenticated_tls_and_fixed_sender(self):
        import json
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            parent=Path(folder)/".config/tgtumbler/tumblr-operation-app"
            parent.mkdir(parents=True,mode=0o700)
            config=parent/"mail-runtime.json"
            config.touch(mode=0o600)
            data={"transport":"smtp_ssl","provider":"mailjet","sender":contacts.SENDER,"username":"fixture-user","password":"fixture-secret","privacy_url":"https://tumblr.hentaigay.org/privacy"}
            mail=contacts.SMTPMail({"HOME":folder})
            config.write_text(json.dumps(data))
            self.assertFalse(mail.ready())
            policy=parent/"campaign-privacy-policy.txt"
            policy.touch(mode=0o600)
            policy.write_text("Fixture approved policy")
            for provider,host in (("mailjet","in-v3.mailjet.com"),("brevo","smtp-relay.brevo.com")):
                config.write_text(json.dumps(dict(data,provider=provider)))
                with patch("tumblrkit.campaign_contacts.smtplib.SMTP_SSL") as smtp,patch("tumblrkit.campaign_contacts.subprocess.run") as run:
                    connection=smtp.return_value.__enter__.return_value
                    connection.send_message.return_value={}
                    self.assertTrue(mail.ready())
                    smtp.assert_not_called()
                    mail.send("fixture@example.com","通知","結果案内","<fixture@hentaigay.org>")
                    self.assertEqual(smtp.call_args.args,(host,465))
                    self.assertIsNotNone(smtp.call_args.kwargs["context"])
                    connection.login.assert_called_once_with("fixture-user","fixture-secret")
                    message=connection.send_message.call_args.args[0]
                    self.assertEqual(message["From"],contacts.SENDER)
                    self.assertEqual(message["To"],"fixture@example.com")
                    self.assertIn(data["privacy_url"],message.get_content())
                    run.assert_not_called()
                    connection.send_message.return_value={"fixture@example.com":(550,b"rejected")}
                    with self.assertRaises(OSError):mail.send("fixture@example.com","通知","結果案内","<fixture@hentaigay.org>")
            for invalid in (dict(data,provider="arbitrary"),dict(data,sender="other@example.com"),dict(data,privacy_url="http://hentaigay.org/privacy"),dict(data,privacy_url="https://hentaigay.org@example.invalid/privacy"),dict(data,password=""),dict(data,host="example.invalid")):
                config.write_text(json.dumps(invalid))
                self.assertFalse(mail.ready())
            config.write_text(json.dumps(data))
            config.chmod(0o644)
            self.assertFalse(mail.ready())

    def test_approved_privacy_public_route_and_owner_file(self):
        from urllib.parse import urlsplit
        from unittest.mock import Mock,patch
        from tumblrkit.campaign_participant import handle_get
        with tempfile.TemporaryDirectory() as folder:
            parent=Path(folder)/".config/tgtumbler/tumblr-operation-app"
            parent.mkdir(parents=True,mode=0o700)
            policy=parent/"campaign-privacy-policy.txt"
            with patch.dict("os.environ",{"HOME":folder}):
                handler=Mock()
                self.assertTrue(handle_get(handler,urlsplit("/privacy")))
                self.assertEqual(handler._send.call_args.args[0],404)
                self.assertNotIn('href="/privacy"',_contact_panel(self.db,"test",self.subjects[0],self.url[-24:],1001))
                policy.touch(mode=0o600)
                policy.write_text("Fixture <script>alert(1)</script>\nApproved text")
                handler.reset_mock()
                self.assertTrue(handle_get(handler,urlsplit("/privacy")))
                self.assertEqual(handler._send.call_args.args[0],200)
                self.assertIn("&lt;script&gt;",handler._send.call_args.args[1])
                self.assertNotIn("<script>",handler._send.call_args.args[1])
                self.assertIn('href="/privacy"',_contact_panel(self.db,"test",self.subjects[0],self.url[-24:],1001))
                self.assertTrue(handle_get(handler,urlsplit("/privacy?x=1")))
                self.assertEqual(handler._send.call_args.args[0],404)
                policy.chmod(0o644)
                self.assertIsNone(contacts.approved_privacy_text())
                policy.unlink()
                policy.symlink_to(parent)
                self.assertIsNone(contacts.approved_privacy_text())

    def test_daily_rollover_shared_quota_and_durable_result(self):
        from unittest.mock import patch
        from contextlib import closing
        base=2000000
        subject=self.subjects[0]
        mail=MailFixture()
        self.assertEqual(contacts.choose_email(self.db,"test",subject,"fixture@example.com",base,mail),"code_sent")
        code=mail.sent[0][2].split("確認コード：")[1].splitlines()[0]
        self.assertTrue(contacts.confirm_email(self.db,"test",subject,code,base+1))
        self.now=base+2
        self.owner.draw("test")
        preview=self.owner.winner_notice_preview("test",mail=mail)
        self.assertEqual(len(preview["notice_ids"]),1)
        self.owner.authorize_winner_notices("test",preview["notice_ids"],mail=mail)
        event=preview["notice_ids"][0]
        with self.db:
            self.db.executemany("INSERT INTO campaign_mail_attempts(reserved_at) VALUES(?)",[(base,)]*199)
        self.assertEqual(contacts.quota_available_at(self.db,base+2),base+contacts.MAIL_DAY)
        with patch("time.time",return_value=base+2):
            self.assertIsNone(deliver_authorized_notice(self.db,None,mail=mail))
            result=deliver_notice(self.db,None,"test",event,mail=mail)
            self.assertEqual(result["state"],"pending")
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM campaign_mail_receipts").fetchone()[0],0)
            self.assertEqual(len(mail.sent),1)
        self.assertIn("翌日以降の送信待ち（無料枠）",[x["label"] for x in self.owner.winner_notice_preview("test",mail=mail)["items"]])
        with closing(connect(str(Path(self.tmp.name)/"ledger.sqlite"))) as restarted:
            with patch("time.time",return_value=base+contacts.MAIL_DAY):
                result=deliver_authorized_notice(restarted,None,mail=mail)
                self.assertTrue(result["verified"])
                self.assertTrue(deliver_notice(restarted,None,"test",event,mail=mail)["verified"])
        self.assertEqual(len(mail.sent),2)

    def test_verification_wait_generates_fresh_code_after_day_boundary(self):
        base=2000000
        subject=self.subjects[0]
        mail=MailFixture()
        with self.db:
            self.db.executemany("INSERT INTO campaign_mail_attempts(reserved_at) VALUES(?)",[(base,)]*200)
        self.assertEqual(contacts.choose_email(self.db,"test",subject,"fixture@example.com",base,mail),"quota_wait")
        self.assertIsNone(contacts.get(self.db,"test",subject)["challenge"])
        self.assertEqual(mail.sent,[])
        self.assertIsNone(contacts.deliver_waiting_confirmation(self.db,mail,base+contacts.MAIL_DAY-1))
        self.assertEqual(contacts.deliver_waiting_confirmation(self.db,mail,base+contacts.MAIL_DAY),"code_sent")
        code=mail.sent[0][2].split("確認コード：")[1].splitlines()[0]
        self.assertEqual(contacts.get(self.db,"test",subject)["expires_at"],base+contacts.MAIL_DAY+600)
        self.assertTrue(contacts.confirm_email(self.db,"test",subject,code,base+contacts.MAIL_DAY+1))
        self.assertIsNone(contacts.deliver_waiting_confirmation(self.db,mail,base+contacts.MAIL_DAY+2))
        self.assertEqual(len(mail.sent),1)

    def test_monthly_limit_and_explicit_provider_quota_rejection(self):
        from unittest.mock import patch
        base=4000000
        with self.db:
            self.db.executemany("INSERT INTO campaign_mail_attempts(reserved_at) VALUES(?)",[(base-i*432,) for i in range(6000)])
        self.assertEqual(contacts.quota_available_at(self.db,base),base-5999*432+contacts.MAIL_MONTH)
        with self.db:self.db.execute("DELETE FROM campaign_mail_attempts")
        self.assertTrue(contacts._quota_rejection(451,b"Daily sending limit reached"))
        self.assertFalse(contacts._quota_rejection(452,b"mailbox quota exceeded"))
        subject=self.subjects[0]
        mail=MailFixture()
        self.assertEqual(contacts.choose_email(self.db,"test",subject,"fixture@example.com",base,mail),"code_sent")
        code=mail.sent[0][2].split("確認コード：")[1].splitlines()[0]
        self.assertTrue(contacts.confirm_email(self.db,"test",subject,code,base+1))
        self.now=base+2
        self.owner.draw("test")
        ids=self.owner.winner_notice_preview("test",mail=mail)["notice_ids"]
        self.owner.authorize_winner_notices("test",ids,mail=mail)
        event=ids[0]
        with patch("time.time",return_value=base+2),patch.object(mail,"send",side_effect=contacts.MailQuotaDeferred(base+contacts.MAIL_DAY,True)) as send:
            result=deliver_notice(self.db,None,"test",event,mail=mail)
            self.assertEqual(result["state"],"pending")
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM campaign_mail_receipts").fetchone()[0],0)
            self.assertIsNone(deliver_authorized_notice(self.db,None,mail=mail))
            send.assert_called_once()
        with patch("time.time",return_value=base+contacts.MAIL_DAY):
            self.assertTrue(deliver_authorized_notice(self.db,None,mail=mail)["verified"])

    def test_queued_confirmation_cancelled_on_telegram_switch(self):
        base=2000000
        subject=self.subjects[0]
        mail=MailFixture()
        with self.db:
            self.db.executemany("INSERT INTO campaign_mail_attempts(reserved_at) VALUES(?)",[(base,)]*200)
        self.assertEqual(contacts.choose_email(self.db,"test",subject,"fixture@example.com",base,mail),"quota_wait")
        self.assertTrue(contacts.choose_telegram(self.db,"test",subject,base+60,TelegramFixture()).startswith("https://t.me/"))
        self.assertIsNone(contacts.deliver_waiting_confirmation(self.db,mail,base+contacts.MAIL_DAY))
        self.assertEqual(mail.sent,[])

    def test_confirmed_dual_contact_selection_controls_delivery_and_keeps_entry(self):
        from unittest.mock import patch
        from tumblrkit import campaign_retention as retention
        self.owner.create("new-flow","賞品",deadline=1100,winners=2,gate_topic_id="100",entry_mode="channels",
            owner_blog="owner",channel_counts={"tumblr":1,"telegram":1,"both":0},channel_draw_mode="channel_bonus",
            result_mode="self_check",reblog_post_id="123")
        public_url(self.db,"new-flow")
        email,telegram,solo="t:NewContact001","t:NewContact002","t:NewContact003"
        for index,sub in enumerate((email,telegram,solo)):
            self.assertTrue(c.record_tumblr(self.db,"new-flow",{"subject":sub,"followed":True,"observed_at":1001,
                "reblog_target":"123","reblog_id":str(456+index),"reblog_at":1001},1001)["qualified"])
        with self.db:
            for sub,user in ((email,"51"),(telegram,"52")):
                c._entry(self.db,"new-flow",user,1002)
                self.db.execute("UPDATE campaign_channel_evidence SET applicant_id=? WHERE campaign_id='new-flow' AND subject=?",(user,sub))
                self.db.execute("INSERT INTO campaign_channel_evidence(campaign_id,channel,subject,applicant_id,observed_at,evidence_at) VALUES('new-flow','telegram',?,?,1002,1002)",(user,user))
                self.db.execute("DELETE FROM campaign_entries WHERE campaign_id='new-flow' AND applicant_id=?",("tumblr:"+sub,))
        mail=MailFixture()
        with self.assertRaises(ValueError):contacts.choose_email(self.db,"new-flow",solo,"solo@example.com",1003,mail)
        self.assertEqual(contacts.choose_email(self.db,"new-flow",email,"dual@example.com",1003,mail),"code_sent")
        code=mail.sent[0][2].split("確認コード：")[1].splitlines()[0]
        self.assertTrue(contacts.confirm_email(self.db,"new-flow",email,code,1004))
        # No additional Bot handshake for an already verified Telegram entrant.
        self.assertIsNone(contacts.choose_telegram(self.db,"new-flow",telegram,1003,None))
        self.assertEqual(contacts.get(self.db,"new-flow",telegram)["telegram_user"],"52")
        self.assertEqual(len(self.owner.entries("new-flow")),3)
        self.now=1101
        self.owner.draw("new-flow")
        preview=self.owner.winner_notice_preview("new-flow",mail=mail)
        self.assertEqual(len(preview["notice_ids"]),2)
        self.owner.authorize_winner_notices("new-flow",preview["notice_ids"],mail=mail)
        class DirectTG(TelegramFixture):
            def campaign_capabilities(inner,topic):return topic=="100"
            def winner_dm(inner,topic,user,event,text):
                self.assertEqual(user,"52")
                inner.sent[event]=text
                return {"verified":True,"message_id":"101"}
        tg=DirectTG()
        with patch("tumblrkit.campaign_runtime.time.time",return_value=1102),patch("tumblrkit.campaign_contacts.time.time",return_value=1102):
            for _ in range(2):self.assertTrue(deliver_authorized_notice(self.db,tg,mail=mail)["verified"])
        self.assertEqual(len(mail.sent),2)
        self.assertEqual(len(tg.sent),1)
        self.assertIn("抽選結果を確認",mail.sent[-1][2])
        self.assertNotIn("当選",mail.sent[-1][2])
        self.assertFalse(retention.tick(self.db,1103))
        self.assertIsNone(retention.status(self.db,"new-flow")["expires_at"])
        # Fixture for independently verified public notice, not a live post.
        with self.db:self.db.execute("INSERT INTO campaign_result_announcements VALUES('new-flow',?,?,?)",("a"*32,"999",1104))
        retention.tick(self.db,1105)
        self.assertEqual(retention.status(self.db,"new-flow")["expires_at"],1104+retention.DAYS)

    def test_dual_contact_does_not_block_telegram_notice_or_retention(self):
        from tumblrkit import campaign_retention as retention
        from unittest.mock import patch
        subject=self.subjects[0]
        mail=MailFixture()
        self.assertEqual(contacts.choose_email(self.db,"test",subject,"fixture@example.com",1001,mail),"code_sent")
        # Fixture models a previously saved Tumblr email and subsequent verified
        # account merge; retain the old contact for retention/privacy accounting.
        old="tumblr:"+subject
        with self.db:
            self.db.execute("INSERT INTO campaign_entries(campaign_id,applicant_id,entered_at,status) SELECT campaign_id,'45',entered_at,status FROM campaign_entries WHERE campaign_id='test' AND applicant_id=?",(old,))
            self.db.execute("UPDATE campaign_channel_evidence SET applicant_id='45' WHERE campaign_id='test' AND subject=?",(subject,))
            self.db.execute("INSERT INTO campaign_channel_evidence(campaign_id,channel,subject,applicant_id,observed_at,evidence_at) VALUES('test','telegram','45','45',1002,1002)")
            self.db.execute("DELETE FROM campaign_entries WHERE campaign_id='test' AND applicant_id=?",(old,))
            self.db.execute("INSERT INTO campaign_email_wait VALUES('test',?,100000)",(subject,))
        self.now=1101
        self.owner.draw("test")
        preview=self.owner.winner_notice_preview("test",mail=mail)
        self.assertEqual(len(preview["notice_ids"]),1)
        self.owner.authorize_winner_notices("test",preview["notice_ids"],mail=mail)
        with patch("tumblrkit.campaign_contacts.quota_available_at",return_value=999999):
            task=self.owner.next_authorized_notice()
            self.assertIsNotNone(task)
            self.assertIsNone(contacts.deliver_waiting_confirmation(self.db,mail,1101))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM campaign_email_wait WHERE campaign_id='test'").fetchone()[0],0)
        with self.db:
            self.db.execute("UPDATE campaign_notifications SET state='verified',updated_at=1102 WHERE event_id=?",(task["event_id"],))
            # Recreate stale pre-merge wait to verify retention excludes it independently.
            self.db.execute("INSERT INTO campaign_email_wait VALUES('test',?,999999)",(subject,))
        retention.tick(self.db,1103)
        self.assertEqual(retention.status(self.db,"test")["expires_at"],1102+retention.DAYS)

    def test_shipping_manual_delete_and_fourteen_day_campaign_retention(self):
        from tumblrkit import campaign_retention as retention
        from tumblrkit.campaign_participant import submit_shipping,_reveal
        from unittest.mock import patch
        from contextlib import closing
        base=2000000
        mail=MailFixture()
        for i,subject in enumerate(self.subjects):
            self.assertEqual(contacts.choose_email(self.db,"test",subject,f"fixture{i}@example.com",base,mail),"code_sent")
            code=mail.sent[-1][2].split("確認コード：")[1].splitlines()[0]
            self.assertTrue(contacts.confirm_email(self.db,"test",subject,code,base+1))
        self.now=base+2
        result=self.owner.draw("test")
        winner=result.winners[0]
        self.assertIsNone(self.db.execute("SELECT claim_deadline FROM campaign_entries WHERE campaign_id='test' AND applicant_id=?",(winner,)).fetchone()[0])
        _reveal(self.db,"test",winner,base+3)
        submit_shipping(self.db,"test",winner,{"consent":"yes","recipient":"Fixture name","postal_code":"1234567","address":"Fixture address"},base+3)
        claim=retention.status(self.db,"test")["claims"][0]
        self.assertNotIn("address",claim)
        self.assertFalse(retention.delete_shipping(self.db,"test",winner,base+2)["deleted"])
        self.assertTrue(retention.delete_shipping(self.db,"test",winner,base+3)["deleted"])
        self.assertFalse(retention.delete_shipping(self.db,"test",winner,base+3)["deleted"])
        self.assertEqual(retention.status(self.db,"test")["shipped_count"],1)
        self.assertEqual(self.db.execute("SELECT status FROM campaign_entries WHERE campaign_id='test' AND applicant_id=?",(winner,)).fetchone()[0],"claimed")
        preview=self.owner.winner_notice_preview("test",mail=mail)
        self.owner.authorize_winner_notices("test",preview["notice_ids"],mail=mail)
        self.assertFalse(retention.tick(self.db,base+4))
        self.assertIsNone(retention.status(self.db,"test")["expires_at"])
        with patch("time.time",return_value=base+5):
            self.assertTrue(deliver_authorized_notice(self.db,None,mail=mail)["verified"])
        self.assertFalse(retention.tick(self.db,base+5))
        self.assertIsNone(retention.status(self.db,"test")["expires_at"])
        with patch("time.time",return_value=base+6):
            self.assertTrue(deliver_authorized_notice(self.db,None,mail=mail)["verified"])
        self.assertFalse(retention.tick(self.db,base+60))
        end=base+6+retention.DAYS
        self.assertEqual(retention.status(self.db,"test")["expires_at"],end)
        self.assertFalse(retention.tick(self.db,end-1))
        self.assertEqual(len(self.owner.entries("test")),2)
        self.owner.create("other","別企画",deadline=base+100,winners=1)
        with closing(connect(str(Path(self.tmp.name)/"ledger.sqlite"))) as restarted:
            self.assertTrue(retention.tick(restarted,end))
            self.assertFalse(retention.tick(restarted,end+1))
            for table in ("campaign_entries","campaign_outcomes","campaign_notice_contacts","campaign_shipping_claims","campaign_channel_evidence","campaign_result_access"):
                self.assertEqual(restarted.execute("SELECT COUNT(*) FROM "+table+" WHERE campaign_id='test'").fetchone()[0],0)
            self.assertEqual(retention.status(restarted,"test")["entrants_count"],2)
            self.assertEqual(restarted.execute("SELECT state FROM campaign_contests WHERE campaign_id='other'").fetchone()[0],"open")
            self.assertEqual(restarted.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_retention_purge_removes_unshipped_claims_and_preserves_other_campaign(self):
        from tumblrkit import campaign_retention as retention
        from tumblrkit.campaign_participant import submit_shipping,_reveal
        base=2000000
        self.now=base
        result=self.owner.draw("test")
        winner=result.winners[0]
        _reveal(self.db,"test",winner,base)
        submit_shipping(self.db,"test",winner,{"consent":"yes","recipient":"Fixture name","postal_code":"1234567","address":"Fixture address"},base)
        self.owner.create("other","別企画",deadline=base+100,winners=1,gate_topic_id="101",entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":1,"telegram":0,"both":0},result_mode="self_check")
        c.record_tumblr(self.db,"other",{"subject":self.subjects[0],"blog_name":"other","followed":True,"earliest_follow_at":base+1,"observed_at":base+1},base+1)
        self.assertEqual(retention.complete_manually(self.db,"test",base)["expires_at"],base+retention.DAYS)
        self.assertFalse(retention.tick(self.db,base+retention.DAYS-1))
        self.assertEqual(len(retention.status(self.db,"test")["claims"]),1)
        self.assertGreater(retention.status(self.db,"test")["pending_units"],0)
        self.assertTrue(retention.tick(self.db,base+retention.DAYS))
        self.assertEqual(retention.status(self.db,"test")["claims"],[])
        self.assertEqual(retention.status(self.db,"test")["unshipped_count_at_purge"],1)
        self.assertEqual(len(self.owner.entries("other")),1)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_close_cannot_bypass_result_delivery_or_retention(self):
        from tumblrkit import campaign_retention as retention
        self.now=1101
        self.owner.draw("test")
        with self.assertRaisesRegex(ValueError,"campaign_retention_pending"):
            self.owner.close("test")
        end=retention.complete_manually(self.db,"test",self.now)["expires_at"]
        self.now=end-1
        with self.assertRaisesRegex(ValueError,"campaign_retention_pending"):
            self.owner.close("test")
        self.assertEqual(len(self.owner.entries("test")),2)
        self.now=end
        self.assertEqual(self.owner.close("test"),"closed")
        self.assertEqual(self.owner.entries("test"),[])
        self.assertEqual(self.owner.close("test"),"already_closed")
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_bridge_retirement_survives_offline_and_checks_receipt(self):
        from tumblrkit import campaign_retention as retention
        tg=TelegramFixture()
        subject=self.subjects[0]
        contacts.choose_telegram(self.db,"test",subject,1001,tg)
        link=tg.link
        self.assertIsNotNone(link)
        self.now=1101
        self.owner.draw("test")
        # Expired, unverified contact is not a notification recipient.
        end=retention.complete_manually(self.db,"test",2000)["expires_at"]
        self.assertTrue(retention.tick(self.db,end))
        self.assertGreater(retention.status(self.db,"test")["bridge_cleanup_pending"],0)
        self.assertFalse(retention.deliver_bridge_retirement(self.db,None))
        class Bridge:
            def __init__(self):self.calls=[];self.ok=False
            def retire_campaign(self,topic,links,operations):
                self.calls.append((topic,links,operations))
                return {"verified":self.ok,"retired_links":len(links),"retired_operations":len(operations)}
        bridge=Bridge()
        self.assertFalse(retention.deliver_bridge_retirement(self.db,bridge))
        bridge.ok=True
        self.assertTrue(retention.deliver_bridge_retirement(self.db,bridge))
        self.assertEqual(bridge.calls[0],bridge.calls[1])
        self.assertIn(link,bridge.calls[1][1])
        self.assertEqual(retention.status(self.db,"test")["bridge_cleanup_pending"],0)
        self.assertFalse(retention.deliver_bridge_retirement(self.db,bridge))
