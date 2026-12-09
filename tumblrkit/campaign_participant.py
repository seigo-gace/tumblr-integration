"""Claimant-facing routes inside the existing operation app.
Separate participant OAuth state/session; never alters the owner OAuth store.
Only campaign-specific opaque links, authenticated consent and private claim
capabilities are accepted. No participant token or shipping data enters AI.
"""
import html
import re
import secrets
import sqlite3
import time
from contextlib import closing
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs, urlencode
from tumblrkit import campaign_channels as c
from tumblrkit import campaign_contacts as contacts, campaign_retention as retention
from tumblrkit.account_runtime import CALLBACK
from tumblrkit.campaign_runtime import CampaignContest, result_mode
from tumblrkit.core import connect

ORIGIN=CALLBACK.removesuffix("/oauth/callback")
COOKIE="__Host-tg_campaign"

def _e(value):return html.escape(str(value),quote=True)
def _page(handler,body,status=200,extra=None):
    handler._send(status,'<!doctype html><html lang="ja"><meta charset="utf-8">'
                  '<meta name="viewport" content="width=device-width, initial-scale=1">'
                  '<title>キャンペーン応募・結果</title><link rel="stylesheet" href="/participate/style.css"><main class="participant">'+body+'</main></html>',
                  "text/html; charset=utf-8",extra,participant_form=("<form " in body))
PARTICIPANT_CSS = """
:root{color-scheme:light;font-family:system-ui,-apple-system,BlinkMacSystemFont,"Hiragino Sans",sans-serif;color:#182331;background:#edf1f6}
*{box-sizing:border-box}body{margin:0;padding:16px;line-height:1.65;font-size:16px}
.participant{width:100%;max-width:640px;margin:0 auto;background:#fff;padding:clamp(16px,4vw,32px);border-radius:16px;overflow-wrap:anywhere}
h1{font-size:clamp(22px,5.5vw,30px);line-height:1.35;margin:0 0 18px}h2{font-size:21px;line-height:1.4}p{margin:12px 0}
a{color:#1955a8;text-underline-offset:3px}
.policy-text,pre{white-space:pre-wrap;overflow-wrap:anywhere}
select{display:block;width:100%;min-width:0;min-height:48px;margin:6px 0 12px;padding:10px;border:1px solid #9ba9ba;border-radius:8px;background:#fff;color:#182331;font:inherit}
form,details{margin:16px 0;padding:14px;border:1px solid #d9e0ea;border-radius:12px}
label{display:block;margin:8px 0}input:not([type=checkbox]):not([type=hidden]):not([type=radio]),textarea{display:block;width:100%;min-width:0;min-height:48px;margin:6px 0 12px;padding:12px;border:1px solid #9ba9ba;border-radius:8px;background:#fff;color:#182331;font:inherit}
textarea{min-height:110px;resize:vertical}input[type=checkbox]{width:21px;height:21px;vertical-align:middle;margin:0 6px 2px 0;accent-color:#245bc0}
button{width:100%;min-height:48px;padding:12px;border:0;border-radius:10px;font:inherit;font-weight:700;background:#245bc0;color:white;cursor:pointer}
summary{cursor:pointer;font-weight:600;min-height:44px;display:list-item;padding:8px 0}
.notification-options{border:0;padding:0;margin:8px 0}
.notification-options input[type=radio]{width:21px;height:21px;vertical-align:middle;accent-color:#245bc0;margin:12px 8px 12px 0}
.notification-options label.choice{display:inline;font-weight:600}
.notification-options .choice-row{min-height:48px}
.notification-options .email-fields{display:none;margin:8px 0 16px}
.notification-options #notice-email:checked ~ .email-fields{display:block}
.notification-options .telegram-fields{display:none;margin:8px 0 16px}
.notification-options #notice-telegram:checked ~ .telegram-fields{display:block}
.result{padding:18px;border:1px solid #d9e0ea;border-radius:12px;text-align:center}
.result.win{background:#effaf1;color:#13592a}.result.lose{background:#f3f5f8}
.result-animation{display:block;width:100%;height:auto;aspect-ratio:4/3;object-fit:contain;border-radius:10px;background:#100b17;margin:0 auto 14px}
@media(prefers-reduced-motion:reduce){.result-animation{scroll-behavior:auto}}
:focus-visible{outline:3px solid #bd7700;outline-offset:3px}
/* Accepted purple participant/rights UI; preserve existing form fields and endpoints. */
:root{color:#202133;background:#f5f6fa}
.participant{border:1px solid #e5e2ee;box-shadow:0 3px 12px #29203e0b}
a{color:#6040ca}button{background:#6843df}
input[type=checkbox],.notification-options input[type=radio]{accent-color:#6843df}
form,details{border-color:#e0dced;background:#fff}
select,input:not([type=checkbox]):not([type=hidden]):not([type=radio]),textarea{border-color:#bdb7cf}
.request-tabs{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:5px;margin:16px 0}
.request-tabs a{display:flex;align-items:center;justify-content:center;text-align:center;min-height:44px;padding:5px;border:1px solid #e0dced;border-radius:8px;text-decoration:none;font-size:12px;overflow-wrap:anywhere}
.request-tabs a[aria-current=page]{background:#eee7ff;color:#5834cf;border-color:#b7a8e7;font-weight:700}
.request-card{border:1px solid #e0dced;border-radius:12px;padding:14px;margin:14px 0}
.request-card h2{font-size:18px;margin:0 0 8px}
.request-badge{display:inline-block;padding:3px 9px;border-radius:8px;font-size:13px;font-weight:700}
.request-badge.pending{color:#994800;background:#fff0d9}.request-badge.working{color:#4e30b3;background:#eee7ff}.request-badge.done{color:#176b38;background:#e0f4e5}
@media(max-width:480px){body{padding:8px}.participant{border-radius:12px;padding:16px}form,details{padding:12px}.request-card{padding:10px}}
"""
def _error(handler,status=400):
    _page(handler,"<h1>手続きを確認できません</h1><p>元の応募・受取案内からやり直してください。</p>",status)
def _session_cookie(handler):
    try:
        jar=SimpleCookie()
        jar.load(handler.headers.get("Cookie",""))
        return c.digest(jar[COOKIE].value) if COOKIE in jar else None
    except (CookieError,ValueError,TypeError):return None
def _session(db,handler,now):
    key=_session_cookie(handler)
    if not key:return None
    row=db.execute("SELECT campaign_id,tumblr_subject FROM campaign_participant_sessions "
                   "WHERE session_digest=? AND expires_at>?",(key,now)).fetchone()
    return (key,*row) if row else None
def _public_campaign(db,link):
    if not isinstance(link,str) or not re.fullmatch(r"[A-Za-z0-9_-]{24}",link):
        raise ValueError("campaign_link_invalid")
    row=db.execute("SELECT l.campaign_id,c.prize,c.deadline,c.state FROM campaign_links l "
                   "JOIN campaign_contests c ON c.campaign_id=l.campaign_id "
                   "WHERE l.link_id=? AND l.source_post_id='campaign-tumblr-entry'",(link,)).fetchone()
    if not row or not c.terms(db,row[0]):raise ValueError("campaign_link_invalid")
    return row
