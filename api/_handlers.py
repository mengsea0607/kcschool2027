"""Framework-free JSON API for the Mini App.

handle(app, method, path, query, body, init_data) -> Resp
api/index.py (the Vercel function) is a thin adapter around it.
"""
import datetime as dt
import hashlib
import hmac
import json
import re
import time
from urllib.parse import parse_qsl

import _excel as ie
import _autott
import _docx
import _export
import _leave_form
import _reports as reports
from _db import MONTHS, PERIOD_TIME, PERIODS, SESSIONS, STATUSES, WEEKDAYS, periods_time, session_of

TZ = dt.timezone(dt.timedelta(hours=7))
ADMIN_ROLES = {"នាយក", "នាយករង", "នាយិការង", "លេខា"}
EDIT_WINDOW_DAYS = 7          # teachers may edit attendance this far back; admins any date
INITDATA_MAX_AGE = 24 * 3600


class Resp:
    def __init__(self, status=200, body=None, ctype="application/json", filename=None):
        self.status, self.body, self.ctype, self.filename = status, body, ctype, filename


def err(status, msg):
    return Resp(status, {"error": msg})


class App:
    def __init__(self, db, bot_token="", admin_ids=(), dev_user=None):
        self.db, self.bot_token = db, bot_token
        self.admin_ids = set(admin_ids)
        self.dev_user = dev_user      # {"id":..} - local testing only
        self.start_link = None        # code -> "https://t.me/<bot>?start=<code>" (set by index.py)
        self.notify = None            # (telegram chat id, text) -> None (set by index.py)
        self.notify_doc = None        # (chat id, filename, bytes, caption, reply_markup) -> None

    def tell(self, chat_id, text):
        if self.notify and chat_id:
            try:
                self.notify(chat_id, text)
            except Exception:  # noqa: BLE001 - a notification must never break the request
                pass


    def tell_doc(self, chat_id, name, data, caption, markup=None):
        if self.notify_doc and chat_id:
            try:
                self.notify_doc(chat_id, name, data, caption, markup)
            except Exception:  # noqa: BLE001
                self.tell(chat_id, caption)       # at least the text gets through


def now():
    return dt.datetime.now(TZ)


def today():
    return now().date()


ENFORCE_LESSON_TIME = True        # teachers may record attendance only while the lesson is on
GRACE_MINUTES = 15                # ... and this long after it ends


def lesson_window(periods):
    """[1, 2] -> (time(7, 0), time(9, 0)): from the start of the first hour to the end of the last."""
    ps = sorted(periods)
    a = dt.time(*map(int, PERIOD_TIME[ps[0]].split("-")[0].split(":")))
    z = dt.time(*map(int, PERIOD_TIME[ps[-1]].split("-")[1].split(":")))
    return a, z


def in_lesson_time(periods, d):
    """True only today, between the start and the end of these hours."""
    if not ENFORCE_LESSON_TIME:
        return True
    a, z = lesson_window(periods)
    n = now()
    end = (dt.datetime.combine(n.date(), z) + dt.timedelta(minutes=GRACE_MINUTES)).time() \
        if z < dt.time(23, 40) else dt.time(23, 59)
    return d == n.date() and a <= n.time().replace(second=0, microsecond=0) <= end


def time_msg(periods):
    a, z = lesson_window(periods)
    return (f"អាចចុះបានតែក្នុងម៉ោងបង្រៀន ({a:%H:%M}-{z:%H:%M}) និងរហូតដល់ {GRACE_MINUTES} នាទីក្រោយម៉ោងប៉ុណ្ណោះ")


# ---------------------------------------------------------------- auth
def validate_init_data(init_data, bot_token, now=None):
    """Telegram Mini App initData check. Returns user dict or None."""
    if not init_data or not bot_token:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    got = pairs.pop("hash", None)
    if not got:
        return None
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    want = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, got):
        return None
    try:
        if (now or time.time()) - int(pairs.get("auth_date", "0")) > INITDATA_MAX_AGE:
            return None
        return json.loads(pairs["user"])
    except (KeyError, ValueError):
        return None


def make_init_data(user, bot_token, auth_date=None):
    """Test helper: build a validly signed initData string."""
    from urllib.parse import urlencode
    pairs = {"auth_date": str(int(auth_date or time.time())), "user": json.dumps(user)}
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


class Ctx:
    def __init__(self, app, user):
        self.app, self.db, self.user = app, app.db, user
        self.tg = user["id"]
        self.teacher = self.db.teacher_by_tg(self.tg)
        self.super_admin = self.tg in app.admin_ids           # ADMIN_IDS (Vercel setting)
        self.admin_off = self.super_admin and self.tg in set(self.db.meta_get("admin_off", []))
        self.is_admin = (self.super_admin and not self.admin_off) or bool(
            self.teacher and self.teacher["role"] in ADMIN_ROLES)

    @property
    def homeroom(self):
        return self.teacher["homeroom"] if self.teacher else None

    def can_class(self, cls):
        """May see this class (attendance list, monthly report)."""
        return self.is_admin or bool(self.teacher and self.db.can_mark_class(self.teacher["id"], cls))

    def can_mark(self, lesson, cls):
        """May record attendance for this timetable lesson: admins always; every teacher
        (homeroom teachers too) only for their own lessons."""
        if self.is_admin:
            return True
        if not self.teacher or not lesson:
            return False
        return lesson["teacher_id"] == self.teacher["id"]


# ---------------------------------------------------------------- helpers
def parse_date(s, ctx, writing=True):
    try:
        d = dt.date.fromisoformat(s)
    except (TypeError, ValueError):
        return None, err(400, "កាលបរិច្ឆេទមិនត្រឹមត្រូវ")
    if d > today():
        return None, err(400, "មិនអាចចុះអវត្តមានជាមុនបានទេ")
    if writing and not ctx.is_admin and (today() - d).days > EDIT_WINDOW_DAYS:
        return None, err(403, f"គ្រូអាចកែបានត្រឹម {EDIT_WINDOW_DAYS} ថ្ងៃមុនប៉ុណ្ណោះ")
    return d, None


def parse_periods(v):
    """'1,2' / [1, 2] -> [1, 2] (valid periods, sorted)."""
    items = v.split(",") if isinstance(v, str) else (v or [])
    out = sorted({int(x) for x in items if str(x).strip()})
    if not out or any(p not in PERIOD_TIME for p in out):
        raise ValueError("bad period")
    return out


def valid_marks(marks):
    return isinstance(marks, dict) and all(v in STATUSES for v in marks.values())


def person(t):
    return {"id": t["id"], "name": t["name"], "role": t["role"], "homeroom": t["homeroom"]}


def session_ok(s):
    return s in SESSIONS


def group_lessons(rows):
    """Consecutive periods of the same class, subject and teacher (same session) -> one block."""
    blocks = []
    for r in sorted(rows, key=lambda r: (ie.class_sort_key(r["class_name"]), r["period"])):
        last = blocks[-1] if blocks else None
        if (last and last["class"] == r["class_name"] and last["subject"] == r["subject"]
                and last["teacher_id"] == r["teacher_id"] and last["periods"][-1] == r["period"] - 1
                and session_of(r["period"]) == session_of(last["periods"][0])):
            last["periods"].append(r["period"])
        else:
            blocks.append({"class": r["class_name"], "subject": r["subject"],
                           "teacher_id": r["teacher_id"], "teacher": r["teacher"],
                           "periods": [r["period"]], "unresolved": r["teacher_id"] is None,
                           "code": r["code"]})
    blocks.sort(key=lambda b: (b["periods"][0], ie.class_sort_key(b["class"])))
    return blocks


def block_json(ctx, b, taken):
    return {**{k: b[k] for k in ("class", "subject", "teacher", "periods", "unresolved")},
            "session": session_of(b["periods"][0]), "time": periods_time(b["periods"]),
            "taken": all((b["class"], p) in taken for p in b["periods"]),
            "can_mark": ctx.can_mark(b, b["class"]),
            "in_time": ctx.is_admin or in_lesson_time(b["periods"], today())}


