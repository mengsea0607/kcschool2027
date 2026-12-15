"""Reports. Each builder returns one description that renders to Excel or PDF:
{"title", "file", "landscape", "sections": [{"title", "subtitle", "header", "rows", "widths"}]}
"""
import calendar
import datetime as dt
import io
import re

import openpyxl
import segno
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

TITLE_FONT = "Khmer OS Muol Light"
BODY_FONT = "Khmer OS Siemreap"

import _excel as ie
import _forms
import _pdf
from _db import LABEL, MONTHS, PERIOD_TIME, SESSION_OF_PERIOD, STATUSES, WEEKDAYS

SCHOOL = "វិទ្យាល័យក្រូចឆ្មារ"
HEAD_FILL = PatternFill("solid", fgColor="DDE6F3")
THIN = Side(style="thin", color="B7C0CC")
SESS = {"am": "ព្រឹក", "pm": "រសៀល"}


def _kdate(iso):
    d = dt.date.fromisoformat(iso)
    return f"{WEEKDAYS.get(d.isoweekday(), 'អាទិត្យ')} {d.day:02d}/{d.month:02d}/{d.year}"


def _month_name(ym):
    y, m = ym.split("-")
    return f"ខែ{MONTHS[int(m)]} {y}"


def _month_range(ym):
    y, m = map(int, ym.split("-"))
    return f"{ym}-01", f"{ym}-{calendar.monthrange(y, m)[1]:02d}"


# ---------------------------------------------------------------- report builders
KH_DIGITS = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
MARK = {"A": "A", "E": "P"}           # cell marks: A = absent, P = permission (ច្បាប់)


def _khdate(d):
    return f"ថ្ងៃទី{str(d.day).translate(KH_DIGITS)} ខែ{MONTHS[d.month]} ឆ្នាំ{str(d.year).translate(KH_DIGITS)}"


def _grid_cols(d):
    y, m = d.year, d.month
    days = calendar.monthrange(y, m)[1]
    sundays = {i for i in range(1, days + 1) if dt.date(y, m, i).isoweekday() == 7}
    return days, sundays


def teacher_grid(db, d):
    """Template 2: teachers by day of the month (attendance by admins + approved leave)."""
    days, sundays = _grid_cols(d)
    marks = db.teacher_day_marks(d.replace(day=1).isoformat(), d.isoformat())
    rows = []
    for i, t in enumerate(_forms.staff_order(db.all_teachers()), 1):
        m = marks.get(t["id"], {})
        rows.append([i, t["name"], _forms.SEX.get(t["sex"] or "", t["sex"]), _forms.job(t)] +
                    [MARK.get(m.get(x), "") for x in range(1, days + 1)] +
                    [sum(1 for v in m.values() if v == "E") or "", sum(1 for v in m.values() if v == "A") or ""])
    return {"title": f"បញ្ជីអវត្តមានលោកគ្រូ អ្នកគ្រូ ខែ{MONTHS[d.month]} ឆ្នាំ{str(d.year).translate(KH_DIGITS)}",
            "subtitle": f"បុគ្គលិកសរុប {len(rows)} នាក់ · P = ច្បាប់ · A = ឥតច្បាប់ · គិតដល់ {d.day:02d}/{d.month:02d}/{d.year}",
            "header": ["ល.រ", "គោត្តនាម និងនាម", "ភេទ", "តួនាទី"] + [str(x) for x in range(1, days + 1)] +
                      ["ច្បាប់", "ឥ.ច្បាប់"],
            "rows": rows, "widths": [5, 24, 5, 18] + [4] * days + [8, 8], "font_size": 7,
            "shade_cols": {3 + x for x in sundays}, "align_left": {1, 3},
            "signatures": [("បានឃើញ និងឯកភាព", "នាយកសាលា"), (f"ធ្វើនៅ{SCHOOL} {_khdate(d)}", "លេខាធិការ")]}