def public_url(db,campaign):
    if not c.terms(db,campaign):raise ValueError("campaign_channel_mode_required")
    from tumblrkit.integration import CoreLinkStore
    return ORIGIN+"/participate?"+urlencode({"link":CoreLinkStore(db).create(campaign,"campaign-tumblr-entry")})
def _public_link(db,campaign):
    row=db.execute("SELECT link_id FROM campaign_links WHERE campaign_id=? AND source_post_id='campaign-tumblr-entry'",(campaign,)).fetchone()
    if not row:raise ValueError("campaign_link_invalid")
    return row[0]
def _query(query,keys):
    data=parse_qs(query,keep_blank_values=True,strict_parsing=True,max_num_fields=12)
    if set(data)!=set(keys) or any(len(v)!=1 for v in data.values()):raise ValueError("campaign_request_invalid")
    return {k:v[0] for k,v in data.items()}
def _form(handler,keys):
    if handler.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/x-www-form-urlencoded":
        raise ValueError("campaign_request_invalid")
    return _query(handler._read_body(4096).decode("utf-8"),keys)
def _hidden(key,value):return '<input type="hidden" name="'+_e(key)+'" value="'+_e(value)+'">'
def _reblog_field(allocation):
    target=allocation.get("reblog_post_id")
    if not target:return ""
    if target=="pending":return "<p>対象投稿の公開準備中です。</p>"
    urls=["https://"+allocation["owner_blog"]+".tumblr.com/post/"+t for t in c.eligible_reblog_targets(allocation)]
    if len(urls)>1:
        links="・".join('<a href="'+_e(url)+'">'+("元のキャンペーン投稿" if i==0 else "関連告知投稿 "+str(i))+"</a>" for i,url in enumerate(urls))
        condition=("対象ブログをフォロー済みの方はリブログだけで条件達成。未フォローの方は先にフォローしてください。期間内の" if c.current_follow_allowed(allocation) else "新規フォローと")
        return '<p>'+condition+'以下のいずれか1つの投稿のリブログが必要です。</p><p>'+links+'</p><p>複数投稿をリブログしても応募は1件です。応募ボタンから自動確認します。</p>'
    url=urls[0]
    condition=('対象ブログをフォロー済みの方はリブログだけで条件達成。未フォローの方は先にフォローしてください。期間内の'
               if c.current_follow_allowed(allocation) else '新規フォローと')
    return ('<p>'+condition+'<a href="'+_e(url)+'">対象投稿のリブログ</a>が必要です。</p>'
            '<p>応募ボタンから、フォロー・リブログの状態を自動確認します。</p>')

def _public_gate(db,campaign):
    row=db.execute("SELECT g.public_url FROM gate_entry_links g JOIN campaign_links l ON l.link_id=g.link_id "
                   "WHERE l.campaign_id=? AND l.source_post_id IN ('campaign-apply','campaign-entry') "
                   "AND g.public_url IS NOT NULL ORDER BY CASE l.source_post_id WHEN 'campaign-apply' THEN 0 ELSE 1 END LIMIT 1",(campaign,)).fetchone()
    return row[0] if row and row[0] else None

def _tumblr_guide(allocation):
    url="https://"+allocation["owner_blog"]+".tumblr.com/"
    return ('<details><summary>Tumblrを初めて利用する方はこちら</summary>'
            '<p>1. <a href="https://www.tumblr.com/">Tumblr公式サイト</a>でアカウントを作成。'
            '2. <a href="'+_e(url)+'">対象ブログ</a>をフォロー。'
            +('3. 対象投稿をリブログ。' if allocation.get("reblog_post_id") else '')+
            ' 最後にTumblrアカウントで応募してください。登録途中で離れた場合は元の案内に戻れます。</p></details>')

def _telegram_guide():
    return ('<details><summary>Telegramを初めて利用する方はこちら</summary>'
            '<p>1. <a href="https://telegram.org/apps">公式アプリ</a>を入手しアカウントを作成。'
            '2. Telegramの設定でユーザーネームを設定。'
            '3. 登録後にこの応募ページへ戻り、参加リンクを開く。'
            '4. 既存GATEの参加資格・規約・3グループのルール・Bot対策に回答し、実際に参加。'
            '既に成立した応募は、追加登録をしなくても有効です。</p></details>')

def _telegram_only(db,campaign):
    url=_public_gate(db,campaign)
    if not url:return '<p>Telegram応募リンクはまだ発行されていません。</p>'
    return ('<p>Telegram未参加の方は、Telegram単独でも応募できます。</p>'+_telegram_guide()+
            '<p><a href="'+_e(url)+'">Telegramから応募する</a></p>')

def _shipping_form(fields):
    return ('<form method="post" action="/participate/claim">'+fields+
            '<p>賞品発送のための情報です。運営者だけが確認します。</p>'+
            ('<p><a href="/privacy">プライバシーポリシー</a></p>' if contacts.approved_privacy_text() is not None else '')+
            '<label>お届け先氏名 <input name="recipient" required maxlength="100" autocomplete="name"></label><p>'
            '<label>郵便番号 <input name="postal_code" required maxlength="20" autocomplete="postal-code"></label></p>'
            '<label>住所 <textarea name="address" required maxlength="500" autocomplete="street-address"></textarea></label>'
            '<p><label><input name="consent" value="yes" type="checkbox" required> 賞品発送目的で情報を提供することに同意します。</label></p>'
            '<button type="submit">受取手続きを確定</button></form>')
def _entry(db,campaign,applicant):
    return db.execute("SELECT e.status,e.claim_deadline,c.prize,c.state FROM campaign_entries e "
                      "JOIN campaign_contests c ON c.campaign_id=e.campaign_id "
                      "WHERE e.campaign_id=? AND e.applicant_id=?",(campaign,applicant)).fetchone()
def _result_access(db,campaign,applicant):
    return db.execute("SELECT revealed_at FROM campaign_result_access WHERE campaign_id=? AND applicant_id=?",(campaign,applicant)).fetchone()

def _result_owner(db,token):
    row=db.execute("SELECT campaign_id,applicant_id FROM campaign_result_access WHERE token_digest=?",(c.digest(token),)).fetchone()
    if not row or result_mode(db,row[0])!="self_check":raise ValueError("campaign_result_unavailable")
    return row

def _require_revealed(db,campaign,applicant):
    if result_mode(db,campaign)=="self_check":
        access=_result_access(db,campaign,applicant)
        if not access or access[0] is None:raise ValueError("campaign_result_not_revealed")

def _animation(initial,autoplay):
    kind="win" if initial else "lose"
    label="当選アニメーション" if initial else "落選アニメーション"
    return ('<video class="result-animation" width="720" height="540" muted playsinline controls '
            +('autoplay preload="auto" ' if autoplay else 'preload="none" ')
            +'aria-label="'+label+'" src="/participate/animation/'+kind+'.mp4">'
            +'動画を再生できない場合は下の結果をご確認ください。</video>')

