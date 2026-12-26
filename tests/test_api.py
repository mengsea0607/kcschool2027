import datetime as dt, io, os, time
import openpyxl, pytest
import _handlers as api
from conftest import reset_db

TOKEN = "123456:TEST"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "ENFORCE_LESSON_TIME", False)     # the time lock has its own test
    db = reset_db()
    a = api.App(db, TOKEN, admin_ids={111})
    t = {x["name"]: x for x in db.all_teachers()}
    db.link_teacher(t["កន ដាវី"]["link_code"], 100)      # teacher: homeroom 7A, teaches 7*
    db.link_teacher(t["ហ៊ីម គង់"]["link_code"], 200)      # director (role នាយក)
    db.link_teacher(t["ណុប ដេត"]["link_code"], 300)       # maths, homeroom 12C
    a.teachers = t
    return a


def call(app, uid, method, path, q=None, body=None):
    init = api.make_init_data({"id": uid, "first_name": "x"}, TOKEN)
    r = api.handle(app, method, path, q or {}, body or {}, init)
    return r


def recent_workday(weekday=None):
    d = api.today()
    while d.isoweekday() == 7 or (weekday and d.isoweekday() != weekday):
        d -= dt.timedelta(days=1)
    return d


def test_init_data():
    ok = api.make_init_data({"id": 5}, TOKEN)
    assert api.validate_init_data(ok, TOKEN)["id"] == 5
    assert api.validate_init_data(ok, "other:token") is None
    assert api.validate_init_data(ok.replace("+5%7D", "+6%7D"), TOKEN) is None      # tampered
    old = api.make_init_data({"id": 5}, TOKEN, auth_date=time.time() - 3 * 86400)
    assert api.validate_init_data(old, TOKEN) is None
    assert api.validate_init_data("", TOKEN) is None


def test_requires_auth(app):
    assert api.handle(app, "GET", "/api/me", {}, {}, "").status == 401
    assert api.handle(app, "GET", "/api/me", {}, {}, "hash=bad").status == 401


def test_me_roles(app):
    me = call(app, 100, "GET", "/api/me").body
    assert not me["is_admin"] and me["teacher"]["homeroom"] == "7A"
    assert "7A" in {c["name"] for c in me["classes"]} and "12A" not in {c["name"] for c in me["classes"]}
    assert call(app, 200, "GET", "/api/me").body["is_admin"]
    assert call(app, 111, "GET", "/api/me").body["is_admin"]        # ADMIN_IDS, not a teacher
    stranger = call(app, 999, "GET", "/api/me").body
    assert stranger["teacher"] is None and stranger["classes"] == []


def test_link(app):
    t = app.teachers["សាម សេង"]
    assert call(app, 999, "POST", "/api/link", body={"code": "000000"}).status == 404
    assert call(app, 999, "POST", "/api/link", body={"code": t["link_code"]}).status == 200
    assert call(app, 998, "POST", "/api/link", body={"code": t["link_code"]}).status == 409


def lesson_of(app, cls, weekday, teacher=None):
    """First timetable period of cls on weekday (optionally taught by teacher name)."""
    sql = ("SELECT s.period, s.teacher_id FROM schedule s LEFT JOIN teachers t ON t.id=s.teacher_id "
           "WHERE s.class_name=? AND s.weekday=?")
    args = [cls, weekday]
    if teacher:
        sql += " AND t.name=?"
        args.append(teacher)
    r = app.db.q1(sql + " ORDER BY s.period", args)
    return r["period"] if r else None


def test_student_attendance_per_lesson(app):
    day = recent_workday(2)                    # a Tuesday
    d = day.isoformat()
    p = lesson_of(app, "7A", 2, teacher="កន ដាវី")            # 100 teaches 7A on Tuesdays
    q = {"class": "7A", "date": d, "periods": str(p)}
    r = call(app, 100, "GET", "/api/att/students", q)
    assert r.status == 200 and len(r.body["students"]) == 31 and r.body["editable"]
    assert r.body["subject"] and r.body["time"] == api.PERIOD_TIME[p]
    ids = [s["id"] for s in r.body["students"]]
    post = lambda **k: call(app, 100, "POST", "/api/att/students",
                            body={"class": "7A", "date": d, "periods": [p], **k})
    assert post(marks={str(ids[0]): "A", str(ids[1]): "L"}).status == 200
    assert post(marks={str(ids[0]): "Z"}).status == 400                 # bad status
    other = app.db.students("7B")[0]["id"]
    assert post(marks={str(other): "A"}).status == 400                  # student of another class
    res = post(marks={}, finish=True)
    assert res.body["summary"] == {"P": 29, "A": 1, "L": 1, "E": 0}
    again = call(app, 100, "GET", "/api/att/students", q).body
    assert again["taken"] and again["students"][0]["status"] == "A"
    # each period is separate
    p2 = next(x for x in range(1, 9) if x != p and app.db.lesson("7A", 2, x))
    other_p = call(app, 200, "GET", "/api/att/students", {**q, "periods": str(p2)}).body
    assert not other_p["taken"] and all(s["status"] is None for s in other_p["students"])
    # a homeroom teacher can't mark another teacher's lesson in their own class
    if app.db.lesson("7A", 2, p2)["teacher_id"] != app.teachers["កន ដាវី"]["id"]:
        assert call(app, 100, "GET", "/api/att/students", {**q, "periods": str(p2)}).status == 403
        assert post(periods=[p2], marks={}).status == 403
    # record keeps subject + teacher of the timetable
    rec = app.db.absences(d, d, cls="7A")
    les = app.db.lesson("7A", 2, p)
    assert rec[0]["subject"] == les["subject"] and rec[0]["period"] == p
    # permissions / limits
    assert call(app, 100, "GET", "/api/att/students", {**q, "class": "12A"}).status == 403
    fut = (api.today() + dt.timedelta(days=1)).isoformat()
    assert post(date=fut, marks={}).status == 400
    old = (day - dt.timedelta(days=14)).isoformat()
    assert post(date=old, marks={}).status == 403                       # teacher edit window
    admin = call(app, 200, "POST", "/api/att/students",
                 body={"class": "7A", "date": old, "periods": [p], "marks": {str(ids[2]): "E"}})
    assert admin.status == 200                                          # admin may backfill
    assert post(periods=[9], marks={}).status == 400


def test_saturday_afternoon_has_no_lessons(app):
    sat = recent_workday(6).isoformat()
    r = call(app, 200, "GET", "/api/att/students", {"class": "7A", "date": sat, "periods": "6"})
    assert r.body["has_lessons"] is False and r.body["editable"] is False
    r = call(app, 200, "POST", "/api/att/students",
             body={"class": "7A", "date": sat, "periods": [6], "marks": {}})
    assert r.status == 400
    les = call(app, 200, "GET", "/api/att/lessons", {"class": "7A", "date": sat}).body["lessons"]
    assert les and all(max(x["periods"]) <= 4 for x in les)


def test_lessons_list(app):
    d = recent_workday(2).isoformat()
    mine = call(app, 300, "GET", "/api/att/lessons", {"date": d}).body["lessons"]
    assert mine and all(x["can_mark"] for x in mine)
    tid = app.teachers["ណុប ដេត"]["id"]
    own = {(r["class_name"], r["period"]) for r in app.db.teacher_lessons(tid, 2)}
    listed = {(x["class"], p) for x in mine for p in x["periods"]}
    assert own == listed                                      # only own lessons, even as homeroom
    # consecutive periods of the same subject are one block, with a time range
    blk = next((x for x in mine if len(x["periods"]) > 1), None)
    if blk:
        assert blk["time"].startswith(api.PERIOD_TIME[blk["periods"][0]].split("-")[0])
    # teachers can't browse other classes - only their homeroom; admins any class
    cls = next(c for c, p in own if c != "12C")
    assert call(app, 300, "GET", "/api/att/lessons", {"date": d, "class": cls}).status == 403
    assert call(app, 300, "GET", "/api/att/lessons", {"date": d, "class": "12C"}).status == 403
    by_class = call(app, 200, "GET", "/api/att/lessons", {"date": d, "class": cls}).body["lessons"]
    assert by_class and all(x["can_mark"] for x in by_class)
    # nor open the student list of another teacher's lesson in a class he teaches
    other = next(x for x in by_class if x["teacher"] != "ណុប ដេត")
    q = {"class": cls, "date": d, "periods": ",".join(map(str, other["periods"]))}
    assert call(app, 300, "GET", "/api/att/students", q).status == 403
    assert call(app, 200, "GET", "/api/att/students", q).status == 200


def test_overview_counts_lessons(app):
    d = api.today()
    if d.isoweekday() == 7:
        return
    ov = call(app, 200, "GET", "/api/report/overview").body["sessions"]
    assert ov["am"]["lessons"] > 0 and ov["am"]["taken"] == 0 and ov["am"]["pending"]


def test_teacher_attendance(app):
    d = recent_workday(1).isoformat()
    assert call(app, 100, "GET", "/api/att/teachers", {"date": d, "session": "am"}).status == 403
    r = call(app, 200, "GET", "/api/att/teachers", {"date": d, "session": "am"})
    assert r.status == 200 and r.body["has_lessons"]
    names = {t["name"] for t in r.body["teachers"]}
    assert "ណុប ដេត" in names and "លី គឹមហួរ" in names                  # scheduled + no-code staff
    tid = r.body["teachers"][0]["id"]
    post = lambda **k: call(app, 200, "POST", "/api/att/teachers", body={"date": d, "session": "am", **k})
    assert post(marks={str(tid): "A"}, finish=True).status == 200
    r2 = call(app, 200, "GET", "/api/att/teachers", {"date": d, "session": "am"}).body
    assert r2["taken"] and r2["teachers"][0]["status"] == "A" and r2["teachers"][1]["status"] == "P"
    allr = call(app, 200, "GET", "/api/att/teachers", {"date": d, "session": "am", "all": "1"}).body
    assert len(allr["teachers"]) == 44                # 41 from Excel + 3 from data/staff.csv
    sat_pm = recent_workday(6).isoformat()
    r = call(app, 200, "GET", "/api/att/teachers", {"date": sat_pm, "session": "pm"}).body
    assert r["teachers"] == [] and not r["has_lessons"]


def test_exams_and_subjects(app):
    names = [e["name"] for e in app.db.exams()]
    assert names[:12] == [f"ខែ{m}" for m in api.MONTHS[1:]] and names[12:14] == ["ឆមាសទី១", "ឆមាសទី២"]
    subj = {r["subject"] for r in app.db.q("SELECT DISTINCT subject FROM schedule")}
    assert {"សីលធម៌-ពលរដ្ឋ", "គេហវិទ្យា", "អប់រំសុខភាព", "កីឡា"} <= subj


def test_migration_from_old_data(app):
    db = app.db
    db.q("UPDATE schedule SET subject='HE.4' WHERE code LIKE 'he%' RETURNING 1")
    db.q("INSERT INTO exams(name, max_score) VALUES('ប្រចាំខែ ១', 100) RETURNING id")
    db.q("UPDATE meta SET value='1' WHERE key='version' RETURNING 1")
    db2 = type(db)(db.url)                       # cold start runs the migration
    assert not db2.q("SELECT 1 FROM schedule WHERE subject='HE.4'")
    assert "ប្រចាំខែ ១" not in [e["name"] for e in db2.exams()]


