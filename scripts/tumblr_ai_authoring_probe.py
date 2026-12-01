"""One actual free-router authoring operation, synthetic input only."""
import os
from tumblrkit.assistant import Assistant, providers_from_env
from scripts.tumblr_ai_probe import _private_quota

def main():
    env=os.environ
    if (env.get("TUMBLR_AI_LIVE_ENABLED")!="1" or
        env.get("TUMBLR_AI_ROUTING_MODE")!="free_router" or
        env.get("TUMBLR_OPENROUTER_MODEL")!="openrouter/free"):
        print("AUTHORING=FAIL reason=free_route_required")
        return 2
    if not env.get("TUMBLR_OPENROUTER_API_KEY"):
        print("AUTHORING=FAIL reason=credential_not_available")
        return 2
    if not _private_quota(env.get("TUMBLR_AI_QUOTA_DB","")):
        print("AUTHORING=FAIL reason=quota_unavailable")
        return 2
    try:
        providers=providers_from_env(env)
        if len(providers)!=1 or providers[0].name!="openrouter" or providers[0].paid:
            print("AUTHORING=FAIL reason=free_route_required")
            return 2
        result=Assistant(providers=providers).author_copy("campaign",{"prize":"架空の読書会の参加記念カード"})
        if result.get("provider")!="openrouter" or not result.get("text"):
            print("AUTHORING=FAIL reason=invalid_response")
            return 1
    except Exception as error:
        code=getattr(error,"code",str(error))
        if code not in {"rate_limited","free_tier_exhausted","model_forbidden","failed","invalid_response","network_unavailable","ai_disabled","quota_exhausted","quota_cooldown","quota_unavailable","ai_copy_unverified","ai_not_connected"}:
            code="unverified"
        print("AUTHORING=FAIL reason="+code)
        return 1
    print("AUTHORING=PASS provider=openrouter model=openrouter/free")
    return 0
if __name__=="__main__":
    raise SystemExit(main())