def _result_panel(db,campaign,applicant,now,fields,autoplay=False):
    if retention.expired(db,campaign,now):
        return '<p>結果通知から14日が経過し、受取受付は終了しました。</p>'
    row=_entry(db,campaign,applicant)
    access=_result_access(db,campaign,applicant)
    if not row or not access or row[3] not in ("drawn","closed"):raise ValueError("campaign_result_unavailable")
    if access[0] is None:
        return ('<section class="result"><h2>抽選結果発表</h2><p>あなたの抽選結果を確認できます。</p>'
                '<form method="post" action="/participate/result">'+fields+
                '<button type="submit">抽選結果を確認する</button></form></section>')
    initial=bool(db.execute("SELECT 1 FROM campaign_outcomes WHERE campaign_id=? AND applicant_id=? AND state='winner'",(campaign,applicant)).fetchone())
    if not initial:
        return '<section class="result lose">'+_animation(False,autoplay)+'<h2>残念！今回ははずれです</h2><p>ご応募ありがとうございました。</p></section>'
    content='<section class="result win">'+_animation(True,autoplay)+'<h2>おめでとうございます！ 当選です</h2><p>賞品：'+_e(row[2])
    award=c.award(db,campaign,applicant)
    content+='（'+str(award["quantity"] if award else 1)+'点）</p></section>'
    if row[0]=="claimed":return content+'<p>受取手続き済みです。</p>'
    if row[0]=="winner" and row[3]=="drawn" and row[1] is None and retention.awaiting_completion(db,campaign):
        return content+'<p>受取期限：結果通知完了から14日以内</p>'+_shipping_form(fields)
    if row[0]=="winner" and row[3]=="drawn" and row[1] and now<row[1]:
        from datetime import datetime,timezone,timedelta
        until=datetime.fromtimestamp(row[1],timezone(timedelta(hours=9))).strftime("%Y年%m月%d日 %H:%M（日本時間）")
        return content+'<p>受取期限：'+_e(until)+'</p>'+_shipping_form(fields)
    return content+'<p>受取受付は終了しました。繰り上げ抽選はありません。</p>'

def _reveal(db,campaign,applicant,now):
    if retention.expired(db,campaign,now):raise ValueError("campaign_result_unavailable")
    with db:
        row=_entry(db,campaign,applicant)
        if not row or row[3] not in ("drawn","closed") or result_mode(db,campaign)!="self_check":
            raise ValueError("campaign_result_unavailable")
        changed=db.execute("UPDATE campaign_result_access SET revealed_at=? WHERE campaign_id=? AND applicant_id=? AND revealed_at IS NULL",(now,campaign,applicant)).rowcount
        if changed!=1 and not _result_access(db,campaign,applicant):raise ValueError("campaign_result_unavailable")
        return changed==1

def _result_view(handler,db,token,now,autoplay=False):
    campaign,applicant=_result_owner(db,token)
    title=db.execute("SELECT name FROM campaigns WHERE id=?",(campaign,)).fetchone()[0]
    _page(handler,"<h1>"+_e(title)+"</h1>"+_result_panel(db,campaign,applicant,now,_hidden("result",token),autoplay))

def _winner(db,campaign,applicant,now):
    row=_entry(db,campaign,applicant)
    if not row or row[0]!="winner" or row[3]!="drawn" or (row[1] is None and not retention.awaiting_completion(db,campaign)) or (row[1] is not None and now>=row[1]):
        raise ValueError("campaign_claim_not_available")
    return row
def _ticket_owner(db,ticket,now):
    row=db.execute("SELECT campaign_id,applicant_id FROM campaign_claim_tickets "
                   "WHERE ticket_digest=? AND redeemed_at IS NULL AND expires_at>?",(c.digest(ticket),now)).fetchall()
    if len(row)!=1:raise ValueError("campaign_claim_ticket_invalid")
    _winner(db,*row[0],now)
    return row[0]

def submit_shipping(db,campaign,applicant,fields,now,*,ticket=None):
    if fields.get("consent")!="yes":raise ValueError("campaign_shipping_consent_required")
    values=[]
    for k,maximum in (("recipient",100),("postal_code",20),("address",500)):
        v=fields.get(k)
        if not isinstance(v,str) or not 1<=len(v.strip())<=maximum or any(ord(x)<32 and x not in "\r\n\t" for x in v):
            raise ValueError("campaign_shipping_invalid")
        values.append(v.strip())
    # Schema is initialized by the existing owner; no nested commit inside transaction.
    owner=CampaignContest(db,clock=lambda:now)
    with db:
        if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
        _winner(db,campaign,applicant,now)
        _require_revealed(db,campaign,applicant)
        if ticket is not None and _ticket_owner(db,ticket,now)!=(campaign,applicant):
            raise ValueError("campaign_claim_ticket_invalid")
        db.execute("INSERT INTO campaign_shipping_claims VALUES(?,?,?,?,?,?)",
                   (campaign,applicant,*values,now))
        changed=db.execute("UPDATE campaign_entries SET status='claimed' WHERE campaign_id=? "
                           "AND applicant_id=? AND status='winner'",(campaign,applicant)).rowcount
        if changed!=1:raise ValueError("campaign_claim_not_available")
        db.execute("UPDATE campaign_claim_tickets SET redeemed_at=? WHERE campaign_id=? AND applicant_id=? AND redeemed_at IS NULL",
                   (now,campaign,applicant))
        owner._outcome(campaign,applicant,"claimed",now)

