"""Framework-free JSON API for the Mini App.

handle(app, method, path, query, body, init_data) -> Resp
server.py (aiohttp) and dev_server.py (stdlib) are thin adapters around it.
"""
import datetime as dt
import hashlib
import hmac
import json
import re
import time
from urllib.parse import parse_qsl

from _db import PERIODS, SESSIONS, STATUSES, WEEKDAYS
from _reports import build_export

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
        self.dev_user = dev_user      # {"id":..} - only the stdlib dev server sets this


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

    def can_class(self, cls):
        return self.is_admin or bool(self.teacher and self.db.can_mark_class(self.teacher["id"], cls))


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


def valid_marks(marks):
    return isinstance(marks, dict) and all(v in STATUSES for v in marks.values())


def person(t):
    return {"id": t["id"], "name": t["name"], "role": t["role"], "homeroom": t["homeroom"]}


def session_ok(s):
    return s in SESSIONS


# ---------------------------------------------------------------- handlers
def h_me(ctx, q, b):
    db = ctx.db
    d = today()
    wd = d.isoweekday()
    names = ([c["name"] for c in db.classes()] if ctx.is_admin
             else db.teacher_classes(ctx.teacher["id"]) if ctx.teacher else [])
    classes = []
    for c in db.classes():
        if c["name"] in names:
            sess = db.class_sessions(c["name"], wd)
            classes.append({
                "name": c["name"], "grade": c["grade"], "count": len(db.students(c["name"])),
                "homeroom": bool(ctx.teacher and ctx.teacher["homeroom"] == c["name"]),
                "sessions": {s: {"taken": db.session_taken(d.isoformat(), s, c["name"])}
                             for s in sess}})
    my_day, assignments = [], []
    if ctx.teacher:
        my_day = [{"period": p, "class": c, "subject": s, "session": ("am" if p <= 4 else "pm")}
                  for p, c, s in db.teacher_day(ctx.teacher["id"], wd)]
        assignments = [{"id": a["id"], "subject": a["subject"], "class": a["class_name"]}
                       for a in db.teacher_assignments(ctx.teacher["id"])]
    return Resp(200, {
        "user": ctx.user, "teacher": person(ctx.teacher) if ctx.teacher else None,
        "is_admin": ctx.is_admin, "classes": classes,
        "all_classes": [c["name"] for c in db.classes()], "assignments": assignments,
        "my_day": my_day, "weekday": wd, "weekday_name": WEEKDAYS.get(wd, "អាទិត្យ"),
        "exams": [{"id": e["id"], "name": e["name"], "max": e["max_score"]} for e in db.exams()],
        "today": d.isoformat(), "window_days": EDIT_WINDOW_DAYS,
        "sessions": SESSIONS, "weekdays": WEEKDAYS,
    })


def h_link(ctx, q, b):
    t, e = ctx.db.link_teacher(str(b.get("code", "")).strip(), ctx.tg)
    if e == "not_found":
        return err(404, "លេខកូដមិនត្រឹមត្រូវ")
    if e == "taken":
        return err(409, "លេខកូដនេះត្រូវបានប្រើរួចហើយ សូមទាក់ទងអ្នកគ្រប់គ្រង")
    return Resp(200, {"ok": True, "name": t["name"]})


def h_att_students_get(ctx, q, b):
    cls, session = q.get("class", ""), q.get("session", "")
    if not ctx.can_class(cls):
        return err(403, "មិនមានសិទ្ធិ")
    if not session_ok(session):
        return err(400, "ពេលមិនត្រឹមត្រូវ")
    d, e = parse_date(q.get("date"), ctx, writing=False)
    if e:
        return e
    iso = d.isoformat()
    st = ctx.db.student_status_map(iso, session, cls)
    has_lessons = session in ctx.db.class_sessions(cls, d.isoweekday())
    return Resp(200, {
        "class": cls, "date": iso, "session": session, "has_lessons": has_lessons,
        "taken": ctx.db.session_taken(iso, session, cls),
        "editable": has_lessons and (ctx.is_admin or (today() - d).days <= EDIT_WINDOW_DAYS),
        "students": [{"id": s["id"], "no": i, "name": s["name"], "sex": s["sex"],
                      "status": st.get(s["id"])}
                     for i, s in enumerate(ctx.db.students(cls), 1)]})


