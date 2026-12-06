"""Typed, ordered dependency plans using existing conversation operation owners.

Only verified result fields may feed a dependent step. No dynamic code, raw
network requests, inferred consent, or automatic retry of uncertain effects.
"""
import json
import re

STEP_ID=re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
UNKNOWN_EFFECT_CODES=frozenset((
    "tumblr_publish_uncertain","tumblr_publish_readback_unverified","tumblr_publish_reconcile_required",
    "tumblr_mutation_uncertain","tumblr_post_readback_unverified","tumblr_post_reconcile_required",
    "engagement_post_uncertain","engagement_readback_unverified","engagement_reconcile_required",
    "tumblr_filter_effect_unknown","tumblr_filter_readback_unavailable",
    "tumblr_filter_readback_mismatch","tumblr_filter_reconcile_required",
    "management_write_uncertain","management_readback_unavailable",
    "management_readback_unresolved","management_unknown_write_no_replay",
    "management_receipt_unavailable",
))
OUTPUTS={
    **{action:frozenset(("target",)) for action in ("tumblr_api.post_npf_create","tumblr_api.post_npf_edit","tumblr_api.post_npf_reblog","tumblr_api.post_legacy_create","tumblr_api.post_legacy_edit","tumblr_api.post_legacy_reblog")},
    "publisher.01":frozenset(("draft_id",)),
    "publisher.02":frozenset(("draft_id",)),
    "publisher.03":frozenset(("draft_id",)),
    "publisher.04":frozenset(("draft_id",)),
    "publisher.05":frozenset(("draft_id",)),
    "publisher.06":frozenset(("draft_id",)),
    "publisher.08":frozenset(("draft_id","schedule_id")),
    "publisher.09":frozenset(("schedule_id",)),
    "campaign.01":frozenset(("campaign_id",)),
    "campaign.02":frozenset(("campaign_id","draft_id")),
    "campaign.03":frozenset(("campaign_id",)),
    "campaign.04":frozenset(("campaign_id",)),
    "engagement.02":frozenset(("draft_id",)),
}


class PlanReferenceError(ValueError):
    """Stable public error code with fixed, non-sensitive failure detail."""
    def __init__(self,detail):
        super().__init__("plan_reference_invalid")
        self.detail=detail


def prompt_contract():
    """Generate model-facing output contract from the actual result registry."""
    example={"action":"","target":"","question":"","reply":"","fields":{},
             "dependent_operations":[
                 {"id":"s1","action":"publisher.01","fields":{"text":"利用者指定本文"},"depends_on":[]},
                 {"id":"s2","action":"publisher.06","fields":{"draft_id":{"from":"s1","key":"draft_id"}},"depends_on":["s1"]}]}
    outputs={action:sorted(keys) for action,keys in sorted(OUTPUTS.items())}
    return (
        "依存計画ではdependent_operationsのみを使い、action,target,questionは空文字、fieldsは空オブジェクト。"
        "operationsとresult_stepsは含めない。各段はid,action,fields,depends_onの4キーだけ。"
        "idは英字で始まる32文字以内の英数字・アンダースコアで、段ごとに一意。depends_onは先行段idの配列。"
        "未生成のIDは文字列で作らない。参照は入力欄の名前をkeyに指定し、fromには先行段のidだけを入れる。"
        "fromの段idを必ず同じ段のdepends_onにも入れる。fromは操作名ではない。"
        "参照元操作が生成できる値は次の一覧だけ。別名や架空の出力名は使わない。\n"
        "参照可能出力="+json.dumps(outputs,ensure_ascii=False,separators=(",",":"))+"\n"
        "完全な依存計画JSON例（下書き保存後、その同じ下書きの表示）：\n"
        +json.dumps(example,ensure_ascii=False,separators=(",",":"))+"\n"
        "上の本文は例示。実際の本文と対象は利用者の入力を使う。実行済みと推測しない。"
        "依存段の成功と出力確認がない場合は後続段は実行されない。"
    )


