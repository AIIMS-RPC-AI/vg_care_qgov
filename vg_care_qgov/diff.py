"""Summarise what a proposed questionnaire write changes. Pure: dicts in, dict out."""

TOP_LEVEL = ("title", "description", "status", "styling_metadata", "actions")
NEUTRAL = (None, "", [], {})


def _flatten(questions, parent=None, out=None):
    """link_id -> question without its children, plus the parent link_id; insertion-ordered."""
    out = {} if out is None else out
    for question in questions or []:
        link_id = question["link_id"]
        out[link_id] = {
            **{k: v for k, v in question.items() if k != "questions"},
            "parent": parent,
        }
        _flatten(question.get("questions"), link_id, out)
    return out


def _brief(question):
    return {
        "link_id": question["link_id"],
        "text": question.get("text"),
        "type": question.get("type"),
    }


def diff_questionnaire(live: dict, proposed: dict) -> dict:
    """`proposed` is the normalised write payload (defaults omitted, as core stores it).

    A top-level field the payload omits is unchanged, as in a core PUT.
    """
    fields = {}
    for name in TOP_LEVEL:
        if name not in proposed:
            continue
        old, new = live.get(name), proposed[name]
        if old != new and not (old in NEUTRAL and new in NEUTRAL):
            fields[name] = {"from": old, "to": new}

    old_q, new_q = _flatten(live.get("questions")), _flatten(proposed.get("questions"))
    changed = []
    for link_id in old_q.keys() & new_q.keys():
        old, new = old_q[link_id], new_q[link_id]
        keys = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
        if keys:
            changed.append(
                {
                    "link_id": link_id,
                    "text": new.get("text"),
                    "fields": {k: {"from": old.get(k), "to": new.get(k)} for k in keys},
                }
            )
    common = old_q.keys() & new_q.keys()
    return {
        "fields": fields,
        "questions": {
            "added": [_brief(new_q[k]) for k in new_q if k not in old_q],
            "removed": [_brief(old_q[k]) for k in old_q if k not in new_q],
            "changed": sorted(changed, key=lambda c: c["link_id"]),
            "reordered": [k for k in old_q if k in common]
            != [k for k in new_q if k in common],
        },
    }