def h_att_students_post(ctx, q, b):
    cls, session = b.get("class", ""), b.get("session", "")
    if not ctx.can_class(cls):
        return err(403, "មិនមានសិទ្ធិ")
    if not session_ok(session):
        return err(400, "ពេលមិនត្រឹមត្រូវ")
    d, e = parse_date(b.get("date"), ctx)
    if e:
        return e
    if session not in ctx.db.class_sessions(cls, d.isoweekday()):
        return err(400, "ថ្នាក់នេះគ្មានម៉ោងសិក្សាក្នុងពេលនេះទេ")
    marks = b.get("marks", {})
    if not valid_marks(marks):
        return err(400, "ស្ថានភាពមិនត្រឹមត្រូវ")
    ids = {s["id"] for s in ctx.db.students(cls)}
    if any(int(sid) not in ids for sid in marks):
        return err(400, "សិស្សមិនស្ថិតក្នុងថ្នាក់នេះ")
    iso = d.isoformat()
    for sid, status in marks.items():
        ctx.db.set_student_status(iso, session, cls, int(sid), status, ctx.tg)
    if b.get("finish"):
        ctx.db.finish_student_att(iso, session, cls, ctx.tg)
    return Resp(200, {"ok": True, "summary": ctx.db.class_summary(iso, session, cls)})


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
                      "lessons": lessons.get(t["id"], []), "status": st.get(t["id"])}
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


def h_scores_get(ctx, q, b):
    a = _own_assignment(ctx, q.get("aid"))
    e = ctx.db.exam(int(q.get("exam") or 0))
    if not a or not e:
        return err(403, "មិនមានសិទ្ធិ")
    sm = ctx.db.score_map(a["class_name"], a["subject"], e["id"])
    return Resp(200, {
        "subject": a["subject"], "class": a["class_name"],
        "exam": {"id": e["id"], "name": e["name"], "max": e["max_score"]},
        "students": [{"id": s["id"], "no": i, "name": s["name"], "score": sm.get(s["id"])}
                     for i, s in enumerate(ctx.db.students(a["class_name"]), 1)]})


def h_scores_post(ctx, q, b):
    a = _own_assignment(ctx, b.get("aid"))
    e = ctx.db.exam(int(b.get("exam") or 0))
    if not a or not e:
        return err(403, "មិនមានសិទ្ធិ")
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
        ctx.db.set_score(sid, a["subject"], e["id"], v, ctx.tg)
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


def h_report_class(ctx, q, b):
    cls = q.get("class", "")
    if not ctx.can_class(cls):
        return err(403, "មិនមានសិទ្ធិ")
    ym = q.get("ym") or today().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-\d{2}", ym):
        return err(400, "ខែមិនត្រឹមត្រូវ")
    data, rec = ctx.db.month_student_report(ym, cls)
    td = today()
    sessions = {}
    for s in ctx.db.class_sessions(cls, td.isoweekday()):
        sessions[s] = {
            "taken": ctx.db.session_taken(td.isoformat(), s, cls),
            "summary": ctx.db.class_summary(td.isoformat(), s, cls),
            "absent": [{"name": st["name"], "status": k}
                       for st, k in ctx.db.class_not_present(td.isoformat(), s, cls)]}
    return Resp(200, {
        "class": cls, "ym": ym, "recorded_sessions": rec, "today": sessions,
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
            "teacher_taken": o["teacher_taken"],
            "teacher_not_present": [{"name": t["name"], "status": st}
                                    for t, st in o["teacher_not_present"]]}
        for s, o in ov.items()}})


def h_export(ctx, q, b):
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    ym = q.get("ym") or today().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-\d{2}", ym):
        return err(400, "ខែមិនត្រឹមត្រូវ")
    return Resp(200, build_export(ctx.db, ym),
                ctype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                filename=f"attendance_scores_{ym}.xlsx")


def h_admin_info(ctx, q, b):
    if not ctx.is_admin:
        return err(403, "សម្រាប់អ្នកគ្រប់គ្រង")
    return Resp(200, {
        "teachers": [{"id": t["id"], "name": t["name"], "linked": bool(t["tg_id"]),
                      "code": None if t["tg_id"] else t["link_code"]}
                     for t in ctx.db.all_teachers()],
        "issues": ctx.db.timetable_issues()})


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
    ("GET", "/api/att/students"): h_att_students_get,
    ("POST", "/api/att/students"): h_att_students_post,
    ("GET", "/api/att/teachers"): h_att_teachers_get,
    ("POST", "/api/att/teachers"): h_att_teachers_post,
    ("GET", "/api/scores"): h_scores_get,
    ("POST", "/api/scores"): h_scores_post,
    ("GET", "/api/schedule"): h_schedule,
    ("GET", "/api/report/class"): h_report_class,
    ("GET", "/api/report/overview"): h_overview,
    ("GET", "/api/export"): h_export,
    ("GET", "/api/admin"): h_admin_info,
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