def teacher_lessons_day(db, d):
    """Each lesson of the day: teacher, period, class, the teacher's own check-in, the
    admins' teacher attendance, and whether student attendance was taken."""
    iso, wd = d.isoformat(), d.isoweekday()
    lessons = db.q("SELECT s.class_name, s.period, s.subject, s.teacher_id, t.name AS teacher "
                   "FROM schedule s JOIN teachers t ON t.id=s.teacher_id WHERE s.weekday=? "
                   "ORDER BY t.name, s.period", (wd,))
    taken = db.taken_periods(iso)
    selfm = db.self_att_map(iso)
    tstatus = {(tid, s): st for s in ("am", "pm") for tid, st in db.teacher_status_map(iso, s).items()}
    rows = [(r["teacher"], r["period"], PERIOD_TIME[r["period"]], r["class_name"], r["subject"],
             LABEL.get(selfm.get((r["teacher_id"], r["period"])), "—"),
             LABEL.get(tstatus.get((r["teacher_id"], SESSION_OF_PERIOD[r["period"]])), "—"),
             "បាន" if (r["class_name"], r["period"]) in taken else "មិនទាន់") for r in lessons]
    return {"title": f"គ្រូ តាមម៉ោងបង្រៀន {_kdate(iso)}", "subtitle": SCHOOL, "official": False,
            "header": ["គ្រូ", "ម៉ោង", "ពេលវេលា", "ថ្នាក់", "មុខវិជ្ជា", "គ្រូចុះវត្តមានខ្លួនឯង",
                       "វត្តមានគ្រូ (អ្នកគ្រប់គ្រង)", "ចុះអវត្តមានសិស្ស"],
            "rows": rows, "widths": [22, 6, 12, 8, 16, 14, 14, 12], "align_left": {0}}


def _absence_list(db, a, z, cls=None, title=None):
    rows = db.absences(a, z, cls=cls)
    return {"title": title or f"បញ្ជីសិស្សអវត្តមាន តាមម៉ោង {_kdate(a)}", "subtitle": SCHOOL, "official": False,
            "header": ["កាលបរិច្ឆេទ", "ថ្នាក់", "ល.រ", "ឈ្មោះសិស្ស", "ម៉ោង", "ពេលវេលា", "មុខវិជ្ជា", "គ្រូ", "ស្ថានភាព"],
            "rows": [(r["date"], r["class_name"], r["no"], r["name"], r["period"], PERIOD_TIME[r["period"]],
                      r["subject"], r["teacher"], LABEL[r["status"]]) for r in rows],
            "widths": [12, 7, 5, 24, 5, 12, 15, 20, 11], "align_left": {3, 7}}


def daily(db, d, cls=None, part=None, style="class"):
    """Daily report on the school's forms: form 1 for every class (this month, filled up to
    this day), form 2 (teachers' signature sheet of this day), then today's absences by hour."""
    iso = d.isoformat()
    if part == "teachers":                        # teachers only: signature sheet + lessons by hour
        return {"title": f"របាយការណ៍គ្រូប្រចាំថ្ងៃ {iso}", "file": f"daily_teachers_{iso}", "landscape": True,
                "sections": [_forms.teacher_section(db, d, style), teacher_lessons_day(db, d)]}
    classes = [cls] if cls else [c["name"] for c in db.classes()]
    sections = [_forms.student_section(db, c, d, d) for c in classes]
    if not cls and part is None:                  # no choice made: everything (older behaviour)
        sections.append(_forms.teacher_section(db, d))
        sections.append(teacher_lessons_day(db, d))
    sections.append(_absence_list(db, iso, iso, cls))
    tag = cls + "_" if cls else ("classes_" if part == "classes" else "")
    return {"title": f"របាយការណ៍សិស្សប្រចាំថ្ងៃ {iso}" if part == "classes" else f"របាយការណ៍ប្រចាំថ្ងៃ {iso}",
            "file": f"daily_{tag}{iso}", "landscape": True, "sections": sections}


def _full_marks(cols, mx):
    """'100' or '100 (គណិតវិទ្យា 150, អក្សរសាស្ត្រខ្មែរ 150)' for the columns shown."""
    odd = [f"{c} {ie.part_max(c, mx):g}" for c in cols if ie.part_max(c, mx) != mx]
    if odd and len(odd) == len(cols):
        return ", ".join(odd)
    return f"{mx:g}" + (f" ({', '.join(odd)})" if odd else "")


