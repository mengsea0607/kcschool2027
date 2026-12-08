"""PostgreSQL storage for the school Mini App (Vercel Postgres / Neon, driver: pg8000).

Model: every class studies a morning session (periods 1-4, 7-11) and an afternoon
session (periods 5-8, 1-5pm) according to the timetable; Saturday has periods 1-4
only. Attendance is recorded per class x date x session.
"""
import datetime as dt
import os
import secrets
import ssl
import threading
import time
from contextlib import contextmanager
from urllib.parse import parse_qs, unquote, urlparse

import pg8000.dbapi

import _excel as ie

STATUSES = ["P", "A", "L", "E"]          # present, absent, late, excused
ICON = {"P": "✅", "A": "❌", "L": "🕒", "E": "📝"}
LABEL = {"P": "មកដល់", "A": "អវត្តមាន", "L": "មកយឺត", "E": "សុំច្បាប់"}
SESSIONS = {"am": "🌅 ព្រឹក ៧-១១", "pm": "🌇 រសៀល ១-៥"}
PERIODS = {"am": (1, 2, 3, 4), "pm": (5, 6, 7, 8)}
SESSION_OF_PERIOD = {p: s for s, ps in PERIODS.items() for p in ps}
WEEKDAYS = {1: "ចន្ទ", 2: "អង្គារ", 3: "ពុធ", 4: "ព្រហស្បតិ៍", 5: "សុក្រ", 6: "សៅរ៍"}

PERIOD_TIME = {1: "7:00-8:00", 2: "8:00-9:00", 3: "9:00-10:00", 4: "10:00-11:00",
               5: "13:00-14:00", 6: "14:00-15:00", 7: "15:00-16:00", 8: "16:00-17:00"}
MONTHS = ["", "មករា", "កុម្ភៈ", "មីនា", "មេសា", "ឧសភា", "មិថុនា", "កក្កដា", "សីហា", "កញ្ញា",
          "តុលា", "វិច្ឆិកា", "ធ្នូ"]
# score periods: 12 monthly exams + 2 semesters, in this order
EXAMS = [(f"ខែ{m}", 100, i) for i, m in enumerate(MONTHS[1:], 1)] + [
    ("ឆមាសទី១", 100, 13), ("ឆមាសទី២", 100, 14)]
DATA_VERSION = "2"


def session_of(period):
    return SESSION_OF_PERIOD.get(period)


def periods_time(periods):
    """[1, 2] -> '7:00-9:00'"""
    ps = sorted(periods)
    return PERIOD_TIME[ps[0]].split("-")[0] + "-" + PERIOD_TIME[ps[-1]].split("-")[1]