def test_scores_with_khmer_parts(app):
    me = call(app, 300, "GET", "/api/me").body
    a = next(x for x in me["assignments"] if x["class"] == "12C")
    assert a["parts"] == [a["subject"]]
    ex = me["exams"][0]
    g = call(app, 300, "GET", "/api/scores", {"aid": a["id"], "exam": ex["id"]})
    assert g.status == 200 and len(g.body["students"]) == 42 and g.body["part"] == a["subject"]
    s0, s1 = g.body["students"][0]["id"], g.body["students"][1]["id"]
    body = lambda sc, **k: {"aid": a["id"], "exam": ex["id"], "scores": sc, **k}
    assert call(app, 300, "POST", "/api/scores", body=body({str(s0): 87.5, str(s1): ""})).body["saved"] == 1
    assert call(app, 300, "POST", "/api/scores", body=body({str(s0): g.body["exam"]["max"] + 1})).status == 400
    assert call(app, 300, "POST", "/api/scores", body=body({str(s0): "abc"})).status == 400
    other_class = app.db.students("7A")[0]["id"]
    assert call(app, 300, "POST", "/api/scores", body=body({str(other_class): 5})).status == 400
    assert call(app, 100, "GET", "/api/scores", {"aid": a["id"], "exam": ex["id"]}).status == 403
    assert call(app, 300, "GET", "/api/scores", {"aid": a["id"], "exam": ex["id"]}).body["students"][0]["score"] == 87.5
    # a Khmer teacher scores three parts
    kt = app.db.q1("SELECT t.name, a.id, a.class_name FROM assignments a JOIN teachers t "
                   "ON t.id=a.teacher_id WHERE a.subject='ខ្មែរ' ORDER BY a.id")
    t = app.teachers[kt["name"]]
    if not t["tg_id"]:
        app.db.link_teacher(t["link_code"], 400)
    uid = app.db.teacher(t["id"])["tg_id"]
    kme = call(app, uid, "GET", "/api/me").body
    ka = next(x for x in kme["assignments"] if x["id"] == kt["id"])
    assert ka["parts"] == ["អក្សរសាស្ត្រខ្មែរ", "តែងសេចក្ដី", "សរសេរតាមអាន"]
    assert call(app, uid, "GET", "/api/scores", {"aid": ka["id"], "exam": ex["id"]}).status == 400
    sid = app.db.students(kt["class_name"])[0]["id"]
    for part, v in zip(ka["parts"], (8, 7, 9)):
        r = call(app, uid, "POST", "/api/scores", body={"aid": ka["id"], "exam": ex["id"],
                                                         "part": part, "scores": {str(sid): v}})
        assert r.status == 200
    assert call(app, uid, "POST", "/api/scores", body={"aid": ka["id"], "exam": ex["id"],
                                                        "part": "គណិតវិទ្យា", "scores": {}}).status == 400
    # Khmer literature (and maths) are out of 150; the other Khmer parts stay out of 100
    kq = lambda part: {"aid": ka["id"], "exam": ex["id"], "part": part}
    assert call(app, uid, "GET", "/api/scores", kq("អក្សរសាស្ត្រខ្មែរ")).body["exam"]["max"] == 150
    assert call(app, uid, "GET", "/api/scores", kq("តែងសេចក្ដី")).body["exam"]["max"] == 100
    assert call(app, uid, "POST", "/api/scores", body={**kq("អក្សរសាស្ត្រខ្មែរ"), "scores": {str(sid): 151}}).status == 400
    assert call(app, uid, "POST", "/api/scores", body={**kq("តែងសេចក្ដី"), "scores": {str(sid): 101}}).status == 400
    assert call(app, uid, "POST", "/api/scores", body={**kq("អក្សរសាស្ត្រខ្មែរ"), "scores": {str(sid): 150}}).status == 200
    assert call(app, uid, "POST", "/api/scores", body={**kq("អក្សរសាស្ត្រខ្មែរ"), "scores": {str(sid): 8}}).status == 200
    mt = app.db.q1("SELECT t.name, a.id FROM assignments a JOIN teachers t ON t.id=a.teacher_id "
                   "WHERE a.subject='គណិតវិទ្យា' ORDER BY a.id")
    t = app.teachers[mt["name"]]
    if not t["tg_id"]:
        app.db.link_teacher(t["link_code"], 401)
    muid = app.db.teacher(t["id"])["tg_id"]
    mb = lambda v: {"aid": mt["id"], "exam": ex["id"], "scores": {str(msid): v}}
    mcls = app.db.q1("SELECT class_name FROM assignments WHERE id=?", (mt["id"],))["class_name"]
    msid = app.db.students(mcls)[0]["id"]
    assert call(app, muid, "GET", "/api/scores", {"aid": mt["id"], "exam": ex["id"]}).body["exam"]["max"] == 150
    assert call(app, muid, "POST", "/api/scores", body=mb(140)).status == 200
    assert call(app, muid, "POST", "/api/scores", body=mb(150.5)).status == 400
    assert api.reports._full_marks(["គណិតវិទ្យា", "រូបវិទ្យា"], 100) == "100 (គណិតវិទ្យា 150)"
    assert api.reports._full_marks(["គណិតវិទ្យា"], 100) == "គណិតវិទ្យា 150"
    cols, data = app.db.score_sheet(kt["class_name"], ex["id"])
    assert cols[:3] == ka["parts"] and {p: data[0][1][p] for p in ka["parts"]} == {"អក្សរសាស្ត្រខ្មែរ": 8, "តែងសេចក្ដី": 7, "សរសេរតាមអាន": 9}


def test_schedule_and_admin(app):
    s = call(app, 100, "GET", "/api/schedule", {"class": "7A"}).body
    assert len(s["grid"]) == 6 and set(s["grid"][1]) <= set(range(1, 9)) and len(s["grid"][6]) <= 4
    me = call(app, 100, "GET", "/api/schedule", {"me": "1"}).body
    assert me["mode"] == "teacher" and me["grid"]
    assert call(app, 100, "GET", "/api/schedule", {"class": "ZZ"}).status == 404
    rc = call(app, 100, "GET", "/api/report/class", {"class": "7A", "ym": "2026-01"})
    assert rc.status == 200 and rc.body["can_scores"] and rc.body["ym"] == "2026-01"
    assert call(app, 100, "GET", "/api/report/class", {"class": "7A", "ym": "2026-13"}).status == 400
    assert call(app, 100, "GET", "/api/report/overview").status == 403
    adm = call(app, 200, "GET", "/api/admin").body
    assert len(adm["teachers"]) == 44 and len(adm["issues"]["unresolved"]) == 14
    assert call(app, 200, "POST", "/api/admin/exam", body={"name": "ប្រចាំខែ ៥", "max": 50}).status == 200
    assert call(app, 200, "POST", "/api/admin/exam", body={"name": "", "max": 50}).status == 400


def test_report_files(app):
    d = recent_workday(2)
    p = lesson_of(app, "7A", 2)
    sid = app.db.students("7A")[0]["id"]
    call(app, 200, "POST", "/api/att/students",
         body={"class": "7A", "date": d.isoformat(), "periods": [p], "marks": {str(sid): "A"}, "finish": True})
    ym = d.strftime("%Y-%m")
    ex = app.db.exams()[12]
    cases = [({"kind": "daily", "date": d.isoformat()}, 200, 300),
             ({"kind": "monthly", "ym": ym}, 111, 300),
             ({"kind": "class", "class": "7A", "ym": ym}, 100, 300),
             ({"kind": "scores", "class": "7A", "exam": ex["id"]}, 100, 300)]
    for q, ok_user, denied in cases:
        for fmt in ("xlsx", "pdf"):
            r = call(app, ok_user, "GET", "/api/report/file", {**q, "fmt": fmt})
            assert r.status == 200 and r.filename.endswith("." + fmt), (q, fmt, r.body)
            if fmt == "pdf":
                assert r.body[:4] == b"%PDF"
            else:
                wb = openpyxl.load_workbook(io.BytesIO(r.body))
                assert wb.sheetnames
        if denied:
            assert call(app, denied, "GET", "/api/report/file", {**q, "fmt": "xlsx"}).status == 403, q
    daily = openpyxl.load_workbook(io.BytesIO(call(app, 200, "GET", "/api/report/file",
                                                   {"kind": "daily", "date": d.isoformat()}).body))
    names = daily.sheetnames
    assert len(names) == len(app.db.classes()) + 3                   # class grids, teachers x2, list
    # the daily report can be split: students (all classes) / teachers only
    sheets = lambda part: openpyxl.load_workbook(io.BytesIO(call(
        app, 200, "GET", "/api/report/file", {"kind": "daily", "date": d.isoformat(), "part": part}).body)).sheetnames
    n_cls = len(app.db.classes())
    assert len(sheets("classes")) == n_cls + 1 and len(sheets("teachers")) == 2
    assert not any(n in sheets("classes") for n in sheets("teachers"))
    grid = daily[next(n for n in names if "7A" in n)]
    rows = [list(r) for r in grid.iter_rows(values_only=True)]
    head = next(r for r in rows if r and r[0] == "ល.រ")
    assert head[1:3] == ["គោត្តនាម និងនាម", "ភេទ"] and head[3] == 1 and head[33] == 31
    assert head[-2:] == ["ច្បាប់", "ឥ.ច្បាប់"]
    first = next(r for r in rows if r and r[0] == 1)
    assert first[2 + d.day] == "A" and first[-1] == 1               # absent on that day, 1 day total
    assert rows[0][0] == "វិទ្យាល័យក្រូចឆ្មារ" and rows[1][0] == "ថ្នាក់ទី7A"            # form 1 header
    assert grid["A1"].font.name == "Khmer OS Muol Light" and grid.cell(rows.index(first) + 1, 2).font.name == "Khmer OS Siemreap"
    detail = [list(r) for r in daily[names[-1]].iter_rows(values_only=True)]
    assert any(r[1] == "7A" and r[4] == p and r[-1] == "អវត្តមាន" for r in detail if r and r[0])
    sheet = openpyxl.load_workbook(io.BytesIO(call(app, 100, "GET", "/api/report/file",
                                                   {"kind": "scores", "class": "7A", "exam": ex["id"]}).body))
    head = next(list(r) for r in sheet.worksheets[0].iter_rows(values_only=True) if r and r[0] == "ល.រ")
    assert head[3:20] == api.ie.SCORE_SUBJECTS and head[-3:] == ["សរុប", "មធ្យមភាគ", "ចំណាត់ថ្នាក់"]
    assert call(app, 100, "GET", "/api/report/file", {"kind": "scores", "class": "7B", "exam": ex["id"]}).status == 403


