"""What the workbench shows and changes of her notes: people cards, room card, diary."""

import json

from . import cards, memory

LABELS = {"into": "爱好", "jokes": "和她的梗", "with_her": "和她的关系", "now": "最近", "note": "备注"}
DIARY_DAYS = 7


def person(db, room, uid, now):
    """The card as the owner sees it, or None when she has no impression yet."""
    card = cards._person(db, room, uid)
    if not card:
        return None
    shown = {field: card[field] for field in LABELS}
    if card["now_until"] <= now:
        shown["now"] = ""
    if not any(shown.values()) and not card["hidden"]:
        return None
    return dict(shown, hidden=bool(card["hidden"]), updated=int(card["updated"]))


def overview(db, room, now, on):
    """Room card and recent diary for the memory page."""
    card = cards._room_card(db, room, now)
    days = []
    for row in memory.rows(db, "SELECT * FROM self_diary WHERE room=? ORDER BY day DESC LIMIT ?", room, DIARY_DAYS):
        day = {field: json.loads(row[field]) for field in cards._DIARY_LISTS}
        days.append(dict(day, day=row["day"], mood=row["mood"]))
    return dict(on=bool(on), vibe=card["vibe"],
                memes=[dict(name=item["name"], gloss=item["gloss"]) for item in card["memes"]],
                ongoing=[item["topic"] for item in card["ongoing"]], diary=days)


def change(db, room, uid, op, payload, now):
    """Apply one owner action. Returns an error text for the owner, or ''."""
    if op in ("hide", "show"):
        cards.hide(db, room, uid, op == "hide")
        return ""
    if op == "drop":
        field, value = payload.get("field"), payload.get("value")
        if field not in LABELS or type(value) is not str:
            raise ValueError("invalid card item")
        current = cards._person(db, room, uid).get(field)
        items = current if isinstance(current, list) else [current] if current else []
        if value not in items:
            return "这一条已经变了，请重新打开看看"
        cards.forget(db, room, uid, field, items.index(value))
        return ""
    if op != "edit":
        raise ValueError("invalid card action")
    patch = payload.get("card")
    if type(patch) is not dict or not patch or patch.keys() - LABELS.keys():
        raise ValueError("invalid card")
    # Refuse the whole edit rather than silently losing the part she may not keep.
    clean = cards._person_patch(patch, now, owner=True)
    lost = [LABELS[field] for field, value in patch.items()
            if field not in clean or isinstance(value, list) and len(clean[field]) != len(value)
            or type(value) is str and value.strip() != clean[field]]
    if lost:
        return "「" + "、".join(lost) + "」没保存：太长、太多，或者写了账号、住址、病情这类不该记的内容"
    cards.edit(db, room, uid, patch, now=now)
    return ""