SCHEMA = """
CREATE TABLE IF NOT EXISTS teachers(
  id SERIAL PRIMARY KEY, name TEXT UNIQUE NOT NULL, role TEXT DEFAULT '',
  homeroom TEXT, tg_id BIGINT UNIQUE, link_code TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS teacher_codes(
  code TEXT PRIMARY KEY, teacher_id INTEGER NOT NULL REFERENCES teachers(id));
CREATE TABLE IF NOT EXISTS classes(
  name TEXT PRIMARY KEY, grade INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS assignments(
  id SERIAL PRIMARY KEY, teacher_id INTEGER NOT NULL REFERENCES teachers(id),
  code TEXT, subject TEXT NOT NULL, class_name TEXT NOT NULL, hours TEXT);
CREATE TABLE IF NOT EXISTS schedule(
  class_name TEXT NOT NULL, weekday INTEGER NOT NULL, period INTEGER NOT NULL,
  code TEXT NOT NULL, teacher_id INTEGER, subject TEXT,
  PRIMARY KEY(class_name, weekday, period));
CREATE TABLE IF NOT EXISTS students(
  id SERIAL PRIMARY KEY, class_name TEXT NOT NULL, no INTEGER, name TEXT NOT NULL,
  sex TEXT, code TEXT, dob TEXT, UNIQUE(class_name, name));
CREATE TABLE IF NOT EXISTS lesson_att(
  date TEXT NOT NULL, period INTEGER NOT NULL, class_name TEXT NOT NULL,
  student_id INTEGER NOT NULL, status TEXT NOT NULL, subject TEXT, teacher_id INTEGER,
  marked_by BIGINT, updated_at TEXT, PRIMARY KEY(date, period, student_id));
CREATE INDEX IF NOT EXISTS lesson_att_class ON lesson_att(class_name, date);
CREATE INDEX IF NOT EXISTS lesson_att_student ON lesson_att(student_id, date);
CREATE TABLE IF NOT EXISTS lessons_taken(
  date TEXT NOT NULL, period INTEGER NOT NULL, class_name TEXT NOT NULL,
  subject TEXT, teacher_id INTEGER, taken_by BIGINT, taken_at TEXT,
  PRIMARY KEY(date, period, class_name));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS teacher_lesson_att(
  date TEXT NOT NULL, period INTEGER NOT NULL, teacher_id INTEGER NOT NULL, class_name TEXT,
  status TEXT NOT NULL, updated_at TEXT, PRIMARY KEY(date, period, teacher_id));
CREATE TABLE IF NOT EXISTS teacher_att(
  date TEXT NOT NULL, session TEXT NOT NULL, teacher_id INTEGER NOT NULL,
  status TEXT NOT NULL, marked_by BIGINT, updated_at TEXT,
  PRIMARY KEY(date, session, teacher_id));
CREATE TABLE IF NOT EXISTS teacher_sessions(
  date TEXT NOT NULL, session TEXT NOT NULL, taken_by BIGINT, taken_at TEXT,
  PRIMARY KEY(date, session));
CREATE TABLE IF NOT EXISTS exams(
  id SERIAL PRIMARY KEY, name TEXT UNIQUE NOT NULL, max_score DOUBLE PRECISION NOT NULL DEFAULT 100);
CREATE TABLE IF NOT EXISTS scores(
  student_id INTEGER NOT NULL, subject TEXT NOT NULL, exam_id INTEGER NOT NULL,
  score DOUBLE PRECISION NOT NULL, entered_by BIGINT, updated_at TEXT,
  PRIMARY KEY(student_id, subject, exam_id));
ALTER TABLE exams ADD COLUMN IF NOT EXISTS ord INTEGER DEFAULT 100;
"""


def now_iso():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=7))).isoformat(timespec="seconds")


def database_url():
    """Vercel → Storage → Neon (Postgres) sets these automatically; the direct URL is preferred."""
    for k in ("DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING", "DATABASE_URL", "POSTGRES_URL"):
        if os.getenv(k, "").strip():
            return os.environ[k].strip()
    return ""


def _connect(url):
    u = urlparse(url)
    q = parse_qs(u.query)
    ctx = None if q.get("sslmode", ["require"])[0] == "disable" else ssl.create_default_context()
    return pg8000.dbapi.connect(
        user=unquote(u.username or "postgres"), password=unquote(u.password or "") or None,
        host=u.hostname or "localhost", port=u.port or 5432,
        database=unquote(u.path.lstrip("/")) or "postgres", ssl_context=ctx, timeout=30)


def _param(v):
    """Send values as text; Postgres casts them to the column type (int, float, text)."""
    if v is None or isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


class _Result:
    def __init__(self, cur):
        cols = [d[0] for d in cur.description] if cur.description else []
        self.rows = [dict(zip(cols, r)) for r in cur.fetchall()] if cols else []

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def __iter__(self):
        return iter(self.rows)


class Conn:
    """sqlite3-style wrapper: c.execute("... WHERE x=?", args).fetchall() -> dict rows."""

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, args=()):
        cur = self.raw.cursor()
        cur.execute(sql.replace("?", "%s"), tuple(_param(a) for a in args))
        return _Result(cur)

    def executemany(self, sql, seq):
        for args in seq:
            self.execute(sql, args)


_local = threading.local()