def test_qr_login(app):
    app.start_link = lambda code: f"https://t.me/school_bot?start={code}"
    t = app.teachers["សាម សេង"]
    r = call(app, 200, "GET", "/api/admin/qr", {"id": t["id"]})
    assert r.status == 200 and r.body["link"].endswith(t["link_code"]) and r.body["svg"].startswith("<svg")
    assert call(app, 100, "GET", "/api/admin/qr", {"id": t["id"]}).status == 403
    linked = app.teachers["កន ដាវី"]
    assert call(app, 200, "GET", "/api/admin/qr", {"id": linked["id"]}).status == 409
    pdf = call(app, 200, "GET", "/api/report/file", {"kind": "qr"})
    assert pdf.status == 200 and pdf.body[:4] == b"%PDF"


class FakeTG:
    def __init__(self, monkeypatch):
        import _tg
        self.sent = []
        monkeypatch.setattr(_tg, "call", lambda tok, method, **p: self.sent.append((method, p)) or True)

    def last(self, method="sendMessage"):
        return next(p for m, p in reversed(self.sent) if m == method)


def test_bot_teacher_qr_link(app, monkeypatch):
    import _bot
    tg = FakeTG(monkeypatch)
    t = app.teachers["សាម សេង"]
    upd = lambda text, uid=555: {"message": {"chat": {"id": uid, "type": "private"}, "from": {"id": uid},
                                             "text": text}}
    _bot.handle(app, upd(f"/start {t['link_code']}"), "https://x.vercel.app", api.today())
    assert "សាម សេង" in tg.last()["text"] and app.db.teacher_by_tg(555)["name"] == "សាម សេង"
    _bot.handle(app, upd(f"/start {t['link_code']}", 556), "https://x.vercel.app", api.today())
    assert "⚠️" in tg.last()["text"]
    _bot.handle(app, upd("/start 000000", 557), "https://x.vercel.app", api.today())
    assert "❌" in tg.last()["text"]
    _bot.handle(app, upd("/start", 558), "https://x.vercel.app", api.today())
    assert tg.last()["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"] == "https://x.vercel.app"


def test_bot_parent_search_by_name(app, monkeypatch):
    import _bot
    tg = FakeTG(monkeypatch)
    d = recent_workday(2)
    p = lesson_of(app, "7A", 2)
    st = app.db.students("7A")[0]
    call(app, 200, "POST", "/api/att/students",
         body={"class": "7A", "date": d.isoformat(), "periods": [p], "marks": {str(st["id"]): "A"},
               "finish": True})
    upd = lambda text: {"message": {"chat": {"id": 9, "type": "private"}, "from": {"id": 9}, "text": text}}
    today = d                                   # report month = month of the absence
    _bot.handle(app, upd("ឈ្មោះមិនមាន ទាល់តែសោះ"), "", today)
    assert "រកមិនឃើញ" in tg.last()["text"]
    # name only, extra spaces ignored
    _bot.handle(app, upd(f"  {st['name'].replace(' ', '  ')} "), "", today)
    msg = tg.last()
    les = app.db.lesson("7A", 2, p)
    assert st["name"] in msg["text"] and "❌ អវត្តមាន 1 ម៉ោង" in msg["text"]
    assert f"ម៉ោង{p} ({api.PERIOD_TIME[p]})" in msg["text"] and les["subject"] in msg["text"]
    assert (les["teacher"] or "-") in msg["text"]
    # month navigation via signed buttons; a forged button is ignored
    prev = msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    cb = lambda data: {"callback_query": {"id": "1", "data": data,
                                          "message": {"chat": {"id": 9}, "message_id": 5}}}
    _bot.handle(app, cb(prev), "", today)
    assert "✅ គ្មានអវត្តមាន" in tg.last("editMessageText")["text"]
    other = app.db.students("7B")[0]
    n = len(tg.sent)
    _bot.handle(app, cb(f"m:{other['id']}:{d.strftime('%Y-%m')}:000000000000"), "", today)
    assert [m for m, _ in tg.sent[n:]] == ["answerCallbackQuery"]
    # two students with the same name -> choose by class
    twin = app.db.students("7B")[1]
    app.db.q("UPDATE students SET name=? WHERE id=? RETURNING 1", (st["name"], twin["id"]))
    _bot.handle(app, upd(st["name"]), "", today)
    kb = tg.last()["reply_markup"]["inline_keyboard"]
    assert len(kb) == 2 and {"7A", "7B"} == {b[0]["text"].split()[-1] for b in kb}
    _bot.handle(app, cb(kb[1][0]["callback_data"]), "", today)
    assert "ថ្នាក់ 7B" in tg.last("editMessageText")["text"]
    # part of a name -> suggestions
    part = st["name"].split()[-1]
    if len(part) >= 4:
        _bot.handle(app, upd(part), "", today)
        assert "inline_keyboard" in tg.last().get("reply_markup", {}) or st["name"] in tg.last()["text"]


def test_teacher_self_checkin(app):
    d = api.today()
    tid = app.teachers["ណុប ដេត"]["id"]
    mine = app.db.teacher_lessons(tid, d.isoweekday())
    if d.isoweekday() == 7 or not mine:
        assert call(app, 300, "POST", "/api/att/self", body={"periods": [1], "status": "P"}).status == 403
        return
    p = mine[0]["period"]
    assert call(app, 300, "POST", "/api/att/self", body={"periods": [p], "status": "L"}).status == 200
    me = call(app, 300, "GET", "/api/me").body
    assert next(x for x in me["my_day"] if p in x["periods"])["self"] == "L"
    assert call(app, 300, "POST", "/api/att/self", body={"periods": [p], "status": "A"}).status == 400
    not_mine = next((x for x in range(1, 9) if x not in {r["period"] for r in mine}), None)
    if not_mine:
        assert call(app, 300, "POST", "/api/att/self", body={"periods": [not_mine], "status": "P"}).status == 403
    assert call(app, 111, "POST", "/api/att/self", body={"periods": [p], "status": "P"}).status == 403
    ta = call(app, 200, "GET", "/api/att/teachers",
              {"date": d.isoformat(), "session": "am" if p <= 4 else "pm"}).body
    assert next(t for t in ta["teachers"] if t["id"] == tid)["self"] == {p: "L"}
    rep = openpyxl.load_workbook(io.BytesIO(call(app, 200, "GET", "/api/report/file",
                                                 {"kind": "daily", "date": d.isoformat()}).body))
    ws = rep[next(n for n in rep.sheetnames if n.startswith("គ្រូ តាមម៉ោង"))]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    assert any(r[0] == "ណុប ដេត" and r[1] == p and r[5] == "មកយឺត" for r in rows)


def test_only_admin_roles_manage_teachers(app):
    t = app.teachers["អឿន លាងហយ"]                    # role ប្រធានក្រុម - not an admin
    app.db.link_teacher(t["link_code"], 600)
    me = call(app, 600, "GET", "/api/me").body
    assert me["teacher"]["role"] == "ប្រធានក្រុម" and not me["is_admin"]
    d = recent_workday(2).isoformat()
    assert call(app, 600, "GET", "/api/att/teachers", {"date": d, "session": "am"}).status == 403
    assert call(app, 600, "POST", "/api/att/teachers", body={"date": d, "session": "am", "marks": {}}).status == 403
    assert call(app, 600, "GET", "/api/admin").status == 403
    for uid in (200, 111):                              # នាយក (Excel role) and ADMIN_IDS
        assert call(app, uid, "GET", "/api/att/teachers", {"date": d, "session": "am"}).status == 200


def test_logout_keeps_code(app, monkeypatch):
    t = app.teachers["សាម សេង"]
    assert call(app, 777, "POST", "/api/link", body={"code": t["link_code"]}).status == 200
    assert call(app, 777, "GET", "/api/me").body["teacher"]["name"] == "សាម សេង"
    assert call(app, 777, "POST", "/api/logout").status == 200
    assert call(app, 777, "GET", "/api/me").body["teacher"] is None
    assert call(app, 777, "POST", "/api/logout").status == 400
    # same code / printed QR works again, also from another phone
    assert call(app, 778, "POST", "/api/link", body={"code": t["link_code"]}).status == 200
    import _bot
    tg = FakeTG(monkeypatch)
    upd = {"message": {"chat": {"id": 778, "type": "private"}, "from": {"id": 778}, "text": "/logout"}}
    _bot.handle(app, upd, "", api.today())
    assert "ចាកចេញ" in tg.last()["text"] and app.db.teacher_by_tg(778) is None


# ---------------------------------------------------------------- admin login / logout
def test_admin_ids_logout_and_login(app):
    assert call(app, 111, "GET", "/api/me").body["is_admin"]
    assert call(app, 111, "POST", "/api/logout").status == 200
    me = call(app, 111, "GET", "/api/me").body
    assert not me["is_admin"] and me["admin_off"] and me["super_admin"]
    assert call(app, 111, "GET", "/api/admin").status == 403
    assert call(app, 111, "POST", "/api/admin/login").status == 200
    assert call(app, 111, "GET", "/api/me").body["is_admin"]
    assert call(app, 999, "POST", "/api/admin/login").status == 403      # not in ADMIN_IDS


