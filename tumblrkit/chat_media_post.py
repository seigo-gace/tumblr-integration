"""Build an exact, owner-selected media proposal. No AI or remote IO."""
import json
import re

COMMAND=re.compile(r"(?:(?:この|その|添付(?:した|の)?|さっきの)?(?:画像|写真|動画|音声|メディア|ファイル)(?:を|で))?(?:(?:Tumblr(?:に|へ))?)(?:(下書き|非公開|キュー)(?:で|として|に))?(?:投稿|公開|保存)(?:して(?:ください|くれ)?|しろ|したい|する)[。！!]*")

def proposal(records,message,options,explicit):
    if not explicit:
        lines=message.strip().splitlines()
        command=COMMAND.fullmatch(lines[0].strip()) if lines else None
        if not command:return None
        state={None:"published","下書き":"draft","非公開":"private","キュー":"queue"}[command.group(1)]
        options={"caption":"","tags":"","state":state}
        seen=set()
        for line in lines[1:]:
            key,sep,value=line.partition(":")
            if not sep:key,sep,value=line.partition("：")
            field={"本文":"caption","タグ":"tags"}.get(key.strip())
            if not sep or not field or field in seen:raise ValueError("media_post_input_invalid")
            seen.add(field);options[field]=value.strip()
    if not isinstance(options,dict) or set(options)-{"caption","tags","state"}:raise ValueError("media_post_input_invalid")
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
    if tags:
        # Keep entered tag text, removing separator whitespace only. Provider
        # readback returns tag arrays, not the wire comma-separated string.
        spec["tags"]=",".join(tag.strip() for tag in tags.split(",") if tag.strip())
    return {"post_spec":json.dumps(spec,ensure_ascii=False,separators=(",",":"))}
