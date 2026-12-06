"""Typed, ordered dependency plans using existing conversation operation owners.

Only verified result fields may feed a dependent step. No dynamic code, raw
network requests, inferred consent, or automatic retry of uncertain effects.
"""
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
                if (set(val)!={"from","key"} or not isinstance(val["from"],str)
                        or val["from"] not in deps or val["key"]!=key
                        or key not in OUTPUTS.get(known[val["from"]],())
                        or key in explicit):
                    raise ValueError("plan_reference_invalid")
                accepted[key]=dict(val)
            elif type(val) in (str,int) and 0<len(str(val))<=2000:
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