# ---------------------------------------------------------------- leave requests
def test_leave_request_flow(app):
    sent = []
    app.notify = lambda chat, text: sent.append((chat, text))
    docs = []
    app.notify_doc = lambda chat, name, data, cap, markup=None: docs.append((chat, name, data, cap, markup))
    d = api.today()
    body = {"from": d.isoformat(), "to": (d + dt.timedelta(days=1)).isoformat(), "reason": "ឈឺ"}
    assert call(app, 999, "POST", "/api/leave", body=body).status == 403          # not a teacher
    assert call(app, 300, "POST", "/api/leave", body={**body, "reason": " "}).status == 400
    assert call(app, 300, "POST", "/api/leave", body={**body, "to": "2000-01-01"}).status == 400
    r = call(app, 300, "POST", "/api/leave", body=body)
    assert r.status == 200
    admins = {x[0] for x in docs}
    assert 200 in admins and 111 in admins and 300 not in admins                # director + ADMIN_IDS
    chat, name, data, cap, markup = docs[0]                                      # the PDF form + approve buttons
    assert name.endswith(".pdf") and data[:4] == b"%PDF" and "សំណើសុំច្បាប់ថ្មី" in cap
    assert [b["callback_data"] for b in markup["inline_keyboard"][0]] == [f"lv:ok:{r.body['id']}", f"lv:no:{r.body['id']}"]
    # the teacher downloads the form as PDF and Word; strangers cannot
    q = {"kind": "leave", "id": r.body["id"]}
    assert call(app, 300, "GET", "/api/report/file", {**q, "fmt": "pdf"}).body[:4] == b"%PDF"
    assert call(app, 300, "GET", "/api/report/file", {**q, "fmt": "docx"}).body[:2] == b"PK"
    assert call(app, 200, "GET", "/api/report/file", {**q, "fmt": "docx"}).status == 200
    assert call(app, 100, "GET", "/api/report/file", {**q, "fmt": "pdf"}).status == 403
    assert call(app, 300, "GET", "/api/report/file", {"kind": "daily", "fmt": "docx"}).status in (400, 403)
    mine = call(app, 300, "GET", "/api/leave").body["leaves"]
    assert mine[0]["status"] == "pending" and mine[0]["reason"] == "ឈឺ"
    assert call(app, 300, "GET", "/api/leave", {"all": "1"}).status == 403
    assert call(app, 300, "POST", "/api/leave/decide", body={"id": r.body["id"], "approve": True}).status == 403
    assert call(app, 200, "GET", "/api/me").body["pending_leaves"] == 1
    sent.clear(); docs.clear()
    # the director approves straight from the Telegram message
    import _bot, _tg
    calls = []
    _tg_call = _tg.call
    _tg.call = lambda tok, method, **p: calls.append((method, p)) or True
    try:
        cb = {"id": "9", "data": f"lv:ok:{r.body['id']}", "from": {"id": 100},
              "message": {"chat": {"id": 200}, "message_id": 5, "caption": "x"}}
        _bot.handle(app, {"callback_query": cb}, "", api.today())
        assert not docs and app.db.leave(r.body["id"])["status"] == "pending"      # not an admin: refused
        cb["from"] = {"id": 200}
        _bot.handle(app, {"callback_query": cb}, "", api.today())
    finally:
        _tg.call = _tg_call
    assert app.db.leave(r.body["id"])["status"] == "approved"
    assert docs and docs[0][0] == 300 and "អនុម័ត" in docs[0][3] and docs[0][2][:4] == b"%PDF"
    assert any(m == "editMessageCaption" for m, _ in calls)
    assert call(app, 200, "POST", "/api/leave/decide", body={"id": r.body["id"], "approve": True}).status == 409
    r2x = call(app, 300, "POST", "/api/leave", body={**body, "reason": "ធុរៈ"}).body["id"]
    sent.clear()
    assert call(app, 200, "POST", "/api/leave/decide", body={"id": r2x, "approve": False, "note": "ទេ"}).status == 200
    assert sent and sent[0][0] == 300 and "បដិសេធ" in sent[0][1]
    sent.clear()
    assert call(app, 200, "POST", "/api/leave/decide", body={"id": r.body["id"], "approve": False}).status == 409
    tid = app.teachers["ណុប ដេត"]["id"]
    if d.isoweekday() != 7:
        assert app.db.teacher_status_map(d.isoformat(), "am").get(tid) == "E"
    marks = app.db.teacher_day_marks(d.replace(day=1).isoformat(), d.isoformat())
    assert marks[tid][d.day] == "E"
    # cancel only own pending requests
    r2 = call(app, 300, "POST", "/api/leave", body=body).body["id"]
    assert call(app, 100, "POST", "/api/leave/cancel", body={"id": r2}).status == 400
    assert call(app, 300, "POST", "/api/leave/cancel", body={"id": r2}).status == 200


# ---------------------------------------------------------------- Khmer lunar date
# (y, m, d, day, phase, month, animal year, sak, BE year) - taken from the `momentkh` reference implementation
LUNAR_REF = [
    [1995, 1, 1, 14, "រោច", "មិគសិរ", "ច", "ឆស័ក", 2538],
    [1997, 11, 7, 8, "កើត", "កត្ដិក", "ឆ្លូវ", "នព្វស័ក", 2541],
    [2000, 11, 23, 12, "រោច", "កត្ដិក", "រោង", "ទោស័ក", 2544],
    [2005, 2, 23, 15, "កើត", "មាឃ", "វក", "ឆស័ក", 2548],
    [2008, 4, 7, 2, "កើត", "ចេត្រ", "កុរ", "នព្វស័ក", 2551],
    [2011, 2, 13, 10, "កើត", "មាឃ", "ខាល", "ទោស័ក", 2554],
    [2015, 4, 18, 1, "កើត", "ពិសាខ", "មមែ", "សប្តស័ក", 2558],
    [2018, 9, 10, 1, "កើត", "ភទ្របទ", "ច", "សំរឹទ្ធិស័ក", 2562],
    [2021, 7, 16, 7, "កើត", "ទុតិយាសាឍ", "ឆ្លូវ", "ត្រីស័ក", 2565],
    [2025, 6, 10, 15, "កើត", "ជេស្ឋ", "ម្សាញ់", "សប្តស័ក", 2569],
    [2029, 2, 10, 12, "រោច", "មាឃ", "វក", "សំរឹទ្ធិស័ក", 2572],
    [2031, 12, 19, 5, "កើត", "មិគសិរ", "កុរ", "ត្រីស័ក", 2575],
    [2035, 8, 3, 14, "រោច", "អាសាឍ", "ថោះ", "សប្តស័ក", 2579],
    [2039, 7, 16, 11, "រោច", "អាសាឍ", "មមែ", "ឯកស័ក", 2583],
    [2042, 5, 19, 15, "រោច", "ពិសាខ", "ច", "ចត្វាស័ក", 2586],
    [2045, 9, 25, 15, "កើត", "ភទ្របទ", "ឆ្លូវ", "សប្តស័ក", 2589],
    [2025, 4, 13, 1, "រោច", "ចេត្រ", "រោង", "ឆស័ក", 2568],
    [2025, 4, 14, 2, "រោច", "ចេត្រ", "ម្សាញ់", "ឆស័ក", 2568],
    [2026, 4, 13, 11, "រោច", "ចេត្រ", "ម្សាញ់", "សប្តស័ក", 2569],
    [2026, 5, 31, 15, "កើត", "ជេស្ឋ", "មមី", "អដ្ឋស័ក", 2570],
    [2026, 6, 1, 1, "រោច", "ជេស្ឋ", "មមី", "អដ្ឋស័ក", 2570]
]


def test_khmer_lunar_date_and_leave_form(app):
    import _khmercal, _leave_form
    for y, m, d, day, phase, month, animal, sak, be in LUNAR_REF:
        L = _khmercal.lunar(dt.date(y, m, d))
        assert [L["day"], L["phase"], L["month"], L["animal"], L["sak"], L["be"]] == [day, phase, month, animal, sak, be], (y, m, d)
    assert _khmercal.text(dt.date(2026, 12, 23)) == "ថ្ងៃពុធ ១៤កើត ខែមិគសិរ ឆ្នាំមមី អដ្ឋស័ក ព.ស. ២៥៧០"
    # the leave form prints the lunar date of the request next to the signature
    lv = {"id": 1, "date_from": "2026-12-23", "date_to": "2026-12-23", "reason": "ឈឺ", "status": "pending",
          "created_at": "2026-12-23T09:00:00+07:00", "decided_at": None}
    c = _leave_form.content(lv, {"name": "ឈន ណារី", "sex": "ស"})
    assert c["sign_date"] == "ថ្ងៃពុធ ១៤កើត ខែមិគសិរ ឆ្នាំមមី អដ្ឋស័ក ព.ស. ២៥៧០" and "ថ្ងៃទី២៣ ខែធ្នូ" in c["town_date"]
    # director: the request's date while waiting, the approval day once approved, blank when rejected
    assert c["approve_lunar"] == c["sign_date"] and c["approve_date"] == c["town_date"] and not c["approved"]
    no = _leave_form.content({**lv, "status": "rejected", "decided_at": "2026-12-24T08:00:00+07:00"}, {"name": "ឈន ណារី"})
    assert no["approve_lunar"].startswith("ថ្ងៃ.") and "ថ្ងៃទី." in no["approve_date"]
    done = _leave_form.content({**lv, "status": "approved", "decided_at": "2026-12-24T08:00:00+07:00"}, {"name": "ឈន ណារី", "sex": "ស"})
    assert done["approve_lunar"] == "ថ្ងៃព្រហស្បតិ៍ ១៥កើត ខែមិគសិរ ឆ្នាំមមី អដ្ឋស័ក ព.ស. ២៥៧០" and "ថ្ងៃទី២៤ ខែធ្នូ" in done["approve_date"]
    assert _leave_form.to_pdf(c)[:4] == b"%PDF" and _leave_form.to_docx(c)[:2] == b"PK"
    assert _leave_form.to_pdf(done)[:4] == b"%PDF" and _leave_form.to_docx(done)[:2] == b"PK"


# ---------------------------------------------------------------- stamp + director's signature on approved forms
def test_leave_stamp_and_director_signature(app):
    import base64, zipfile
    from PIL import Image, ImageDraw
    from pypdf import PdfReader
    def pic(kind):
        img = Image.new("RGB", (800, 800 if kind == "stamp" else 300), "white")
        dr = ImageDraw.Draw(img)
        if kind == "stamp":
            dr.ellipse([40, 40, 760, 760], outline=(200, 30, 40), width=22)
            dr.ellipse([200, 200, 600, 600], outline=(200, 30, 40), width=14)
        else:
            dr.line([(20, 250), (250, 40), (450, 260), (780, 80)], fill=(20, 20, 120), width=12)
        b = io.BytesIO(); img.save(b, "JPEG")
        return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()
    stamp = lambda uid, **b: call(app, uid, "POST", "/api/admin/stamp", body=b)
    # the director, deputies, secretaries and ADMIN_IDS manage the stamp; other teachers don't
    sec = next(t for t in app.db.all_teachers() if t["role"] == "លេខា")
    app.db.link_teacher(sec["link_code"], 400)
    for role, uid in (("នាយករង", 500), ("នាយិការង", 600)):
        app.db.link_teacher(next(t for t in app.db.all_teachers() if t["role"] == role)["link_code"], uid)
    for uid in (111, 400, 500, 600):
        assert stamp(uid, image=pic("stamp")).body["has"] is True and call(app, uid, "GET", "/api/admin/stamp").body["has"] is True
        assert stamp(uid, image="").body["has"] is False
    for uid in (300,):
        assert stamp(uid, image=pic("stamp")).status == 403 and call(app, uid, "GET", "/api/admin/stamp").status == 403
    assert stamp(200, image="data:image/png;base64,AAAA").status == 400
    assert call(app, 200, "GET", "/api/admin/stamp").body["has"] is False
    assert stamp(200, image=pic("stamp")).body["has"] is True
    got = call(app, 200, "GET", "/api/admin/stamp").body
    png = Image.open(io.BytesIO(base64.b64decode(got["image"].split(",")[1])))
    assert png.mode == "RGBA" and png.getpixel((2, 2))[3] == 0 and max(png.size) <= 600     # transparent paper, red kept
    assert call(app, 200, "POST", "/api/leave/signature", body={"image": pic("sig")}).body["has"] is True   # director's own signature
    d = api.today()
    lid = call(app, 300, "POST", "/api/leave", body={"from": d.isoformat(), "to": d.isoformat(), "reason": "ឈឺ"}).body["id"]
    q = {"kind": "leave", "id": lid}
    pdf_images = lambda: len(PdfReader(io.BytesIO(call(app, 300, "GET", "/api/report/file", {**q, "fmt": "pdf"}).body)).pages[0].images)
    assert pdf_images() == 0                                            # nothing printed before the decision
    assert call(app, 200, "POST", "/api/leave/decide", body={"id": lid, "approve": True}).status == 200
    assert pdf_images() == 1                                            # one picture: the stamp with the signature across it
    docx = call(app, 300, "GET", "/api/report/file", {**q, "fmt": "docx"}).body
    z = zipfile.ZipFile(io.BytesIO(docx))
    assert any(n.startswith("word/media/") for n in z.namelist())
    xml = z.read("word/document.xml").decode()
    assert "ហ៊ីម គង់" not in xml and "<wp:anchor" in xml                 # no name; the stamp floats over the date
    import _leave_form
    seal = _leave_form.seal(base64.b64decode(app.db.meta_get("stamp")), base64.b64decode(app.db.meta_get(f"sig:{app.teachers['ហ៊ីម គង់']['id']}")))
    im = Image.open(io.BytesIO(seal))
    assert im.height == 420 and im.getchannel("A").crop((0, 0, 420, 420)).getbbox()[:2] == (0, 0)   # margins cut: the stamp fills it
    # approved by the secretary: stamp yes, but no signature under the director's title
    import _handlers
    l2 = call(app, 300, "POST", "/api/leave", body={"from": d.isoformat(), "to": d.isoformat(), "reason": "ឈឺ"}).body["id"]
    call(app, 400, "POST", "/api/leave/signature", body={"image": pic("sig")})
    assert call(app, 400, "POST", "/api/leave/decide", body={"id": l2, "approve": True}).status == 200
    ap = _handlers.leave_form(app.db, app.db.leave(l2))["approver"]
    assert ap["stamp"] and ap["sig"] is None
    assert im.width > im.height                                          # the signature runs out to the right of the stamp
    assert stamp(200, image="").body["has"] is False and pdf_images() == 1     # without a stamp the signature alone is printed
    # a deputy signs as deputy
    assert _leave_form.content({"id": 1, "date_from": "2026-12-23", "date_to": "2026-12-23", "reason": "x", "status": "approved",
                                "created_at": "2026-12-23", "decided_at": "2026-12-24T08:00:00+07:00"}, {"name": "a"}, None,
                               {"role": "នាយករង"})["title"] == "នាយករងវិទ្យាល័យ"