def my_scores(db, a, exam):
    """Scores a subject teacher entered for one class and exam (Khmer: three columns)."""
    parts = ie.score_parts(a["subject"])
    maps = {p: db.score_map(a["class_name"], p, exam["id"]) for p in parts}
    rows = [[i, s["name"], s["sex"]] + [maps[p].get(s["id"]) for p in parts]
            for i, s in enumerate(db.students(a["class_name"]), 1)]
    t = db.teacher(a["teacher_id"])
    return {"title": f"ពិន្ទុ {a['subject']} ថ្នាក់ {a['class_name']} {exam['name']}",
            "file": f"scores_{a['class_name']}_{a['id']}_{exam['id']}", "landscape": False,
            "sections": [{"title": f"តារាងពិន្ទុមុខវិជ្ជា {a['subject']} ថ្នាក់ទី {a['class_name']}",
                          "subtitle": f"{exam['name']} · ពិន្ទុពេញ {_full_marks(parts, exam['max_score'])} · គ្រូ {t['name'] if t else ''}",
                          "header": ["ល.រ", "គោត្តនាម និងនាម", "ភេទ"] + parts,
                          "rows": rows, "widths": [6, 40, 8] + [18] * len(parts), "align_left": {1},
                          "signatures": [("បានឃើញ និងឯកភាព", "នាយកសាលា"),
                                         (f"ធ្វើនៅ{SCHOOL} {_khdate(dt.date.today())}", "គ្រូមុខវិជ្ជា")]}]}


def monthly_teachers(db, ym, style="class", today=None):
    """Teachers only, the whole month: the day-1..31 grid, then the daily sheet of every school day."""
    first, last = (dt.date.fromisoformat(x) for x in _month_range(ym))
    upto = min(last, today or dt.date.today())
    school_days = {r["weekday"] for r in db.q("SELECT DISTINCT weekday FROM schedule")}
    sections = [teacher_grid(db, upto)]
    day = first
    while day <= upto:
        if day.isoweekday() in school_days:
            sections.append(_forms.teacher_section(db, day, style))
        day += dt.timedelta(days=1)
    return {"title": f"របាយការណ៍គ្រូប្រចាំខែ {_month_name(ym)}", "file": f"monthly_teachers_{ym}",
            "landscape": True, "sections": sections}


def monthly(db, ym, today=None):
    """Monthly report: form 1 for every class (whole month), form 2 for every school day of
    the month, the teachers' month grid and a summary by class."""
    first, last = (dt.date.fromisoformat(x) for x in _month_range(ym))
    upto = min(last, today or dt.date.today())
    sections = [_forms.student_section(db, c["name"], first, upto) for c in db.classes()]
    school_days = {r["weekday"] for r in db.q("SELECT DISTINCT weekday FROM schedule")}
    day = first
    while day <= upto:
        if day.isoweekday() in school_days:
            sections.append(_forms.teacher_section(db, day))
        day += dt.timedelta(days=1)
    sections.append(teacher_grid(db, upto))
    summary = []
    for c in db.classes():
        data, lessons = db.month_student_report(ym, c["name"])
        tot = {k: sum(cnt.get(k, 0) for _, cnt in data) for k in ("A", "L", "E")}
        summary.append((c["name"], len(data), lessons, tot["A"], tot["L"], tot["E"]))
    sections.append({"title": "សង្ខេបអវត្តមានសិស្សតាមថ្នាក់ (ម៉ោង)", "subtitle": f"{SCHOOL} · {_month_name(ym)}",
                     "header": ["ថ្នាក់", "ចំនួនសិស្ស", "ម៉ោងបានចុះ", "អវត្តមាន(ម៉ោង)", "មកយឺត", "សុំច្បាប់"],
                     "rows": summary, "widths": [10, 12, 12, 14, 10, 10]})
    sections.append(_absence_list(db, first.isoformat(), upto.isoformat(),
                                  title=f"បញ្ជីសិស្សអវត្តមាន តាមម៉ោង {_month_name(ym)}"))
    return {"title": f"របាយការណ៍ប្រចាំខែ {_month_name(ym)}", "file": f"monthly_{ym}",
            "landscape": True, "sections": sections}


