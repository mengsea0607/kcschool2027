"""Automatic timetable: teaching-load plan -> teacher allocation -> conflict-free timetable.

Plan row   : (class, code, teacher_id | None, hours per week)       [table teach_plan]
Teacher rule: days the teacher is not available + max lessons per day [meta 'tt_rules']
Hard rules : a class has one lesson per hour, a teacher is in one class per hour, no lessons on a
             teacher's days off, Saturday has no afternoon lessons.
Soft rules : spread a subject over the week, at most 2 hours of one subject a day (a double
             period is welcome), few gaps in a teacher's day.
"""
import random
import re
import time

import _excel as ie
from _db import PERIOD_TIME, SESSION_OF_PERIOD, WEEKDAYS

MAX_DAY_DEFAULT = 6
SATURDAY = 6


def slots():
    """All (weekday, period) of a school week: Mon-Fri every hour, Saturday the morning only."""
    return [(wd, p) for wd in sorted(WEEKDAYS) for p in sorted(PERIOD_TIME)
            if not (wd == SATURDAY and SESSION_OF_PERIOD.get(p) != "am")]


def prefix(code):
    m = re.match(r"[A-Za-z]+", code or "")
    return (m.group(0) if m else code or "").lower()


# ------------------------------------------------------------------ plan
def plan_from_schedule(db):
    """Teaching-load plan = what the current timetable already gives each class."""
    codes = {r["code"]: r["teacher_id"] for r in db.q("SELECT code, teacher_id FROM teacher_codes")}
    cells = {}
    for r in db.q("SELECT class_name, code, teacher_id FROM schedule"):
        d = cells.setdefault((r["class_name"], r["code"]), {"n": 0, "t": {}})
        d["n"] += 1
        if r["teacher_id"]:
            d["t"][r["teacher_id"]] = d["t"].get(r["teacher_id"], 0) + 1
    out = []
    for (cls, code), d in sorted(cells.items()):
        tid = max(d["t"], key=d["t"].get) if d["t"] else codes.get(code)
        out.append({"class": cls, "code": code, "teacher_id": tid, "hours": d["n"]})
    return out


def allocate(db, rows, rules=None):
    """Give every plan row without a teacher the eligible teacher with the lightest load.
    Eligible: the owner of the subject code, else teachers who already teach that subject.
    -> number of rows allocated."""
    owner = {r["code"]: r["teacher_id"] for r in db.q("SELECT code, teacher_id FROM teacher_codes")}
    by_subject = {}
    for r in db.q("SELECT DISTINCT teacher_id, subject FROM assignments"):
        by_subject.setdefault(r["subject"], set()).add(r["teacher_id"])
    cap = len(slots())
    load = {}
    for r in rows:
        if r["teacher_id"]:
            load[r["teacher_id"]] = load.get(r["teacher_id"], 0) + r["hours"]
    done = 0
    for r in sorted((x for x in rows if not x["teacher_id"]), key=lambda x: -x["hours"]):
        cands = ({owner[r["code"]]} if r["code"] in owner else set()) | by_subject.get(ie.subject_name(r["code"]), set())
        cands = [t for t in cands if load.get(t, 0) + r["hours"] <= cap] or list(cands)
        if cands:
            t = min(cands, key=lambda t: (load.get(t, 0), t))
            r["teacher_id"] = t
            load[t] = load.get(t, 0) + r["hours"]
            done += 1
    return done


def check_plan(rows):
    """Problems that make a full timetable impossible: -> list of text."""
    cap = len(slots())
    per_class, per_teacher = {}, {}
    for r in rows:
        per_class[r["class"]] = per_class.get(r["class"], 0) + r["hours"]
        if r["teacher_id"]:
            per_teacher[r["teacher_id"]] = per_teacher.get(r["teacher_id"], 0) + r["hours"]
    return ([("class", c, n) for c, n in sorted(per_class.items()) if n > cap] +
            [("teacher", t, n) for t, n in per_teacher.items() if n > cap])