# ---------------------------------------------------------------- signature on the leave form
def test_leave_signature(app):
    import base64, zipfile
    from PIL import Image, ImageDraw
    from pypdf import PdfReader
    img = Image.new("RGB", (900, 400), "white")
    ImageDraw.Draw(img).line([(60, 300), (300, 80), (500, 320), (800, 100)], fill=(20, 20, 120), width=14)
    buf = io.BytesIO(); img.save(buf, "JPEG")
    data = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    sig = lambda uid, **b: call(app, uid, "POST", "/api/leave/signature", body=b)
    d = api.today()
    lid = call(app, 300, "POST", "/api/leave", body={"from": d.isoformat(), "to": d.isoformat(),
                                                      "reason": "ទៅជួបអ្នកដែលមានជំងឺធ្ងន់ធ្ងរ ហើយត្រូវការពេលវេលាច្រើនសម្រាប់ដំណើរ"}).body["id"]
    q = {"kind": "leave", "id": lid}
    plain = call(app, 300, "GET", "/api/report/file", {**q, "fmt": "pdf"}).body
    assert call(app, 300, "GET", "/api/leave/signature").body["has"] is False
    assert sig(111, image=data).status == 403                                       # ADMIN_IDS account without a teacher
    assert sig(300, image="data:image/png;base64,AAAA").status == 400               # not a picture
    assert sig(300, image="x" * 2_100_000).status == 400                            # too big
    assert sig(300, image=data).body["has"] is True
    got = call(app, 300, "GET", "/api/leave/signature").body
    assert got["has"] and got["image"].startswith("data:image/png;base64,")
    png = Image.open(io.BytesIO(base64.b64decode(got["image"].split(",")[1])))
    assert png.mode == "RGBA" and max(png.size) <= 700 and png.getpixel((2, 2))[3] == 0     # white paper -> transparent
    pdf = call(app, 300, "GET", "/api/report/file", {**q, "fmt": "pdf"}).body
    assert len(PdfReader(io.BytesIO(pdf)).pages[0].images) == 1 and not PdfReader(io.BytesIO(plain)).pages[0].images
    docx = call(app, 300, "GET", "/api/report/file", {**q, "fmt": "docx"}).body
    assert any(n.startswith("word/media/") for n in zipfile.ZipFile(io.BytesIO(docx)).namelist())
    assert sig(300, image="").body["has"] is False
    assert not PdfReader(io.BytesIO(call(app, 300, "GET", "/api/report/file", {**q, "fmt": "pdf"}).body)).pages[0].images


# ---------------------------------------------------------------- attendance only during the lesson
def test_attendance_only_during_lesson(app, monkeypatch):
    monkeypatch.setattr(api, "ENFORCE_LESSON_TIME", True)
    d = recent_workday()
    day = dt.datetime.combine(d, dt.time(0, 0), tzinfo=api.TZ)
    me = call(app, 300, "GET", "/api/me").body
    wd = d.isoweekday()
    les = app.db.teacher_lessons(app.teachers["ណុប ដេត"]["id"], wd)
    assert les, "teacher 300 teaches on this weekday"
    blk = api.group_lessons(les)[0]
    ps, cls = blk["periods"], blk["class"]
    a, z = api.lesson_window(ps)
    at = lambda t: monkeypatch.setattr(api, "now", lambda: dt.datetime.combine(d, t, tzinfo=api.TZ))
    mark = lambda uid=300: call(app, uid, "POST", "/api/att/students", body={
        "class": cls, "periods": ps, "date": d.isoformat(), "marks": {}, "finish": True})
    get = lambda uid=300: call(app, uid, "GET", "/api/att/students", {
        "class": cls, "periods": ",".join(map(str, ps)), "date": d.isoformat()})
    selfatt = lambda: call(app, 300, "POST", "/api/att/self", body={"periods": ps, "status": "P"})
    # before the lesson / after it: read-only, writes refused (also for the self check-in)
    for t in (dt.time(a.hour - 1, 30), dt.time(min(z.hour + 1, 23), 0)):
        at(t)
        assert get().body["editable"] is False and "ម៉ោងបង្រៀន" in get().body["lock_reason"]
        assert mark().status == 403 and "ម៉ោងបង្រៀន" in mark().body["error"]
        assert selfatt().status == 403
    # 15 minutes of grace after the lesson; a minute later it is closed
    end = dt.datetime.combine(d, z) + dt.timedelta(minutes=15)
    at(end.time())
    assert mark().status == 200 and selfatt().status == 200
    at((end + dt.timedelta(minutes=1)).time())
    assert mark().status == 403 and selfatt().status == 403
    # while the lesson is on: allowed
    at(a)
    assert get().body["editable"] is True and mark().status == 200 and selfatt().status == 200
    at(dt.time(z.hour, z.minute))
    assert mark().status == 200
    # a different day than the timetable's: not allowed (yesterday's lesson, tomorrow's lesson)
    for off in (-1, 1):
        other = d + dt.timedelta(days=off)
        r = call(app, 300, "POST", "/api/att/students", body={
            "class": cls, "periods": ps, "date": other.isoformat(), "marks": {}, "finish": True})
        assert r.status in (400, 403), off
    # another day: not allowed either (past days used to be editable for a week)
    monkeypatch.setattr(api, "now", lambda: dt.datetime.combine(d + dt.timedelta(days=1), a, tzinfo=api.TZ))
    assert mark().status in (400, 403)
    # admins are not bound by the clock
    at(dt.time(23, 0))
    assert mark(200).status == 200
    # the Today list tells the app which lessons are open right now
    at(a)
    assert any(x["in_time"] for x in call(app, 300, "GET", "/api/me").body["my_day"]) or d != api.today()


# ---------------------------------------------------------------- teacher sheets: free hours, codes, month
def test_teacher_sheet_free_hours_and_month(app):
    import _forms
    d = recent_workday(1)
    data = _forms.teacher_form_data(app.db, d)
    tids = {t["name"]: t for t in app.db.all_teachers()}
    has = {r["teacher_id"] for r in app.db.q("SELECT DISTINCT teacher_id FROM schedule WHERE weekday=1 AND teacher_id IS NOT NULL")}
    names = {r["name"] for r in data["rows"]}
    office = {t["name"] for t in app.db.all_teachers() if _forms.job(t) != "បង្រៀន"}
    assert len(office) == 10 and office <= names                                      # office staff: every day
    assert names == {t["name"] for t in app.db.all_teachers() if t["id"] in has} | office   # teachers w/o lesson: not listed
    assert [r["no"] for r in data["rows"]] == list(range(1, len(data["rows"]) + 1))
    row = next(r for r in data["rows"] if r["job"] == "បង្រៀន")
    assert _forms.FREE in [c[0] for c in row["cells"].values()]                         # free hour -> ទំ
    office = [r for r in data["rows"] if r["job"] != "បង្រៀន"]
    assert all(_forms.FREE not in [c[0] for c in r["cells"].values()] for r in office)  # office staff: blank
    assert _forms.code_label("k1", "12D") == "K₁12D" and _forms.code_label("ag4", "8B") == "Ag₄8B"
    code = _forms.teacher_form_data(app.db, d, "code")["rows"]
    assert any("₁" in c[0] or "₂" in c[0] or "₃" in c[0] for r in code for c in r["cells"].values())
    # daily + monthly downloads (both styles)
    for st in ("class", "code"):
        r = call(app, 200, "GET", "/api/report/file", {"kind": "daily", "date": d.isoformat(), "part": "teachers",
                                                         "style": st, "fmt": "pdf"})
        assert r.status == 200 and r.body[:4] == b"%PDF"
    ym = d.strftime("%Y-%m")
    m = call(app, 200, "GET", "/api/report/file", {"kind": "monthly", "ym": ym, "part": "teachers", "fmt": "xlsx"})
    wb = openpyxl.load_workbook(io.BytesIO(m.body))
    assert len(wb.sheetnames) >= 2 and not any(n.startswith("អវត្តមាន") for n in wb.sheetnames)   # no student sheets
    assert call(app, 100, "GET", "/api/report/file", {"kind": "monthly", "ym": ym, "part": "teachers"}).status == 403


