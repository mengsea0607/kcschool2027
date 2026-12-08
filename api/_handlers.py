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


def today():
    return dt.datetime.now(TZ).date()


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
        self.is_admin = self.tg in app.admin_ids or bool(
            self.teacher and self.teacher["role"] in ADMIN_ROLES)

    @property
    def homeroom(self):
        return self.teacher["homeroom"] if self.teacher else None

    def can_class(self, cls):
        """May see this class (attendance list, monthly report)."""
        return self.is_admin or bool(self.teacher and self.db.can_mark_class(self.teacher["id"], cls))

    def can_mark(self, lesson, cls):
        """May record attendance for this timetable lesson: admins always; the homeroom
        teacher for their own class; any other teacher only for their own lesson."""
        if self.is_admin:
            return True
        if not self.teacher or not lesson:
            return False
        return self.homeroom == cls or lesson["teacher_id"] == self.teacher["id"]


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
            "can_mark": ctx.can_mark(b, b["class"])}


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
    if not ctx.teacher:
        return err(400, "មិនទាន់ចូលជាគ្រូទេ")
    ctx.db.logout_teacher(ctx.teacher["id"])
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
    ctx.db.set_self_att(d.isoformat(), periods, ctx.teacher["id"], own[periods[0]], status)
    return Resp(200, {"ok": True, "status": status})


def h_lessons(ctx, q, b):
    """Lessons of a day: ?class=7A -> that class's timetable; else my lessons (+ homeroom)."""
    d, e = parse_date(q.get("date") or today().isoformat(), ctx, writing=False)
    if e:
        return e
    wd, iso = d.isoweekday(), d.isoformat()
    cls = q.get("class")
    if cls:
        if not (ctx.is_admin or cls == ctx.homeroom):     # teachers: only their own lessons
            return err(403, "មិនមានសិទ្ធិ")
        rows = ctx.db.class_lessons(cls, wd)
    elif ctx.teacher:
        rows = list(ctx.db.teacher_lessons(ctx.teacher["id"], wd))
        if ctx.homeroom:
            mine = {r["period"] for r in rows if r["class_name"] == ctx.homeroom}
            rows += [r for r in ctx.db.class_lessons(ctx.homeroom, wd) if r["period"] not in mine]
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
        "editable": can_mark and (ctx.is_admin or (today() - d).days <= EDIT_WINDOW_DAYS),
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
        "exam": {"id": e["id"], "name": e["name"], "max": e["max_score"]},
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
    clean = {}
    for sid, v in (b.get("scores") or {}).items():
        if int(sid) not in ids:
            return err(400, "សិស្សមិនស្ថិតក្នុងថ្នាក់នេះ")
        if v is None or v == "":
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            return err(400, "ពិន្ទុមិនត្រឹមត្រូវ")
        if not (0 <= v <= e["max_score"]):
            return err(400, f"ពិន្ទុត្រូវនៅចន្លោះ 0–{e['max_score']:g}")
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
    """?kind=daily|monthly|class|scores|qr &fmt=xlsx|pdf  (+date / ym / class / exam)"""
    kind, fmt = q.get("kind"), q.get("fmt", "xlsx")
    if fmt not in ("xlsx", "pdf"):
        return err(400, "ទម្រង់មិនត្រឹមត្រូវ")
    db = ctx.db
    if kind == "daily":
        if not ctx.is_admin:
            return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
        d, e = parse_date(q.get("date") or today().isoformat(), ctx, writing=False)
        if e:
            return e
        rep = reports.daily(db, d)
    elif kind == "monthly":
        if not ctx.is_admin:
            return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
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


ROUTES = {
    ("GET", "/api/me"): h_me,
    ("POST", "/api/link"): h_link,
    ("POST", "/api/logout"): h_logout,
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
    try:
        return fn(Ctx(app, user), query or {}, body or {})
    except (ValueError, TypeError, KeyError):
        return err(400, "ទិន្នន័យមិនត្រឹមត្រូវ")
