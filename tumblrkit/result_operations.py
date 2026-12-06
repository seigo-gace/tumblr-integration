"""Typed, read-only composition over a verified discovery snapshot.

No network access, provider credentials or mutation is allowed here. Results
are candidate proposals; the existing per-target engagement gates own writes.
"""
import re

BLOG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
POST = re.compile(r"[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}")
TYPES = frozenset(("text", "image", "photo", "video", "audio", "quote", "link", "chat", "answer"))
ACTIONS = frozenset(("follow", "reblog", "like", "view"))


def validate_steps(steps):
    if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
        raise ValueError("result_steps_invalid")
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("result_step_invalid")
        op = step.get("op")
        if op == "type":
            if set(step) != {"op", "value"} or not isinstance(step["value"], str) or step["value"] not in TYPES:
                raise ValueError("result_type_invalid")
        elif op == "limit":
            if set(step) != {"op", "value"} or type(step["value"]) is not int or not 1 <= step["value"] <= 100:
                raise ValueError("result_limit_invalid")
        elif op == "distinct_blogs":
            if set(step) != {"op"}:
                raise ValueError("result_step_invalid")
        elif op == "candidates":
            value = step.get("actions")
            if set(step) != {"op", "actions"} or not isinstance(value, list) or not value or len(value) > 4 or any(not isinstance(a, str) or a not in ACTIONS for a in value) or len(set(value)) != len(value):
                raise ValueError("result_actions_invalid")
        else:
            raise ValueError("result_step_invalid")
    if steps[-1].get("op") != "candidates" or any(s.get("op") == "candidates" for s in steps[:-1]):
        raise ValueError("result_terminal_required")


def compose(rows, steps):
    """Return bounded candidates with original verified identities, never writes."""
    validate_steps(steps)
    if not isinstance(rows, list):
        raise ValueError("result_snapshot_invalid")
    selected = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        blog, post = row.get("blog"), row.get("candidate_id")
        if not isinstance(blog, str) or not BLOG.fullmatch(blog):
            continue
        if post and (not isinstance(post, str) or not POST.fullmatch(post) or post.split(":")[0] != blog):
            continue
        key = post or "blog:" + blog
        if key in seen:
            continue
        seen.add(key)
        selected.append(dict(row))
    source_count = len(selected)
    for step in steps:
        op = step["op"]
        if op == "type":
            wanted = {"photo", "image"} if step["value"] in ("photo", "image") else {step["value"]}
            selected = [r for r in selected if r.get("type") in wanted]
        elif op == "limit":
            selected = selected[:step["value"]]
        elif op == "distinct_blogs":
            blogs = set()
            selected = [r for r in selected if r["blog"] not in blogs and not blogs.add(r["blog"])]
        elif op == "candidates":
            actions = step["actions"]
            if "follow" not in actions and any(a in actions for a in ("like", "reblog")):
                selected = [r for r in selected if r.get("candidate_id")]
    return {"kind": "records", "status": "connected", "action": "tumblr.discover",
            "title": "取得済み結果からの操作候補", "columns": ["title", "type", "date", "url"],
            "rows": selected[:100], "total": len(selected), "truncated": len(selected) > 100,
            "source_count": source_count, "candidate_selection": True,
            "candidate_actions": list(steps[-1]["actions"])}