# ---------------------------------------------------------------- automatic timetable
def test_auto_timetable(app):
    db = app.db
    post = lambda uid, path, **b: call(app, uid, "POST", "/api/auto/" + path, body=b)
    assert post(300, "init").status == 403 and call(app, 300, "GET", "/api/auto/state").status == 403
    assert post(200, "generate").status == 400                                       # no plan yet
    st = post(200, "init", **{"class": "7A"}).body
    assert st["plan_rows"] > 300 and st["class_hours"] == 43 and st["slots"] == 44
    assert any(p["kind"] == "teacher" for p in st["problems"])                       # one teacher has > 44 hours today
    # edit one row: hours, teacher; bad input; remove
    row = st["rows"][0]
    r = post(200, "row", **{"class": "7A", "code": row["code"], "teacher_id": row["teacher_id"], "hours": row["hours"] + 1})
    assert r.status == 200 and r.body["class_hours"] == 44
    assert post(200, "row", **{"class": "7A", "code": "zz9", "hours": 2}).status == 400   # unknown subject
    assert post(200, "row", **{"class": "7A", "code": row["code"], "hours": 99}).status == 400
    post(200, "row", **{"class": "7A", "code": row["code"], "teacher_id": row["teacher_id"], "hours": row["hours"]})
    # a teacher rule: no lessons on Monday for this teacher
    tid = app.teachers["ណុប ដេត"]["id"]
    assert post(200, "rules", teacher_id=tid, off=[1], max_day=4).status == 200
    assert next(x for x in call(app, 200, "GET", "/api/auto/rules").body["rules"] if x["id"] == tid)["off"] == [1]
    n_missing = st["missing"]
    a = post(200, "allocate")
    assert a.status == 200 and a.body["allocated"] <= n_missing and a.body["missing"] == n_missing - a.body["allocated"]
    # generate (rebuild): nothing is applied yet; the proposal has no clashes and obeys the rules
    g = post(200, "generate", seconds=4).body
    prop = g["proposal"]
    assert prop["mode"] == "rebuild" and prop["placed"] + sum(u["hours"] for u in prop["unplaced"]) == prop["total"]
    assert prop["placed"] > 0.97 * prop["total"]
    stored = db.meta_get("tt_proposal")
    seen = {}
    for c, wd, p, code, t in stored["cells"]:
        assert (c, wd, p) not in seen
        seen[(c, wd, p)] = 1
        if t:
            assert (t, wd, p) not in seen, "teacher in two classes at once"
            seen[(t, wd, p)] = 1
        assert not (wd == 6 and p > 4)                                               # no Saturday afternoon
        assert not (t == tid and wd == 1), "day off respected"
    before = db.q("SELECT COUNT(*) n FROM schedule")[0]["n"]
    pr = call(app, 200, "GET", "/api/auto/proposal", {"class": "7A"}).body
    assert pr["mode"] == "class" and sum(len(v) for v in pr["grid"].values()) >= 40
    # apply: the real timetable becomes the proposal
    ap = post(200, "apply")
    assert ap.status == 200 and ap.body["cells"] == len(stored["cells"])
    assert db.q("SELECT COUNT(*) n FROM schedule")[0]["n"] == len(stored["cells"]) != 0 and db.meta_get("tt_proposal") is None
    assert post(200, "apply").status == 404
    assert db.q1("SELECT COUNT(*) n FROM schedule WHERE teacher_id=? AND weekday=1", (tid,))["n"] == 0
    # fill mode keeps what exists and only adds missing hours
    g2 = post(200, "generate", mode="fill", seconds=3).body["proposal"]
    assert g2["mode"] == "fill" and g2["placed"] <= 5 and g2["total"] <= 20


# ---------------------------------------------------------------- timetable by teacher (admins)
def test_timetable_edit_by_teacher(app):
    db = app.db
    free = next((w, p) for w in range(1, 7) for p in range(1, 9)
                if not db.q1("SELECT 1 FROM schedule WHERE class_name='7A' AND weekday=? AND period=?", (w, p))
                and not db.q1("SELECT 1 FROM schedule WHERE class_name='7B' AND weekday=? AND period=?", (w, p)))
    w, p = free
    tid = app.teachers["ណុប ដេត"]["id"]
    sched = lambda uid, **q: call(app, uid, "GET", "/api/schedule", q)
    assert sched(300, teacher=tid).status == 403 and sched(200, teacher=99999).status == 404
    body = {"teacher_id": tid, "weekday": w, "period": p, "class": "7A", "code": "m"}
    assert call(app, 300, "POST", "/api/data/tcell", body=body).status == 403          # teachers can't
    assert call(app, 200, "POST", "/api/data/tcell", body={**body, "code": ""}).status == 400
    assert call(app, 200, "POST", "/api/data/tcell", body=body).status == 200
    r = sched(200, teacher=tid).body
    assert {"class": "7A", "subject": "គណិតវិទ្យា", "code": "m"} in r["items"][w][p]
    assert db.class_timetable("7A")[w][p]["teacher"] == "ណុប ដេត"
    # the same teacher in another class at the same hour: asks first, `force` overrides
    c = call(app, 200, "POST", "/api/data/tcell", body={**body, "class": "7B"})
    assert c.status == 409 and c.body["conflict"]
    assert call(app, 200, "POST", "/api/data/tcell", body={**body, "class": "7B", "force": True}).status == 200
    # delete a lesson through the class cell endpoint
    assert call(app, 200, "POST", "/api/data/cell", body={"class": "7B", "weekday": w, "period": p, "code": ""}).status == 200
    assert [x["class"] for x in sched(200, teacher=tid).body["items"][w][p]] == ["7A"]
    # taking a slot that belongs to another teacher also asks first
    other = next(t["id"] for t in db.all_teachers() if t["id"] != tid)
    c = call(app, 200, "POST", "/api/data/tcell", body={**body, "teacher_id": other})
    assert c.status == 409 and "ណុប ដេត" in c.body["error"]


# ---------------------------------------------------------------- timetable downloads
def test_timetable_downloads(app):
    from pypdf import PdfReader
    get = lambda uid, fmt, **q: call(app, uid, "GET", "/api/report/file", {"kind": "timetable", "fmt": fmt, **q})
    n = len(app.db.classes())
    wb = openpyxl.load_workbook(io.BytesIO(get(100, "xlsx", scope="classes").body))
    assert len(wb.sheetnames) == n and "7A" in wb.sheetnames
    ws = wb["7A"]
    allrows = [r for r in ws.iter_rows(values_only=True) if r and r[0]]
    rows = [r for r in allrows if "-" in str(r[0]) and len(str(r[0])) <= 5]
    assert len(rows) == 8 and rows[0][0] == "៧-៨" and rows[4][0] == "១-២"        # hours, not period numbers
    assert [r[0] for r in allrows if str(r[0]).startswith(("ព្រឹក", "រសៀល"))] == ["ព្រឹក ៧-១១", "រសៀល ១-៥"]
    assert any("(" in str(c) for r in rows for c in r[1:] if c)                   # (teacher name)
    assert any(c for r in rows for c in r[1:])
    assert get(100, "pdf", scope="class", **{"class": "7A"}).body[:4] == b"%PDF"
    for sc, kw in (("class", {"class": "7A"}), ("classes", {}), ("me", {})):
        d = get(300, "docx", scope=sc, **kw)
        assert d.status == 200 and d.body[:2] == b"PK", sc
    assert get(300, "xlsx", scope="teachers").status == 403                        # admins only
    assert get(999, "xlsx", scope="me").status == 403                               # not a linked teacher
    t = get(200, "pdf", scope="teachers")
    assert t.status == 200 and len(PdfReader(io.BytesIO(t.body)).pages) >= 2
    assert get(200, "docx", scope="teachers").body[:2] == b"PK"
    assert get(300, "pdf", scope="class", **{"class": "ZZ"}).status == 404


# ---------------------------------------------------------------- my scores download
def test_subject_teacher_downloads_own_scores(app):
    me = call(app, 300, "GET", "/api/me").body
    a = me["assignments"][0]
    ex = me["exams"][0]
    sid = app.db.students(a["class"])[0]["id"]
    call(app, 300, "POST", "/api/scores", body={"aid": a["id"], "exam": ex["id"], "scores": {str(sid): 77}})
    q = {"kind": "myscores", "aid": a["id"], "exam": ex["id"]}
    x = call(app, 300, "GET", "/api/report/file", {**q, "fmt": "xlsx"})
    rows = [list(r) for r in openpyxl.load_workbook(io.BytesIO(x.body)).worksheets[0].iter_rows(values_only=True)]
    assert any(r and r[0] == 1 and r[3] == 77 for r in rows)
    pdf = call(app, 300, "GET", "/api/report/file", {**q, "fmt": "pdf"}).body
    assert pdf[:4] == b"%PDF" and b"KhmerOSMuolLight" in pdf and b"KhmerOSSiemreap" in pdf
    assert call(app, 100, "GET", "/api/report/file", {**q, "fmt": "pdf"}).status == 403     # not his


# ---------------------------------------------------------------- data management
def test_data_students_crud(app):
    assert call(app, 300, "GET", "/api/data/students", {"class": "7A"}).status == 403
    n = len(call(app, 200, "GET", "/api/data/students", {"class": "7A"}).body["students"])
    r = call(app, 200, "POST", "/api/data/student", body={"class": "7a", "name": "សុខ  ថ្មី", "sex": "ស"})
    assert r.status == 200
    lst = call(app, 200, "GET", "/api/data/students", {"class": "7A"}).body["students"]
    new = next(s for s in lst if s["id"] == r.body["id"])
    assert len(lst) == n + 1 and new["name"] == "សុខ ថ្មី" and new["no"] == max(s["no"] or 0 for s in lst)
    assert call(app, 200, "POST", "/api/data/student", body={"class": "7A", "name": "សុខ ថ្មី"}).status == 409
    assert call(app, 200, "POST", "/api/data/student", body={"class": "x", "name": "a"}).status == 400
    assert call(app, 200, "POST", "/api/data/student", body={"class": "7A", "name": "a", "sex": "M"}).status == 400
    assert call(app, 200, "POST", "/api/data/student",
                body={"id": new["id"], "class": "13Z", "name": "សុខ ថ្មី", "sex": "ប", "code": "999"}).status == 200
    assert "13Z" in [c["name"] for c in app.db.classes()]                          # new class created
    assert call(app, 200, "POST", "/api/data/student/delete", body={"id": new["id"]}).status == 200
    assert not app.db.student(new["id"])


def test_data_teachers_and_admin_role(app):
    r = call(app, 200, "POST", "/api/data/teacher", body={"name": "គ្រូ ថ្មី", "role": "នាយករង", "sex": "ស"})
    assert r.status == 200
    t = app.db.teacher(r.body["id"])
    assert len(t["link_code"]) == 6
    assert call(app, 200, "POST", "/api/data/teacher", body={"name": "គ្រូ ថ្មី"}).status == 409
    assert call(app, 700, "POST", "/api/link", body={"code": t["link_code"]}).status == 200
    assert call(app, 700, "GET", "/api/me").body["is_admin"]                      # role នាយករង
    lst = call(app, 200, "GET", "/api/data/teachers").body
    assert next(x for x in lst["teachers"] if x["id"] == t["id"])["admin"] and "លេខា" in lst["roles"]
    call(app, 200, "POST", "/api/data/teacher", body={"id": t["id"], "name": "គ្រូ ថ្មី", "role": "", "homeroom": "8A"})
    assert not call(app, 700, "GET", "/api/me").body["is_admin"]
    assert call(app, 200, "POST", "/api/data/teacher", body={"id": t["id"], "name": "x", "homeroom": "bad"}).status == 400
    assert call(app, 200, "POST", "/api/data/teacher/delete", body={"id": t["id"]}).status == 200
    assert not app.db.teacher(t["id"])
    assert call(app, 200, "POST", "/api/data/teacher/delete",
                body={"id": app.teachers["ហ៊ីម គង់"]["id"]}).status == 400                  # self