# ---------------------------------------------------------------- handlers
def h_me(ctx, q, b):
    db = ctx.db
    d = today()
    wd = d.isoweekday()
    names = ([c["name"] for c in db.classes()] if ctx.is_admin
             else db.teacher_classes(ctx.teacher["id"]) if ctx.teacher else [])
    classes = [{"name": c["name"], "grade": c["grade"], "count": len(db.students(c["name"])),
                "homeroom": ctx.homeroom == c["name"]}
               for c in db.classes() if c["name"] in names]
    my_day, assignments = [], []
    if ctx.teacher:
        taken = db.taken_periods(d.isoformat())
        mine = db.self_att_map(d.isoformat(), ctx.teacher["id"])
        my_day = [{**block_json(ctx, x, taken),
                   "self": mine.get((ctx.teacher["id"], x["periods"][0]))}
                  for x in group_lessons(db.teacher_lessons(ctx.teacher["id"], wd))]
        assignments = [{"id": a["id"], "subject": a["subject"], "class": a["class_name"],
                        "parts": ie.score_parts(a["subject"])}
                       for a in db.teacher_assignments(ctx.teacher["id"])]
    return Resp(200, {
        "user": ctx.user, "teacher": person(ctx.teacher) if ctx.teacher else None,
        "is_admin": ctx.is_admin, "homeroom": ctx.homeroom, "classes": classes,
        "super_admin": ctx.super_admin, "admin_off": ctx.admin_off,
        "pending_leaves": len(db.leaves(status="pending")) if ctx.is_admin else 0,
        "all_classes": [c["name"] for c in db.classes()], "assignments": assignments,
        "my_day": my_day, "weekday": wd, "weekday_name": WEEKDAYS.get(wd, "អាទិត្យ"),
        "exams": [{"id": e["id"], "name": e["name"], "max": e["max_score"]} for e in db.exams()],
        "today": d.isoformat(), "window_days": EDIT_WINDOW_DAYS, "period_time": PERIOD_TIME,
        "sessions": SESSIONS, "weekdays": WEEKDAYS, "months": MONTHS,
    })


def h_link(ctx, q, b):
    t, e = ctx.db.link_teacher(str(b.get("code", "")).strip(), ctx.tg)
    if e == "not_found":
        return err(404, "លេខកូដមិនត្រឹមត្រូវ")
    if e == "taken":
        return err(409, "លេខកូដនេះត្រូវបានប្រើរួចហើយ សូមទាក់ទងអ្នកគ្រប់គ្រង")
    return Resp(200, {"ok": True, "name": t["name"]})


def h_logout(ctx, q, b):
    """Teachers sign out of their teacher account; ADMIN_IDS admins switch admin rights off
    for this Telegram account until they sign in again."""
    if not ctx.teacher and not (ctx.super_admin and not ctx.admin_off):
        return err(400, "មិនទាន់ចូលទេ")
    if ctx.teacher:
        ctx.db.logout_teacher(ctx.teacher["id"])
    if ctx.super_admin:
        off = set(ctx.db.meta_get("admin_off", []))
        off.add(ctx.tg)
        ctx.db.meta_set("admin_off", sorted(off))
    return Resp(200, {"ok": True})


def h_admin_login(ctx, q, b):
    if not ctx.super_admin:
        return err(403, "គណនី Telegram នេះមិនមែនជាអ្នកគ្រប់គ្រងទេ")
    off = set(ctx.db.meta_get("admin_off", []))
    off.discard(ctx.tg)
    ctx.db.meta_set("admin_off", sorted(off))
    return Resp(200, {"ok": True})


SELF_STATUSES = ("P", "L", "E")       # a teacher can't report themself absent


def h_self_att(ctx, q, b):
    """A teacher checks in for their own lesson today: present / late / excused."""
    if not ctx.teacher:
        return err(403, "សម្រាប់គ្រូ")
    status = b.get("status")
    if status not in SELF_STATUSES:
        return err(400, "ស្ថានភាពមិនត្រឹមត្រូវ")
    periods = parse_periods(b.get("periods"))
    d = today()
    own = {r["period"]: r["class_name"] for r in ctx.db.teacher_lessons(ctx.teacher["id"], d.isoweekday())}
    if any(p not in own for p in periods):
        return err(403, "នេះមិនមែនជាម៉ោងបង្រៀនរបស់អ្នកថ្ងៃនេះទេ")
    if periods and not in_lesson_time(periods, d):
        return err(403, time_msg(periods))
    ctx.db.set_self_att(d.isoformat(), periods, ctx.teacher["id"], own[periods[0]], status)
    return Resp(200, {"ok": True, "status": status})


def h_lessons(ctx, q, b):
    """Lessons of a day: ?class=7A (admins) -> that class's timetable; else my own lessons."""
    d, e = parse_date(q.get("date") or today().isoformat(), ctx, writing=False)
    if e:
        return e
    wd, iso = d.isoweekday(), d.isoformat()
    cls = q.get("class")
    if cls:
        if not ctx.is_admin:                     # teachers: only their own lessons
            return err(403, "មិនមានសិទ្ធិ")
        rows = ctx.db.class_lessons(cls, wd)
    elif ctx.teacher:
        rows = list(ctx.db.teacher_lessons(ctx.teacher["id"], wd))
    else:
        rows = []
    taken = ctx.db.taken_periods(iso)
    return Resp(200, {"date": iso, "weekday": wd, "class": cls,
                      "lessons": [block_json(ctx, x, taken) for x in group_lessons(rows)]})


def _lessons_for(ctx, cls, d, periods):
    les = [ctx.db.lesson(cls, d.isoweekday(), p) for p in periods]
    return None if any(x is None for x in les) else les


def h_att_students_get(ctx, q, b):
    cls = q.get("class", "")
    if not ctx.can_class(cls):
        return err(403, "មិនមានសិទ្ធិ")
    d, e = parse_date(q.get("date"), ctx, writing=False)
    if e:
        return e
    periods = parse_periods(q.get("periods") or q.get("period"))
    iso = d.isoformat()
    les = _lessons_for(ctx, cls, d, periods)
    students = ctx.db.students(cls)
    if les is None:
        return Resp(200, {"class": cls, "date": iso, "periods": periods, "has_lessons": False,
                          "editable": False, "can_mark": False, "students": []})
    can_mark = all(ctx.can_mark(x, cls) for x in les)
    if not can_mark:
        return err(403, "អ្នកគ្មានម៉ោងបង្រៀនថ្នាក់នេះក្នុងម៉ោងនេះទេ")
    st = ctx.db.lesson_status_map(iso, periods[0], cls)
    taken = ctx.db.taken_periods(iso, cls)
    return Resp(200, {
        "class": cls, "date": iso, "periods": periods, "has_lessons": True,
        "subject": les[0]["subject"], "teacher": les[0]["teacher"], "time": periods_time(periods),
        "taken": all((cls, p) in taken for p in periods), "can_mark": can_mark,
        "editable": can_mark and (ctx.is_admin or in_lesson_time(periods, d)),
        "lock_reason": None if ctx.is_admin or in_lesson_time(periods, d) else time_msg(periods),
        "students": [{"id": s["id"], "no": i, "name": s["name"], "sex": s["sex"],
                      "status": st.get(s["id"])} for i, s in enumerate(students, 1)]})


def h_att_students_post(ctx, q, b):
    cls = b.get("class", "")
    if not ctx.can_class(cls):
        return err(403, "មិនមានសិទ្ធិ")
    d, e = parse_date(b.get("date"), ctx)
    if e:
        return e
    periods = parse_periods(b.get("periods") or b.get("period"))
    les = _lessons_for(ctx, cls, d, periods)
    if les is None:
        return err(400, "ថ្នាក់នេះគ្មានម៉ោងសិក្សាក្នុងម៉ោងនេះទេ")
    if not all(ctx.can_mark(x, cls) for x in les):
        return err(403, "អ្នកគ្មានម៉ោងបង្រៀនថ្នាក់នេះក្នុងម៉ោងនេះទេ")
    if not ctx.is_admin and not in_lesson_time(periods, d):
        return err(403, time_msg(periods))
    marks = b.get("marks", {})
    if not valid_marks(marks):
        return err(400, "ស្ថានភាពមិនត្រឹមត្រូវ")
    ids = {s["id"] for s in ctx.db.students(cls)}
    marks = {int(k): v for k, v in marks.items()}
    if any(sid not in ids for sid in marks):
        return err(400, "សិស្សមិនស្ថិតក្នុងថ្នាក់នេះ")
    iso = d.isoformat()
    for x in les:
        teacher_id = x["teacher_id"] or (ctx.teacher["id"] if ctx.teacher else None)
        ctx.db.save_lesson(iso, x["period"], cls, marks, x["subject"], teacher_id, ctx.tg,
                           bool(b.get("finish")))
    return Resp(200, {"ok": True, "summary": ctx.db.lesson_summary(iso, periods[0], cls)})