def class_month(db, cls, ym):
    a, b = _month_range(ym)
    data, lessons = db.month_student_report(ym, cls)
    rows = [(i, s["name"], s["sex"], cnt.get("A", 0), cnt.get("L", 0), cnt.get("E", 0))
            for i, (s, cnt) in enumerate(data, 1)]
    detail = [(r["date"], r["no"], r["name"], r["period"], PERIOD_TIME[r["period"]], r["subject"],
               r["teacher"], LABEL[r["status"]]) for r in db.absences(a, b, cls=cls)]
    sub = f"{SCHOOL} · ថ្នាក់ {cls} · {_month_name(ym)} · ម៉ោងបានចុះ {lessons}"
    return {"title": f"អវត្តមានថ្នាក់ {cls} {_month_name(ym)}", "file": f"class_{cls}_{ym}",
            "landscape": False, "sections": [
                {"title": f"អវត្តមានថ្នាក់ {cls}", "subtitle": sub,
                 "header": ["ល.រ", "ឈ្មោះសិស្ស", "ភេទ", "អវត្តមាន", "មកយឺត", "សុំច្បាប់"],
                 "rows": rows, "widths": [6, 30, 6, 10, 10, 10]},
                {"title": "លម្អិត តាមម៉ោង", "subtitle": sub,
                 "header": ["កាលបរិច្ឆេទ", "ល.រ", "ឈ្មោះសិស្ស", "ម៉ោង", "ពេលវេលា", "មុខវិជ្ជា", "គ្រូ",
                            "ស្ថានភាព"],
                 "rows": detail, "widths": [12, 5, 24, 5, 12, 15, 20, 11]},
            ]}


def score_sheet(db, cls, exam):
    cols, data = db.score_sheet(cls, exam["id"])
    used = [c for c in cols if any(c in sc for _, sc in data)]
    n = len(used)
    rows = []
    for i, (s, sc) in enumerate(data, 1):
        has = n and any(sc.get(c) is not None for c in used)
        total = sum(sc.get(c, 0) or 0 for c in used)
        avg = round(total / n, 2) if has else None
        rows.append([i, s["name"], s["sex"]] + [sc.get(c) for c in cols] +
                    [round(total, 2) if has else None, avg])
    order = sorted((r[-1] for r in rows if r[-1] is not None), reverse=True)
    for r in rows:
        r.append(order.index(r[-1]) + 1 if r[-1] is not None else None)
    home = db.q1("SELECT name FROM teachers WHERE homeroom=?", (cls,))
    sub = (f"{SCHOOL} · {exam['name']} · ពិន្ទុពេញ {_full_marks(cols, exam['max_score'])}"
           + (f" · គ្រូបន្ទុកថ្នាក់ {home['name']}" if home else "")
           + f" · មធ្យមភាគ = សរុប ÷ {n} មុខវិជ្ជាដែលមានពិន្ទុ")
    return {"title": f"តារាងពិន្ទុ ថ្នាក់ {cls} {exam['name']}", "file": f"scores_{cls}_{exam['id']}",
            "landscape": True, "sections": [{
                "title": f"តារាងពិន្ទុ ថ្នាក់ {cls} · {exam['name']}", "subtitle": sub,
                "header": ["ល.រ", "ឈ្មោះសិស្ស", "ភេទ"] + cols + ["សរុប", "មធ្យមភាគ", "ចំណាត់ថ្នាក់"],
                "rows": rows, "widths": [4, 22, 4] + [8] * len(cols) + [8, 8, 8],
                "font_size": 6.5 if len(cols) > 17 else 7, "align_left": {1},
                "signatures": [("បានឃើញ និងឯកភាព", "នាយកសាលា"),
                               (f"ធ្វើនៅ{SCHOOL} {_khdate(dt.date.today())}", "គ្រូបន្ទុកថ្នាក់")]}]}


# ---------------------------------------------------------------- QR codes
def qr_svg(link):
    buf = io.BytesIO()
    segno.make(link, error="m").save(buf, kind="svg", scale=5, border=2, xmldecl=False,
                                     svgns=True, nl=False)
    return buf.getvalue().decode()