def test_data_timetable_cell_subjects_periods(app):
    tid = app.teachers["សាម សេង"]["id"]
    r = call(app, 200, "POST", "/api/data/cell", body={"class": "7A", "weekday": 6, "period": 4,
                                                       "code": "m", "teacher_id": tid})
    assert r.status == 200
    les = app.db.lesson("7A", 6, 4)
    assert les["subject"] == "គណិតវិទ្យា" and les["teacher_id"] == tid
    assert app.db.q1("SELECT 1 FROM assignments WHERE teacher_id=? AND class_name='7A' AND subject='គណិតវិទ្យា'", (tid,))
    assert call(app, 200, "POST", "/api/data/cell", body={"class": "7A", "weekday": 6, "period": 4,
                                                          "code": "zz", "teacher_id": tid}).status == 400
    call(app, 200, "POST", "/api/data/cell", body={"class": "7A", "weekday": 6, "period": 4, "code": ""})
    assert app.db.lesson("7A", 6, 4) is None
    # subjects: rename -> timetable follows, new subject with parts
    assert call(app, 200, "POST", "/api/data/subject", body={"code": "ed", "name": "អប់រំកាយ និងកីឡា",
                                                             "ord": 16}).status == 200
    assert app.db.q1("SELECT 1 FROM schedule WHERE subject='អប់រំកាយ និងកីឡា'")
    assert "អប់រំកាយ និងកីឡា" in api.ie.SCORE_SUBJECTS
    assert call(app, 200, "POST", "/api/data/subject", body={"code": "art", "name": "សិល្បៈ",
                                                             "parts": ["គំនូរ", "តន្ត្រី"], "ord": 99}).status == 200
    subs = call(app, 200, "GET", "/api/data/subjects").body["subjects"]
    assert next(x for x in subs if x["code"] == "art")["parts"] == ["គំនូរ", "តន្ត្រី"]
    assert api.ie.score_parts("សិល្បៈ") == ["គំនូរ", "តន្ត្រី"]
    assert call(app, 200, "POST", "/api/data/subject/delete", body={"code": "m"}).status == 409       # in use
    assert call(app, 200, "POST", "/api/data/subject/delete", body={"code": "art"}).status == 200
    assert call(app, 200, "POST", "/api/data/subject", body={"code": "Math 1", "name": "x"}).status == 400
    # period times
    r = call(app, 200, "POST", "/api/data/periods", body={"times": {"1": "7:15-8:00"}})
    assert r.status == 200 and api.PERIOD_TIME[1] == "7:15-8:00"
    assert call(app, 200, "GET", "/api/me").body["period_time"][1] == "7:15-8:00"
    assert call(app, 200, "POST", "/api/data/periods", body={"times": {"1": "seven"}}).status == 400
    assert call(app, 300, "POST", "/api/data/periods", body={"times": {"1": "7:00-8:00"}}).status == 403
    call(app, 200, "POST", "/api/data/periods", body={"times": {"1": "7:00-8:00"}})


def test_data_import_excel(app):
    import base64, conftest
    data = lambda name: base64.b64encode(open(os.path.join(conftest.ROOT, "data", name), "rb").read()).decode()
    # students: same file again -> all skipped (already there)
    r = call(app, 200, "POST", "/api/data/import", body={"kind": "students", "file": data("students.xlsx")})
    assert r.status == 200 and "បន្ថែមសិស្ស 0" in r.body["message"]
    # simple template: ថ្នាក់ / ល.រ / ឈ្មោះ / ភេទ
    wb = openpyxl.Workbook()
    wb.active.append(["ថ្នាក់", "ល.រ", "ឈ្មោះ", "ភេទ"])
    wb.active.append(["7A", 40, "សិស្ស នាំចូល", "ស"])
    buf = io.BytesIO(); wb.save(buf)
    r = call(app, 200, "POST", "/api/data/import", body={"kind": "students", "file": base64.b64encode(buf.getvalue()).decode()})
    assert r.status == 200 and "បន្ថែមសិស្ស 1" in r.body["message"]
    # teachers: links, timetable and cells edited in the app survive a re-import
    tid = app.teachers["សាម សេង"]["id"]
    call(app, 200, "POST", "/api/data/cell", body={"class": "7A", "weekday": 6, "period": 4, "code": "m", "teacher_id": tid})
    r = call(app, 200, "POST", "/api/data/import", body={"kind": "teachers", "file": data("teachers.xlsx")})
    assert app.db.lesson("7A", 6, 4)["teacher_id"] == tid
    assert r.status == 200 and "41" in r.body["message"]
    assert app.db.teacher_by_tg(300)["name"] == "ណុប ដេត"
    assert app.db.q1("SELECT COUNT(*) n FROM schedule WHERE teacher_id IS NULL")["n"] == 14
    r = call(app, 200, "POST", "/api/data/import", body={"kind": "schedule", "file": data("schedule.xlsx")})
    assert r.status == 200
    assert call(app, 200, "POST", "/api/data/import", body={"kind": "schedule", "file": "bm90IGV4Y2Vs"}).status == 400
    assert call(app, 300, "POST", "/api/data/import", body={"kind": "schedule", "file": data("schedule.xlsx")}).status == 403


# ---------------------------------------------------------------- data downloads (import layouts)
def test_data_export_round_trip(app):
    import base64
    db = app.db
    get = lambda uid, what, **k: call(app, uid, "GET", "/api/report/file", {"kind": "export", "what": what, "fmt": "xlsx", **k})
    imp = lambda what, data: call(app, 200, "POST", "/api/data/import", body={
        "kind": what, "filename": what + ".xlsx", "file": base64.b64encode(data).decode()})
    for what in ("students", "teachers", "schedule"):
        assert get(300, what).status == 403 and get(200, what).body[:2] == b"PK"
    assert get(200, "secrets").status == 400 and get(200, "students", fmt="pdf").status == 400
    # give two lessons to teachers who don't own the code: one through the app, one as the generator does
    tid = app.teachers["ណុប ដេត"]["id"]
    db.set_cell("7A", 1, 1, "h", tid)                                 # bare subject code, teacher has no H code
    other = db.q1("SELECT * FROM schedule WHERE code='m2' AND class_name='11B' LIMIT 1")
    db.set_cell("11B", other["weekday"], other["period"], "m2", tid)  # m2 belongs to somebody else; this teacher owns m1
    snap = lambda: {
        "schedule": {(r["class_name"], r["weekday"], r["period"]): (r["teacher_id"], r["subject"]) for r in db.q("SELECT * FROM schedule")},
        "codes": {r["code"]: r["teacher_id"] for r in db.q("SELECT * FROM teacher_codes")},
        "teachers": {t["name"]: (t["role"], t["homeroom"], t["tg_id"], t["link_code"]) for t in db.all_teachers()},
        "assign": {(r["teacher_id"], r["subject"], r["class_name"]) for r in db.q("SELECT * FROM assignments")},
        "students": sorted((r["class_name"], r["no"] or 0, r["name"], r["sex"] or "", r["code"] or "", r["dob"] or "")
                           for r in db.q("SELECT * FROM students"))}
    before = snap()
    files = {w: get(200, w).body for w in ("students", "teachers", "schedule")}
    assert imp("teachers", files["teachers"]).status == 200
    assert imp("schedule", files["schedule"]).status == 200
    db.q("DELETE FROM students RETURNING id")
    assert imp("students", files["students"]).status == 200
    after = snap()
    for k in before:
        assert after[k] == before[k], k
    # importing the student list again adds nobody
    assert "បានបន្ថែមសិស្ស 0 នាក់" in imp("students", files["students"]).body["message"]


