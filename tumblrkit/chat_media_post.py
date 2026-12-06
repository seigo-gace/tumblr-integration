"""Build an exact, owner-selected media proposal. No AI or remote IO."""
import json
import re
from datetime import datetime

COMMAND=re.compile(r"(?:(?:この|その|添付(?:した|の)?|さっきの)?(?:画像|写真|動画|音声|メディア|ファイル|添付)(?:を|で)?\s*)?(?:Tumblr(?:に|へ)\s*)?(?:(下書き|非公開|キュー|予約)(?:で|として|に)?\s*)?(投稿|公開|保存)(?:して(?:ください|くれ|ほしい)?|しろ|したい|する|をお願い(?:します)?)[。！!]*",re.IGNORECASE)

def proposal(records,message,options,explicit):
    if not explicit:
        lines=message.strip().splitlines()
        command=COMMAND.fullmatch(lines[0].strip()) if lines else None
        if not command:return None
        mode,verb=command.groups()
        # A bare "save" is not authorization to propose a public post.
        if verb=="保存" and mode!="下書き":return None
        state={None:"published","下書き":"draft","非公開":"private","キュー":"queue","予約":"queue"}[mode]
        options={"caption":"","tags":"","state":state}
        seen=set()
        for line in lines[1:]:
            key,sep,value=line.partition(":")
            if not sep:key,sep,value=line.partition("：")
            field={"本文":"caption","タグ":"tags","予約日時":"publish_on"}.get(key.strip())
            if not sep or not field or field in seen:raise ValueError("media_post_input_invalid")
            seen.add(field);options[field]=value.strip()
        if mode=="予約" and not options.get("publish_on"):raise ValueError("media_post_input_invalid")
    if not isinstance(options,dict) or set(options)-{"caption","tags","state","publish_on"}:raise ValueError("media_post_input_invalid")
    if not records:raise ValueError("media_post_no_attachment")
    caption=options.get("caption","");tags=options.get("tags","");state=options.get("state","published")
    if not isinstance(caption,str) or len(caption)>4096 or not isinstance(tags,str) or len(tags)>4096 or state not in ("published","draft","private","queue"):
        raise ValueError("media_post_input_invalid")
    blocks=[{"type":"text","text":caption}] if caption else []
    for item in records:
        kind=item["media_type"].split("/")[0]
        if kind not in ("image","audio","video"):raise ValueError("media_post_type_invalid")
        ref={"attachment_id":item["id"]}
        blocks.append({"type":kind,"media":[ref] if kind=="image" else ref})
    spec={"state":state,"content":blocks}
    if "publish_on" in options:
        stamp=options["publish_on"]
        if state!="queue" or not isinstance(stamp,str) or len(stamp)>64:
            raise ValueError("media_post_input_invalid")
        try:
            parsed=datetime.fromisoformat(stamp.replace("Z","+00:00"))
            if parsed.tzinfo is None:raise ValueError("timezone_required")
        except (ValueError,TypeError,OverflowError) as exc:
            raise ValueError("media_post_input_invalid") from exc
        spec["publish_on"]=stamp
    if tags:
        # Keep entered tag text, removing separator whitespace only. Provider
        # readback returns tag arrays, not the wire comma-separated string.
        spec["tags"]=",".join(tag.strip() for tag in tags.split(",") if tag.strip())
    return {"post_spec":json.dumps(spec,ensure_ascii=False,separators=(",",":"))}