def _contact_panel(db,campaign,subject,link,now):
    current=contacts.get(db,campaign,subject)
    method=current["method"] if current else None
    checked_email=' checked' if method=="email" else ''
    checked_tg=' checked' if method=="telegram" else ''
    state="通知先が未登録です。"
    if current:
        if current["verified_at"] is not None:
            state="メール通知先確認済み" if method=="email" else "Telegram通知先連携済み"
            if method=="email":
                address=current["email"];local,domain=address.rsplit("@",1)
                state+="（"+local[:1]+"***@"+domain+"）"
        else:state="通知先の確認が完了していません。"
    html='<section><h2>抽選結果の通知方法</h2><p>'+_e(state)+'</p>'
    html+='<p>当落に関係なく結果確認の案内をお送りします。通知先の情報はこの企画の通知に使用します。</p>'
    if method=="email" and current["verified_at"] is None and db.execute("SELECT 1 FROM campaign_email_wait WHERE campaign_id=? AND subject=?",(campaign,subject)).fetchone():
        html+='<p>無料送信枠の空きを待っています。送信可能になり次第、新しい確認コードを自動送信します。</p>'
    if contacts.approved_privacy_text() is not None:
        html+='<p><a href="/privacy">プライバシーポリシー</a></p>'
    html+='<form method="post" action="/participate/contact">'+_hidden("link",link)
    html+='<fieldset class="notification-options"><legend>通知先を選択してください</legend>'
    html+='<input type="radio" id="notice-telegram" name="method" value="telegram" required'+checked_tg+'><label class="choice" for="notice-telegram">Telegramで受け取る</label><div></div>'
    html+='<input type="radio" id="notice-email" name="method" value="email" required'+checked_email+'><label class="choice" for="notice-email">メールで受け取る</label>'
    html+='<div class="email-fields"><label>メールアドレス <input name="email" type="email" maxlength="254" autocomplete="email" inputmode="email"></label><p>登録後に確認コードを入力してください。</p></div>'
    applicant=c.applicant_for_tumblr(db,campaign,subject)
    dual=bool(applicant and c.cohort(db,campaign,applicant)=="both")
    html+='<div class="telegram-fields"><p>'+("連携済みのTelegramアカウントに通知します。" if dual else "未連携の場合は、BotでTelegramの通知先を連携します。グループ参加や追加応募は不要です。")+'</p></div>'
    html+='</fieldset><button type="submit">通知方法を登録する</button></form>'
    if method=="email" and current["verified_at"] is None and current["challenge"] and current["expires_at"]>now:
        html+='<form method="post" action="/participate/contact/email">'+_hidden("link",link)+'<label>メール確認コード <input name="code" required maxlength="12" autocomplete="one-time-code"></label><button>メール通知先を確認する</button></form>'
    if method=="telegram" and current["verified_at"] is None and current["telegram_link"] and current["expires_at"]>now:
        html+='<form method="post" action="/participate/contact/telegram">'+_hidden("link",link)+'<button>Telegram連携を確認する</button></form>'
    return html+'</section>'

def _bonus_form(db,campaign,link,allocation,current_member,*,confirmed=False):
    intro="<h2>🎊 さらにダブルチャンス！</h2><p>Telegramでも応募すると、当選時の賞品は合計"+str(allocation["quantities"]["both"])+"点です。片方だけの応募でも有効です。</p>"+_telegram_guide()
    form='<form method="post" action="/participate/link">'+_hidden("link",link)
    if confirmed:
        form+='<p>下のボタンを押すと、Tumblr応募を確定し、両アカウントの応募記録の連携に同意します。</p>'+_hidden("consent","yes")
    else:
        form+='<p><label><input type="checkbox" name="consent" value="yes" required>両方の応募を同一応募者として扱うため、Telegramアカウントと応募記録の連携に同意します。</label></p>'
    return intro+form+('<button>🎁 ダブルチャンスに応募する</button></form>' if current_member or confirmed else '<button>Telegram新規参加へ</button></form>')


