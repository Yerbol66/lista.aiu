"""Задания всех типов: снимок для показа, приём ответа, подсчёт баллов.

Снимок (payload, JSON) фиксирует то, что увидел ученик: порядок вариантов, числа задачи
с параметрами, текст разбора. Поэтому последующая правка вопроса не меняет прошлые попытки.

payload = {"type": "single"|"multi"|"match", "text", "context", "solution",
           "options": [{"k", "t", "c"}],                     # single / multi, в порядке показа
           "lefts": [{"k", "t"}], "rights": [{"k", "t"}]}     # match: левая k сопоставлена правой с тем же k
response = {"sel": [k, ...]}  или  {"map": {k_left: k_right}}
"""
from __future__ import annotations

import json
import random

from . import gen
from .grading import max_points, score_errors

LETTERS = "ABCDEFGHIJKLMNOP"


def instantiate(q, rng: random.Random | None = None, shuffle: bool = True) -> dict:
    rng = rng or random.Random()
    qtype = q.qtype or "single"
    opts = sorted(q.options, key=lambda o: o.id or 0)
    p = {"type": qtype, "text": q.text, "context": q.context.text if q.context else "",
         "solution": q.solution or "", "qid": q.id}
    if qtype == "match":
        p["lefts"] = [{"k": f"o{o.id}", "t": o.text} for o in opts if o.text]
        rights = [{"k": f"o{o.id}", "t": o.match} for o in opts]
        if shuffle:
            rng.shuffle(rights)
        p["rights"] = rights
        return p
    if q.gen:
        extra = [q.solution] if q.solution else []
        res = gen.generate(q.text, [o.text for o in opts], q.gen, rng, extra=extra or ())
        text, texts = res[0], res[1]
        p["text"] = text
        if extra:
            p["solution"] = res[2][0]
        options = [{"k": f"g{i}", "t": t, "c": bool(o.is_correct)} for i, (o, t) in enumerate(zip(opts, texts))]
    else:
        options = [{"k": f"o{o.id}", "t": o.text, "c": bool(o.is_correct)} for o in opts]
    if shuffle:
        rng.shuffle(options)
    p["options"] = options
    return p


def parse_response(p: dict, form) -> dict | None:
    """Ответ из формы: single — поле opt, multi — несколько opt, match — поля m_<k левой>."""
    if p["type"] == "match":
        rights = {r["k"] for r in p["rights"]}
        m = {}
        for left in p["lefts"]:
            v = str(form.get(f"m_{left['k']}", "") or "")
            if v in rights:
                m[left["k"]] = v
        return {"map": m} if m else None
    keys = {o["k"] for o in p["options"]}
    sel = [str(v) for v in form.getlist("opt") if str(v) in keys]
    if p["type"] == "single":
        sel = sel[:1]
    return {"sel": sorted(set(sel))} if sel else None


def grade(p: dict, resp: dict | None) -> tuple[int, int]:
    """(баллы, максимум). Пустой ответ — 0 баллов."""
    mp = max_points(p["type"])
    if not resp:
        return 0, mp
    if p["type"] == "match":
        m = resp.get("map", {})
        errors = sum(1 for left in p["lefts"] if m.get(left["k"]) != left["k"])
    else:
        correct = {o["k"] for o in p["options"] if o["c"]}
        sel = set(resp.get("sel", []))
        errors = len(correct ^ sel)
    return score_errors(p["type"], errors), mp


def build_view(p: dict, resp: dict | None, points: int | None, answered: bool) -> dict:
    """Данные для шаблона _item_body.html."""
    v = {"type": p["type"], "text": p["text"], "context": p.get("context", ""), "solution": p.get("solution", ""),
         "answered": answered, "points": points, "max_points": max_points(p["type"])}
    if p["type"] == "match":
        labels = {r["k"]: LETTERS[i] for i, r in enumerate(p["rights"])}
        m = (resp or {}).get("map", {})
        v["rights"] = [{"k": r["k"], "t": r["t"], "label": labels[r["k"]]} for r in p["rights"]]
        v["lefts"] = [{"k": lft["k"], "t": lft["t"], "chosen": m.get(lft["k"], ""),
                       "chosen_label": labels.get(m.get(lft["k"], ""), ""), "right_label": labels[lft["k"]],
                       "ok": m.get(lft["k"]) == lft["k"]} for lft in p["lefts"]]
    else:
        sel = set((resp or {}).get("sel", []))
        v["options"] = [{"k": o["k"], "t": o["t"], "c": o["c"], "sel": o["k"] in sel,
                         "letter": LETTERS[i]} for i, o in enumerate(p["options"])]
    return v


def attempt_item_view(item) -> dict:
    p = json.loads(item.payload)
    resp = json.loads(item.response) if item.response else None
    return build_view(p, resp, item.points, item.response is not None)


def practice_item_view(pi) -> dict:
    p = json.loads(pi.payload)
    resp = json.loads(pi.response) if pi.response else None
    return build_view(p, resp, pi.points, pi.answered_at is not None)