def h_att_teachers_get(ctx, q, b):
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    session = q.get("session", "am")
    if not session_ok(session):
        return err(400, "ពេលមិនត្រឹមត្រូវ")
    d, e = parse_date(q.get("date"), ctx, writing=False)
    if e:
        return e
    iso = d.isoformat()
    show_all = q.get("all") == "1"
    st = ctx.db.teacher_status_map(iso, session)
    selfm = ctx.db.self_att_map(iso)
    teachers = ctx.db.teachers_for_session(d.isoweekday(), session, include_all=show_all)
    lessons = {}
    for r in ctx.db.q("SELECT teacher_id, period, class_name FROM schedule WHERE weekday=? "
                      "AND teacher_id IS NOT NULL AND period IN (%s) ORDER BY period"
                      % ",".join(map(str, PERIODS[session])), (d.isoweekday(),)):
        lessons.setdefault(r["teacher_id"], []).append(f"{r['period']}:{r['class_name']}")
    return Resp(200, {
        "session": session, "date": iso, "all": show_all,
        "has_lessons": bool(ctx.db.teachers_for_session(d.isoweekday(), session)),
        "taken": ctx.db.teacher_session_taken(iso, session),
        "teachers": [{"id": t["id"], "no": i, "name": t["name"], "role": t["role"],
                      "lessons": lessons.get(t["id"], []), "status": st.get(t["id"]),
                      "self": {p: s for (tid, p), s in selfm.items() if tid == t["id"]}}
                     for i, t in enumerate(teachers, 1)]})


def h_att_teachers_post(ctx, q, b):
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    session = b.get("session")
    d, e = parse_date(b.get("date"), ctx)
    if e:
        return e
    marks = b.get("marks", {})
    if not session_ok(session) or not valid_marks(marks):
        return err(400, "ទិន្នន័យមិនត្រឹមត្រូវ")
    valid = {t["id"] for t in ctx.db.teachers_for_session(d.isoweekday(), session, include_all=True)}
    if any(int(k) not in valid for k in marks):
        return err(400, "គ្រូមិនត្រឹមត្រូវ")
    iso = d.isoformat()
    for tid, status in marks.items():
        ctx.db.set_teacher_status(iso, session, int(tid), status, ctx.tg)
    if b.get("finish"):
        ctx.db.finish_teacher_att(iso, d.isoweekday(), session, ctx.tg)
    return Resp(200, {"ok": True})


def _own_assignment(ctx, aid):
    try:
        a = ctx.db.assignment(int(aid))
    except (TypeError, ValueError):
        return None
    return a if (ctx.teacher and a and a["teacher_id"] == ctx.teacher["id"]) else None


def _part(a, v):
    """Score column for this assignment: Khmer has three, other subjects one."""
    parts = ie.score_parts(a["subject"])
    return v if v in parts else (parts[0] if len(parts) == 1 and not v else None)


def h_scores_get(ctx, q, b):
    a = _own_assignment(ctx, q.get("aid"))
    e = ctx.db.exam(int(q.get("exam") or 0))
    if not a or not e:
        return err(403, "មិនមានសិទ្ធិ")
    part = _part(a, q.get("part"))
    if not part:
        return err(400, "សូមជ្រើសផ្នែកមុខវិជ្ជា")
    sm = ctx.db.score_map(a["class_name"], part, e["id"])
    return Resp(200, {
        "subject": a["subject"], "part": part, "class": a["class_name"],
        "exam": {"id": e["id"], "name": e["name"], "max": ie.part_max(part, e["max_score"])},
        "students": [{"id": s["id"], "no": i, "name": s["name"], "score": sm.get(s["id"])}
                     for i, s in enumerate(ctx.db.students(a["class_name"]), 1)]})


def h_scores_post(ctx, q, b):
    a = _own_assignment(ctx, b.get("aid"))
    e = ctx.db.exam(int(b.get("exam") or 0))
    if not a or not e:
        return err(403, "មិនមានសិទ្ធិ")
    part = _part(a, b.get("part"))
    if not part:
        return err(400, "សូមជ្រើសផ្នែកមុខវិជ្ជា")
    ids = {s["id"] for s in ctx.db.students(a["class_name"])}
    clean, mx = {}, ie.part_max(part, e["max_score"])
    for sid, v in (b.get("scores") or {}).items():
        if int(sid) not in ids:
            return err(400, "សិស្សមិនស្ថិតក្នុងថ្នាក់នេះ")
        if v is None or v == "":
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            return err(400, "ពិន្ទុមិនត្រឹមត្រូវ")
        if not (0 <= v <= mx):
            return err(400, f"ពិន្ទុត្រូវនៅចន្លោះ 0–{mx:g}")
        clean[int(sid)] = v
    for sid, v in clean.items():
        ctx.db.set_score(sid, part, e["id"], v, ctx.tg)
    return Resp(200, {"ok": True, "saved": len(clean)})


def h_schedule(ctx, q, b):
    """?class=7A -> class timetable;  ?me=1 -> my own timetable."""
    db = ctx.db
    if q.get("me") == "1":
        if not ctx.teacher:
            return err(403, "មិនទាន់ភ្ជាប់គណនីគ្រូ")
        tt = db.teacher_timetable(ctx.teacher["id"])
        grid = {wd: {p: " · ".join(f"{x['class']} {x['subject']}" for x in items)
                     for p, items in per.items()} for wd, per in tt.items()}
        return Resp(200, {"title": ctx.teacher["name"], "mode": "teacher", "grid": grid,
                          "weekdays": WEEKDAYS})
    if q.get("teacher"):                                  # admins: any teacher's timetable (editable)
        if not ctx.is_admin:
            return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
        try:
            t = db.teacher(int(q["teacher"]))
        except (TypeError, ValueError):
            t = None
        if not t:
            return err(404, "រកមិនឃើញគ្រូ")
        tt = db.teacher_timetable(t["id"])
        grid = {wd: {p: " · ".join(f"{x['class']} {x['subject']}" for x in items)
                     for p, items in per.items()} for wd, per in tt.items()}
        return Resp(200, {"title": t["name"], "mode": "teacher", "grid": grid, "items": tt,
                          "weekdays": WEEKDAYS})
    cls = q.get("class", "")
    if not any(c["name"] == cls for c in db.classes()):
        return err(404, "រកមិនឃើញថ្នាក់")
    tt = db.class_timetable(cls)
    grid = {wd: {p: {"subject": c["subject"], "teacher": c["teacher"],
                     "unresolved": c["unresolved"], "code": c["code"]}
                 for p, c in per.items()} for wd, per in tt.items()}
    return Resp(200, {"title": cls, "mode": "class", "grid": grid, "weekdays": WEEKDAYS,
                      "all_classes": [c["name"] for c in db.classes()]})


def _ym(q):
    ym = q.get("ym") or today().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", ym):
        raise ValueError("bad month")
    return ym


def h_report_class(ctx, q, b):
    cls = q.get("class", "")
    if not ctx.can_class(cls):
        return err(403, "មិនមានសិទ្ធិ")
    ym = _ym(q)
    data, lessons = ctx.db.month_student_report(ym, cls)
    td = today().isoformat()
    absent_today = [{"name": r["name"], "status": r["status"], "period": r["period"],
                     "subject": r["subject"]} for r in ctx.db.absences(td, td, cls=cls)]
    return Resp(200, {
        "class": cls, "ym": ym, "recorded_lessons": lessons, "absent_today": absent_today,
        "can_scores": ctx.is_admin or ctx.homeroom == cls,
        "students": [{"no": i, "name": s["name"], "A": c.get("A", 0), "L": c.get("L", 0),
                      "E": c.get("E", 0)} for i, (s, c) in enumerate(data, 1)]})


