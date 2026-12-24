"""PostgreSQL storage for the school Mini App (Vercel Postgres / Neon, driver: pg8000).

Model: every class studies a morning session (periods 1-4, 7-11) and an afternoon
session (periods 5-8, 1-5pm) according to the timetable; Saturday has periods 1-4
only. Attendance is recorded per class x date x session.
"""
import datetime as dt
import json
import os
import re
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
DATA_VERSION = "3"
DEFAULT_PERIOD_TIME = dict(PERIOD_TIME)
SETTINGS_TTL = 30                     # seconds between reloads of subjects / period times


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
CREATE TABLE IF NOT EXISTS leave_requests(
  id SERIAL PRIMARY KEY, teacher_id INTEGER NOT NULL, date_from TEXT NOT NULL, date_to TEXT NOT NULL,
  reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT,
  decided_by BIGINT, decided_at TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS subjects(
  code TEXT PRIMARY KEY, name TEXT NOT NULL, parts TEXT, ord INTEGER DEFAULT 100,
  core BOOLEAN DEFAULT TRUE);
CREATE TABLE IF NOT EXISTS pdf_queue(
  id SERIAL PRIMARY KEY, chat_id BIGINT NOT NULL, file_id TEXT NOT NULL, name TEXT, kind TEXT,
  added TEXT);
ALTER TABLE pdf_queue ADD COLUMN IF NOT EXISTS size BIGINT DEFAULT 0;
CREATE TABLE IF NOT EXISTS pdf_state(chat_id BIGINT PRIMARY KEY, message_id BIGINT);
CREATE TABLE IF NOT EXISTS teach_plan(
  class_name TEXT NOT NULL, code TEXT NOT NULL, teacher_id INTEGER, hours INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(class_name, code));
CREATE TABLE IF NOT EXISTS pdf_tool(
  chat_id BIGINT PRIMARY KEY, mode TEXT, file_id TEXT, name TEXT, pages INTEGER, size BIGINT,
  awaiting TEXT, updated TEXT);
ALTER TABLE teachers ADD COLUMN IF NOT EXISTS sex TEXT;
ALTER TABLE teachers ADD COLUMN IF NOT EXISTS ord INTEGER;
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
            if not c.execute("SELECT 1 FROM subjects").fetchone():
                self._seed_subjects(c)
        self._settings_at = 0
        self.load_settings()

    @staticmethod
    def _seed_subjects(c):
        """Subjects table from the built-in defaults (code prefix -> name, score columns)."""
        order = {name: i for i, name in enumerate(ie.SCORE_SUBJECTS)}
        for code, name in ie.DEFAULT_SUBJECT_NAMES.items():
            parts = ie.DEFAULT_SCORE_PARTS.get(name, [name])
            ord_ = min(order.get(p, 100) for p in parts)
            c.execute("INSERT INTO subjects(code,name,parts,ord,core) VALUES(?,?,?,?,?) "
                      "ON CONFLICT(code) DO NOTHING",
                      (code.lower(), name, "|".join(parts), ord_, ord_ < 100))

    # ------------------------------------------------------------ settings (admin-editable)
    def load_settings(self, force=False):
        """Subjects and period times live in the database (editable by admins). They are
        copied into the module-level tables every SETTINGS_TTL seconds."""
        if not force and time.time() - self._settings_at < SETTINGS_TTL:
            return
        subs = self.q("SELECT * FROM subjects ORDER BY ord, code")
        if subs:
            ie.SUBJECT_NAMES.clear()
            ie.SUBJECT_NAMES.update({r["code"]: r["name"] for r in subs})
            ie.SCORE_PARTS.clear()
            ie.SCORE_PARTS.update({r["name"]: (r["parts"] or r["name"]).split("|") for r in subs})
            ie.SCORE_SUBJECTS[:] = [p for r in subs if r["core"]
                                    for p in (r["parts"] or r["name"]).split("|")]
        row = self.q1("SELECT value FROM meta WHERE key='period_time'")
        PERIOD_TIME.clear()
        PERIOD_TIME.update(DEFAULT_PERIOD_TIME)
        if row:
            PERIOD_TIME.update({int(k): v for k, v in json.loads(row["value"]).items()})
        self._settings_at = time.time()

    def subjects(self):
        return self.q("SELECT * FROM subjects ORDER BY ord, code")

    def save_subject(self, code, name, parts, ord_, core):
        with self.conn() as c:
            c.execute("INSERT INTO subjects(code,name,parts,ord,core) VALUES(?,?,?,?,?) "
                      "ON CONFLICT(code) DO UPDATE SET name=excluded.name, parts=excluded.parts, "
                      "ord=excluded.ord, core=excluded.core", (code, name, "|".join(parts), ord_, core))
            # timetable cells and teaching assignments with this code get the new name
            like = code + "%"
            for table in ("schedule", "assignments"):
                for r in c.execute(f"SELECT DISTINCT code FROM {table} WHERE code LIKE ?", (like,)).fetchall():
                    if re.match(r"[a-z]+", r["code"]).group(0) == code:
                        c.execute(f"UPDATE {table} SET subject=? WHERE code=?", (name, r["code"]))
        self.load_settings(force=True)

    def delete_subject(self, code):
        with self.conn() as c:
            c.execute("DELETE FROM subjects WHERE code=?", (code,))
        self.load_settings(force=True)

    def save_period_times(self, times):
        with self.conn() as c:
            c.execute("INSERT INTO meta VALUES('period_time',?) ON CONFLICT(key) DO UPDATE "
                      "SET value=excluded.value", (json.dumps({str(k): v for k, v in times.items()}),))
        self.load_settings(force=True)

    def meta_get(self, key, default=None):
        row = self.q1("SELECT value FROM meta WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def meta_set(self, key, value):
        with self.conn() as c:
            c.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, json.dumps(value)))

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
            teaches = {}                          # (subject, class) -> teachers, for bare codes like 'm'
            for r in c.execute("SELECT DISTINCT teacher_id, subject, class_name FROM assignments"):
                teaches.setdefault((r["subject"], r["class_name"]), []).append(r["teacher_id"])
            bare = {k.lower() for k in ie.SUBJECT_NAMES}
            now = {(r["class_name"], r["weekday"], r["period"]): r for r in c.execute("SELECT * FROM schedule")}
            c.execute("DELETE FROM schedule")
            added = set()
            for cls, wd, per, code in entries:
                tid = codes.get(code)
                subj = ie.subject_name(code)
                if tid is None and code in bare:      # who holds this lesson now, else the class's only teacher
                    cur, one = now.get((cls, wd, per)), teaches.get((subj, cls), ())
                    tid = (cur["teacher_id"] if cur and cur["subject"] == subj else None) or \
                        (one[0] if len(one) == 1 else None)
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

    def apply_staff_list(self, rows):
        """Official staff list (order, name, sex, job - the school's attendance sheet):
        fills sex / order / non-teaching job of matching teachers and adds missing staff."""
        from difflib import SequenceMatcher
        norm = lambda s: re.sub(r"\s+", "", s or "")
        teachers = {t["id"]: t for t in self.all_teachers()}
        with self.conn() as c:
            for ord_, name, sex, role in rows:
                best = max(teachers.values(), key=lambda t: SequenceMatcher(None, norm(t["name"]), norm(name)).ratio(),
                           default=None)
                if best and SequenceMatcher(None, norm(best["name"]), norm(name)).ratio() >= 0.8:
                    c.execute("UPDATE teachers SET sex=COALESCE(sex, ?), ord=COALESCE(ord, ?), "
                              "role=CASE WHEN COALESCE(role,'')='' AND ?<>'បង្រៀន' THEN ? ELSE role END WHERE id=?",
                              (sex, ord_, role, role, best["id"]))
                    teachers.pop(best["id"])
                elif not c.execute("SELECT 1 FROM teachers WHERE name=?", (name,)).fetchone():
                    c.execute("INSERT INTO teachers(name,role,sex,ord,link_code) VALUES(?,?,?,?,?)",
                              (name, "" if role == "បង្រៀន" else role, sex, ord_, self._new_code(c)))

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
        """{weekday: {period: [{class, subject, code}]}}"""
        out = {}
        for r in self.q("SELECT class_name, weekday, period, subject, code FROM schedule WHERE teacher_id=? "
                        "ORDER BY weekday, period, class_name",
                        (tid,)):
            out.setdefault(r["weekday"], {}).setdefault(r["period"], []).append(
                {"class": r["class_name"], "subject": r["subject"], "code": r["code"]})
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

    # --------------------------------------------------------------- admin: data management
    def ensure_class(self, c, name):
        if not c.execute("SELECT 1 FROM classes WHERE name=?", (name,)).fetchone():
            c.execute("INSERT INTO classes(name,grade) VALUES(?,?)", (name, ie.class_grade(name)))

    def save_student(self, sid, cls, no, name, sex, code):
        with self.conn() as c:
            self.ensure_class(c, cls)
            dup = c.execute("SELECT id FROM students WHERE class_name=? AND name=? AND id<>?",
                            (cls, name, sid or 0)).fetchone()
            if dup:
                return None, "duplicate"
            if no is None:
                no = c.execute("SELECT COALESCE(MAX(no),0)+1 m FROM students WHERE class_name=?",
                               (cls,)).fetchone()["m"]
            if sid:
                if not c.execute("SELECT 1 FROM students WHERE id=?", (sid,)).fetchone():
                    return None, "not_found"
                c.execute("UPDATE students SET class_name=?, no=?, name=?, sex=?, code=? WHERE id=?",
                          (cls, no, name, sex, code, sid))
            else:
                sid = c.execute("INSERT INTO students(class_name,no,name,sex,code) VALUES(?,?,?,?,?) "
                                "RETURNING id", (cls, no, name, sex, code)).fetchone()["id"]
        return sid, None

    def delete_student(self, sid):
        with self.conn() as c:
            for t in ("lesson_att", "scores"):
                c.execute(f"DELETE FROM {t} WHERE student_id=?", (sid,))
            c.execute("DELETE FROM students WHERE id=?", (sid,))

    def save_teacher(self, tid, name, role, homeroom, sex, ord_=None):
        with self.conn() as c:
            if homeroom:
                self.ensure_class(c, homeroom)
            if c.execute("SELECT 1 FROM teachers WHERE name=? AND id<>?", (name, tid or 0)).fetchone():
                return None, "duplicate"
            if tid:
                c.execute("UPDATE teachers SET name=?, role=?, homeroom=?, sex=?, ord=? WHERE id=?",
                          (name, role, homeroom, sex, ord_, tid))
            else:
                tid = c.execute("INSERT INTO teachers(name,role,homeroom,sex,ord,link_code) VALUES(?,?,?,?,?,?) "
                                "RETURNING id", (name, role, homeroom, sex, ord_, self._new_code(c))).fetchone()["id"]
        return tid, None

    def delete_teacher(self, tid):
        with self.conn() as c:
            c.execute("UPDATE schedule SET teacher_id=NULL WHERE teacher_id=?", (tid,))
            for t in ("assignments", "teacher_codes", "teacher_att", "teacher_lesson_att", "leave_requests"):
                c.execute(f"DELETE FROM {t} WHERE teacher_id=?", (tid,))
            c.execute("DELETE FROM teachers WHERE id=?", (tid,))

    def set_cell(self, cls, weekday, period, code, teacher_id):
        """Edit one timetable cell. code = subject code (e.g. 'm'); empty -> free period.
        The teacher also gets a teaching assignment for that subject (score entry)."""
        with self.conn() as c:
            if not code:
                c.execute("DELETE FROM schedule WHERE class_name=? AND weekday=? AND period=?",
                          (cls, weekday, period))
                return
            subject = ie.subject_name(code)
            c.execute("INSERT INTO schedule VALUES(?,?,?,?,?,?) ON CONFLICT(class_name,weekday,period) "
                      "DO UPDATE SET code=excluded.code, teacher_id=excluded.teacher_id, "
                      "subject=excluded.subject", (cls, weekday, period, code, teacher_id, subject))
            if teacher_id and not c.execute(
                    "SELECT 1 FROM assignments WHERE teacher_id=? AND subject=? AND class_name=?",
                    (teacher_id, subject, cls)).fetchone():
                c.execute("INSERT INTO assignments(teacher_id,code,subject,class_name,hours) VALUES(?,?,?,?,?)",
                          (teacher_id, code, subject, cls, "កាលវិភាគ"))

    # --------------------------------------------------------------- automatic timetable
    def plan_rows(self, cls=None):
        sql, args = "SELECT * FROM teach_plan", []
        if cls:
            sql, args = sql + " WHERE class_name=?", [cls]
        return [{"class": r["class_name"], "code": r["code"], "teacher_id": r["teacher_id"], "hours": r["hours"]}
                for r in self.q(sql + " ORDER BY class_name, code", args)]

    def plan_replace(self, rows):
        with self.conn() as c:
            c.execute("DELETE FROM teach_plan")
            for r in rows:
                c.execute("INSERT INTO teach_plan(class_name,code,teacher_id,hours) VALUES(?,?,?,?)",
                          (r["class"], r["code"], r["teacher_id"], r["hours"]))

    def plan_set(self, cls, code, teacher_id, hours):
        """Create / change one row; hours <= 0 removes it."""
        with self.conn() as c:
            if hours <= 0:
                c.execute("DELETE FROM teach_plan WHERE class_name=? AND code=?", (cls, code))
                return
            c.execute("INSERT INTO teach_plan(class_name,code,teacher_id,hours) VALUES(?,?,?,?) "
                      "ON CONFLICT(class_name,code) DO UPDATE SET teacher_id=excluded.teacher_id, "
                      "hours=excluded.hours", (cls, code, teacher_id, hours))

    def replace_schedule(self, classes, cells):
        """Swap the timetable of `classes` for cells [(class, weekday, period, code, teacher_id)];
        teachers get a teaching assignment for what they now teach (score entry)."""
        with self.conn() as c:
            for cls in classes:
                self.ensure_class(c, cls)
                c.execute("DELETE FROM schedule WHERE class_name=?", (cls,))
            for cls, wd, p, code, tid in cells:
                subject = ie.subject_name(code)
                c.execute("INSERT INTO schedule VALUES(?,?,?,?,?,?)", (cls, wd, p, code, tid, subject))
                if tid and not c.execute("SELECT 1 FROM assignments WHERE teacher_id=? AND subject=? AND class_name=?",
                                         (tid, subject, cls)).fetchone():
                    c.execute("INSERT INTO assignments(teacher_id,code,subject,class_name,hours) VALUES(?,?,?,?,?)",
                              (tid, code, subject, cls, "កាលវិភាគស្វ័យប្រវត្តិ"))

    def schedule_entries(self):
        return [(r["class_name"], r["weekday"], r["period"], r["code"]) for r in self.q(
            "SELECT class_name, weekday, period, code FROM schedule")]

    # --------------------------------------------------------------- leave requests
    def add_leave(self, tid, date_from, date_to, reason):
        with self.conn() as c:
            return c.execute("INSERT INTO leave_requests(teacher_id,date_from,date_to,reason,created_at) "
                             "VALUES(?,?,?,?,?) RETURNING id", (tid, date_from, date_to, reason, now_iso())
                             ).fetchone()["id"]

    def leaves(self, tid=None, status=None):
        sql = ("SELECT l.*, t.name AS teacher, t.tg_id FROM leave_requests l "
               "LEFT JOIN teachers t ON t.id=l.teacher_id WHERE 1=1")
        args = []
        if tid:
            sql += " AND l.teacher_id=?"
            args.append(tid)
        if status:
            sql += " AND l.status=?"
            args.append(status)
        return self.q(sql + " ORDER BY (l.status='pending') DESC, l.id DESC LIMIT 100", args)

    def leave(self, lid):
        return self.q1("SELECT l.*, t.name AS teacher, t.tg_id FROM leave_requests l "
                       "LEFT JOIN teachers t ON t.id=l.teacher_id WHERE l.id=?", (lid,))

    def decide_leave(self, lid, approve, by, note):
        lv = self.leave(lid)
        with self.conn() as c:
            c.execute("UPDATE leave_requests SET status=?, decided_by=?, decided_at=?, note=? WHERE id=?",
                      ("approved" if approve else "rejected", by, now_iso(), note, lid))
            if approve:                       # mark the teacher excused on those school days
                d, end = dt.date.fromisoformat(lv["date_from"]), dt.date.fromisoformat(lv["date_to"])
                while d <= end:
                    if d.isoweekday() in WEEKDAYS:
                        for s in SESSIONS:
                            c.execute("INSERT INTO teacher_att(date,session,teacher_id,status,marked_by,updated_at) "
                                      "VALUES(?,?,?,'E',?,?) ON CONFLICT(date,session,teacher_id) DO NOTHING",
                                      (d.isoformat(), s, lv["teacher_id"], by, now_iso()))
                    d += dt.timedelta(days=1)

    def cancel_leave(self, lid, tid):
        with self.conn() as c:
            return c.execute("DELETE FROM leave_requests WHERE id=? AND teacher_id=? AND status='pending' "
                             "RETURNING id", (lid, tid)).fetchone()

    # --------------------------------------------------------------- month grids (reports)
    def student_day_marks(self, cls, date_from, date_to):
        """{student_id: {day: 'A'|'E'}} - a day counts as absent if any lesson was absent
        without permission, else excused if any lesson was excused."""
        out = {}
        for r in self.q("SELECT student_id, date, status FROM lesson_att WHERE class_name=? "
                        "AND date>=? AND date<=? AND status IN ('A','E')", (cls, date_from, date_to)):
            day = int(r["date"][8:])
            cur = out.setdefault(r["student_id"], {})
            if cur.get(day) != "A":
                cur[day] = r["status"]
        return out

    def teacher_day_marks(self, date_from, date_to):
        """{teacher_id: {day: 'A'|'E'}} from teacher attendance (any session) and approved leave."""
        out = {}
        for r in self.q("SELECT teacher_id, date, status FROM teacher_att WHERE date>=? AND date<=? "
                        "AND status IN ('A','E')", (date_from, date_to)):
            cur = out.setdefault(r["teacher_id"], {})
            day = int(r["date"][8:])
            if cur.get(day) != "A":
                cur[day] = r["status"]
        for lv in self.q("SELECT teacher_id, date_from, date_to FROM leave_requests WHERE status='approved' "
                         "AND date_to>=? AND date_from<=?", (date_from, date_to)):
            d = max(dt.date.fromisoformat(lv["date_from"]), dt.date.fromisoformat(date_from))
            end = min(dt.date.fromisoformat(lv["date_to"]), dt.date.fromisoformat(date_to))
            while d <= end:
                out.setdefault(lv["teacher_id"], {}).setdefault(d.day, "E")
                d += dt.timedelta(days=1)
        return out

    # --------------------------------------------------------------- bot: PDF queue
    def pdf_add(self, chat_id, file_id, name, kind, size=0):
        with self.conn() as c:
            return c.execute("INSERT INTO pdf_queue(chat_id,file_id,name,kind,added,size) "
                             "VALUES(?,?,?,?,?,?) RETURNING id",
                             (chat_id, file_id, name, kind, now_iso(), size or 0)).fetchone()["id"]

    def pdf_status_msg(self, chat_id, message_id=None):
        """Get (message_id=None) or set the id of the 'Files uploaded' card shown to this chat."""
        if message_id is None:
            r = self.q1("SELECT message_id FROM pdf_state WHERE chat_id=?", (chat_id,))
            return r["message_id"] if r else None
        with self.conn() as c:
            c.execute("INSERT INTO pdf_state(chat_id,message_id) VALUES(?,?) ON CONFLICT(chat_id) "
                      "DO UPDATE SET message_id=excluded.message_id", (chat_id, message_id))

    def pdf_tool(self, chat_id):
        """The split/edit session of a chat (None when idle or older than 30 minutes)."""
        r = self.q1("SELECT * FROM pdf_tool WHERE chat_id=?", (chat_id,))
        if not r:
            return None
        age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(r["updated"])
        return dict(r) if age < dt.timedelta(minutes=30) else None

    def pdf_tool_set(self, chat_id, **kw):
        cur = self.q1("SELECT * FROM pdf_tool WHERE chat_id=?", (chat_id,)) or {}
        row = {"mode": None, "file_id": None, "name": None, "pages": None, "size": None, "awaiting": None,
               **{k: v for k, v in dict(cur).items() if k != "chat_id"}, **kw, "updated": now_iso()}
        with self.conn() as c:
            c.execute("INSERT INTO pdf_tool(chat_id,mode,file_id,name,pages,size,awaiting,updated) "
                      "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET mode=excluded.mode, "
                      "file_id=excluded.file_id, name=excluded.name, pages=excluded.pages, size=excluded.size, "
                      "awaiting=excluded.awaiting, updated=excluded.updated",
                      (chat_id, row["mode"], row["file_id"], row["name"], row["pages"], row["size"],
                       row["awaiting"], row["updated"]))

    def pdf_tool_clear(self, chat_id):
        with self.conn() as c:
            c.execute("DELETE FROM pdf_tool WHERE chat_id=?", (chat_id,))

    def pdf_list(self, chat_id):
        return self.q("SELECT * FROM pdf_queue WHERE chat_id=? ORDER BY id", (chat_id,))

    def pdf_clear(self, chat_id):
        with self.conn() as c:
            c.execute("DELETE FROM pdf_queue WHERE chat_id=?", (chat_id,))
            c.execute("DELETE FROM pdf_state WHERE chat_id=?", (chat_id,))