def qr_cards(db, start_link):
    """A4 sheet of cards (name, QR, code) for every teacher who has not linked yet."""
    teachers = [t for t in db.all_teachers() if not t["tg_id"]]
    pdf = _pdf._Doc("QR ភ្ជាប់គណនីគ្រូ", "P")
    pdf.set_auto_page_break(False)
    cols, w, h = 3, 63, 64
    for i, t in enumerate(teachers):
        if i % 12 == 0:
            pdf.add_page()
            pdf.set_font("muol", "", 11)
            pdf.cell(0, 7, f"{SCHOOL} · ស្កេន QR ដើម្បីភ្ជាប់គណនីគ្រូ", new_x="LMARGIN", new_y="NEXT")
        k = i % 12
        x, y = 10 + (k % cols) * (w + 1), 19 + (k // cols) * (h + 1)
        pdf.rect(x, y, w, h)
        buf = io.BytesIO()
        segno.make(start_link(t["link_code"]), error="m").save(buf, kind="png", scale=8, border=2)
        buf.seek(0)
        pdf.image(buf, x=x + (w - 42) / 2, y=y + 2, w=42, h=42)
        pdf.set_xy(x, y + 45)
        pdf.set_font("sr", "", 11)
        pdf.cell(w, 7, t["name"], align="C")
        pdf.set_xy(x, y + 53)
        pdf.set_font("sr", "", 9)
        pdf.cell(w, 6, f"លេខកូដ៖ {t['link_code']}", align="C")
    if not teachers:
        pdf.add_page()
        pdf.set_font("sr", "", 12)
        pdf.cell(0, 10, "គ្រូទាំងអស់បានភ្ជាប់គណនីរួចហើយ")
    return bytes(pdf.output())


# ---------------------------------------------------------------- timetables
def _hr(t):
    h = int(t.split(":")[0])
    return str(h - 12 if h > 12 else h).translate(KH_DIGITS)


def _hours(p):
    """Period 1 -> '៧-៨' (afternoon: 13:00-14:00 -> '១-២', as on the paper forms)."""
    a, b = PERIOD_TIME[p].split("-")
    return f"{_hr(a)}-{_hr(b)}"


SESSION_NAME = {"am": "ព្រឹក", "pm": "រសៀល"}


def _tt_section(title, sheet, cell):
    """One timetable page: a merged 'ព្រឹក ៧-១១' / 'រសៀល ១-៥' band before each session, then its
    hours (rows) x Monday..Saturday (columns). cell(weekday, period) -> text."""
    rows, last = [], None
    for p in sorted(PERIOD_TIME):
        ses = SESSION_OF_PERIOD.get(p)
        if ses != last:
            ps = [q for q in sorted(PERIOD_TIME) if SESSION_OF_PERIOD.get(q) == ses]
            rows.append({"sep": f"{SESSION_NAME.get(ses, '')} {_hr(PERIOD_TIME[ps[0]].split('-')[0])}-"
                                f"{_hr(PERIOD_TIME[ps[-1]].split('-')[1])}"})
            last = ses
        rows.append([_hours(p)] + [cell(w, p) for w in WEEKDAYS])
    return {"title": title, "sheet": sheet, "subtitle": SCHOOL, "header": ["ម៉ោង"] + list(WEEKDAYS.values()),
            "rows": rows, "widths": [14] + [26] * len(WEEKDAYS), "font_size": 8.5}


def _class_tt(db, cls):
    tt = db.class_timetable(cls)

    def cell(w, p):
        c = tt.get(w, {}).get(p)
        if not c:
            return ""
        return c["subject"] + (f"\n({c['teacher']})" if c["teacher"] else "")
    return _tt_section(f"កាលវិភាគថ្នាក់ {cls}", cls, cell)


def _teacher_tt(db, t):
    tt = db.teacher_timetable(t["id"])

    def cell(w, p):
        return " / ".join(f"{x['class']} {x['subject']}" for x in tt.get(w, {}).get(p, []))
    return _tt_section(f"កាលវិភាគគ្រូ {t['name']}", t["name"], cell), bool(tt)


def timetable(db, scope, cls=None, teacher=None):
    """scope: class (one) | classes (all) | teachers (all) | me (one teacher row)."""
    if scope == "class":
        return {"title": f"កាលវិភាគថ្នាក់ {cls}", "file": f"timetable_{cls}", "landscape": True,
                "sections": [_class_tt(db, cls)]}
    if scope == "classes":
        return {"title": "កាលវិភាគគ្រប់ថ្នាក់", "file": "timetable_classes", "landscape": True,
                "sections": [_class_tt(db, c["name"]) for c in db.classes()]}
    if scope == "me":
        return {"title": f"កាលវិភាគ {teacher['name']}", "file": f"timetable_{teacher['id']}", "landscape": True,
                "sections": [_teacher_tt(db, teacher)[0]]}
    secs = [x for x, has in (_teacher_tt(db, t) for t in _forms.staff_order(db.all_teachers())) if has]
    return {"title": "កាលវិភាគគ្រូទាំងអស់", "file": "timetable_teachers", "landscape": True, "sections": secs}


# ---------------------------------------------------------------- renderers
def to_pdf(rep):
    return _pdf.build_pdf(rep["title"], rep["sections"], landscape=rep.get("landscape", False))


def to_xlsx(rep):
    """One sheet per section. Titles in Khmer OS Muol Light, text in Khmer OS Siemreap
    (the fonts Cambodian school computers use)."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    used = set()
    body = Font(name=BODY_FONT, size=10)
    border = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
    for sec in rep["sections"]:
        if sec.get("draw_xlsx"):                      # a school form drawn by _forms
            sec["draw_xlsx"](wb)
            continue
        name = re.sub(r"[\[\]:*?/\\]", "", sec.get("sheet") or sec["title"])[:31] or "Sheet"
        while name in used:
            name = name[:28] + str(len(used))
        used.add(name)
        ws = wb.create_sheet(name)
        ncol = len(sec["header"])
        last = openpyxl.utils.get_column_letter(ncol)
        r = 1
        if sec.get("official", True):
            for text in ("ព្រះរាជាណាចក្រកម្ពុជា", "ជាតិ សាសនា ព្រះមហាក្សត្រ"):
                ws.cell(r, 1, text).font = Font(name=TITLE_FONT, size=11)
                ws.merge_cells(f"A{r}:{last}{r}")
                ws.cell(r, 1).alignment = Alignment(horizontal="center")
                r += 1
            ws.cell(r, 1, SCHOOL).font = Font(name=TITLE_FONT, size=10)
            r += 1
        ws.cell(r, 1, sec["title"]).font = Font(name=TITLE_FONT, size=12)
        ws.merge_cells(f"A{r}:{last}{r}")
        ws.cell(r, 1).alignment = Alignment(horizontal="center")
        r += 1
        if sec.get("subtitle"):
            ws.cell(r, 1, sec["subtitle"]).font = body
            ws.merge_cells(f"A{r}:{last}{r}")
            ws.cell(r, 1).alignment = Alignment(horizontal="center")
            r += 1
        head = r + 1
        for j, h in enumerate(sec["header"], 1):
            cell = ws.cell(head, j, h)
            cell.font = Font(name=BODY_FONT, size=10, bold=True)
            cell.fill = HEAD_FILL
            cell.alignment = Alignment(wrap_text=True, horizontal="center", vertical="center")
            cell.border = border
        shade = set(sec.get("shade_cols") or ())
        left = set(sec.get("align_left") or ())
        grey = PatternFill("solid", fgColor="EBEBEB")
        for i, row in enumerate(sec["rows"], head + 1):
            if isinstance(row, dict):                     # a merged band across the whole row
                ws.merge_cells(start_row=i, start_column=1, end_row=i, end_column=ncol)
                c = ws.cell(i, 1, row["sep"])
                c.font = Font(name=BODY_FONT, size=10, bold=True)
                c.alignment = Alignment(horizontal="center", vertical="center")
                for j in range(1, ncol + 1):
                    ws.cell(i, j).fill = grey
                    ws.cell(i, j).border = border
                continue
            for j, v in enumerate(row):
                cell = ws.cell(i, j + 1, v)
                cell.font = body
                cell.border = border
                cell.alignment = Alignment(horizontal="left" if j in left else "center", vertical="center",
                                           wrap_text=isinstance(v, str) and "\n" in v)
                if j in shade:
                    cell.fill = grey
        end = head + len(sec["rows"]) + 2
        for k, lines in enumerate(sec.get("signatures") or []):
            col = 2 if k == 0 else max(ncol - 6, 4)
            for n, line in enumerate(lines):
                c = ws.cell(end + n, col, line)
                c.font = Font(name=TITLE_FONT if n == len(lines) - 1 else BODY_FONT, size=10)
        for i, wdt in enumerate(sec.get("widths") or []):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i + 1)].width = wdt * 1.1 + 2
        ws.freeze_panes = ws.cell(head + 1, 3 if ncol > 10 else 1)
        ws.page_setup.orientation = "landscape" if rep.get("landscape") else "portrait"
        ws.page_setup.fitToWidth = 1
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToHeight = 0
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


__all__ = ["daily", "monthly_teachers", "my_scores", "teacher_grid", "monthly", "class_month", "score_sheet", "qr_svg", "qr_cards", "to_pdf",
           "to_xlsx", "STATUSES"]