def normalize(items,schemas,explicit):
    if not isinstance(items,list) or not 1<=len(items)<=8:
        raise ValueError("plan_length_invalid")
    known={}
    normalized=[]
    for item in items:
        if not isinstance(item,dict) or set(item)!={"id","action","fields","depends_on"}:
            raise ValueError("plan_step_invalid")
        ident,action,fields,deps=(item[k] for k in ("id","action","fields","depends_on"))
        if (not isinstance(ident,str) or not STEP_ID.fullmatch(ident) or ident in known
                or not isinstance(action,str) or action not in schemas
                or not isinstance(fields,dict) or set(fields)-set(schemas[action])
                or not isinstance(deps,list) or any(not isinstance(d,str) or d not in known for d in deps)
                or len(set(deps))!=len(deps)):
            raise ValueError("plan_step_invalid")
        accepted={}
        for key,val in fields.items():
            if key=="rights":
                continue  # Only the live owner answer can grant saving rights.
            if isinstance(val,dict):
                if set(val)!={"from","key"}:
                    raise PlanReferenceError("reference_shape")
                if not isinstance(val["from"],str) or val["from"] not in known:
                    raise PlanReferenceError("reference_source")
                if val["from"] not in deps:
                    raise PlanReferenceError("reference_not_dependency")
                if val["key"]!=key:
                    raise PlanReferenceError("reference_field_mismatch")
                if key not in OUTPUTS.get(known[val["from"]],()):
                    raise PlanReferenceError("reference_output_unsupported")
                if key in explicit:
                    raise PlanReferenceError("reference_explicit_conflict")
                accepted[key]=dict(val)
            elif type(val) in (str,int) and 0<len(str(val))<=(16000 if key=="post_spec" and action.startswith("tumblr_api.post_") else 2000):
                if key in explicit and str(val)!=explicit[key]:
                    raise ValueError("plan_explicit_input_conflict")
                accepted[key]=val
            else:
                raise ValueError("plan_field_invalid")
        normalized.append({"id":ident,"action":action,"fields":accepted,"depends_on":list(deps)})
        known[ident]=action
    return normalized


def initialize(dialog,items):
    dialog["dependent_plan"]={item["id"]:{"action":item["action"],"state":"PLANNED","outputs":{}}
                              for item in items}
    dialog["queue"]=[dict(item) for item in items]


def advance(dialog):
    plan=dialog.get("dependent_plan",{})
    dialog["current"]=None
    dialog["fields"]={}
    dialog.pop("active_step_id",None)
    while dialog["queue"]:
        item=dialog["queue"].pop(0)
        ident=item["id"]
        record=plan[ident]
        if any(plan[dep]["state"]!="SUCCEEDED" for dep in item["depends_on"]):
            record["state"]="SKIPPED"
            record["reason"]="dependency_not_succeeded"
            continue
        fields={}
        for key,val in item["fields"].items():
            if isinstance(val,dict):
                result=plan[val["from"]]["outputs"].get(val["key"])
                if not isinstance(result,str):
                    record["state"]="SKIPPED"
                    record["reason"]="dependency_output_missing"
                    break
                fields[key]=result
            else:
                fields[key]=val
        if record["state"]=="SKIPPED":
            continue
        dialog["active_step_id"]=ident
        dialog["current"],dialog["fields"]=item["action"],fields
        record["state"]="READY"
        return


def mark(dialog,response,wait=None):
    ident=dialog.get("active_step_id")
    if not ident:return
    record=dialog["dependent_plan"][ident]
    if wait:
        record["state"]=wait
        return
    if response.get("state")=="completed" and response.get("effect_verification")=="acknowledged":
        record["state"]="UNKNOWN"
        record["reason"]="provider_acknowledged_readback_unverified"
    elif response.get("state")=="completed":
        record["state"]="SUCCEEDED"
        context=response.get("verified_outputs")
        if isinstance(context,dict):
            record["outputs"]={key:val for key,val in context.items()
                if key in OUTPUTS.get(record["action"],()) and isinstance(val,str)
                and re.fullmatch(r"[A-Za-z0-9_.:\\-]{1,150}",val)}
    else:
        code=response.get("error_code")
        unknown=isinstance(code,str) and code in UNKNOWN_EFFECT_CODES
        record["state"]="UNKNOWN" if unknown else "FAILED"
        record["reason"]=code if unknown else str(response.get("state","failed"))[:80]
    dialog.pop("active_step_id",None)


def report(dialog,response):
    plan=dialog.get("dependent_plan")
    if not plan:return response
    rows=[{"id":key,"action":val["action"],"state":val["state"],
           **({"reason":val["reason"]} if "reason" in val else {})} for key,val in plan.items()]
    response["execution_steps"]=rows
    if dialog.get("plan_resume"):
        response["resume_plan"]=dialog["plan_resume"]
    if any(row["state"]=="CANCELLED" for row in rows) and response.get("state")=="completed":
        response["state"]="aborted"
        response["text"]+="\n中断済みの操作があります。全計画は完了していません。"
    if any(row["state"] in ("FAILED","SKIPPED","UNKNOWN") for row in rows):
        response["plan_partial"]=True
        if response.get("state")=="completed" and not dialog.get("queue") and not dialog.get("current"):
            response["state"]="failed"
            response["text"]+="\n依存関係を満たせない操作があり、全計画は完了していません。"
    return response