def h_overview(ctx, q, b):
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    d = today()
    ov = ctx.db.attendance_overview(d.isoformat(), d.isoweekday())
    return Resp(200, {"date": d.isoformat(), "weekday_name": WEEKDAYS.get(d.isoweekday(), "អាទិត្យ"),
                      "sessions": {
        s: {"classes": len(o["classes"]), "pending": o["pending"], "totals": o["totals"],
            "lessons": o["lessons"], "taken": o["taken"], "teacher_taken": o["teacher_taken"],
            "teacher_not_present": [{"name": t["name"], "status": st}
                                    for t, st in o["teacher_not_present"]]}
        for s, o in ov.items()}})


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def h_report_file(ctx, q, b):
    """?kind=daily|monthly|class|scores|myscores|qr &fmt=xlsx|pdf  (+date / ym / class / exam / aid)"""
    kind, fmt = q.get("kind"), q.get("fmt", "xlsx")
    if fmt not in ("xlsx", "pdf", "docx"):
        return err(400, "ទម្រង់មិនត្រឹមត្រូវ")
    db = ctx.db
    if kind == "leave":
        return _leave_file(ctx, q.get("id"), fmt)
    if kind == "timetable":
        return _timetable_file(ctx, q, fmt)
    if kind == "export":                                  # the data itself, in the import page's layouts
        if not ctx.is_admin:
            return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
        what = q.get("what")
        if what not in _export.BUILD or fmt != "xlsx":
            return err(400, "របាយការណ៍មិនត្រឹមត្រូវ")
        return Resp(200, _export.BUILD[what](db, today()), ctype=XLSX, filename=f"{what}_{today().isoformat()}.xlsx")
    if fmt == "docx":
        return err(400, "ទម្រង់មិនត្រឹមត្រូវ")
    if kind == "daily":
        if not ctx.is_admin:
            return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
        d, e = parse_date(q.get("date") or today().isoformat(), ctx, writing=False)
        if e:
            return e
        cls = q.get("class") or None
        if cls and not any(c["name"] == cls for c in db.classes()):
            return err(404, "រកមិនឃើញថ្នាក់")
        part = q.get("part") if q.get("part") in ("classes", "teachers") else None
        rep = reports.daily(db, d, cls, part, "code" if q.get("style") == "code" else "class")
    elif kind == "myscores":
        a = _own_assignment(ctx, q.get("aid"))
        e = db.exam(int(q.get("exam") or 0))
        if not a or not e:
            return err(403, "មិនមានសិទ្ធិ")
        rep = reports.my_scores(db, a, e)
    elif kind == "monthly":
        if not ctx.is_admin:
            return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
        if q.get("part") == "teachers":
            rep = reports.monthly_teachers(db, _ym(q), "code" if q.get("style") == "code" else "class")
        else:
            rep = reports.monthly(db, _ym(q))
    elif kind == "class":
        cls = q.get("class", "")
        if not ctx.can_class(cls):
            return err(403, "មិនមានសិទ្ធិ")
        rep = reports.class_month(db, cls, _ym(q))
    elif kind == "scores":
        cls = q.get("class") or ctx.homeroom or ""
        if not (ctx.is_admin or (ctx.homeroom and ctx.homeroom == cls)):
            return err(403, "សម្រាប់គ្រូបន្ទុកថ្នាក់ ឬអ្នកគ្រប់គ្រង")
        e = db.exam(int(q.get("exam") or 0))
        if not e or not any(c["name"] == cls for c in db.classes()):
            return err(400, "សូមជ្រើសថ្នាក់ និងការប្រលង")
        rep = reports.score_sheet(db, cls, e)
    elif kind == "qr":
        if not ctx.is_admin:
            return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
        if not getattr(ctx.app, "start_link", None):
            return err(500, "bot មិនទាន់រួចរាល់")
        return Resp(200, reports.qr_cards(db, ctx.app.start_link), ctype="application/pdf",
                    filename="teacher_login_qr.pdf")
    else:
        return err(400, "របាយការណ៍មិនត្រឹមត្រូវ")
    if fmt == "pdf":
        return Resp(200, reports.to_pdf(rep), ctype="application/pdf", filename=rep["file"] + ".pdf")
    return Resp(200, reports.to_xlsx(rep), ctype=XLSX, filename=rep["file"] + ".xlsx")


def h_admin_info(ctx, q, b):
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    return Resp(200, {
        "teachers": [{"id": t["id"], "name": t["name"], "linked": bool(t["tg_id"]),
                      "code": None if t["tg_id"] else t["link_code"]}
                     for t in ctx.db.all_teachers()],
        "issues": ctx.db.timetable_issues()})


def h_admin_qr(ctx, q, b):
    """QR code that opens the bot and links the teacher's Telegram account in one tap."""
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    t = ctx.db.teacher(int(q.get("id") or 0))
    if not t:
        return err(404, "រកមិនឃើញ")
    if t["tg_id"]:
        return err(409, "គ្រូនេះបានភ្ជាប់គណនីរួចហើយ")
    link = ctx.app.start_link(t["link_code"]) if getattr(ctx.app, "start_link", None) else None
    if not link:
        return err(500, "bot មិនទាន់រួចរាល់ (ពិនិត្យ /api/status)")
    return Resp(200, {"name": t["name"], "code": t["link_code"], "link": link,
                      "svg": reports.qr_svg(link)})


def h_unlink(ctx, q, b):
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    t = ctx.db.teacher(int(b.get("id") or 0))
    if not t:
        return err(404, "រកមិនឃើញ")
    ctx.db.unlink_teacher(t["id"])
    return Resp(200, {"ok": True})


def h_exam(ctx, q, b):
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    name = str(b.get("name", "")).strip()
    try:
        mx = float(b.get("max", 100))
    except (TypeError, ValueError):
        mx = 0
    if not name or mx <= 0:
        return err(400, "ទិន្នន័យមិនត្រឹមត្រូវ")
    ctx.db.add_exam(name, mx)
    return Resp(200, {"ok": True})


# ---------------------------------------------------------------- leave requests
LEAVE_LABEL = {"pending": "⏳ រង់ចាំ", "approved": "✅ អនុម័ត", "rejected": "❌ បដិសេធ"}


def _leave_json(r):
    return {"id": r["id"], "teacher": r["teacher"], "from": r["date_from"], "to": r["date_to"],
            "reason": r["reason"], "status": r["status"], "note": r["note"], "created": r["created_at"]}


def _admin_chats(ctx):
    ids = {t["tg_id"] for t in ctx.db.all_teachers() if t["tg_id"] and t["role"] in ADMIN_ROLES}
    off = set(ctx.db.meta_get("admin_off", []))
    return ids | {x for x in ctx.app.admin_ids if x not in off}


def h_leave_list(ctx, q, b):
    if q.get("all") == "1":
        if not ctx.is_admin:
            return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
        rows = ctx.db.leaves()
    elif ctx.teacher:
        rows = ctx.db.leaves(tid=ctx.teacher["id"])
    else:
        return err(403, "សម្រាប់គ្រូ")
    return Resp(200, {"leaves": [_leave_json(r) for r in rows]})


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def leave_form(db, lv):
    """(content dict, teacher) of the printed form for one leave request row."""
    t = db.teacher(lv["teacher_id"])
    approver = None
    if lv["status"] == "approved":                      # the school stamp, and the signature of who approved
        who = db.teacher_by_tg(lv["decided_by"]) if lv["decided_by"] else None
        role = who["role"] if who else None
        # only the person whose title is printed signs there: a secretary's or an ADMIN_IDS approval
        # carries the stamp, never somebody's signature under "នាយកវិទ្យាល័យ"
        signs = role in ("នាយក", "នាយករង", "នាយិការង")
        approver = {"role": role, "sig": _signature(db, who["id"]) if signs else None, "stamp": _stamp(db)}
    return _leave_form.content(dict(lv), dict(t) if t else None, _signature(db, lv["teacher_id"]), approver)


