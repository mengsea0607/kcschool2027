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

import _excel as ie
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
def daily(db, d):
    iso, wd = d.isoformat(), d.isoweekday()
    lessons = db.q("SELECT s.class_name, s.period, s.subject, s.teacher_id, t.name AS teacher "
                   "FROM schedule s LEFT JOIN teachers t ON t.id=s.teacher_id WHERE s.weekday=?", (wd,))
    taken = db.taken_periods(iso)
    absent = db.absences(iso, iso)

    per_class = {}
    for r in lessons:
        c = per_class.setdefault(r["class_name"], {"lessons": 0, "taken": 0, "A": 0, "L": 0, "E": 0,
                                                   "students": set()})
        c["lessons"] += 1
        c["taken"] += (r["class_name"], r["period"]) in taken
    for r in absent:
        c = per_class.setdefault(r["class_name"], {"lessons": 0, "taken": 0, "A": 0, "L": 0, "E": 0,
                                                   "students": set()})
        c[r["status"]] += 1
        if r["status"] == "A":
            c["students"].add(r["student_id"])
    summary = [(cls, len(db.students(cls)), v["lessons"], v["taken"], len(v["students"]),
                v["A"], v["L"], v["E"])
               for cls, v in sorted(per_class.items(), key=lambda kv: ie.class_sort_key(kv[0]))]

    detail = [(r["class_name"], r["no"], r["name"], r["period"], PERIOD_TIME[r["period"]],
               r["subject"], r["teacher"], LABEL[r["status"]]) for r in absent]

    tstatus = {}
    for s in ("am", "pm"):
        for tid, st in db.teacher_status_map(iso, s).items():
            tstatus[(tid, s)] = st
    selfm = db.self_att_map(iso)
    teach = sorted((r for r in lessons if r["teacher_id"]),
                   key=lambda r: (r["teacher"], r["period"]))
    teacher_rows = [(r["teacher"], r["period"], PERIOD_TIME[r["period"]], r["class_name"], r["subject"],
                     LABEL.get(selfm.get((r["teacher_id"], r["period"])), "—"),
                     LABEL.get(tstatus.get((r["teacher_id"], SESSION_OF_PERIOD[r["period"]])), "—"),
                     "✔" if (r["class_name"], r["period"]) in taken else "✘") for r in teach]
    sub = f"{SCHOOL} · {_kdate(iso)}"
    return {"title": f"របាយការណ៍ប្រចាំថ្ងៃ {iso}", "file": f"daily_{iso}", "landscape": True,
            "sections": [
                {"title": "សង្ខេបអវត្តមានសិស្សតាមថ្នាក់", "subtitle": sub,
                 "header": ["ថ្នាក់", "ចំនួនសិស្ស", "ម៉ោងសិក្សា", "ម៉ោងបានចុះ", "សិស្សអវត្តមាន",
                            "អវត្តមាន(ម៉ោង)", "មកយឺត", "សុំច្បាប់"],
                 "rows": summary, "widths": [10, 12, 12, 12, 14, 14, 10, 10]},
                {"title": "បញ្ជីសិស្សអវត្តមាន មកយឺត សុំច្បាប់", "subtitle": sub,
                 "header": ["ថ្នាក់", "ល.រ", "ឈ្មោះសិស្ស", "ម៉ោង", "ពេលវេលា", "មុខវិជ្ជា", "គ្រូ",
                            "ស្ថានភាព"],
                 "rows": detail, "widths": [8, 6, 26, 6, 13, 16, 22, 12]},
                {"title": "គ្រូ តាមម៉ោងបង្រៀន", "subtitle": sub + " · ✔ = បានចុះអវត្តមានសិស្ស",
                 "header": ["គ្រូ", "ម៉ោង", "ពេលវេលា", "ថ្នាក់", "មុខវិជ្ជា", "គ្រូចុះវត្តមានខ្លួនឯង",
                            "វត្តមានគ្រូ (អ្នកគ្រប់គ្រង)", "ចុះអវត្តមានសិស្ស"],
                 "rows": teacher_rows, "widths": [22, 6, 12, 8, 16, 14, 14, 12]},
            ]}