def _view(handler,db,link,now,notice="",autoplay=False):
    campaign,prize,deadline,state=_public_campaign(db,link)
    if retention.expired(db,campaign,now):
        _page(handler,"<h1>キャンペーン受付終了</h1><p>結果通知終了から14日が経過し、受取受付は終了しました。</p>")
        return
    allocation=c.terms(db,campaign)
    title=db.execute("SELECT name FROM campaigns WHERE id=?",(campaign,)).fetchone()
    page="<h1>"+_e(title[0] if title else prize)+"</h1><p>賞品："+_e(prize)+"</p>"
    from datetime import datetime, timezone, timedelta
    page+="<p>応募締切："+datetime.fromtimestamp(deadline-1,timezone(timedelta(hours=9))).strftime("%Y年%m月%d日 %H:%M（日本時間）")+"</p>"
    if notice:page+="<p>"+_e(notice)+"</p>"
    current_member=c.current_member_application(db,campaign)
    page+="<p>Tumblr枠："+_e(c.tumblr_condition(allocation))+"。Telegram枠："+("GATE通過済みの会員も応募可能" if current_member else "新規参加")+"。片方だけでも応募できます。</p>"
    labels={"tumblr":"Tumblrのみ","telegram":"Telegramのみ","both":"両方"}
    if allocation.get("draw_mode")=="channel_bonus":
        counts=allocation["counts"];qty=allocation["quantities"]
        page+=f"<p>Tumblr応募枠：{counts['tumblr']}名、Telegram応募枠：{counts['telegram']}名。重複当選なし。</p>"
        page+=f"<p>当選時：Tumblr単独 {qty['tumblr']}点、Telegram単独 {qty['telegram']}点、両方応募 {qty['both']}点。</p>"
    else:
        page+="<p>"+"、".join(labels[k]+"："+str(allocation["counts"][k])+"名（"+str(allocation["quantities"][k])+"点）" for k in c.COHORTS if allocation["counts"][k]>0)+"</p>"
    session=_session(db,handler,now)
    confirmed=c.confirmed_flow(db,campaign)
    if state=="open" and now<deadline:
        page+=_tumblr_guide(allocation)
    if session and session[1]==campaign and session[2]:
        applicant=c.applicant_for_tumblr(db,campaign,session[2])
        row=_entry(db,campaign,applicant) if applicant else None
        reverse=db.execute("SELECT COALESCE(s.generation_digest,s.token_digest),r.telegram_user "
                           "FROM campaign_reverse_sessions s JOIN campaign_reverse_links r ON r.token_digest=s.token_digest "
                           "WHERE s.session_digest=? AND r.campaign_id=?",(session[0],campaign)).fetchone()
        pending=confirmed and state=="open" and now<deadline and c.pending_tumblr(db,session[0])
        if confirmed and reverse and state=="open" and now<deadline and not pending and (
                not row or applicant!=reverse[1] or c.cohort(db,campaign,applicant)!="both"):
            reason=db.execute("SELECT reason FROM campaign_participant_status WHERE session_digest=?",(session[0],)).fetchone()
            messages={"follow_missing":"対象ブログのフォローを確認できません。",
                      "campaign_reblog_not_verified":"対象投稿のリブログを確認できません。",
                      "campaign_reblog_check_unavailable":"現在リブログの確認ができません。",
                      "existing_follower":"今回のフォロー条件を確認してください。",
                      "follow_time_unknown":"フォロー時期を確認できませんでした。"}
            page+="<h2>ダブルチャンスの応募はまだ完了していません</h2><p>"+_e(messages.get(reason[0] if reason else None,"応募条件を再確認してください。"))+"</p>"
            page+="<p>成立済みのTelegram応募は有効です。Tumblrの応募条件を確認してから再試行してください。</p>"
            page+=_reblog_field(allocation)
            try:
                c.reverse_target(db,reverse[0],now)
            except ValueError:
                url=_public_gate(db,campaign)
                page+="<p>連携案内を更新してください。</p>"
                if url:page+='<p><a href="'+_e(url)+'">Telegramの応募案内を開く</a></p>'
            else:
                page+='<form method="post" action="/participate/start">'+_hidden("link",link)+_hidden("consent","yes")+_hidden("retry_reverse","yes")+'<button>Tumblrにログインしてダブルチャンスを再確認する</button></form>'
            _page(handler,page)
            return
        if pending and (not row or reverse):
            page+="<h2>応募条件を確認しました！</h2><p>✓ フォロー済み<br>✓ リブログ済み</p><p>すべての応募条件を達成しています。</p>"
            page+='<form method="post" action="/participate/complete">'+_hidden("link",link)+'<button>'+("ダブルチャンス応募を完了する" if reverse else "応募を完了する")+'</button></form>'
            if not reverse:page+=_bonus_form(db,campaign,link,allocation,current_member,confirmed=True)
            _page(handler,page)
            return
        if row and result_mode(db,campaign)=="self_check" and state in ("drawn","closed"):
            page+=_result_panel(db,campaign,applicant,now,_hidden("link",link),autoplay)
            if state=="drawn" and not retention.closed_for_contacts(db,campaign) and c.cohort(db,campaign,applicant)==("both" if confirmed else "tumblr") and not (contacts.get(db,campaign,session[2]) or {}).get("verified_at"):
                page+=_contact_panel(db,campaign,session[2],link,now)
        elif row:
            status={"entered":"応募済み","winner":"当選","waitlisted":"補欠","claimed":"受取手続き済み","expired":"受取期限切れ"}.get(row[0],"確認中")
            page+="<p>あなたの結果："+status+"</p>"
            group=c.cohort(db,campaign,applicant)
            page+="<p>応募条件："+{"tumblr":"Tumblr","telegram":"Telegram","both":"両方"}[group]+"</p>"
            if row[0]=="winner" and row[1] and now<row[1] and row[3]=="drawn":
                page+="<p>賞品："+str(c.award(db,campaign,applicant)["quantity"])+"点</p>"+_shipping_form(_hidden("link",link))
            elif state=="open" and now<deadline and group=="tumblr":
                if result_mode(db,campaign)=="self_check" and not confirmed:page+=_contact_panel(db,campaign,session[2],link,now)
                page+="<h2>🎉 Tumblr応募が完了しました！</h2>"
                if confirmed:
                    page+="<p>メールアドレスの登録は不要です。抽選結果はTumblrの運営からのお知らせでご確認ください。</p>"
                page+=_bonus_form(db,campaign,link,allocation,current_member,confirmed=confirmed)
            elif state=="open" and now<deadline and group=="both" and confirmed:
                page+="<h2>🎉 ダブルチャンス応募完了！</h2><p>✓ Tumblr応募完了<br>✓ Telegram応募完了</p><p>当選時の賞品：合計"+str(allocation["quantities"]["both"])+"点</p>"
                page+=_contact_panel(db,campaign,session[2],link,now)
        else:
            if state=="open" and now<deadline:
                record=db.execute("SELECT reason FROM campaign_participant_status WHERE session_digest=?",(session[0],)).fetchone()
                reason=record[0] if record else None
                messages={"existing_follower":"いつもフォローありがとうございます。今回はTumblrの新規フォロワーが対象です。",
                          "follow_missing":"対象ブログのフォローを確認できません。フォロー後に再確認してください。",
                          "follow_time_unknown":"フォロー時期を確認できませんでした。時間をおいてもう一度ログインしてください。",
                          "campaign_reblog_not_verified":"対象投稿のリブログを確認できません。リブログと公開状態を確認して再応募してください。",
                          "campaign_reblog_check_unavailable":"現在リブログの確認ができません。時間をおいて応募ボタンから再試行してください。"}
                if confirmed:
                    if reason=="follow_missing":page+="<p>フォロー：未確認<br>リブログ：未確認</p>"
                    elif reason=="campaign_reblog_not_verified":page+="<p>✓ フォロー済み<br>リブログ：未確認</p>"
                    elif reason=="campaign_reblog_check_unavailable":page+="<p>✓ フォロー済み<br>リブログ：確認処理を再試行してください。</p>"
                page+="<p>"+_e(messages.get(reason,"応募条件を確認できませんでした。必要な操作を行い、もう一度確認してください。"))+"</p>"
                if db.execute("SELECT 1 FROM campaign_reverse_sessions WHERE session_digest=?",(session[0],)).fetchone():
                    page+="<p>成立済みのTelegram応募は取り消されません。ダブル応募の再試行は元のDMから進めてください。リンクを紛失した場合は元のTelegram応募リンクを開き直してください。</p>"
                elif not current_member:
                    page+=_telegram_only(db,campaign)
            else:
                if state=="open":
                    page+="<p>応募受付は終了しました。抽選結果の発表をお待ちください。</p>"
                else:page+="<p>応募記録が確認できませんでした。応募したTumblrアカウントをご確認ください。</p>"
    if not session and state=="open" and now<deadline and not current_member:
        page+=_telegram_only(db,campaign)
    if confirmed and session and session[1]==campaign and session[2] and row:
        # Reuse the still-valid authenticated session, including result reveal.
        _page(handler,page)
        return
    page+=('<form method="post" action="/participate/start">'+_hidden("link",link)+
           (_reblog_field(allocation) if state=="open" and now<deadline else ""))
    if confirmed:
        applying=state=="open" and now<deadline
        page+='<p>'+("Tumblrにログインして、フォロー・リブログを自動確認します。" if applying else "応募したTumblrアカウントでログインすると、抽選結果を確認できます。")+'</p>'
        page+='<p><small>ログインして進むと、応募条件・結果確認に必要なアカウント情報の利用に同意したことになります。</small></p>'+_hidden("consent","yes")
        page+='<button>'+("Tumblrにログインして応募する" if applying else "Tumblrにログインして結果を確認する")+'</button></form>'
    else:
        page+='<p><label><input name="consent" value="yes" type="checkbox" required>応募条件・結果確認に必要な範囲でTumblrアカウント情報を利用することに同意します。</label></p><button>Tumblrで応募・結果確認</button></form>'
    _page(handler,page)

