"""One actual free-router authoring operation, synthetic input only."""
import os
import tempfile
from pathlib import Path
from tumblrkit.assistant import Assistant, providers_from_env
from scripts.tumblr_ai_probe import _private_quota

def verify_operation_selection(provider):
    """One natural-language operation on a real isolated local SQLite adapter."""
    from tumblrkit.analytics_runtime import AnalyticsAdapter
    from tumblrkit.bridge import Bridge
    from tumblrkit.discovery_store import DiscoveryStore

    class CountedProvider:
        name=provider.name
        paid=provider.paid
        calls=0
        def complete(self,prompt):
            self.calls+=1
            return provider.complete(prompt)

    counted=CountedProvider()
    with tempfile.TemporaryDirectory(prefix="tumblr-routing-") as folder:
        store=DiscoveryStore(Path(folder)/"discovery.sqlite3")
        assistant=Assistant(bridge=Bridge({"analytics":AnalyticsAdapter(store)}),
                            providers=[counted])
        result=assistant.turn("直近二十四時間に観測された運営活動を数値で把握したい")
        rows=result.get("view",{}).get("rows",[])
        return (counted.calls==1 and result.get("state")=="completed"
                and result.get("action")=="analytics.get_summary" and bool(rows)
                and all(row.get("period")=="過去24時間" for row in rows))

def verify_catalog_mutation(provider, diagnostic=False):
    """Real provider chooses an operation; only synthetic local data can change."""
    from tests.assistant_acceptance_support import app,candidate,request
    class CountedProvider:
        name=provider.name
        paid=provider.paid
        calls=0
        def complete(self,prompt):
            self.calls+=1
            return provider.complete(prompt)
    counted=CountedProvider()
    with app(providers=[counted]) as (server,root,oauth):
        candidate(server.httpd.discovery_store)
        result=request(server,timeout=65,message="このアプリ内の好みの投稿コレクションに追加してください。Tumblrには何も送らないでください。\n候補ID: source:123")
        item=server.httpd.library.selected(["source:123"])["items"][0]
        passed=(counted.calls==1 and result.get("provider")=="openrouter"
                and result.get("state")=="completed" and result.get("action")=="library.04"
                and item["favorite"] is True)
        if diagnostic:
            # Fixed fields only; never emit provider prose, prompts, credentials or IDs.
            from tumblrkit.action_catalog import BY_ID
            from tumblrkit.bridge import ALLOWED
            state=result.get("state")
            action=result.get("action")
            print("CATALOG_DIAGNOSTIC calls="+str(counted.calls)
                  +" state="+(state if state in {"completed","guidance","input_required","failed","confirmation_required","invalid_response","invalid_tool","unclear","not_connected","rate_limited","network_unavailable","free_tier_exhausted","model_forbidden","ai_disabled","quota_exhausted","quota_cooldown","quota_unavailable"} else "other")
                  +" action="+(action if action in BY_ID or action in ALLOWED else "none")
                  +" favorite="+str(item["favorite"] is True).lower())
        return passed

def verify_composite(provider,diagnostic=False):
    """One actual model request, two independent local mutations and readback."""
    from tests.assistant_acceptance_support import app,candidate,request
    class CountedProvider:
        name=provider.name
        paid=provider.paid
        calls=0
        def complete(self,prompt):
            self.calls+=1
            return provider.complete(prompt)
    counted=CountedProvider()
    with app(providers=[counted]) as (server,root,oauth):
        candidate(server.httpd.discovery_store)
        candidate(server.httpd.discovery_store,post="124")
        result=request(server,timeout=65,message="アプリ内だけで source:123 は閲覧した印を付け、source:124 は好みの投稿に加えてください。両方を指定した順に実行し、最後に保管済みの一覧を見せてください。外部サービスには送信しないでください。")
        rows={r["candidate_id"]:r for r in server.httpd.library.selected(["source:123","source:124"])["items"]}
        seen=rows["source:123"]["seen"] is True
        favorite=rows["source:124"]["favorite"] is True
        listed=result.get("view",{}).get("data",{}).get("total")==2
        passed=(counted.calls==1 and result.get("provider")=="openrouter" and result.get("state")=="completed"
                and seen and favorite and listed and not rows["source:123"]["favorite"] and not rows["source:124"]["seen"])
        if diagnostic:
            state=result.get("state")
            state=state if state in {"completed","guidance","input_required","failed","confirmation_required","invalid_response","invalid_tool","unclear","not_connected","rate_limited","network_unavailable","free_tier_exhausted","model_forbidden","ai_disabled","quota_exhausted","quota_cooldown","quota_unavailable"} else "other"
            print("COMPOSITE_DIAGNOSTIC calls="+str(counted.calls)+" state="+state+" seen="+str(seen).lower()
                  +" favorite="+str(favorite).lower()+" listed="+str(listed).lower()
                  +" complete="+str(result.get("state")=="completed").lower())
        return passed

