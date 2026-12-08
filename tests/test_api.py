import datetime as dt, io, time
import openpyxl, pytest
import _handlers as api
from conftest import reset_db

TOKEN = "123456:TEST"


@pytest.fixture
def app(tmp_path):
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


def test_student_attendance(app):
    d = recent_workday(2).isoformat()          # a Tuesday: both sessions have lessons
    r = call(app, 100, "GET", "/api/att/students", {"class": "7A", "date": d, "session": "am"})
    assert r.status == 200 and len(r.body["students"]) == 31 and r.body["editable"]
    ids = [s["id"] for s in r.body["students"]]
    post = lambda **k: call(app, 100, "POST", "/api/att/students",
                            body={"class": "7A", "date": d, "session": "am", **k})
    assert post(marks={str(ids[0]): "A", str(ids[1]): "L"}).status == 200
    assert post(marks={str(ids[0]): "Z"}).status == 400                 # bad status
    other = app.db.students("7B")[0]["id"]
    assert post(marks={str(other): "A"}).status == 400                  # student of another class
    res = post(marks={}, finish=True)
    assert res.body["summary"] == {"P": 29, "A": 1, "L": 1, "E": 0}
    again = call(app, 100, "GET", "/api/att/students", {"class": "7A", "date": d, "session": "am"})
    assert again.body["taken"] and again.body["students"][0]["status"] == "A"
    # sessions are independent
    pm = call(app, 100, "GET", "/api/att/students", {"class": "7A", "date": d, "session": "pm"})
    assert not pm.body["taken"] and all(s["status"] is None for s in pm.body["students"])
    # permissions / limits
    assert call(app, 100, "GET", "/api/att/students", {"class": "12A", "date": d, "session": "am"}).status == 403
    fut = (api.today() + dt.timedelta(days=1)).isoformat()
    assert post(date=fut, marks={}).status == 400
    old = (recent_workday(2) - dt.timedelta(days=14)).isoformat()
    assert post(date=old, marks={}).status == 403                       # teacher edit window
    admin = call(app, 200, "POST", "/api/att/students",
                 body={"class": "7A", "date": old, "session": "am", "marks": {str(ids[2]): "E"}})
    assert admin.status == 200                                          # admin may backfill


def test_saturday_afternoon_has_no_lessons(app):
    sat = recent_workday(6).isoformat()
    r = call(app, 200, "GET", "/api/att/students", {"class": "7A", "date": sat, "session": "pm"})
    assert r.body["has_lessons"] is False and r.body["editable"] is False
    r = call(app, 200, "POST", "/api/att/students",
             body={"class": "7A", "date": sat, "session": "pm", "marks": {}})
    assert r.status == 400
    am = call(app, 200, "GET", "/api/att/students", {"class": "7A", "date": sat, "session": "am"})
    assert am.body["has_lessons"] is True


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
    assert len(allr["teachers"]) == 41
    sat_pm = recent_workday(6).isoformat()
    r = call(app, 200, "GET", "/api/att/teachers", {"date": sat_pm, "session": "pm"}).body
    assert r["teachers"] == [] and not r["has_lessons"]


def test_scores(app):
    me = call(app, 300, "GET", "/api/me").body
    a = next(x for x in me["assignments"] if x["class"] == "12C")
    ex = me["exams"][0]
    g = call(app, 300, "GET", "/api/scores", {"aid": a["id"], "exam": ex["id"]})
    assert g.status == 200 and len(g.body["students"]) == 42
    s0, s1 = g.body["students"][0]["id"], g.body["students"][1]["id"]
    body = lambda sc: {"aid": a["id"], "exam": ex["id"], "scores": sc}
    assert call(app, 300, "POST", "/api/scores", body=body({str(s0): 87.5, str(s1): ""})).body["saved"] == 1
    assert call(app, 300, "POST", "/api/scores", body=body({str(s0): 101})).status == 400
    assert call(app, 300, "POST", "/api/scores", body=body({str(s0): "abc"})).status == 400
    other_class = app.db.students("7A")[0]["id"]
    assert call(app, 300, "POST", "/api/scores", body=body({str(other_class): 5})).status == 400
    assert call(app, 100, "GET", "/api/scores", {"aid": a["id"], "exam": ex["id"]}).status == 403
    assert call(app, 300, "GET", "/api/scores", {"aid": a["id"], "exam": ex["id"]}).body["students"][0]["score"] == 87.5


def test_schedule_reports_export_admin(app):
    s = call(app, 100, "GET", "/api/schedule", {"class": "7A"}).body
    assert len(s["grid"]) == 6 and set(s["grid"][1]) <= set(range(1, 9)) and len(s["grid"][6]) <= 4
    me = call(app, 100, "GET", "/api/schedule", {"me": "1"}).body
    assert me["mode"] == "teacher" and me["grid"]
    assert call(app, 100, "GET", "/api/schedule", {"class": "ZZ"}).status == 404
    assert call(app, 100, "GET", "/api/report/class", {"class": "7A"}).status == 200
    assert call(app, 100, "GET", "/api/report/overview").status == 403
    ov = call(app, 200, "GET", "/api/report/overview").body
    assert set(ov["sessions"]) == {"am", "pm"}
    ex = call(app, 200, "GET", "/api/export")
    wb = openpyxl.load_workbook(io.BytesIO(ex.body))
    assert "ពិន្ទុ" in wb.sheetnames and ex.filename.endswith(".xlsx")
    assert call(app, 100, "GET", "/api/export").status == 403
    adm = call(app, 200, "GET", "/api/admin").body
    assert len(adm["teachers"]) == 41 and len(adm["issues"]["unresolved"]) == 14
    assert any(x["code"] == "k7" and x["class_name"] == "7C" for x in adm["issues"]["unscheduled"])
    assert call(app, 200, "POST", "/api/admin/exam", body={"name": "ប្រចាំខែ ៥", "max": 50}).status == 200
    assert call(app, 200, "POST", "/api/admin/exam", body={"name": "", "max": 50}).status == 400
