"""One local call into the existing GayBBS GATE/MPB owner.

The running Bot owns Telegram credentials, approvals, verified topics and
durable delivery receipts. Tumblr does not duplicate these databases.
"""
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from tumblrkit.cm_links import append_cm_buttons, CMRegistry


class LocalTelegramOwner:
    def __init__(self, token_file, *, endpoint="http://127.0.0.1:8876/internal/tumblr",
                 member_id=None, transport=None, cm_registry=None, cm_store_path=None):
        if endpoint != "http://127.0.0.1:8876/internal/tumblr":
            raise ValueError("telegram_owner_endpoint_invalid")
        self.token = Path(token_file).read_text(encoding="utf-8").strip()
        if len(self.token) < 32:
            raise ValueError("telegram_owner_token_invalid")
        self.endpoint = endpoint
        self.member_id = member_id
        self.transport = transport or self._post
        self.cm_registry = cm_registry
        self.cm_store_path = cm_store_path

    def _post(self, value):
        request = Request(self.endpoint,
                          json.dumps(value, ensure_ascii=False).encode("utf-8"),
                          {"Content-Type": "application/json",
                           "Authorization": "Bearer " + self.token},
                          method="POST")
        with urlopen(request, timeout=8) as response:
            if response.status != 200:
                raise ValueError("telegram_owner_unavailable")
            return json.load(response)

    def campaign_capabilities(self, topic):
        result=self.transport({"action":"campaign_capabilities","destination":topic})
        return (isinstance(result,dict) and result.get("verified") is True
                and result.get("contract")=="tumblr-gate-v1")

    def supports_notification_contact(self,topic):
        result=self.transport({"action":"campaign_capabilities","destination":topic})
        return isinstance(result,dict) and result.get("verified") is True and result.get("notification_contact") is True

    def retire_campaign(self,topic,links,operations):
        return self.transport({"action":"campaign_retire","destination":topic,"link_ids":links,"operation_keys":operations})

    def prepare_notification(self,topic,link):
        return self.transport({"action":"notification_link","destination":topic,"link_id":link})

    def notification_contact(self,topic,link):
        return self.transport({"action":"notification_contact","destination":topic,"link_id":link})

    def notification_dm(self,topic,user,link,event,text):
        return self.transport({"action":"notification_dm","destination":topic,"user_id":user,"link_id":link,"operation_key":event,"text":text})

    def supports_account_link(self,topic):
        result=self.transport({"action":"campaign_capabilities","destination":topic})
        return isinstance(result,dict) and result.get("verified") is True and result.get("account_link") is True

    def supports_campaign_status(self,topic):
        result=self.transport({"action":"campaign_capabilities","destination":topic})
        return isinstance(result,dict) and result.get("verified") is True and result.get("campaign_status") is True

    def offer_campaign_bonus(self,topic,user,event,url,notice):
        return self.transport({"action":"campaign_link_dm","destination":topic,"user_id":user,
                               "operation_key":event,"text":url,"notice":notice})

    def campaign_status_dm(self,topic,user,event,text,link=None):
        payload={"action":"campaign_status_dm","destination":topic,"user_id":user,"operation_key":event,"text":text}
        if link is not None:payload["link_id"]=link
        return self.transport(payload)

    def offer_account_link(self,topic,user,event,url):
        return self.transport({"action":"campaign_link_dm","destination":topic,
                               "user_id":user,"operation_key":event,"text":url})

    def prepare_entry(self,topic,link):
        return self.transport({"action":"entry_link","destination":topic,"link_id":link})

    def entry_events(self,topic,link,after):
        return self.transport({"action":"entry_events","destination":topic,
                               "link_id":link,"after":str(after),"include_revisits":True})

    def entry_join_status(self,topic,link,user):
        return self.transport({"action":"entry_join_status","destination":topic,
                               "link_id":link,"user_id":user})

    def winner_dm(self,topic,user,event,text):
        return self.transport({"action":"winner_dm","destination":topic,
                               "user_id":user,"operation_key":event,"text":text})

    def winner_readback(self,topic,user,event,reference=None):
        payload={"action":"winner_readback","destination":topic,"user_id":user,"operation_key":event}
        if reference is not None:
            payload["message_id"]=reference
        return self.transport(payload)

    def preview_cm(self, destination, operation_key=None):
        """Read-only preview of CM selection; never advance the cursor."""
        if self.cm_store_path is None:
            return (self.cm_registry.select_for_operation(destination, operation_key)
                    if operation_key else self.cm_registry.select(destination)) if self.cm_registry else []
        with closing(sqlite3.connect(self.cm_store_path, timeout=3)) as db:
            registry = CMRegistry(db)
            return (registry.select_for_operation(destination, operation_key)
                    if operation_key else registry.select(destination))

    def perform(self, action, target, payload):
        if action == "telegram.check_membership":
            # The owner identity must come from the private app configuration.
            # In a future user-bound flow, the trusted server may inject it.
            if ":" in target:
                destination, user_id = target.split(":", 1)
            else:
                destination, user_id = target, self.member_id
            if not user_id:
                return {"verified": False, "status": "not_connected"}
            result = self.transport({"action": "member",
                                     "destination": destination,
                                     "user_id": str(user_id)})
            return {"verified": result.get("verified") is True,
                    "status": "member_verified" if result.get("verified") is True
                              else "not_verified"}
        if action == "telegram.publish_announcement":
            if self.cm_store_path is not None:
                with closing(sqlite3.connect(self.cm_store_path, timeout=3)) as db:
                    return self._publish_announcement(target, payload, CMRegistry(db))
            return self._publish_announcement(target, payload, self.cm_registry)
        raise ValueError("telegram_owner_action_invalid")

    def _publish_announcement(self, target, payload, registry):
            text, operation = payload.get("text"), payload.get("operation_key")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("announcement_text_required")
            if not isinstance(operation, str) or not operation:
                raise ValueError("announcement_operation_key_required")
            # Producer-owned URL rows are never replaced by the CM footer.
            # Only MPB is permitted to render the combined keyboard.
            original_rows = payload.get("buttons", [])
            if not isinstance(original_rows, list):
                raise ValueError("announcement_buttons_invalid")
            cm_selection = (registry.select_for_operation(target, operation)
                            if registry and payload.get("cm_disabled") is not True else [])
            cm_rows = append_cm_buttons([], cm_selection) if cm_selection else []
            expected_rows = append_cm_buttons(original_rows, cm_selection)
            # Existing MPB operation ledger is the recovery source. Check it
            # first, so a retry after a lost response only reads the post.
            try:
                previous = self.transport({"action": "lookup",
                                           "destination": target,
                                           "operation_key": operation})
            except (OSError, ValueError, TypeError, KeyError):
                return {"verified": False, "status": "unverified", "reference": None}
            message = previous.get("message_id") if isinstance(previous, dict) and previous.get("verified") is True else None
            if not isinstance(message, str) or not message:
                # No existing sent receipt: ask the same MPB owner to publish,
                # always reusing the Bridge's stable operation key.
                try:
                    result = self.transport({"action": "publish",
                                             "destination": target,
                                             "text": text,
                                             "operation_key": operation,
                                             **({"buttons": original_rows} if original_rows else {}),
                                             **({"cm_buttons": cm_rows} if cm_rows else {})})
                except (OSError, ValueError, TypeError, KeyError):
                    return {"verified": False, "status": "unverified", "reference": None}
                message = result.get("message_id") if isinstance(result, dict) else None
                if not isinstance(result, dict) or result.get("verified") is not True or not isinstance(message, str) or not message:
                    return {"verified": False, "status": "unverified", "reference": None}
            # A response from publish/lookup alone cannot prove delivery.
            # The existing Bot's owner-bound readback is authoritative.
            try:
                receipt = self.transport({"action": "readback",
                                          "destination": target,
                                          "message_id": message})
            except (OSError, ValueError, TypeError, KeyError):
                return {"verified": False, "status": "unverified", "reference": message}
            verified = isinstance(receipt, dict) and receipt.get("verified") is True
            if verified:
                keyboard = receipt.get("inline_keyboard")
                # Empty means no buttons were approved. Verify their absence
                # too: CMなし must not be reported as successful if the
                # provider unexpectedly attached any keyboard.
                verified = isinstance(keyboard, list) and keyboard == expected_rows
            if verified and cm_rows:
                try:
                    ids = [item["id"] for item in cm_selection]
                    if not registry.is_advanced(target, operation, ids):
                        registry.advance_after_delivery(
                            target, operation, ids, verified=True)
                except ValueError:
                    verified = False
            return {"verified": verified,
                    "status": "published" if verified else "unverified",
                    "reference": message}
    

def telegram_owner_from_env(env=None, *, cm_store_path=None):
    env = os.environ if env is None else env
    key_file = env.get("TUMBLR_BRIDGE_KEY_FILE", "")
    if not key_file:
        existing = Path.home() / ".config" / "tgtumbler" / "bridge" / "owner-token"
        if not existing.is_file():
            return None
        key_file = str(existing)
    return LocalTelegramOwner(key_file,
                              member_id=env.get("TUMBLR_TELEGRAM_MEMBER_ID"),
                              cm_store_path=cm_store_path)