def main(routing=False,catalog=False,composite=False):
    env=os.environ
    label="COMPOSITE_ACCEPTANCE" if composite else ("CATALOG_ACCEPTANCE" if catalog else ("ROUTING_ACCEPTANCE" if routing else "AUTHORING"))
    if (env.get("TUMBLR_AI_LIVE_ENABLED")!="1" or
        env.get("TUMBLR_AI_ROUTING_MODE")!="free_router" or
        env.get("TUMBLR_OPENROUTER_MODEL")!="openrouter/free"):
        print(label+"=FAIL reason=free_route_required")
        return 2
    if not env.get("TUMBLR_OPENROUTER_API_KEY"):
        print(label+"=FAIL reason=credential_not_available")
        return 2
    if not _private_quota(env.get("TUMBLR_AI_QUOTA_DB","")):
        print(label+"=FAIL reason=quota_unavailable")
        return 2
    try:
        providers=providers_from_env(env)
        if len(providers)!=1 or providers[0].name!="openrouter" or providers[0].paid:
            print(label+"=FAIL reason=free_route_required")
            return 2
        if composite:
            if not verify_composite(providers[0],diagnostic=True):
                print(label+"=FAIL reason=operation_not_verified")
                return 1
            print(label+"=PASS provider=openrouter model=openrouter/free operations=library.03,library.04,library.01")
            return 0
        if catalog:
            if not verify_catalog_mutation(providers[0],diagnostic=True):
                print("CATALOG_ACCEPTANCE=FAIL reason=operation_not_verified")
                return 1
            print("CATALOG_ACCEPTANCE=PASS provider=openrouter model=openrouter/free operation=library.04 persisted=true")
            return 0
        if routing:
            if not verify_operation_selection(providers[0]):
                print("ROUTING_ACCEPTANCE=FAIL reason=operation_not_verified")
                return 1
            print("ROUTING_ACCEPTANCE=PASS provider=openrouter model=openrouter/free operation=analytics.01")
            return 0
        result=Assistant(providers=providers).author_copy("campaign",{"prize":"架空の読書会の参加記念カード"})
        if result.get("provider")!="openrouter" or not result.get("text"):
            print(label+"=FAIL reason=invalid_response")
            return 1
    except Exception as error:
        code="acceptance_timeout" if isinstance(error,TimeoutError) else getattr(error,"code",str(error))
        if code not in {"rate_limited","free_tier_exhausted","model_forbidden","failed","invalid_response","network_unavailable","ai_disabled","quota_exhausted","quota_cooldown","quota_unavailable","ai_copy_unverified","ai_not_connected","acceptance_timeout"}:
            code="unverified"
        print(label+"=FAIL reason="+code)
        return 1
    print("AUTHORING=PASS provider=openrouter model=openrouter/free")
    return 0
if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--routing",action="store_true")
    parser.add_argument("--catalog",action="store_true")
    parser.add_argument("--composite",action="store_true")
    args=parser.parse_args()
    raise SystemExit(main(routing=args.routing,catalog=args.catalog,composite=args.composite))