def callback_if_participant(handler,query):
    """Existing OAuth callback dispatch; unrelated owner states remain untouched."""
    if len(query)>4096:return False
    try:params=parse_qs(query,keep_blank_values=True,max_num_fields=12)
    except ValueError:return False
    states=params.get("state",[])
    if len(states)!=1:return False
    try: state_key=c.digest(states[0])
    except ValueError:return False
    now=int(time.time())
    with closing(connect(str(handler.server.draft_store.path))) as db:
        row=db.execute("SELECT session_digest,expires_at FROM campaign_participant_oauth WHERE state_digest=?",(state_key,)).fetchone()
        if row is None:return False
        consumed=False
        session=None
        stage="campaign_oauth_state_invalid"
        try:
            session=_session(db,handler,now)
            with db:
                if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
                if not session or session[0]!=row[0] or now>=row[1]:
                    raise ValueError("campaign_oauth_state_invalid")
                if db.execute("DELETE FROM campaign_participant_oauth WHERE state_digest=? AND session_digest=?",(state_key,session[0])).rowcount!=1:
                    raise ValueError("campaign_oauth_state_invalid")
            consumed=True
            stage="campaign_tumblr_not_connected"
            owner=handler.server.owner_oauth
            reader=handler.server.assistant.bridge.adapters.get("tumblr")
            if not owner or not reader:raise ValueError("campaign_tumblr_not_connected")
            campaign=session[1];allocation=c.terms(db,campaign)
            if not allocation or reader.blog!=allocation["owner_blog"]:raise ValueError("campaign_tumblr_owner_changed")
            stage="campaign_oauth_exchange_failed"
            tokens=owner._client().exchange(query,states[0])
            stage="campaign_identity_lookup_failed"
            primary=c.read_tumblr_primary(reader.transport,tokens.access_token)
            subject=primary["uuid"]
            # Retain the authenticated identity even if independent qualification fails.
            with db:
                db.execute("UPDATE campaign_participant_sessions SET tumblr_subject=? WHERE session_digest=?",(subject,session[0]))
            stage="campaign_qualification_unavailable"
            current=db.execute("SELECT state,deadline FROM campaign_contests WHERE campaign_id=?",(campaign,)).fetchone()
            reverse=db.execute("SELECT 1 FROM campaign_reverse_sessions WHERE session_digest=?",(session[0],)).fetchone()
            existing=c.applicant_for_tumblr(db,campaign,subject)
            evidence=None
            if current and current[0]=="open" and int(time.time())<current[1]:
                reused=None
                if c.confirmed_flow(db,campaign) and existing:
                    if not reverse:
                        reused={"reason":"already_entered"}
                    else:
                        reused=c.stage_accepted_tumblr(db,campaign,session[0],subject,int(time.time()))
                if reused:
                    with db:
                        db.execute("INSERT OR REPLACE INTO campaign_participant_status VALUES(?,?)",(session[0],reused["reason"]))
                else:
                    starts,_=c.open_window(db,campaign,int(time.time()))
                    evidence=c.read_tumblr_identity(reader.transport,tokens.access_token,allocation["owner_blog"],
                        target_post_id=allocation.get("reblog_post_id"),starts_at=starts,primary=primary,
                        related_target_post_ids=allocation.get("related_reblog_post_ids",()))
            stage="campaign_entry_save_failed"
            # Tokens are never persisted or copied to owner state.
            now=int(time.time())
            current=db.execute("SELECT state,deadline FROM campaign_contests WHERE campaign_id=?",(campaign,)).fetchone()
            if evidence is not None and current and current[0]=="open" and now<current[1]:
                reverse=db.execute("SELECT COALESCE(generation_digest,token_digest) FROM campaign_reverse_sessions WHERE session_digest=?",(session[0],)).fetchone()
                existing=c.applicant_for_tumblr(db,campaign,subject)
                if c.confirmed_flow(db,campaign):
                    # Do not register at OAuth callback. Existing entries remain
                    # valid; a reverse bonus must still be explicitly confirmed.
                    result=c.stage_tumblr(db,campaign,session[0],evidence,now) if (not existing or reverse) else {"qualified":True,"reason":"already_entered"}
                else:
                    result=c.record_tumblr(db,campaign,evidence,now,reverse_key=reverse[0] if reverse else None)
                with db:
                    db.execute("INSERT OR REPLACE INTO campaign_participant_status VALUES(?,?)",(session[0],result["reason"]))
            elif not c.applicant_for_tumblr(db,campaign,subject) and not c.confirmed_flow(db,campaign):
                raise ValueError("campaign_entry_missing")
            with db:
                db.execute("UPDATE campaign_participant_sessions SET tumblr_subject=? WHERE session_digest=?",(subject,session[0]))
            handler._send(303,"","text/plain; charset=utf-8",[("Location","/participate?"+urlencode({"link":_public_link(db,campaign)}))])
        except (ValueError,TypeError,OSError,PermissionError,sqlite3.Error):
            if not consumed or not session:
                _error(handler)
                return True
            try:
                campaign=session[1]
                link=_public_link(db,campaign)
                with db:
                    db.execute("INSERT OR REPLACE INTO campaign_participant_status VALUES(?,?)",(session[0],stage))
                reverse=db.execute("SELECT COALESCE(generation_digest,token_digest) FROM campaign_reverse_sessions WHERE session_digest=?",(session[0],)).fetchone()
                message={"campaign_tumblr_not_connected":"現在Tumblrとの接続を確認できません。",
                         "campaign_oauth_exchange_failed":"Tumblrのログイン処理を完了できませんでした。",
                         "campaign_identity_lookup_failed":"Tumblrアカウントの確認を完了できませんでした。",
                         "campaign_qualification_unavailable":"応募条件の確認処理を完了できませんでした。",
                         "campaign_entry_save_failed":"応募結果の保存を完了できませんでした。"}[stage]
                body="<h1>応募手続きを再確認してください</h1><p>"+_e(message)+"</p><p>成立済みの応募は取り消されません。</p>"
                if reverse:
                    try:c.reverse_target(db,reverse[0],int(time.time()))
                    except ValueError:
                        body+="<p>Telegramの元の応募案内から新しい連携案内を取得してください。</p>"
                        url=_public_gate(db,campaign)
                        if url:body+='<p><a href="'+_e(url)+'">Telegramの応募案内を開く</a></p>'
                    else:
                        body+='<form method="post" action="/participate/start">'+_hidden("link",link)+_hidden("consent","yes")+_hidden("retry_reverse","yes")+'<button>Tumblrにログインしてダブルチャンスを再確認する</button></form>'
                else:
                    body+='<p><a href="/participate?'+urlencode({"link":link})+'">応募ページへ戻る</a></p>'
                _page(handler,body,400)
            except (ValueError,TypeError,OSError,sqlite3.Error):
                _error(handler)
    return True

def handle_animation(handler,parts,head_only=False):
    # Only the two fixed, non-personal media files are public; no outcome lookup.
    names={"/participate/animation/win.mp4":"result-win.mp4",
           "/participate/animation/lose.mp4":"result-lose.mp4"}
    name=names.get(parts.path)
    if name is None:return False
    if parts.query:
        handler._send(400,"","text/plain",head_only=head_only)
        return True
    try:
        data=(handler.server.release/name).read_bytes()
    except OSError:
        handler._send(404,"","text/plain",head_only=head_only)
        return True
    total=len(data)
    headers=[("Accept-Ranges","bytes")]
    value=handler.headers.get("Range")
    if value:
        match=re.fullmatch(r"bytes=([0-9]{0,12})-([0-9]{0,12})",value)
        start,end=0,total-1
        if match and match[1]:
            start=int(match[1])
            if match[2]:end=min(int(match[2]),end)
        elif match and match[2] and int(match[2])>0:
            start=max(0,total-int(match[2]))
        else:start=total
        if start>=total or end<start:
            handler._send(416,"","video/mp4",headers+[("Content-Range","bytes */"+str(total))],head_only=head_only)
        else:
            handler._send(206,data[start:end+1],"video/mp4",headers+[("Content-Range",f"bytes {start}-{end}/{total}")],head_only=head_only)
    else:
        handler._send(200,data,"video/mp4",headers,head_only=head_only)
    return True