def _signature(db, tid):
    import base64
    b64 = db.meta_get(f"sig:{tid}")
    return base64.b64decode(b64) if b64 else None


def h_sig_get(ctx, q, b):
    if not ctx.teacher:
        return err(403, "សម្រាប់គ្រូ")
    return Resp(200, _picture_json(_signature(ctx.db, ctx.teacher["id"])))


def _clean_image(raw, box):
    """data-URL -> PNG bytes: checked, shrunk to `box` and its white paper made transparent.
    Raises ValueError(message) for a bad picture."""
    import base64
    import io as _io
    from PIL import Image
    if len(raw) > 2_000_000:
        raise ValueError("រូបភាពធំពេក (អតិបរមា ~១.៥MB)")
    try:
        img = Image.open(_io.BytesIO(base64.b64decode(raw.split(",", 1)[-1]))).convert("RGBA")
    except Exception:  # noqa: BLE001
        raise ValueError("ឯកសារមិនមែនជារូបភាពទេ") from None
    img.thumbnail(box)
    px = img.load()
    for y in range(img.height):                         # white paper -> transparent
        for x in range(img.width):
            r, g, bl, a = px[x, y]
            if min(r, g, bl) > 205:
                px[x, y] = (255, 255, 255, 0)
    buf = _io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _save_picture(db, key, raw, box):
    import base64
    if not raw:
        db.meta_set(key, None)
        return Resp(200, {"ok": True, "has": False})
    try:
        db.meta_set(key, base64.b64encode(_clean_image(raw, box)).decode())
    except ValueError as e:
        return err(400, str(e))
    return Resp(200, {"ok": True, "has": True})


def _picture_json(png):
    import base64
    return {"has": bool(png), "image": ("data:image/png;base64," + base64.b64encode(png).decode()) if png else None}


def h_sig_set(ctx, q, b):
    """{image: data URL} saves the teacher's signature picture ('' removes it)."""
    if not ctx.teacher:
        return err(403, "សម្រាប់គ្រូ")
    return _save_picture(ctx.db, f"sig:{ctx.teacher['id']}", str(b.get("image") or ""), (700, 280))


def _stamp(db):
    import base64
    b64 = db.meta_get("stamp")
    return base64.b64decode(b64) if b64 else None


def h_stamp_get(ctx, q, b):
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    return Resp(200, _picture_json(_stamp(ctx.db)))


def h_stamp_set(ctx, q, b):
    """The school's stamp (ត្រា) printed on approved leave forms. Admins only (director, deputies, secretaries, ADMIN_IDS); '' removes it."""
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    return _save_picture(ctx.db, "stamp", str(b.get("image") or ""), (600, 600))


def _leave_file(ctx, lid, fmt):
    try:
        lv = ctx.db.leave(int(lid or 0))
    except (TypeError, ValueError):
        lv = None
    if not lv or not (ctx.is_admin or (ctx.teacher and lv["teacher_id"] == ctx.teacher["id"])):
        return err(403, "មិនមានសិទ្ធិ")
    c = leave_form(ctx.db, lv)
    if fmt == "docx":
        return Resp(200, _leave_form.to_docx(c), ctype=DOCX, filename=c["file"] + ".docx")
    if fmt == "pdf":
        return Resp(200, _leave_form.to_pdf(c), ctype="application/pdf", filename=c["file"] + ".pdf")
    return err(400, "ទម្រង់មិនត្រឹមត្រូវ")


def _timetable_file(ctx, q, fmt):
    """?kind=timetable &scope=me|class|classes|teachers (+class) &fmt=xlsx|pdf|docx"""
    db, scope = ctx.db, q.get("scope")
    cls = q.get("class", "")
    if scope == "me":
        if not ctx.teacher:
            return err(403, "មិនទាន់ភ្ជាប់គណនីគ្រូ")
        rep = reports.timetable(db, "me", teacher=ctx.teacher)
    elif scope == "class":
        if not any(c["name"] == cls for c in db.classes()):
            return err(404, "រកមិនឃើញថ្នាក់")
        rep = reports.timetable(db, "class", cls=cls)
    elif scope == "classes":
        rep = reports.timetable(db, "classes")
    elif scope == "teachers":
        if not ctx.is_admin:
            return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
        rep = reports.timetable(db, "teachers")
    else:
        return err(400, "របាយការណ៍មិនត្រឹមត្រូវ")
    if fmt == "docx":
        return Resp(200, _docx.to_docx(rep), ctype=DOCX, filename=rep["file"] + ".docx")
    if fmt == "pdf":
        return Resp(200, reports.to_pdf(rep), ctype="application/pdf", filename=rep["file"] + ".pdf")
    return Resp(200, reports.to_xlsx(rep), ctype=XLSX, filename=rep["file"] + ".xlsx")


def leave_markup(lid):
    return {"inline_keyboard": [[{"text": "✅ អនុម័ត", "callback_data": f"lv:ok:{lid}"},
                                 {"text": "❌ បដិសេធ", "callback_data": f"lv:no:{lid}"}]]}


def leave_decide(ctx, lid, approve, note=None):
    """Approve / reject (admins only); tells the teacher. -> Resp"""
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    lv = ctx.db.leave(lid)
    if not lv:
        return err(404, "រកមិនឃើញ")
    if lv["status"] != "pending":
        return err(409, "សំណើនេះបានសម្រេចរួចហើយ")
    ctx.db.decide_leave(lv["id"], approve, ctx.tg, note)
    days = lv["date_from"] + ("" if lv["date_to"] == lv["date_from"] else f" ដល់ {lv['date_to']}")
    text = (("✅ សំណើសុំច្បាប់របស់អ្នកត្រូវបានអនុម័ត" if approve else
             "❌ សំណើសុំច្បាប់របស់អ្នកត្រូវបានបដិសេធ") + f"\n📅 {days}" + (f"\n💬 {note}" if note else ""))
    if approve:                       # the teacher gets the form with the approval date filled in
        c = leave_form(ctx.db, ctx.db.leave(lid))
        ctx.app.tell_doc(lv["tg_id"], c["file"] + ".pdf", _leave_form.to_pdf(c), text)
    else:
        ctx.app.tell(lv["tg_id"], text)
    return Resp(200, {"ok": True})


def h_leave_add(ctx, q, b):
    if not ctx.teacher:
        return err(403, "សម្រាប់គ្រូ")
    try:
        a, z = dt.date.fromisoformat(b.get("from")), dt.date.fromisoformat(b.get("to") or b.get("from"))
    except (TypeError, ValueError):
        return err(400, "កាលបរិច្ឆេទមិនត្រឹមត្រូវ")
    reason = str(b.get("reason") or "").strip()
    if not reason:
        return err(400, "សូមសរសេរមូលហេតុ")
    if z < a or (z - a).days > 60 or a < today() - dt.timedelta(days=EDIT_WINDOW_DAYS):
        return err(400, "ចន្លោះថ្ងៃមិនត្រឹមត្រូវ")
    lid = ctx.db.add_leave(ctx.teacher["id"], a.isoformat(), z.isoformat(), reason[:500])
    days = f"{a:%d/%m/%Y}" + (f" ដល់ {z:%d/%m/%Y}" if z != a else "")
    text = (f"📝 សំណើសុំច្បាប់ថ្មី\n👩‍🏫 {ctx.teacher['name']}\n📅 {days} ({(z - a).days + 1} ថ្ងៃ)\n"
            f"💬 {reason[:300]}\n\n👇 សូមអនុម័ត ឬបដិសេធ (ពាក្យសុំ PDF ភ្ជាប់មកជាមួយ)")
    c = leave_form(ctx.db, ctx.db.leave(lid))
    pdf = _leave_form.to_pdf(c)
    for chat in _admin_chats(ctx):
        ctx.app.tell_doc(chat, c["file"] + ".pdf", pdf, text, leave_markup(lid))
    return Resp(200, {"ok": True, "id": lid})


def h_leave_cancel(ctx, q, b):
    if not ctx.teacher or not ctx.db.cancel_leave(int(b.get("id") or 0), ctx.teacher["id"]):
        return err(400, "មិនអាចលុបបានទេ")
    return Resp(200, {"ok": True})