class DB:
    def __init__(self, url=None):
        self.url = url or database_url()
        if not self.url:
            raise RuntimeError("DATABASE_URL is not set: Vercel → Storage → connect a Neon (Postgres) database")
        with self.conn() as c:
            c.execute("SELECT pg_advisory_xact_lock(4242)")
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            row = c.execute("SELECT value FROM meta WHERE key='version'").fetchone()
            if not row or row["value"] != DATA_VERSION:
                self._migrate(c)
                c.execute("INSERT INTO meta VALUES('version',?) ON CONFLICT(key) DO UPDATE "
                          "SET value=excluded.value", (DATA_VERSION,))

    @staticmethod
    def _migrate(c):
        """Bring an existing database up to DATA_VERSION (safe to run more than once)."""
        for name, mx, ord_ in EXAMS:
            c.execute("INSERT INTO exams(name,max_score,ord) VALUES(?,?,?) ON CONFLICT(name) "
                      "DO UPDATE SET ord=excluded.ord", (name, mx, ord_))
        names = [e[0] for e in EXAMS]
        c.execute("DELETE FROM exams WHERE name NOT IN (%s) AND NOT EXISTS "
                  "(SELECT 1 FROM scores WHERE exam_id=exams.id)" % ",".join("?" * len(names)), names)
        # subject names follow the code (S/HE/I got names in version 2)
        for table in ("assignments", "schedule"):
            for r in c.execute(f"SELECT DISTINCT code FROM {table} WHERE code IS NOT NULL").fetchall():
                c.execute(f"UPDATE {table} SET subject=? WHERE code=?",
                          (ie.subject_name(r["code"]), r["code"]))

    def _raw(self):
        """One connection per thread, reused while the serverless instance stays warm."""
        c = getattr(_local, "conn", None)
        if c is not None and getattr(_local, "url", None) == self.url:
            if time.time() - getattr(_local, "used", 0) < 30:
                return c
            try:                                   # idle for a while: the server may have closed it
                c.cursor().execute("SELECT 1")
                c.rollback()
                return c
            except Exception:  # noqa: BLE001
                try:
                    c.close()
                except Exception:  # noqa: BLE001
                    pass
        _local.conn, _local.url = _connect(self.url), self.url
        return _local.conn

    @contextmanager
    def conn(self):
        raw = self._raw()
        try:
            yield Conn(raw)
            raw.commit()
        except Exception:
            try:
                raw.rollback()
            except Exception:  # noqa: BLE001 - broken connection: open a new one next time
                _local.conn = None
            raise
        finally:
            _local.used = time.time()

    def q(self, sql, args=()):
        with self.conn() as c:
            return c.execute(sql, args).fetchall()

    def q1(self, sql, args=()):
        r = self.q(sql, args)
        return r[0] if r else None

    # ------------------------------------------------------------ seeding
    def seed_from_excel(self, parsed):
        """Idempotent: keeps tg links / link codes / students / attendance."""
        with self.conn() as c:
            c.execute("SELECT pg_advisory_xact_lock(4242)")
            for cls in parsed["classes"]:
                c.execute("INSERT INTO classes(name,grade) VALUES(?,?) ON CONFLICT DO NOTHING",
                          (cls, ie.class_grade(cls)))
            c.execute("DELETE FROM assignments")
            c.execute("DELETE FROM teacher_codes")
            for t in parsed["teachers"]:
                c.execute(
                    "INSERT INTO teachers(name,role,homeroom) VALUES(?,?,?) "
                    "ON CONFLICT(name) DO UPDATE SET role=excluded.role, homeroom=excluded.homeroom",
                    (t["name"], t["role"], t["homeroom"]))
                row = c.execute("SELECT id, link_code FROM teachers WHERE name=?",
                                (t["name"],)).fetchone()
                if not row["link_code"]:
                    c.execute("UPDATE teachers SET link_code=? WHERE id=?",
                              (self._new_code(c), row["id"]))
                for code in t.get("codes", ()):
                    c.execute("INSERT INTO teacher_codes VALUES(?,?) ON CONFLICT(code) DO UPDATE "
                              "SET teacher_id=excluded.teacher_id", (code, row["id"]))
                for a in t["assignments"]:
                    c.execute(
                        "INSERT INTO assignments(teacher_id,code,subject,class_name,hours) "
                        "VALUES(?,?,?,?,?)",
                        (row["id"], ie.norm_code(a["code"]), a["subject"], a["class"], a["hours"]))

    def seed_schedule(self, entries):
        """entries: [(class, weekday, period, code)]. Resolves code -> teacher.
        Teaching pairs found only in the timetable are added to `assignments` so the
        teacher can enter scores for them. Returns {'unresolved': [...], 'extra': [...]}"""
        unresolved, extra = [], []
        with self.conn() as c:
            c.execute("SELECT pg_advisory_xact_lock(4242)")
            codes = {r["code"]: r["teacher_id"] for r in c.execute("SELECT * FROM teacher_codes")}
            known = {(r["teacher_id"], r["code"], r["class_name"])
                     for r in c.execute("SELECT * FROM assignments")}
            c.execute("DELETE FROM schedule")
            added = set()
            for cls, wd, per, code in entries:
                tid = codes.get(code)
                subj = ie.subject_name(code)
                c.execute("INSERT INTO schedule VALUES(?,?,?,?,?,?) ON CONFLICT(class_name,weekday,period) "
                          "DO UPDATE SET code=excluded.code, teacher_id=excluded.teacher_id, "
                          "subject=excluded.subject",
                          (cls, wd, per, code, tid, subj))
                if tid is None:
                    unresolved.append((cls, wd, per, code))
                elif (tid, code, cls) not in known and (tid, code, cls) not in added:
                    added.add((tid, code, cls))
                    extra.append((cls, code))
                    c.execute("INSERT INTO assignments(teacher_id,code,subject,class_name,hours) "
                              "VALUES(?,?,?,?,?)", (tid, code, subj, cls, "កាលវិភាគ"))
        return {"unresolved": unresolved, "extra": extra}

    @staticmethod
    def _new_code(c):
        while True:
            code = f"{secrets.randbelow(900000) + 100000}"
            if not c.execute("SELECT 1 FROM teachers WHERE link_code=?", (code,)).fetchone():
                return code

    def has_teachers(self):
        return bool(self.q1("SELECT 1 FROM teachers"))

    def has_schedule(self):
        return bool(self.q1("SELECT 1 FROM schedule"))

    # ------------------------------------------------------------ teachers
    def teacher_by_tg(self, tg_id):
        return self.q1("SELECT * FROM teachers WHERE tg_id=?", (tg_id,))

    def teacher(self, tid):
        return self.q1("SELECT * FROM teachers WHERE id=?", (tid,))

    def link_teacher(self, code, tg_id):
        """Returns (teacher_row|None, error|None)."""
        t = self.q1("SELECT * FROM teachers WHERE link_code=?", (code.strip(),))
        if not t:
            return None, "not_found"
        if t["tg_id"] and t["tg_id"] != tg_id:
            return None, "taken"
        with self.conn() as c:
            c.execute("UPDATE teachers SET tg_id=NULL WHERE tg_id=? AND id!=?", (tg_id, t["id"]))
            c.execute("UPDATE teachers SET tg_id=? WHERE id=?", (tg_id, t["id"]))
        return self.teacher(t["id"]), None

    def logout_teacher(self, tid):
        """The teacher signs out themself: the link code (and printed QR) stay valid."""
        with self.conn() as c:
            c.execute("UPDATE teachers SET tg_id=NULL WHERE id=?", (tid,))

    def unlink_teacher(self, tid):
        with self.conn() as c:
            c.execute("UPDATE teachers SET tg_id=NULL, link_code=? WHERE id=?",
                      (self._new_code(c), tid))

    def all_teachers(self):
        return self.q("SELECT * FROM teachers ORDER BY id")

    # ------------------------------------------------------------- classes
    def classes(self):
        rows = self.q("SELECT * FROM classes")
        return sorted(rows, key=lambda r: ie.class_sort_key(r["name"]))

    def teacher_classes(self, tid):
        """Classes a teacher teaches or heads (homeroom first)."""
        t = self.teacher(tid)
        names = {r["class_name"] for r in
                 self.q("SELECT DISTINCT class_name FROM assignments WHERE teacher_id=?", (tid,))}
        names |= {r["class_name"] for r in
                  self.q("SELECT DISTINCT class_name FROM schedule WHERE teacher_id=?", (tid,))}
        if t and t["homeroom"]:
            names.add(t["homeroom"])
        home = t["homeroom"] if t else None
        return sorted(names, key=lambda n: (n != home, ie.class_sort_key(n)))

    def teacher_assignments(self, tid):
        rows = self.q("SELECT * FROM assignments WHERE teacher_id=?", (tid,))
        return sorted(rows, key=lambda r: (r["subject"], ie.class_sort_key(r["class_name"])))

    def assignment(self, aid):
        return self.q1("SELECT * FROM assignments WHERE id=?", (aid,))

    def teaches_in_session(self, tid, cls, weekday, session):
        """True if the timetable gives this teacher a lesson in cls on that weekday/session."""
        return bool(self.q1(
            "SELECT 1 FROM schedule WHERE teacher_id=? AND class_name=? AND weekday=? "
            "AND period IN (%s)" % ",".join(map(str, PERIODS[session])), (tid, cls, weekday)))

    def can_mark_class(self, tid, cls):
        return cls in self.teacher_classes(tid)

    # ------------------------------------------------------------ timetable
    def class_sessions(self, cls, weekday):
        """Sessions ('am'/'pm') in which the class has lessons on this weekday."""
        rows = self.q("SELECT period FROM schedule WHERE class_name=? AND weekday=?", (cls, weekday))
        return [s for s in ("am", "pm") if any(SESSION_OF_PERIOD.get(r["period"]) == s for r in rows)]

    def class_timetable(self, cls):
        """{weekday: {period: {subject, code, teacher, unresolved}}}"""
        out = {}
        for r in self.q("SELECT s.*, t.name AS tname FROM schedule s "
                        "LEFT JOIN teachers t ON t.id=s.teacher_id WHERE class_name=?", (cls,)):
            out.setdefault(r["weekday"], {})[r["period"]] = {
                "subject": r["subject"], "code": r["code"], "teacher": r["tname"],
                "unresolved": r["teacher_id"] is None}
        return out

    def teacher_timetable(self, tid):
        """{weekday: {period: [{class, subject}]}}"""
        out = {}
        for r in self.q("SELECT class_name, weekday, period, subject FROM schedule WHERE teacher_id=? "
                        "ORDER BY weekday, period, class_name",
                        (tid,)):
            out.setdefault(r["weekday"], {}).setdefault(r["period"], []).append(
                {"class": r["class_name"], "subject": r["subject"]})
        return out

    def teacher_day(self, tid, weekday):
        """[(period, class, subject)] sorted."""
        rows = self.q("SELECT period, class_name, subject FROM schedule "
                      "WHERE teacher_id=? AND weekday=? ORDER BY period", (tid, weekday))
        return [(r["period"], r["class_name"], r["subject"]) for r in rows]

    # ------------------------------------------------------------ students
    def students(self, cls):
        rows = self.q("SELECT * FROM students WHERE class_name=?", (cls,))
        return sorted(rows, key=lambda r: (r["no"] is None, r["no"] or 0, r["id"]))

    def student(self, sid):
        return self.q1("SELECT * FROM students WHERE id=?", (sid,))

    def student_count(self):
        return self.q1("SELECT COUNT(*) n FROM students")["n"]

    def add_students(self, rows):
        """rows: (class, no|None, name, sex|None[, code, dob]) -> (added, skipped)."""
        added = skipped = 0
        with self.conn() as c:
            c.execute("SELECT pg_advisory_xact_lock(4242)")
            for row in rows:
                cls, no, name, sex = row[:4]
                code, dob = (row[4], row[5]) if len(row) >= 6 else (None, None)
                if not c.execute("SELECT 1 FROM classes WHERE name=?", (cls,)).fetchone():
                    skipped += 1
                    continue
                if c.execute("SELECT 1 FROM students WHERE class_name=? AND name=?",
                             (cls, name)).fetchone():
                    skipped += 1
                    continue
                if no is None:
                    no = (c.execute("SELECT COALESCE(MAX(no),0) m FROM students WHERE class_name=?",
                                    (cls,)).fetchone()["m"]) + 1
                c.execute("INSERT INTO students(class_name,no,name,sex,code,dob) VALUES(?,?,?,?,?,?)",
                          (cls, no, name, sex, code, dob))
                added += 1
        return added, skipped

    # ------------------------------------------------- student attendance (per lesson)
    def lesson(self, cls, weekday, period):
        """Timetable cell -> {period, subject, teacher_id, teacher, code} or None."""
        return self.q1("SELECT s.period, s.subject, s.teacher_id, s.code, t.name AS teacher "
                       "FROM schedule s LEFT JOIN teachers t ON t.id=s.teacher_id "
                       "WHERE s.class_name=? AND s.weekday=? AND s.period=?", (cls, weekday, period))

    def class_lessons(self, cls, weekday):
        return self.q("SELECT s.class_name, s.period, s.subject, s.teacher_id, s.code, t.name AS teacher "
                      "FROM schedule s LEFT JOIN teachers t ON t.id=s.teacher_id "
                      "WHERE s.class_name=? AND s.weekday=? ORDER BY s.period", (cls, weekday))

    def teacher_lessons(self, tid, weekday):
        return self.q("SELECT s.class_name, s.period, s.subject, s.teacher_id, s.code, t.name AS teacher "
                      "FROM schedule s LEFT JOIN teachers t ON t.id=s.teacher_id "
                      "WHERE s.teacher_id=? AND s.weekday=? ORDER BY s.period, s.class_name",
                      (tid, weekday))

    def lesson_status_map(self, date, period, cls):
        return {r["student_id"]: r["status"] for r in self.q(
            "SELECT student_id,status FROM lesson_att WHERE date=? AND period=? AND class_name=?",
            (date, period, cls))}

    def save_lesson(self, date, period, cls, marks, subject, teacher_id, by, finish):
        """marks: {student_id: status}. finish=True: unmarked students become present and
        the lesson counts as taken."""
        now = now_iso()
        with self.conn() as c:
            have = {r["student_id"] for r in c.execute(
                "SELECT student_id FROM lesson_att WHERE date=? AND period=? AND class_name=?",
                (date, period, cls))}
            rows = dict(marks)
            if finish:
                for s in self.students(cls):
                    if s["id"] not in have and s["id"] not in rows:
                        rows[s["id"]] = "P"
            for sid, status in rows.items():
                c.execute(
                    "INSERT INTO lesson_att(date,period,class_name,student_id,status,subject,teacher_id,"
                    "marked_by,updated_at) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(date,period,student_id) "
                    "DO UPDATE SET status=excluded.status, subject=excluded.subject, "
                    "teacher_id=excluded.teacher_id, marked_by=excluded.marked_by, "
                    "updated_at=excluded.updated_at",
                    (date, period, cls, sid, status, subject, teacher_id, by, now))
            if finish:
                c.execute("INSERT INTO lessons_taken VALUES(?,?,?,?,?,?,?) ON CONFLICT(date,period,class_name) "
                          "DO UPDATE SET subject=excluded.subject, teacher_id=excluded.teacher_id, "
                          "taken_by=excluded.taken_by, taken_at=excluded.taken_at",
                          (date, period, cls, subject, teacher_id, by, now))

    def taken_periods(self, date, cls=None):
        """{(class, period)} recorded on that date."""
        if cls:
            rows = self.q("SELECT class_name, period FROM lessons_taken WHERE date=? AND class_name=?",
                          (date, cls))
        else:
            rows = self.q("SELECT class_name, period FROM lessons_taken WHERE date=?", (date,))
        return {(r["class_name"], r["period"]) for r in rows}

    def lesson_summary(self, date, period, cls):
        counts = {s: 0 for s in STATUSES}
        for st in self.lesson_status_map(date, period, cls).values():
            counts[st] += 1
        return counts

    def absences(self, date_from, date_to, cls=None, student_id=None):
        """Not-present records with student, time, subject and teacher."""
        sql = ("SELECT a.date, a.period, a.class_name, a.status, a.subject, s.id AS student_id, "
               "s.no, s.name, s.code, t.name AS teacher FROM lesson_att a "
               "JOIN students s ON s.id=a.student_id LEFT JOIN teachers t ON t.id=a.teacher_id "
               "WHERE a.status<>'P' AND a.date>=? AND a.date<=?")
        args = [date_from, date_to]
        if cls:
            sql += " AND a.class_name=?"
            args.append(cls)
        if student_id:
            sql += " AND a.student_id=?"
            args.append(student_id)
        return self.q(sql + " ORDER BY a.date, a.class_name, a.period, s.no", args)

    def month_student_report(self, ym, cls):
        """-> ([(student, {A:n,L:n,E:n})], lessons_recorded)"""
        per = {}
        for r in self.q(
                "SELECT student_id,status,COUNT(*) n FROM lesson_att "
                "WHERE class_name=? AND date LIKE ? GROUP BY student_id,status", (cls, ym + "%")):
            per.setdefault(r["student_id"], {})[r["status"]] = r["n"]
        lessons = self.q1("SELECT COUNT(*) n FROM lessons_taken WHERE class_name=? AND date LIKE ?",
                          (cls, ym + "%"))["n"]
        return [(s, per.get(s["id"], {})) for s in self.students(cls)], lessons

    def students_all(self):
        return self.q("SELECT * FROM students")

    # ------------------------------------------------- teacher self check-in (per lesson)
    def set_self_att(self, date, periods, tid, cls, status):
        now = now_iso()
        with self.conn() as c:
            for p in periods:
                c.execute("INSERT INTO teacher_lesson_att VALUES(?,?,?,?,?,?) ON CONFLICT(date,period,teacher_id) "
                          "DO UPDATE SET status=excluded.status, class_name=excluded.class_name, "
                          "updated_at=excluded.updated_at", (date, p, tid, cls, status, now))

    def self_att_map(self, date, tid=None):
        """{(teacher_id, period): status}"""
        sql, args = "SELECT teacher_id, period, status FROM teacher_lesson_att WHERE date=?", [date]
        if tid:
            sql += " AND teacher_id=?"
            args.append(tid)
        return {(r["teacher_id"], r["period"]): r["status"] for r in self.q(sql, args)}

    # ------------------------------------------------- teacher attendance
    def teachers_for_session(self, weekday, session, include_all=False):
        """Teachers with a lesson in this session on this weekday, plus staff who have
        no teaching code at all (director/secretary...), on Mon-Sat."""
        if weekday not in WEEKDAYS or not self.q1(
                "SELECT 1 FROM schedule WHERE weekday=? AND period IN (%s)"
                % ",".join(map(str, PERIODS[session])), (weekday,)):
            return []                       # no lessons in this session (e.g. Saturday pm)
        scheduled = {r["teacher_id"] for r in self.q(
            "SELECT DISTINCT teacher_id FROM schedule WHERE weekday=? AND teacher_id IS NOT NULL "
            "AND period IN (%s)" % ",".join(map(str, PERIODS[session])), (weekday,))}
        with_codes = {r["teacher_id"] for r in self.q("SELECT DISTINCT teacher_id FROM teacher_codes")}
        out = []
        for t in self.all_teachers():
            if include_all or t["id"] in scheduled or t["id"] not in with_codes:
                out.append(t)
        return out

    def teacher_status_map(self, date, session):
        return {r["teacher_id"]: r["status"] for r in self.q(
            "SELECT teacher_id,status FROM teacher_att WHERE date=? AND session=?", (date, session))}

    def set_teacher_status(self, date, session, tid, status, by):
        with self.conn() as c:
            c.execute(
                "INSERT INTO teacher_att(date,session,teacher_id,status,marked_by,updated_at) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(date,session,teacher_id) DO UPDATE SET "
                "status=excluded.status, marked_by=excluded.marked_by, updated_at=excluded.updated_at",
                (date, session, tid, status, by, now_iso()))

    def finish_teacher_att(self, date, weekday, session, by):
        have = self.teacher_status_map(date, session)
        for t in self.teachers_for_session(weekday, session):
            if t["id"] not in have:
                self.set_teacher_status(date, session, t["id"], "P", by)
        with self.conn() as c:
            c.execute("INSERT INTO teacher_sessions VALUES(?,?,?,?) ON CONFLICT(date,session) "
                      "DO UPDATE SET taken_by=excluded.taken_by, taken_at=excluded.taken_at",
                      (date, session, by, now_iso()))

    def timetable_issues(self):
        """Data problems in the Excel files, for the admin to review."""
        unresolved = [dict(r) for r in self.q(
            "SELECT class_name, weekday, period, code FROM schedule WHERE teacher_id IS NULL "
            "ORDER BY class_name, weekday, period")]
        extra = [dict(r) for r in self.q(
            "SELECT a.class_name, a.code, t.name AS teacher FROM assignments a "
            "JOIN teachers t ON t.id=a.teacher_id WHERE a.hours='កាលវិភាគ' "
            "ORDER BY a.class_name, a.code")]
        unscheduled = [dict(r) for r in self.q(
            "SELECT a.class_name, a.code, t.name AS teacher FROM assignments a "
            "JOIN teachers t ON t.id=a.teacher_id WHERE a.hours!='កាលវិភាគ' AND NOT EXISTS ("
            "SELECT 1 FROM schedule s WHERE s.class_name=a.class_name AND s.teacher_id=a.teacher_id "
            "AND s.code=a.code) ORDER BY a.class_name, a.code")]
        return {"unresolved": unresolved, "extra": extra, "unscheduled": unscheduled}

    def teacher_session_taken(self, date, session):
        return bool(self.q1("SELECT 1 FROM teacher_sessions WHERE date=? AND session=?",
                            (date, session)))

    # --------------------------------------------------------------- scores
    def exams(self):
        return self.q("SELECT * FROM exams ORDER BY ord, id")

    def exam(self, eid):
        return self.q1("SELECT * FROM exams WHERE id=?", (eid,))

    def add_exam(self, name, max_score=100):
        with self.conn() as c:
            c.execute("INSERT INTO exams(name,max_score) VALUES(?,?) ON CONFLICT(name) "
                      "DO UPDATE SET max_score=excluded.max_score", (name, max_score))

    def set_score(self, sid, subject, eid, score, by):
        with self.conn() as c:
            c.execute(
                "INSERT INTO scores(student_id,subject,exam_id,score,entered_by,updated_at) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(student_id,subject,exam_id) DO UPDATE SET "
                "score=excluded.score, entered_by=excluded.entered_by, updated_at=excluded.updated_at",
                (sid, subject, eid, score, by, now_iso()))

    def score_map(self, cls, subject, eid):
        return {r["student_id"]: r["score"] for r in self.q(
            "SELECT sc.student_id, sc.score FROM scores sc JOIN students s ON s.id=sc.student_id "
            "WHERE s.class_name=? AND sc.subject=? AND sc.exam_id=?", (cls, subject, eid))}

    # ---------------------------------------------------------------- admin
    def attendance_overview(self, date, weekday):
        """Per session: lessons in the timetable, which classes still have lessons without
        attendance, totals of the records, teachers not present."""
        lessons = self.q("SELECT class_name, period FROM schedule WHERE weekday=?", (weekday,))
        taken = self.taken_periods(date)
        counts = {(r["period"], r["status"]): r["n"] for r in self.q(
            "SELECT period, status, COUNT(*) n FROM lesson_att WHERE date=? GROUP BY period, status",
            (date,))}
        res = {}
        for session, ps in PERIODS.items():
            mine = [r for r in lessons if r["period"] in ps]
            classes = sorted({r["class_name"] for r in mine}, key=ie.class_sort_key)
            pending = sorted({r["class_name"] for r in mine
                              if (r["class_name"], r["period"]) not in taken}, key=ie.class_sort_key)
            totals = {s: sum(counts.get((p, s), 0) for p in ps) for s in STATUSES}
            tmap = self.teacher_status_map(date, session)
            res[session] = {
                "classes": classes, "pending": pending, "totals": totals,
                "lessons": len(mine), "taken": sum(1 for r in mine
                                                   if (r["class_name"], r["period"]) in taken),
                "teacher_taken": self.teacher_session_taken(date, session),
                "teacher_not_present": [(self.teacher(tid), st) for tid, st in tmap.items()
                                        if st != "P"],
            }
        return res

    # --------------------------------------------------------------- score sheet
    def class_subjects(self, cls):
        """Teaching subjects of a class (from assignments and the timetable)."""
        rows = self.q("SELECT DISTINCT subject FROM assignments WHERE class_name=? UNION "
                      "SELECT DISTINCT subject FROM schedule WHERE class_name=?", (cls, cls))
        return {r["subject"] for r in rows if r["subject"]}

    def score_sheet(self, cls, eid):
        """-> (columns, [(student, {column: score})]). Columns: the school's standard list,
        then any other subject this class is scored in."""
        cols = list(ie.SCORE_SUBJECTS)
        extra = set()
        for subj in self.class_subjects(cls):
            for part in ie.score_parts(subj):
                if part not in cols and part in ie.SUBJECT_NAMES.values():
                    extra.add(part)
        per = {}
        for r in self.q("SELECT sc.student_id, sc.subject, sc.score FROM scores sc "
                        "JOIN students s ON s.id=sc.student_id WHERE s.class_name=? AND sc.exam_id=?",
                        (cls, eid)):
            per.setdefault(r["student_id"], {})[r["subject"]] = r["score"]
            if r["subject"] not in cols:
                extra.add(r["subject"])
        cols += sorted(extra)
        return cols, [(s, per.get(s["id"], {})) for s in self.students(cls)]