def monthly(db, ym):
    a, b = _month_range(ym)
    absent = db.absences(a, b)
    summary, students = [], []
    for c in db.classes():
        data, lessons = db.month_student_report(ym, c["name"])
        tot = {k: sum(cnt.get(k, 0) for _, cnt in data) for k in ("A", "L", "E")}
        summary.append((c["name"], len(data), lessons, tot["A"], tot["L"], tot["E"]))
        students += [(c["name"], s["no"], s["name"], cnt.get("A", 0), cnt.get("L", 0), cnt.get("E", 0))
                     for s, cnt in data if any(cnt.get(k) for k in ("A", "L", "E"))]
    detail = [(r["date"], r["class_name"], r["no"], r["name"], r["period"], PERIOD_TIME[r["period"]],
               r["subject"], r["teacher"], LABEL[r["status"]]) for r in absent]
    trows = [(r["date"], SESS[r["session"]], r["name"], LABEL[r["status"]]) for r in db.q(
        "SELECT a.date, a.session, t.name, a.status FROM teacher_att a JOIN teachers t "
        "ON t.id=a.teacher_id WHERE a.date LIKE ? AND a.status<>'P' ORDER BY a.date, a.session, t.name",
        (ym + "%",))]
    sub = f"{SCHOOL} · {_month_name(ym)}"
    return {"title": f"របាយការណ៍អវត្តមាន {_month_name(ym)}", "file": f"monthly_{ym}",
            "landscape": True, "sections": [
                {"title": "សង្ខេបតាមថ្នាក់", "subtitle": sub,
                 "header": ["ថ្នាក់", "ចំនួនសិស្ស", "ម៉ោងបានចុះ", "អវត្តមាន(ម៉ោង)", "មកយឺត", "សុំច្បាប់"],
                 "rows": summary, "widths": [10, 12, 12, 14, 10, 10]},
                {"title": "សិស្សដែលមានអវត្តមាន", "subtitle": sub,
                 "header": ["ថ្នាក់", "ល.រ", "ឈ្មោះសិស្ស", "អវត្តមាន", "មកយឺត", "សុំច្បាប់"],
                 "rows": students, "widths": [8, 6, 28, 10, 10, 10]},
                {"title": "លម្អិត តាមម៉ោង", "subtitle": sub,
                 "header": ["កាលបរិច្ឆេទ", "ថ្នាក់", "ល.រ", "ឈ្មោះសិស្ស", "ម៉ោង", "ពេលវេលា", "មុខវិជ្ជា",
                            "គ្រូ", "ស្ថានភាព"],
                 "rows": detail, "widths": [12, 7, 5, 24, 5, 12, 15, 20, 11]},
                {"title": "គ្រូអវត្តមាន មកយឺត សុំច្បាប់", "subtitle": sub,
                 "header": ["កាលបរិច្ឆេទ", "ពេល", "គ្រូ", "ស្ថានភាព"],
                 "rows": trows, "widths": [14, 10, 28, 14]},
            ]}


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
    sub = (f"{SCHOOL} · {exam['name']} · ពិន្ទុពេញ {exam['max_score']:g}"
           + (f" · គ្រូបន្ទុកថ្នាក់ {home['name']}" if home else "")
           + f" · មធ្យមភាគ = សរុប ÷ {n} មុខវិជ្ជាដែលមានពិន្ទុ")
    return {"title": f"តារាងពិន្ទុ ថ្នាក់ {cls} {exam['name']}", "file": f"scores_{cls}_{exam['id']}",
            "landscape": True, "sections": [{
                "title": f"តារាងពិន្ទុ ថ្នាក់ {cls} · {exam['name']}", "subtitle": sub,
                "header": ["ល.រ", "ឈ្មោះសិស្ស", "ភេទ"] + cols + ["សរុប", "មធ្យមភាគ", "ចំណាត់ថ្នាក់"],
                "rows": rows, "widths": [4, 22, 4] + [8] * len(cols) + [8, 8, 8],
                "font_size": 6.5 if len(cols) > 17 else 7}]}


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
            pdf.set_font("kh", "B", 12)
            pdf.cell(0, 7, f"{SCHOOL} · ស្កេន QR ដើម្បីភ្ជាប់គណនីគ្រូ", new_x="LMARGIN", new_y="NEXT")
        k = i % 12
        x, y = 10 + (k % cols) * (w + 1), 19 + (k // cols) * (h + 1)
        pdf.rect(x, y, w, h)
        buf = io.BytesIO()
        segno.make(start_link(t["link_code"]), error="m").save(buf, kind="png", scale=8, border=2)
        buf.seek(0)
        pdf.image(buf, x=x + (w - 42) / 2, y=y + 2, w=42, h=42)
        pdf.set_xy(x, y + 45)
        pdf.set_font("kh", "B", 11)
        pdf.cell(w, 7, t["name"], align="C")
        pdf.set_xy(x, y + 53)
        pdf.set_font("kh", "", 9)
        pdf.cell(w, 6, f"លេខកូដ៖ {t['link_code']}", align="C")
    if not teachers:
        pdf.add_page()
        pdf.set_font("kh", "", 12)
        pdf.cell(0, 10, "គ្រូទាំងអស់បានភ្ជាប់គណនីរួចហើយ")
    return bytes(pdf.output())


# ---------------------------------------------------------------- renderers
def to_pdf(rep):
    return _pdf.build_pdf(rep["title"], rep["sections"], landscape=rep.get("landscape", False))


def to_xlsx(rep):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    used = set()
    for sec in rep["sections"]:
        name = re.sub(r"[\[\]:*?/\\]", "", sec["title"])[:31] or "Sheet"
        while name in used:
            name = name[:29] + str(len(used))
        used.add(name)
        ws = wb.create_sheet(name)
        ws.append([sec["title"]])
        ws["A1"].font = Font(bold=True, size=13)
        ws.append([sec.get("subtitle", "")])
        ws.append([])
        ws.append(sec["header"])
        for cell in ws[4]:
            cell.font = Font(bold=True)
            cell.fill = HEAD_FILL
            cell.alignment = Alignment(wrap_text=True, horizontal="center", vertical="center")
            cell.border = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
        for r in sec["rows"]:
            ws.append(list(r))
        for row in ws.iter_rows(min_row=5):
            for cell in row:
                cell.border = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
        for i, wdt in enumerate(sec.get("widths") or []):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i + 1)].width = wdt * 1.1 + 2
        ws.freeze_panes = "C5" if len(sec["header"]) > 10 else "A5"
        ws.page_setup.orientation = "landscape" if rep.get("landscape") else "portrait"
        ws.page_setup.fitToWidth = 1
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


__all__ = ["daily", "monthly", "class_month", "score_sheet", "qr_svg", "qr_cards", "to_pdf",
           "to_xlsx", "STATUSES"]