def h_leave_decide(ctx, q, b):
    note = str(b.get("note") or "").strip()[:300] or None
    return leave_decide(ctx, int(b.get("id") or 0), bool(b.get("approve")), note)


# ---------------------------------------------------------------- automatic timetable (admins)
def _rules(db):
    return {int(k): v for k, v in (db.meta_get("tt_rules", {}) or {}).items()}


def _auto_state(ctx, cls):
    db = ctx.db
    rows = db.plan_rows(cls) if cls else []
    teachers = {t["id"]: t["name"] for t in db.all_teachers()}
    allrows = db.plan_rows()
    load = {}
    for r in allrows:
        if r["teacher_id"]:
            load[r["teacher_id"]] = load.get(r["teacher_id"], 0) + r["hours"]
    prop = db.meta_get("tt_proposal")
    return {
        "classes": [c["name"] for c in db.classes()], "class": cls, "slots": len(_autott.slots()),
        "plan_rows": len(allrows), "class_hours": sum(r["hours"] for r in rows),
        "rows": [{**r, "subject": ie.subject_name(r["code"]), "teacher": teachers.get(r["teacher_id"])}
                 for r in rows],
        "teachers": [{"id": t["id"], "name": t["name"], "load": load.get(t["id"], 0)} for t in db.all_teachers()],
        "missing": sum(1 for r in allrows if not r["teacher_id"]),
        "problems": [{"kind": k, "name": teachers.get(i, i) if k == "teacher" else i, "hours": n}
                     for k, i, n in _autott.check_plan(allrows)],
        "proposal": None if not prop else {k: prop[k] for k in ("mode", "created", "placed", "total", "unplaced")}}