# ---------------------------------------------------------------- bot: combine PDF
def test_bot_combine_pdf(app, monkeypatch):
    import _bot, _tg, _pdf
    from PIL import Image
    from pypdf import PdfReader
    tg = FakeTG(monkeypatch)
    pdf2 = _pdf.build_pdf("t", [{"title": "ក", "header": ["a"], "rows": [[1]] * 80, "widths": [10]}])
    img = io.BytesIO(); Image.new("RGB", (300, 400), "red").save(img, "JPEG")
    files = {"f1": pdf2, "f2": img.getvalue()}
    monkeypatch.setattr(_tg, "download", lambda token, fid: files[fid])
    out = []
    monkeypatch.setattr(_tg, "send_document", lambda token, chat, name, data, caption=None: out.append((chat, name, data, caption)))
    msg = lambda **k: {"message": {"chat": {"id": 300, "type": "private"}, "from": {"id": 300}, **k}}
    _bot.handle(app, msg(document={"file_id": "f1", "file_name": "a.pdf", "mime_type": "application/pdf"}), "", api.today())
    assert "សរុប 1" in tg.last()["text"]
    _bot.handle(app, msg(photo=[{"file_id": "small"}, {"file_id": "f2"}]), "", api.today())
    assert tg.last()["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "pdf:go"
    _bot.handle(app, msg(document={"file_id": "x", "file_name": "a.docx", "mime_type": "application/msword"}), "", api.today())
    assert "PDF ឬរូបភាព" in tg.last()["text"]
    n_pages = len(PdfReader(io.BytesIO(pdf2)).pages)
    _bot.handle(app, {"callback_query": {"id": "1", "data": "pdf:go", "from": {"id": 300},
                                         "message": {"chat": {"id": 300}, "message_id": 1}}}, "", api.today())
    chat, name, data, caption = out[-1]
    assert chat == 300 and name.endswith(".pdf") and len(PdfReader(io.BytesIO(data)).pages) == n_pages + 1
    assert app.db.pdf_list(300) == []
    _bot.handle(app, msg(text="/combine"), "", api.today())
    assert "មិនទាន់មានឯកសារ" in tg.last()["text"]
    # strangers (parents) can't use it
    stranger = {"message": {"chat": {"id": 5, "type": "private"}, "from": {"id": 5},
                            "document": {"file_id": "f1", "file_name": "a.pdf", "mime_type": "application/pdf"}}}
    _bot.handle(app, stranger, "", api.today())
    assert "សម្រាប់គ្រូ" in tg.last()["text"] and app.db.pdf_list(5) == []
    # limits: 100 files, 200 MB in total, 20 MB per file; big results are split below 50 MB
    big = lambda i, mb: {"file_id": f"b{i}", "file_name": f"d{i}.pdf", "mime_type": "application/pdf",
                         "file_size": mb << 20}
    _bot.handle(app, msg(document=big(0, 21)), "", api.today())
    assert "20MB" in tg.last()["text"] and app.db.pdf_list(300) == []
    for i in range(10):
        _bot.handle(app, msg(document=big(i, 20)), "", api.today())
    assert len(app.db.pdf_list(300)) == 10
    _bot.handle(app, msg(document=big(11, 1)), "", api.today())
    assert "200MB" in tg.last()["text"] and len(app.db.pdf_list(300)) == 10
    assert [len(p) for p in _bot.split_parts(app.db.pdf_list(300))] == [2] * 5
    app.db.pdf_clear(300)
    for i in range(100):
        app.db.pdf_add(300, f"s{i}", f"s{i}.pdf", "pdf", 1000)
    _bot.handle(app, msg(document=big(101, 1)), "", api.today())
    assert "100" in tg.last()["text"] and len(app.db.pdf_list(300)) == 100
    app.db.pdf_clear(300)


def test_bot_split_and_edit_pdf(app, monkeypatch):
    import _bot, _tg, _pdf
    from pypdf import PdfReader
    tg = FakeTG(monkeypatch)
    big = _pdf.build_pdf("t", [{"title": "ក", "header": ["a"], "rows": [[i] for i in range(300)], "widths": [10]}])
    n = len(PdfReader(io.BytesIO(big)).pages)
    assert n >= 8
    store, sent = {"f1": big}, []

    def send_document(token, chat, name, data, caption=None, reply_markup=None):
        fid = f"out{len(store)}"
        store[fid] = data
        sent.append((name, data, caption, reply_markup))
        return {"document": {"file_id": fid}}
    monkeypatch.setattr(_tg, "download", lambda token, fid: store[fid])
    monkeypatch.setattr(_tg, "send_document", send_document)
    msg = lambda **k: {"message": {"chat": {"id": 300, "type": "private"}, "from": {"id": 300}, **k}}
    cb = lambda data, uid=300: {"callback_query": {"id": "1", "data": data, "from": {"id": uid},
                                                     "message": {"chat": {"id": uid}, "message_id": 1}}}
    h = lambda u: _bot.handle(app, u, "", api.today())
    pages = lambda i: len(PdfReader(io.BytesIO(sent[i][1])).pages)
    # menu + mode; strangers are refused
    h(msg(text="/pdf"))
    assert [b["callback_data"] for r in tg.last()["reply_markup"]["inline_keyboard"] for b in r] == \
        ["pdf:mode:combine", "pdf:mode:split", "pdf:mode:edit", "pdf:mode:compress"]
    h({"message": {"chat": {"id": 5, "type": "private"}, "from": {"id": 5}, "text": "/split"}})
    assert "សម្រាប់គ្រូ" in tg.last()["text"] and app.db.pdf_tool(5) is None
    h(cb("pdf:mode:split"))
    assert app.db.pdf_tool(300)["mode"] == "split"
    h(msg(photo=[{"file_id": "p"}]))                                      # a photo is no PDF
    assert "PDF" in tg.last()["text"] and app.db.pdf_list(300) == []
    h(msg(document={"file_id": "f1", "file_name": "doc.pdf", "mime_type": "application/pdf", "file_size": len(big)}))
    assert f"{n} ទំព័រ" in tg.last()["text"] and "doc.pdf" in tg.last()["text"]
    assert app.db.pdf_list(300) == []                                      # not queued for combine
    # split: two ranges -> two files; bad range keeps waiting; one page per file; chunks
    h(cb("pdf:t:extract"))
    assert app.db.pdf_tool(300)["awaiting"] == "extract" and "1-3" in tg.last()["text"]
    h(msg(text="1-99"))
    assert "ក្រៅចន្លោះ" in tg.last()["text"] and app.db.pdf_tool(300)["awaiting"] == "extract"
    h(msg(text="1-3;5,៧"))
    assert [pages(0), pages(1)] == [3, 2] and sent[0][0] == "doc_p1-3.pdf" and sent[1][0] == "doc_p5_7.pdf"
    assert app.db.pdf_tool(300)["awaiting"] is None and app.db.pdf_tool(300)["file_id"] == "f1"
    sent.clear(); h(cb("pdf:t:each")); assert len(sent) == n
    sent.clear(); h(cb("pdf:t:chunk")); h(msg(text="3"))
    assert [pages(i) for i in range(len(sent))] == [3] * (n // 3) + ([n % 3] if n % 3 else [])
    # edit: results chain (the edited file becomes the working file)
    sent.clear(); h(cb("pdf:t:delete")); h(msg(text="1-2"))
    assert pages(0) == n - 2 and sent[0][3] is not None and app.db.pdf_tool(300)["pages"] == n - 2
    h(cb("pdf:t:reverse")); assert pages(1) == n - 2
    h(cb("pdf:t:order")); h(msg(text="3,1"))
    assert pages(2) == 2 and app.db.pdf_tool(300)["pages"] == 2
    h(cb("pdf:t:rotate")); h(cb("pdf:rot:90"))
    assert PdfReader(io.BytesIO(sent[3][1])).pages[0].rotation == 90
    h(cb("pdf:t:rotate")); h(msg(text="180 2"))
    r = PdfReader(io.BytesIO(sent[4][1])); assert r.pages[1].rotation == 270 and r.pages[0].rotation == 90      # turns add up: 90 + 180
    h(cb("pdf:t:rotate")); h(msg(text="45"))
    assert "90, 180" in tg.last()["text"]
    h(cb("pdf:t:number")); assert pages(5) == 2
    h(cb("pdf:t:wm")); h(msg(text="សម្ងាត់")); assert pages(6) == 2 and "ទឹកសញ្ញា" in sent[6][2]
    h(cb("pdf:t:compress")); assert sent[7][1][:4] == b"%PDF"
    h(cb("pdf:t:done"))
    assert app.db.pdf_tool(300) is None
    # compress: its own mode, three levels, the original stays for another try
    from PIL import Image
    import random
    random.seed(1)
    im = Image.effect_noise((1800, 1800), 60).convert("RGB")
    jb = io.BytesIO(); im.save(jb, "PNG")
    from pypdf import PdfWriter
    pw = PdfWriter(); buf = io.BytesIO(); im.save(buf, "PDF", resolution=100)
    store["img"] = buf.getvalue()
    h(msg(text="/compress"))
    assert app.db.pdf_tool(300)["mode"] == "compress"
    h(msg(document={"file_id": "img", "file_name": "scan.pdf", "mime_type": "application/pdf"}))
    kb = tg.last()["reply_markup"]["inline_keyboard"]
    assert [b["callback_data"] for r in kb for b in r][:3] == ["pdf:c:light", "pdf:c:mid", "pdf:c:strong"]
    sent.clear()
    for lv in ("light", "mid", "strong"):
        h(cb(f"pdf:c:{lv}"))
    sizes = [len(x[1]) for x in sent]
    assert sizes[2] < sizes[1] <= sizes[0] <= len(store["img"]) and "%" in sent[2][2]
    assert app.db.pdf_tool(300)["file_id"] == "img"                   # not chained: the original stays
    sent.clear(); h(cb("pdf:c:xstrong")); h(cb("pdf:c:ultra"))
    assert len(sent[1][1]) < len(sent[0][1]) < sizes[2]               # each level is smaller than the last
    sent.clear(); h(cb("pdf:c:t1")); assert "🎯" in sent[0][2] and len(sent[0][1]) < len(store["img"])   # quick 1 MB target
    # a size target: the gentlest level that fits; an impossible one says so
    sent.clear()
    h(cb("pdf:t:target")); assert "MB" in tg.last()["text"] and app.db.pdf_tool(300)["awaiting"] == "target"
    h(msg(text="abc")); assert "ទំហំគោលដៅ" in tg.last()["text"]
    h(msg(text=f"{(sizes[0] + sizes[1]) / 2 / 1048576:.2f}"))
    assert len(sent[0][1]) <= (sizes[0] + sizes[1]) / 2 + 20000 and "🎯" in sent[0][2]
    h(cb("pdf:t:target")); h(msg(text="0.001"))
    assert "មិនទាន់ដល់" in sent[1][2] and len(sent[1][1]) <= sizes[2]
    h(cb("pdf:t:target")); h(msg(text="50%")); assert len(sent) == 3
    h(cb("pdf:t:target")); h(msg(text="999"))
    assert "តូចជាងគោលដៅ" in tg.last()["text"] and len(sent) == 3
    h(cb("pdf:t:done"))
    # back to normal: PDFs are collected for combine again, free text searches students
    h(msg(document={"file_id": "f1", "file_name": "a.pdf", "mime_type": "application/pdf"}))
    assert len(app.db.pdf_list(300)) == 1 and "សរុប" in tg.last()["text"]


def test_teacher_form_and_monthly(app):
    import _forms, _reports
    d = api.today()
    staff = _forms.staff_order(app.db.all_teachers())
    assert [t["name"] for t in staff[:3]] == ["ហ៊ីម គង់", "ហេង ស៊ីថាត", "ប្រាក់ សុភាព"]     # official order
    assert staff[0]["sex"] == "ប" and staff[2]["sex"] == "ស"
    assert next(t for t in staff if t["name"] == "ថាត មករា")["role"] == "បណ្ណាល័យ"     # job from the sheet
    assert {"ម៉ាត់ ហាសាណាស់", "ឡា សុខលី", "កូប ហ្សុតតាលី"} <= {t["name"] for t in staff}
    tid = app.teachers["ណុប ដេត"]["id"]
    mine = app.db.teacher_lessons(tid, d.isoweekday())
    if mine:
        app.db.set_self_att(d.isoformat(), [mine[0]["period"]], tid, mine[0]["class_name"], "L")
    other = app.teachers["សាម សេង"]["id"]
    lid = app.db.add_leave(other, d.isoformat(), d.isoformat(), "ឈឺ")
    app.db.decide_leave(lid, True, 1, None)
    data = _forms.teacher_form_data(app.db, d)
    row = next(r for r in data["rows"] if r["name"] == "ណុប ដេត")
    assert row["sex"] == "ប្រុស" and row["job"] == "បង្រៀន"
    if mine:
        assert row["cells"][mine[0]["period"]] == ("យឺត", False) and row["late"] == 1
    lv = next(r for r in data["rows"] if r["name"] == "សាម សេង")
    assert lv["letter"] == "មាន" and lv["other"] == "ឈឺ" and data["excused"] >= 1
    # Excel form 2: 3-row header with merged cells, vertical letter column
    rep = {"sections": [_forms.teacher_section(app.db, d)]}
    wb = openpyxl.load_workbook(io.BytesIO(_reports.to_xlsx(rep)))
    ws = wb.worksheets[0]
    vals = [c.value for c in ws[10]]
    assert vals[4:12] == ["7->8", "8->9", "9->10", "10->11", "1->2", "2->3", "3->4", "4->5"]
    assert ws["O8"].value == "លិខិតបញ្ជាក់" and ws["O8"].alignment.text_rotation == 90
    assert any(r[0].value == 1 and r[1].value == "ហ៊ីម គង់" for r in ws.iter_rows(min_row=11, max_row=11))
    # monthly: a form 1 per class + a form 2 per school day so far
    m = _reports.monthly(app.db, d.strftime("%Y-%m"), today=d)
    school_days = sum(1 for i in range(1, d.day + 1) if d.replace(day=i).isoweekday() != 7)
    forms = [x for x in m["sections"] if x.get("draw_pdf")]
    assert len(forms) == len(app.db.classes()) + school_days
    pdf = _reports.to_pdf({**m, "sections": m["sections"][:1] + forms[-1:]})
    assert pdf[:4] == b"%PDF"