def handle_get(handler,parts):
    if parts.path=="/privacy":
        policy=contacts.approved_privacy_text() if not parts.query else None
        if policy is None:
            handler._send(404,"not found\n","text/plain; charset=utf-8")
        else:
            _page(handler,'<h1>プライバシーポリシー</h1><div class="policy-text">'+_e(policy)+'</div><p><a href="/privacy/request">個人情報に関する法定請求・苦情の受付</a></p>')
        return True
    if handle_animation(handler,parts):return True
    if parts.path=="/participate/style.css":
        handler._send(200,PARTICIPANT_CSS,"text/css; charset=utf-8")
        return True
    if parts.path not in ("/participate","/participate/claim","/participate/result"):return False
    try:
        now=int(time.time())
        with closing(connect(str(handler.server.draft_store.path))) as db:
            if parts.path=="/participate/result":
                _result_view(handler,db,_query(parts.query,{"result"})["result"],now)
            elif parts.path=="/participate":
                if parts.query.startswith("reverse="):
                    data=_query(parts.query,{"reverse"})
                    campaign,_user=c.reverse_target(db,c.digest(data["reverse"]),now)
                    confirmed=c.confirmed_flow(db,campaign)
                    consent=('<p>Tumblrにログインすると、Telegramの応募と自動で連携します。</p><p><small>ログインして進むと、両アカウントの応募情報の照合に同意したことになります。</small></p>'+_hidden("consent","yes") if confirmed else '<p><label><input name="consent" value="yes" type="checkbox" required> 両アカウントの応募情報の照合に同意します。</label></p>')
                    _page(handler,'<h1>Tumblrでも応募する</h1><p>Telegramの応募にTumblrの応募条件を追加します。追加応募をしなくても、成立済みのTelegram応募は有効です。</p>'+_tumblr_guide(c.terms(db,campaign))+
                          '<form method="post" action="/participate/start">'+_hidden("reverse",data["reverse"])+
                          _reblog_field(c.terms(db,campaign))+consent+
                          '<button>'+("Tumblrにログインして応募する" if confirmed else "Tumblrで応募する")+'</button></form>')
                else:
                    data=_query(parts.query,{"link"});_view(handler,db,data["link"],now)
            else:
                data=_query(parts.query,{"ticket"})
                campaign,applicant=_ticket_owner(db,data["ticket"],now)
                row=_winner(db,campaign,applicant,now)
                award=c.award(db,campaign,applicant)
                if c.terms(db,campaign) and award is None:
                    raise ValueError("campaign_claim_not_available")
                quantity=award["quantity"] if award else 1
                _page(handler,"<h1>"+_e(row[2])+"：受取手続き</h1><p>賞品："+str(quantity)+"点</p>"+_shipping_form(_hidden("ticket",data["ticket"])))
    except (ValueError,TypeError,OSError,PermissionError,sqlite3.Error):_error(handler)
    return True