# ------------------------------------------------------------------ solver
def solve(rows, rules=None, locked=None, seed=0, seconds=12.0):
    """rows: plan rows (hours already reduced by `locked`). locked: {(class, wd, p): (code, teacher_id)}.
    -> {"cells": {(class, wd, p): (code, teacher_id)}, "unplaced": [(class, code, teacher_id)]}"""
    rng = random.Random(seed)
    rules = rules or {}
    allslots = slots()
    class_at, teacher_at = {}, {}          # (cls, wd, p) -> unit ; (tid, wd, p) -> unit
    cls_code_day, teacher_day = {}, {}
    cells = {}

    def put(u, wd, p):
        cls, code, tid = u
        cells[(cls, wd, p)] = u
        class_at[(cls, wd, p)] = u
        if tid:
            teacher_at[(tid, wd, p)] = u
            teacher_day[(tid, wd)] = teacher_day.get((tid, wd), 0) + 1
        cls_code_day[(cls, code, wd)] = cls_code_day.get((cls, code, wd), 0) + 1

    def drop(u, wd, p):
        cls, code, tid = u
        del cells[(cls, wd, p)]
        del class_at[(cls, wd, p)]
        if tid:
            del teacher_at[(tid, wd, p)]
            teacher_day[(tid, wd)] -= 1
        cls_code_day[(cls, code, wd)] -= 1

    for (cls, wd, p), (code, tid) in (locked or {}).items():
        put((cls, code, tid), wd, p)
    units = []
    for r in rows:
        units += [(r["class"], r["code"], r["teacher_id"])] * max(0, r["hours"])
    # busiest teachers first: they have the fewest choices
    tload = {}
    for u in units:
        if u[2]:
            tload[u[2]] = tload.get(u[2], 0) + 1
    units.sort(key=lambda u: (-tload.get(u[2], 0), u[0], u[1]))

    def allowed(u, wd):
        tid = u[2]
        rule = rules.get(tid) or {}
        return wd not in (rule.get("off") or ()) if tid else True

    def cost(u, wd, p):
        cls, code, tid = u
        c = 0.0
        same = cls_code_day.get((cls, code, wd), 0)
        if same:
            near = any(class_at.get((cls, wd, q)) and class_at[(cls, wd, q)][1] == code
                       and SESSION_OF_PERIOD.get(q) == SESSION_OF_PERIOD.get(p) for q in (p - 1, p + 1))
            c += -2 if near and same == 1 else 12 * same
        week = sum(cls_code_day.get((cls, code, d), 0) for d in WEEKDAYS)
        c += 1.5 * week * same
        if tid:
            mx = (rules.get(tid) or {}).get("max_day") or MAX_DAY_DEFAULT
            if teacher_day.get((tid, wd), 0) >= mx:
                c += 40
            mine = [q for q in PERIOD_TIME if teacher_at.get((tid, wd, q)) and
                    SESSION_OF_PERIOD.get(q) == SESSION_OF_PERIOD.get(p)]
            if mine:                                              # keep a teacher's morning/afternoon compact
                gap = min(abs(q - p) for q in mine) - 1
                c += 2 * max(0, gap)
        return c + rng.random()

    queue = list(units)
    evicted = {}
    lock = locked or {}
    deadline = time.time() + seconds
    guard, limit = 0, 40 * len(units) + 2000
    while queue and time.time() < deadline and guard < limit:
        guard += 1
        u = queue.pop(0)
        cls, code, tid = u
        free, clash = [], []
        for wd, p in allslots:
            if not allowed(u, wd):
                continue
            blockers = []                                   # [(cell, unit)] that would have to move
            if (cls, wd, p) in class_at:
                blockers.append(((cls, wd, p), class_at[(cls, wd, p)]))
            bt = teacher_at.get((tid, wd, p)) if tid else None
            if bt is not None and not any(k[0] == bt[0] for k, _ in blockers):
                blockers.append(((bt[0], wd, p), bt))
            if not blockers:
                free.append((cost(u, wd, p), wd, p))
            elif not any(k in lock for k, _ in blockers):   # a locked lesson never moves
                pen = 30 * len(blockers) + 8 * sum(evicted.get(x, 0) for _, x in blockers)
                clash.append((pen + cost(u, wd, p), wd, p, blockers))
        if free:
            _, wd, p = min(free)
            put(u, wd, p)
            continue
        if not clash:
            queue.append(u)
            break
        _, wd, p, blockers = min(clash, key=lambda x: x[0])
        for (c2, w2, p2), b in blockers:
            drop(b, w2, p2)
            evicted[b] = evicted.get(b, 0) + 1
            queue.append(b)
        put(u, wd, p)
    unplaced = list(queue)
    placed = {k: (v[1], v[2]) for k, v in cells.items()}
    return {"cells": placed, "unplaced": unplaced}


def generate(rows, rules=None, locked=None, tries=6, seconds=14.0):
    """Best of a few random restarts (fewest hours left unplaced)."""
    best, t0 = None, time.time()
    for s in range(tries):
        left = max(1.0, seconds - (time.time() - t0))
        res = solve(rows, rules, locked, seed=s, seconds=left / max(1, tries - s))
        if best is None or len(res["unplaced"]) < len(best["unplaced"]):
            best = res
        if not best["unplaced"] or time.time() - t0 > seconds:
            break
    return best