def h_auto_state(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    cls = _class_name(q.get("class")) or None
    return Resp(200, _auto_state(ctx, cls))


def h_auto_init(ctx, q, b):
    """Plan = the current timetable (replaces the plan)."""
    if (e := _admin_only(ctx)):
        return e
    ctx.db.plan_replace(_autott.plan_from_schedule(ctx.db))
    return Resp(200, {"ok": True, **_auto_state(ctx, _class_name(b.get("class")) or None)})


def h_auto_row(ctx, q, b):
    """One plan row: {class, code, teacher_id, hours}; hours 0 removes it."""
    if (e := _admin_only(ctx)):
        return e
    cls, code = _class_name(b.get("class")), _clean(b.get("code"), 10).lower()
    try:
        hours = int(b.get("hours"))
        tid = int(b.get("teacher_id") or 0) or None
    except (TypeError, ValueError):
        return err(400, "ទិន្នន័យមិនត្រឹមត្រូវ")
    if not cls or not re.fullmatch(r"[a-z]{1,6}[0-9-]{0,3}", code) or ie.subject_name(code) == code or not 0 <= hours <= 44:
        return err(400, "ទិន្នន័យមិនត្រឹមត្រូវ")
    if tid and not ctx.db.teacher(tid):
        return err(404, "រកមិនឃើញគ្រូ")
    ctx.db.plan_set(cls, code, tid, hours)
    return Resp(200, {"ok": True, **_auto_state(ctx, cls)})


def h_auto_rules(ctx, q, b):
    """GET: all teachers' rules.  POST {teacher_id, off:[weekdays], max_day}."""
    if (e := _admin_only(ctx)):
        return e
    rules = _rules(ctx.db)
    if b:
        try:
            tid = int(b.get("teacher_id"))
            off = sorted({int(x) for x in (b.get("off") or []) if int(x) in WEEKDAYS})
            mx = int(b.get("max_day") or 0)
        except (TypeError, ValueError):
            return err(400, "ទិន្នន័យមិនត្រឹមត្រូវ")
        if not ctx.db.teacher(tid) or not 0 <= mx <= 8:
            return err(400, "ទិន្នន័យមិនត្រឹមត្រូវ")
        if off or mx:
            rules[tid] = {"off": off, "max_day": mx}
        else:
            rules.pop(tid, None)
        ctx.db.meta_set("tt_rules", {str(k): v for k, v in rules.items()})
    return Resp(200, {"rules": [{"id": t["id"], "name": t["name"], **{"off": [], "max_day": 0, **rules.get(t["id"], {})}}
                                for t in ctx.db.all_teachers()], "weekdays": WEEKDAYS})


def h_auto_allocate(ctx, q, b):
    """Give plan rows without a teacher the lightest-loaded eligible teacher."""
    if (e := _admin_only(ctx)):
        return e
    rows = ctx.db.plan_rows()
    n = _autott.allocate(ctx.db, rows)
    ctx.db.plan_replace(rows)
    return Resp(200, {"ok": True, "allocated": n, **_auto_state(ctx, _class_name(b.get("class")) or None)})


AUTO_SECONDS = 12.0


def h_auto_generate(ctx, q, b):
    """Build a proposal (not applied): mode 'rebuild' = every class from scratch,
    'fill' = keep today's lessons and only place what the plan still needs."""
    if (e := _admin_only(ctx)):
        return e
    db = ctx.db
    mode = "fill" if b.get("mode") == "fill" else "rebuild"
    rows = db.plan_rows()
    if not rows:
        return err(400, "សូមទាញផែនការពីកាលវិភាគបច្ចុប្បន្នជាមុនសិន")
    _autott.allocate(db, rows)
    locked, todo = {}, rows
    if mode == "fill":
        have = {}
        for r in db.q("SELECT class_name, weekday, period, code, teacher_id FROM schedule"):
            locked[(r["class_name"], r["weekday"], r["period"])] = (r["code"], r["teacher_id"])
            have[(r["class_name"], r["code"])] = have.get((r["class_name"], r["code"]), 0) + 1
        todo = [{**r, "hours": r["hours"] - have.get((r["class"], r["code"]), 0)} for r in rows]
    res = _autott.generate(todo, _rules(db), locked, tries=3, seconds=float(b.get("seconds") or AUTO_SECONDS))
    cells = {**{k: v for k, v in locked.items()}, **res["cells"]}
    names = {t["id"]: t["name"] for t in db.all_teachers()}
    unplaced = {}
    for cls, code, tid in res["unplaced"]:
        d = unplaced.setdefault((cls, code, tid), 0)
        unplaced[(cls, code, tid)] = d + 1
    prop = {"mode": mode, "created": dt.datetime.now(TZ).isoformat(timespec="seconds"),
            "classes": sorted({c for c, _, _ in cells}),
            "cells": [[c, wd, p, code, tid] for (c, wd, p), (code, tid) in sorted(cells.items())],
            "placed": len(res["cells"]) - len(locked), "total": sum(max(0, r["hours"]) for r in todo),
            "unplaced": [{"class": c, "code": code, "subject": ie.subject_name(code), "teacher_id": tid,
                          "teacher": names.get(tid), "hours": n} for (c, code, tid), n in sorted(unplaced.items())]}
    db.meta_set("tt_proposal", prop)
    return Resp(200, {"ok": True, **_auto_state(ctx, _class_name(b.get("class")) or None)})


def h_auto_proposal(ctx, q, b):
    """?class=7A -> the proposed timetable of that class (same shape as /api/schedule)."""
    if (e := _admin_only(ctx)):
        return e
    prop = ctx.db.meta_get("tt_proposal")
    if not prop:
        return err(404, "មិនទាន់មានកាលវិភាគបង្កើតស្វ័យប្រវត្តិទេ")
    cls = _class_name(q.get("class")) or (prop["classes"] or [""])[0]
    names = {t["id"]: t["name"] for t in ctx.db.all_teachers()}
    grid = {}
    for c, wd, p, code, tid in prop["cells"]:
        if c == cls:
            grid.setdefault(wd, {})[p] = {"subject": ie.subject_name(code), "teacher": names.get(tid),
                                          "unresolved": tid is None, "code": code}
    return Resp(200, {"title": cls, "mode": "class", "grid": grid, "weekdays": WEEKDAYS,
                      "all_classes": prop["classes"]})


def h_auto_apply(ctx, q, b):
    """Write the proposal into the real timetable."""
    if (e := _admin_only(ctx)):
        return e
    prop = ctx.db.meta_get("tt_proposal")
    if not prop:
        return err(404, "មិនទាន់មានកាលវិភាគបង្កើតស្វ័យប្រវត្តិទេ")
    ctx.db.replace_schedule(prop["classes"], [tuple(c) for c in prop["cells"]])
    ctx.db.meta_set("tt_proposal", None)
    return Resp(200, {"ok": True, "cells": len(prop["cells"]), "unplaced": sum(u["hours"] for u in prop["unplaced"])})


# ---------------------------------------------------------------- admin: data management
def _admin_only(ctx):
    return None if ctx.is_admin else err(403, "សម្រាប់អ្នកគ្រប់គ្រង")


def _clean(v, n=100):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def _class_name(v):
    v = _clean(v, 10).upper().replace(" ", "")
    return v if re.fullmatch(r"\d{1,2}[A-Z]{1,2}", v) else None


def h_data_students(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    cls = q.get("class", "")
    return Resp(200, {"class": cls, "students": [
        {"id": s["id"], "no": s["no"], "name": s["name"], "sex": s["sex"], "code": s["code"]}
        for s in ctx.db.students(cls)]})


def h_data_student_save(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    cls, name = _class_name(b.get("class")), _clean(b.get("name"))
    if not cls or not name:
        return err(400, "សូមបញ្ចូលថ្នាក់ (ឧ. 7A) និងឈ្មោះ")
    no = int(b["no"]) if str(b.get("no") or "").strip() else None
    sex = _clean(b.get("sex"), 3) or None
    if sex and sex not in ("ប", "ស"):
        return err(400, "ភេទ៖ ប ឬ ស")
    sid, why = ctx.db.save_student(int(b.get("id") or 0) or None, cls, no, name, sex,
                                   _clean(b.get("code"), 20) or None)
    if why == "duplicate":
        return err(409, "មានសិស្សឈ្មោះនេះក្នុងថ្នាក់នេះរួចហើយ")
    if why:
        return err(404, "រកមិនឃើញ")
    return Resp(200, {"ok": True, "id": sid})


def h_data_student_delete(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    ctx.db.delete_student(int(b.get("id") or 0))
    return Resp(200, {"ok": True})


def h_data_teachers(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    codes = {}
    for r in ctx.db.q("SELECT teacher_id, code FROM teacher_codes"):
        codes.setdefault(r["teacher_id"], []).append(r["code"])
    subj = {}
    for r in ctx.db.q("SELECT DISTINCT teacher_id, subject, class_name FROM assignments ORDER BY class_name"):
        subj.setdefault(r["teacher_id"], []).append(f"{r['subject']} {r['class_name']}")
    return Resp(200, {"roles": sorted(ADMIN_ROLES), "teachers": [
        {"id": t["id"], "name": t["name"], "role": t["role"], "homeroom": t["homeroom"], "sex": t["sex"],
         "ord": t["ord"],
         "linked": bool(t["tg_id"]), "admin": t["role"] in ADMIN_ROLES,
         "codes": sorted(codes.get(t["id"], [])), "teaches": subj.get(t["id"], [])}
        for t in ctx.db.all_teachers()]})


def h_data_teacher_save(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    name = _clean(b.get("name"))
    if not name:
        return err(400, "សូមបញ្ចូលឈ្មោះ")
    home = b.get("homeroom")
    home = _class_name(home) if home else None
    if b.get("homeroom") and not home:
        return err(400, "ថ្នាក់បន្ទុកមិនត្រឹមត្រូវ (ឧ. 7A)")
    sex = _clean(b.get("sex"), 3) or None
    ord_ = int(b["ord"]) if str(b.get("ord") or "").strip() else None
    tid, why = ctx.db.save_teacher(int(b.get("id") or 0) or None, name, _clean(b.get("role"), 40),
                                   home, sex, ord_)
    if why:
        return err(409, "មានគ្រូឈ្មោះនេះរួចហើយ")
    return Resp(200, {"ok": True, "id": tid})


def h_data_teacher_delete(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    t = ctx.db.teacher(int(b.get("id") or 0))
    if t and t["tg_id"] == ctx.tg:
        return err(400, "មិនអាចលុបគណនីខ្លួនឯងបានទេ")
    ctx.db.delete_teacher(int(b.get("id") or 0))
    return Resp(200, {"ok": True})


def h_data_cell(ctx, q, b):
    """Edit one timetable cell: {class, weekday, period, code (subject code, '' = empty), teacher_id}."""
    if (e := _admin_only(ctx)):
        return e
    cls = _class_name(b.get("class"))
    wd, p = int(b.get("weekday")), int(b.get("period"))
    code = _clean(b.get("code"), 10).lower()
    if not cls or wd not in WEEKDAYS or p not in PERIOD_TIME or (code and code not in ie.SUBJECT_NAMES):
        return err(400, "ទិន្នន័យមិនត្រឹមត្រូវ")
    tid = int(b.get("teacher_id") or 0) or None
    if tid and not ctx.db.teacher(tid):
        return err(404, "រកមិនឃើញគ្រូ")
    with ctx.db.conn() as c:
        ctx.db.ensure_class(c, cls)
    ctx.db.set_cell(cls, wd, p, code, tid)
    return Resp(200, {"ok": True})


def h_data_tcell(ctx, q, b):
    """Timetable by teacher: give {teacher_id} the lesson {class, code} at {weekday, period}.
    Asks for `force` when the class slot belongs to another teacher or the teacher is already busy."""
    if (e := _admin_only(ctx)):
        return e
    try:
        tid, wd, p = int(b.get("teacher_id")), int(b.get("weekday")), int(b.get("period"))
    except (TypeError, ValueError):
        return err(400, "ទិន្នន័យមិនត្រឹមត្រូវ")
    cls = _class_name(b.get("class"))
    code = _clean(b.get("code"), 10).lower()
    if not cls or not code or wd not in WEEKDAYS or p not in PERIOD_TIME or code not in ie.SUBJECT_NAMES:
        return err(400, "សូមជ្រើសថ្នាក់ និងមុខវិជ្ជា")
    db = ctx.db
    t = db.teacher(tid)
    if not t:
        return err(404, "រកមិនឃើញគ្រូ")
    if not b.get("force"):
        other = db.q1("SELECT t.name FROM schedule s JOIN teachers t ON t.id=s.teacher_id WHERE s.class_name=? "
                      "AND s.weekday=? AND s.period=? AND s.teacher_id<>?", (cls, wd, p, tid))
        busy = db.q1("SELECT class_name FROM schedule WHERE teacher_id=? AND weekday=? AND period=? "
                     "AND class_name<>?", (tid, wd, p, cls))
        msg = (f"ថ្នាក់ {cls} ម៉ោងនេះមានគ្រូ {other['name']} រួចហើយ" if other else
               f"{t['name']} មានម៉ោងបង្រៀនថ្នាក់ {busy['class_name']} ក្នុងម៉ោងនេះរួចហើយ" if busy else "")
        if msg:
            return Resp(409, {"error": msg, "conflict": True})
    with db.conn() as c:
        db.ensure_class(c, cls)
    db.set_cell(cls, wd, p, code, tid)
    return Resp(200, {"ok": True})


def h_data_subjects(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    return Resp(200, {"subjects": [{"code": r["code"], "name": r["name"], "parts": (r["parts"] or r["name"]).split("|"),
                                    "ord": r["ord"], "core": r["core"]} for r in ctx.db.subjects()]})


def h_data_subject_save(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    code = _clean(b.get("code"), 10).lower()
    name = _clean(b.get("name"), 60)
    if not re.fullmatch(r"[a-z]{1,6}", code) or not name:
        return err(400, "កូដ (អក្សរឡាតាំង ឧ. m, lap) និងឈ្មោះមុខវិជ្ជា ត្រូវតែមាន")
    parts = [x for x in (_clean(p, 60) for p in (b.get("parts") or [])) if x] or [name]
    ctx.db.save_subject(code, name, parts, int(b.get("ord") or 100), bool(b.get("core", True)))
    return Resp(200, {"ok": True})


def h_data_subject_delete(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    code = _clean(b.get("code"), 10).lower()
    if ctx.db.q1("SELECT 1 FROM schedule WHERE code=? OR code LIKE ?", (code, code + "%")) and \
            any(re.match(r"[a-z]+", r["code"]).group(0) == code
                for r in ctx.db.q("SELECT DISTINCT code FROM schedule WHERE code LIKE ?", (code + "%",))):
        return err(409, "មុខវិជ្ជានេះនៅប្រើក្នុងកាលវិភាគ")
    ctx.db.delete_subject(code)
    return Resp(200, {"ok": True})


def h_data_periods(ctx, q, b):
    if (e := _admin_only(ctx)):
        return e
    times = {}
    for k, v in (b.get("times") or {}).items():
        v = _clean(v, 20).replace(" ", "")
        if int(k) not in PERIOD_TIME or not re.fullmatch(r"\d{1,2}:\d{2}-\d{1,2}:\d{2}", v):
            return err(400, f"ម៉ោង {k}៖ ទម្រង់ត្រូវជា 7:00-8:00")
        times[int(k)] = v
    ctx.db.save_period_times({**PERIOD_TIME, **times})
    return Resp(200, {"ok": True, "period_time": PERIOD_TIME})


def h_data_import(ctx, q, b):
    """{kind: students|teachers|schedule, file: base64 .xlsx} - same layouts as the school's
    original Excel files (students: ministry list or a simple ថ្នាក់/ល.រ/ឈ្មោះ/ភេទ sheet)."""
    if (e := _admin_only(ctx)):
        return e
    import base64
    import io as _io
    kind = b.get("kind")
    try:
        data = base64.b64decode(b.get("file") or "")
        buf = lambda: _io.BytesIO(data)
        db = ctx.db
        if kind == "students":
            rows, warnings = ie.read_ministry_students(buf())
            if not rows:
                rows, warnings = ie.read_students_file(data, b.get("filename") or "x.xlsx"), []
            with db.conn() as c:
                for cls in {r[0] for r in rows}:
                    db.ensure_class(c, cls)
            added, skipped = db.add_students(rows)
            return Resp(200, {"ok": True, "message": f"បានបន្ថែមសិស្ស {added} នាក់ · រំលង {skipped} (មានរួច)",
                              "warnings": warnings[:20]})
        if kind == "teachers":
            parsed = ie.parse_workbook(buf())
            if not parsed["teachers"]:
                return err(400, "រកមិនឃើញគ្រូក្នុងឯកសារ (ទម្រង់បំណែងចែកភារកិច្ច)")
            entries = db.schedule_entries()
            manual = db.q("SELECT class_name, weekday, period, teacher_id FROM schedule "
                          "WHERE code ~ '^[a-z]+$' AND teacher_id IS NOT NULL")   # edited in the app
            db.seed_from_excel(parsed)
            db.seed_schedule(entries)                       # re-link the timetable to teachers
            with db.conn() as c:
                for r in manual:
                    c.execute("UPDATE schedule SET teacher_id=? WHERE class_name=? AND weekday=? AND period=?",
                              (r["teacher_id"], r["class_name"], r["weekday"], r["period"]))
            res = {"unresolved": db.q("SELECT 1 FROM schedule WHERE teacher_id IS NULL")}
            return Resp(200, {"ok": True, "message": f"បានធ្វើបច្ចុប្បន្នភាពគ្រូ {len(parsed['teachers'])} នាក់ · "
                                                     f"កាលវិភាគរកមិនឃើញគ្រូ {len(res['unresolved'])} ក្រឡា"})
        if kind == "schedule":
            entries = ie.parse_schedule(buf())
            if not entries:
                return err(400, "រកមិនឃើញកាលវិភាគក្នុងឯកសារ")
            res = db.seed_schedule(entries)
            return Resp(200, {"ok": True, "message": f"បាននាំចូលកាលវិភាគ {len(entries)} ក្រឡា · "
                                                     f"រកមិនឃើញគ្រូ {len(res['unresolved'])} ក្រឡា"})
    except (ValueError, KeyError, IndexError, TypeError, OSError) as ex:
        return err(400, f"មិនអាចអានឯកសារបានទេ៖ {type(ex).__name__}")
    except Exception as ex:  # noqa: BLE001 - openpyxl raises many kinds on bad files
        if "zip" in type(ex).__name__.lower() or "Invalid" in type(ex).__name__:
            return err(400, "ឯកសារមិនមែនជា Excel (.xlsx) ទេ")
        raise
    return err(400, "ប្រភេទនាំចូលមិនត្រឹមត្រូវ")



ROUTES = {
    ("GET", "/api/me"): h_me,
    ("POST", "/api/link"): h_link,
    ("POST", "/api/logout"): h_logout,
    ("POST", "/api/admin/login"): h_admin_login,
    ("GET", "/api/leave"): h_leave_list,
    ("POST", "/api/leave"): h_leave_add,
    ("POST", "/api/leave/cancel"): h_leave_cancel,
    ("GET", "/api/admin/stamp"): h_stamp_get,
    ("POST", "/api/admin/stamp"): h_stamp_set,
    ("GET", "/api/leave/signature"): h_sig_get,
    ("POST", "/api/leave/signature"): h_sig_set,
    ("POST", "/api/leave/decide"): h_leave_decide,
    ("GET", "/api/data/students"): h_data_students,
    ("POST", "/api/data/student"): h_data_student_save,
    ("POST", "/api/data/student/delete"): h_data_student_delete,
    ("GET", "/api/data/teachers"): h_data_teachers,
    ("POST", "/api/data/teacher"): h_data_teacher_save,
    ("POST", "/api/data/teacher/delete"): h_data_teacher_delete,
    ("POST", "/api/data/cell"): h_data_cell,
    ("POST", "/api/data/tcell"): h_data_tcell,
    ("GET", "/api/auto/state"): h_auto_state,
    ("POST", "/api/auto/init"): h_auto_init,
    ("POST", "/api/auto/row"): h_auto_row,
    ("GET", "/api/auto/rules"): h_auto_rules,
    ("POST", "/api/auto/rules"): h_auto_rules,
    ("POST", "/api/auto/allocate"): h_auto_allocate,
    ("POST", "/api/auto/generate"): h_auto_generate,
    ("GET", "/api/auto/proposal"): h_auto_proposal,
    ("POST", "/api/auto/apply"): h_auto_apply,
    ("GET", "/api/data/subjects"): h_data_subjects,
    ("POST", "/api/data/subject"): h_data_subject_save,
    ("POST", "/api/data/subject/delete"): h_data_subject_delete,
    ("POST", "/api/data/periods"): h_data_periods,
    ("POST", "/api/data/import"): h_data_import,
    ("POST", "/api/att/self"): h_self_att,
    ("GET", "/api/att/lessons"): h_lessons,
    ("GET", "/api/att/students"): h_att_students_get,
    ("POST", "/api/att/students"): h_att_students_post,
    ("GET", "/api/att/teachers"): h_att_teachers_get,
    ("POST", "/api/att/teachers"): h_att_teachers_post,
    ("GET", "/api/scores"): h_scores_get,
    ("POST", "/api/scores"): h_scores_post,
    ("GET", "/api/schedule"): h_schedule,
    ("GET", "/api/report/class"): h_report_class,
    ("GET", "/api/report/overview"): h_overview,
    ("GET", "/api/report/file"): h_report_file,
    ("GET", "/api/admin"): h_admin_info,
    ("GET", "/api/admin/qr"): h_admin_qr,
    ("POST", "/api/admin/unlink"): h_unlink,
    ("POST", "/api/admin/exam"): h_exam,
}


def handle(app, method, path, query, body, init_data):
    fn = ROUTES.get((method, path))
    if not fn:
        return err(404, "not found")
    user = validate_init_data(init_data, app.bot_token)
    if user is None and app.dev_user and not init_data:
        user = app.dev_user
    if user is None:
        return err(401, "សូមបើកតាម Telegram")
    app.db.load_settings()
    try:
        return fn(Ctx(app, user), query or {}, body or {})
    except (ValueError, TypeError, KeyError):
        return err(400, "ទិន្នន័យមិនត្រឹមត្រូវ")