def handle_post(handler,parts,same_origin):
    if parts.path not in ("/participate/start","/participate/complete","/participate/link","/participate/claim","/participate/result","/participate/contact","/participate/contact/email","/participate/contact/telegram"):return False
    if parts.query or not same_origin(handler):
        _error(handler,403);return True
    try:
        now=int(time.time())
        with closing(connect(str(handler.server.draft_store.path))) as db:
            if parts.path in ("/participate/contact","/participate/contact/email","/participate/contact/telegram"):
                keys={"link","method","email"} if parts.path=="/participate/contact" else {"link","code"} if parts.path=="/participate/contact/email" else {"link"}
                data=_form(handler,keys)
                campaign,*_=_public_campaign(db,data["link"]);session=_session(db,handler,now)
                if not session or session[1]!=campaign or not session[2]:raise ValueError("campaign_identity_unverified")
                subject=session[2]
                telegram=handler.server.assistant.bridge.adapters.get("telegram")
                mail=getattr(handler.server,"campaign_mail",None) or contacts.SMTPMail()
                if parts.path=="/participate/contact/email":
                    ok=contacts.confirm_email(db,campaign,subject,data["code"],now)
                    notice="メール通知先を確認しました。" if ok else "確認コードが無効または期限切れです。"
                elif parts.path=="/participate/contact/telegram":
                    ok=contacts.confirm_telegram(db,campaign,subject,now,telegram)
                    notice="Telegram通知先を連携しました。" if ok else "Telegram連携が未確認です。Botを開いてからもう一度確認してください。"
                elif data["method"]=="email":
                    outcome=contacts.choose_email(db,campaign,subject,data["email"],now,mail)
                    notice={"verified":"メール通知先確認済みです。","unconfigured":"メールアドレスを登録しました。現在メール送信設定が未接続のため、通知先は未確認です。","code_sent":"確認メールを送信サーバーが受け付けました（到達未確認）。届いた確認コードを入力してください。","send_unknown":"確認メールの送信結果が不明です。時間をおいて再登録してください。","quota_wait":"無料送信枠に達したため、確認メールを送信待ちに登録しました。枠が空いたら新しい確認コードを自動送信します。"}[outcome]
                elif data["method"]=="telegram":
                    url=contacts.choose_telegram(db,campaign,subject,now,telegram)
                    if url:
                        _page(handler,'<h1>Telegram通知先の連携</h1><p>10分以内にご自身のTelegramでBotを開いてください。通知専用です。グループ参加や追加応募は行いません。</p><p><a href="'+_e(url)+'">Telegramで連携する</a></p><form method="post" action="/participate/contact/telegram">'+_hidden("link",data["link"])+'<button>Telegram連携を確認する</button></form><p><a href="/participate?'+urlencode({"link":data["link"]})+'">応募ページへ戻る</a></p>')
                        return True
                    notice="Telegram通知先連携済みです。" if url is None else "Telegram通知先連携が未接続です。通知先は未確認です。"
                else:raise ValueError("campaign_contact_invalid")
                _view(handler,db,data["link"],now,notice)
            elif parts.path=="/participate/result":
                if handler.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/x-www-form-urlencoded":
                    raise ValueError("campaign_request_invalid")
                raw=handler._read_body(4096).decode("utf-8")
                if raw.startswith("result="):
                    token=_query(raw,{"result"})["result"]
                    campaign,applicant=_result_owner(db,token)
                    first=_reveal(db,campaign,applicant,now)
                    _result_view(handler,db,token,now,autoplay=first)
                else:
                    link=_query(raw,{"link"})["link"]
                    campaign,*_=_public_campaign(db,link)
                    session=_session(db,handler,now)
                    if not session or session[1]!=campaign or not session[2]:raise ValueError("campaign_identity_unverified")
                    applicant=c.applicant_for_tumblr(db,campaign,session[2])
                    if not applicant:raise ValueError("campaign_identity_unverified")
                    first=_reveal(db,campaign,applicant,now)
                    _view(handler,db,link,now,autoplay=first)
            elif parts.path=="/participate/start":
                if handler.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/x-www-form-urlencoded":
                    raise ValueError("campaign_request_invalid")
                raw=handler._read_body(4096).decode("utf-8")
                reverse_key=None
                fields=parse_qs(raw,keep_blank_values=True,strict_parsing=True,max_num_fields=3)
                if any(len(v)!=1 for v in fields.values()):raise ValueError("campaign_request_invalid")
                extra={"reblog"} if "reblog" in fields else set()
                if "reverse" in fields:
                    data=_query(raw,{"reverse","consent"}|extra)
                    reverse_key=c.digest(data["reverse"])
                    campaign,_user=c.reverse_target(db,reverse_key,now)
                elif "retry_reverse" in fields:
                    data=_query(raw,{"link","consent","retry_reverse"})
                    campaign,*_=_public_campaign(db,data["link"])
                    old_session=_session(db,handler,now)
                    if data["retry_reverse"]!="yes" or not c.confirmed_flow(db,campaign) or not old_session or old_session[1]!=campaign:
                        raise ValueError("campaign_identity_unverified")
                    binding=db.execute("SELECT COALESCE(generation_digest,token_digest) FROM campaign_reverse_sessions WHERE session_digest=?",(old_session[0],)).fetchone()
                    if not binding:raise ValueError("campaign_identity_link_invalid")
                    reverse_key=binding[0]
                    if c.reverse_target(db,reverse_key,now)[0]!=campaign:
                        raise ValueError("campaign_identity_link_invalid")
                else:
                    data=_query(raw,{"link","consent"}|extra)
                    campaign,*_=_public_campaign(db,data["link"])
                if retention.expired(db,campaign,now):raise ValueError("campaign_claim_not_available")
                if data["consent"]!="yes" or handler.server.owner_oauth is None:
                    raise ValueError("campaign_oauth_not_connected")
                # Accept a cached old form for compatibility, but never require,
                # trust or store its manually supplied reblog ID.
                start=handler.server.owner_oauth._client().begin(("basic",))
                token=secrets.token_urlsafe(32);key=c.digest(token)
                with db:
                    if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
                    db.execute("DELETE FROM campaign_participant_sessions WHERE expires_at<=?",(now,))
                    db.execute("DELETE FROM campaign_participant_oauth WHERE expires_at<=?",(now,))
                    if db.execute("SELECT COUNT(*) FROM campaign_participant_oauth WHERE expires_at>?",(now,)).fetchone()[0]>=1000:
                        raise ValueError("campaign_oauth_pending_limit")
                    db.execute("INSERT INTO campaign_participant_sessions VALUES(?,?,NULL,?)",(key,campaign,now+1800))
                    db.execute("INSERT INTO campaign_participant_oauth VALUES(?,?,?)",(c.digest(start.state),key,now+600))
                    if reverse_key:
                        c.bind_reverse_session(db,key,reverse_key,now)
                handler._send(303,"","text/plain; charset=utf-8",
                              [("Location",start.url),("Set-Cookie",COOKIE+"="+token+"; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=1800")])
            elif parts.path=="/participate/complete":
                data=_form(handler,{"link"});campaign,*_=_public_campaign(db,data["link"])
                session=_session(db,handler,now)
                if not c.confirmed_flow(db,campaign) or not session or session[1]!=campaign or not session[2]:
                    raise ValueError("campaign_identity_unverified")
                c.complete_tumblr(db,campaign,session[0],session[2],now)
                handler._send(303,"","text/plain; charset=utf-8",[("Location","/participate?"+urlencode({"link":data["link"]}))])
            elif parts.path=="/participate/link":
                data=_form(handler,{"link","consent"});campaign,*_=_public_campaign(db,data["link"])
                session=_session(db,handler,now)
                if data["consent"]!="yes" or not session or session[1]!=campaign or not session[2]:
                    raise ValueError("campaign_identity_consent_required")
                subject=session[2];applicant=c.applicant_for_tumblr(db,campaign,subject)
                if c.confirmed_flow(db,campaign) and not applicant:
                    if db.execute("SELECT 1 FROM campaign_reverse_sessions WHERE session_digest=?",(session[0],)).fetchone():
                        raise ValueError("campaign_identity_already_linked")
                    applicant=c.complete_tumblr(db,campaign,session[0],subject,now)
                if not applicant or c.cohort(db,campaign,applicant)!="tumblr":
                    raise ValueError("campaign_identity_already_linked")
                _,deadline=c.open_window(db,campaign,now)
                from tumblrkit.gate_entry_runtime import GateEntry
                telegram=handler.server.assistant.bridge.adapters.get("telegram")
                prepared=GateEntry(db,telegram).prepare(campaign,"consent:"+secrets.token_hex(16),local_only=False)
                if not prepared["public_url"]:raise ValueError("campaign_gate_not_connected")
                now=int(time.time());c.bind_link(db,campaign,prepared["link_id"],subject,min(deadline,now+600),now)
                guidance=("GATE通過済み会員はそのまま応募できます。未参加者は承認質問GATEと実参加を完了してください。" if c.current_member_application(db,campaign) else "承認と実参加が必要です。既に参加済みの場合は新規参加の対象外です。")
                _page(handler,'<h1>Telegramでも応募する</h1><p>10分以内にご自身のTelegramアカウントで開いてください。'+guidance+'</p><a href="'+_e(prepared["public_url"])+'">Telegramへ</a><p>期限切れ・登録途中の場合は<a href="/participate?'+urlencode({"link":data["link"]})+'">応募ページへ戻る</a>。成立済みのTumblr応募は有効です。</p>')
            else:
                if handler.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/x-www-form-urlencoded":
                    raise ValueError("campaign_request_invalid")
                raw=handler._read_body(4096).decode("utf-8")
                data=parse_qs(raw,keep_blank_values=True,strict_parsing=True,max_num_fields=5)
                expected={"recipient","postal_code","address","consent"}
                if set(data) not in (expected|{"ticket"},expected|{"link"},expected|{"result"}) or any(len(v)!=1 for v in data.values()):
                    raise ValueError("campaign_request_invalid")
                fields={k:v[0] for k,v in data.items()}
                if "result" in fields:
                    campaign,applicant=_result_owner(db,fields["result"])
                    submit_shipping(db,campaign,applicant,fields,now)
                elif "ticket" in fields:
                    campaign,applicant=_ticket_owner(db,fields["ticket"],now)
                    submit_shipping(db,campaign,applicant,fields,now,ticket=fields["ticket"])
                else:
                    campaign,*_=_public_campaign(db,fields["link"]);session=_session(db,handler,now)
                    if not session or session[1]!=campaign or not session[2]:raise ValueError("campaign_identity_unverified")
                    applicant=c.applicant_for_tumblr(db,campaign,session[2])
                    if not applicant:raise ValueError("campaign_identity_unverified")
                    submit_shipping(db,campaign,applicant,fields,now)
                _page(handler,"<h1>受取手続きが完了しました</h1><p>賞品の発送をお待ちください。</p>")
    except (ValueError,TypeError,OSError,PermissionError,sqlite3.Error):_error(handler)
    return True
