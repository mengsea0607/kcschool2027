"""The school's own paper forms, filled from the data (PDF and Excel):

  Form 1 (students): one class, one month - ល.រ | គោត្តនាម និងនាម | ភេទ | 1-31 | ច្បាប់ | ឥ.ច្បាប់
  Form 2 (teachers): one day - signature sheet of civil servants by teaching hour
"""
import calendar
import re
import datetime as dt

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from _db import MONTHS, PERIOD_TIME, SESSION_OF_PERIOD, WEEKDAYS
from _pdf import BODY_FONT, TITLE_FONT

SCHOOL = "វិទ្យាល័យក្រូចឆ្មារ"
OFFICE = "ការិយាល័យអប់រំយុវជននិងកីឡាស្រុកក្រូចឆ្មារ"
TOWN = "ក្រូចឆ្មារ"
SCHOOL_YEAR_START_MONTH = 10            # school year 2026-2027 starts in October 2026
KH = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
MARK = {"A": "A", "E": "P"}               # cells: A = absent, P = permission (ច្បាប់)
TMARK = {"P": "មក", "L": "យឺត", "E": "P", "A": "A"}
SEX = {"ប": "ប្រុស", "ស": "ស្រី"}
STAFF_RANK = {"នាយក": 0, "នាយករង": 1, "នាយិការង": 1, "លេខា": 2}
NOT_A_JOB = {"", "ប្រធានក្រុម", "អនុប្រធាន"}   # group leaders teach: their job is បង្រៀន
SHADE, DARK = (232, 232, 232), (190, 190, 190)

XL_TITLE = "Khmer OS Muol Light"
XL_BODY = "Khmer OS Siemreap"
THIN = Side(style="thin", color="000000")
BOX = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)


def kh(x):
    return str(x).translate(KH)


def school_year(d):
    y = d.year if d.month >= SCHOOL_YEAR_START_MONTH else d.year - 1
    return f"{kh(y)}-{kh(y + 1)}"


def kdate(d):
    return f"ថ្ងៃទី{kh(d.day)} ខែ{MONTHS[d.month]} ឆ្នាំ{kh(d.year)}"


def hour_label(p):
    """'13:00-14:00' -> '1->2' as on the paper form."""
    a, b = (int(x.split(":")[0]) for x in PERIOD_TIME[p].split("-"))
    f = lambda h: h - 12 if h > 12 else h
    return f"{f(a)}->{f(b)}"


def job(t):
    return "បង្រៀន" if (t["role"] or "") in NOT_A_JOB else t["role"]


def staff_order(teachers):
    return sorted(teachers, key=lambda t: (t["ord"] if t["ord"] is not None else 1000,
                                           STAFF_RANK.get(t["role"] or "", 9), t["id"]))


# ================================================================ data
def student_form_data(db, cls, d, upto):
    """Rows for form 1. d: any day in the month; upto: last day to fill."""
    days = calendar.monthrange(d.year, d.month)[1]
    first = d.replace(day=1)
    marks = db.student_day_marks(cls, first.isoformat(), upto.isoformat())
    rows = []
    for i, s in enumerate(db.students(cls), 1):
        m = marks.get(s["id"], {})
        rows.append({"no": i, "name": s["name"], "sex": s["sex"] or "",
                     "days": {x: MARK[v] for x, v in m.items()},
                     "E": sum(1 for v in m.values() if v == "E"), "A": sum(1 for v in m.values() if v == "A")})
    girls = sum(1 for s in db.students(cls) if s["sex"] == "ស")
    sundays = {x for x in range(1, days + 1) if dt.date(d.year, d.month, x).isoweekday() == 7}
    return {"cls": cls, "d": d, "days": days, "sundays": sundays, "rows": rows, "girls": girls}


SUB = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
FREE = "ទំ"                                # free hour (ម៉ោងទំនេរ) of a teaching teacher


def code_label(code, cls):
    """Schedule code + class as on the school's sheet: 'k1' + '12D' -> 'K₁12D', 'ag4' + '8B' -> 'Ag₄8B'."""
    m = re.match(r"([a-z]+)(.*)", (code or "").lower())
    if not m:
        return cls
    return m.group(1).capitalize() + m.group(2).translate(SUB) + cls


def teacher_form_data(db, d, style="class"):
    """Rows of the daily teacher sheet. style: 'class' -> the class name in each lesson cell,
    'code' -> subject code + class (K₁12D). Teachers without a lesson that day are left out (office staff stay); a
    teaching teacher (not office staff) gets 'ទំ' in the hours of the day with no lesson."""
    iso, wd = d.isoformat(), d.isoweekday()
    rows_db = db.q("SELECT teacher_id, period, class_name, code FROM schedule WHERE weekday=?", (wd,))
    lessons = {(r["teacher_id"], r["period"]): (r["class_name"], r["code"]) for r in rows_db if r["teacher_id"]}
    active = {r["period"] for r in rows_db}                      # hours the school teaches that day
    selfm = db.self_att_map(iso)
    sess = {(tid, s): st for s in ("am", "pm") for tid, st in db.teacher_status_map(iso, s).items()}
    leave = {r["teacher_id"]: r["reason"] for r in db.q(
        "SELECT teacher_id, reason FROM leave_requests WHERE status='approved' AND date_from<=? AND date_to>=?",
        (iso, iso))}
    rows, absent, excused = [], 0, 0
    for t in staff_order(db.all_teachers()):
        tid = t["id"]
        teaches = any((tid, p) in lessons for p in PERIOD_TIME)
        marked = tid in leave or any(v != "P" for (x, _), v in {**sess, **selfm}.items() if x == tid)
        office = job(t) != "បង្រៀន"
        if not teaches and not marked and not office:            # a teacher with no lesson today: not listed
            continue                                             # (office staff are on every day's sheet)
        cells, late = {}, 0
        for p in sorted(PERIOD_TIME):
            st = selfm.get((tid, p)) or sess.get((tid, SESSION_OF_PERIOD[p]))
            if tid in leave and not st:
                st = "E"
            if (tid, p) in lessons:
                cls, code = lessons[(tid, p)]
                hint = code_label(code, cls) if style == "code" else cls
                cells[p] = (TMARK[st], False) if st else (hint, True)    # True: grey hint
            elif not teaches and st and st != "P":
                cells[p] = (TMARK[st], False)
            elif teaches and not office and p in active:
                cells[p] = (FREE, False)
            late += st == "L" and (tid, p) in lessons
        sts = {v for (x, _), v in sess.items() if x == tid} | {v for (x, _), v in selfm.items() if x == tid}
        is_e, is_a = tid in leave or "E" in sts, "A" in sts
        absent += is_e or is_a
        excused += is_e
        rows.append({"no": len(rows) + 1, "name": t["name"], "sex": SEX.get(t["sex"] or "", t["sex"] or ""),
                     "job": job(t), "cells": cells, "late": late or "", "letter": "មាន" if tid in leave else "",
                     "other": (leave.get(tid) or "")[:22] if tid in leave else ("ឥតច្បាប់" if is_a else "")})
    return {"d": d, "rows": rows, "absent": absent, "excused": excused}


# ================================================================ PDF
def _cell(pdf, x, y, w, h, text="", font=BODY_FONT, size=7, fill=None, align="C", grey=False):
    if fill:
        pdf.set_fill_color(*fill)
    pdf.set_xy(x, y)
    pdf.set_font(font, "", size)
    if grey:
        pdf.set_text_color(150, 150, 150)
    pdf.cell(w, h, str(text), border=1, align=align, fill=bool(fill))
    pdf.set_text_color(0, 0, 0)


def student_form_pdf(pdf, data):
    """Letter portrait, like the school's template (one page per class)."""
    pdf.add_page(orientation="P", format="letter")
    d, L = data["d"], 10
    W = pdf.w - 2 * L
    cols = [7, 34, 7] + [4.1] * 31 + [10, 10]
    pdf.set_font(TITLE_FONT, "", 10)
    pdf.set_xy(L, 9)
    pdf.cell(W / 2, 7, SCHOOL)
    pdf.cell(W / 2, 7, f"អវត្តមានខែ{MONTHS[d.month]} ឆ្នាំ{kh(d.year)}", align="R")
    pdf.set_xy(L, 16)
    pdf.cell(W / 2, 7, f"ថ្នាក់ទី{data['cls']}")
    pdf.cell(W / 2, 7, f"ឆ្នាំសិក្សា {school_year(d)}", align="R")
    y, hh = 25, 7
    x = L
    heads = ["ល.រ", "គោត្តនាម និងនាម", "ភេទ"] + [str(i) for i in range(1, 32)] + ["ច្បាប់", "ឥ.ច្បាប់"]
    for j, (w, t) in enumerate(zip(cols, heads)):
        f = TITLE_FONT if j < 3 or j > 33 else BODY_FONT
        _cell(pdf, x, y, w, hh, t, font=f, size=6.5 if j < 3 or j > 33 else 6.5)
        x += w
    n = max(len(data["rows"]), 1)
    rh = min(5.0, (pdf.h - 18 - (y + hh)) / n)
    y += hh
    for r in data["rows"]:
        x = L
        vals = [r["no"], r["name"], r["sex"]] + [r["days"].get(i, "") for i in range(1, 32)] + [r["E"] or "", r["A"] or ""]
        for j, (w, v) in enumerate(zip(cols, vals)):
            day = j - 2
            fill = DARK if 1 <= day <= 31 and day > data["days"] else (SHADE if day in data["sundays"] else None)
            _cell(pdf, x, y, w, rh, v, size=6.5, fill=fill, align="L" if j == 1 else "C")
            x += w
        y += rh
    pdf.set_xy(L + 40, y + 2)
    pdf.set_font(BODY_FONT, "", 9)
    pdf.cell(0, 6, f"សិស្សសរុប   {kh(len(data['rows']))}  នាក់        ស្រី   {kh(data['girls'])}  នាក់")


def teacher_form_pdf(pdf, data):
    """A4 portrait daily signature sheet, like the school's template."""
    pdf.add_page(orientation="P", format="A4")
    d, L = data["d"], 10
    W = pdf.w - 2 * L
    pdf.set_font(TITLE_FONT, "", 10)
    pdf.set_xy(pdf.w - L - 75, 8)
    pdf.cell(75, 6, "ព្រះរាជាណាចក្រកម្ពុជា", align="C")
    pdf.set_xy(pdf.w - L - 75, 14)
    pdf.cell(75, 6, "ជាតិ សាសនា ព្រះមហាក្សត្រ", align="C")
    mid = pdf.w - L - 37.5
    pdf.line(mid - 10, 21.5, mid + 10, 21.5)
    pdf.set_font(TITLE_FONT, "", 8)
    pdf.set_xy(L, 19)
    pdf.cell(90, 5, OFFICE)
    pdf.set_xy(L, 24)
    pdf.cell(90, 5, "វិទ្យាល័យ ក្រូចឆ្មារ")
    pdf.set_font(TITLE_FONT, "", 11)
    pdf.set_xy(L, 30)
    pdf.cell(W, 7, f"បញ្ជីសម្រង់អវត្តមានប្រចាំថ្ងៃរបស់មន្ត្រីរាជការស៊ីវិលក្នុងខែ{MONTHS[d.month]}", align="C")
    pdf.set_font(TITLE_FONT, "", 9)
    pdf.set_xy(L, 37)
    pdf.cell(W, 6, f"ថ្ងៃ{WEEKDAYS.get(d.isoweekday(), 'អាទិត្យ')} ទី{kh(d.day)} ខែ{MONTHS[d.month]} ឆ្នាំ{kh(d.year)}", align="C")
    # header: 3 rows
    cw = {"no": 7, "name": 33, "sex": 9, "job": 15, "p": 9.5, "early": 11, "late": 11, "letter": 8, "other": 20}
    y0, h = 45, 5
    x = L
    for key, text in (("no", "ល.រ"), ("name", "គោត្តនាម និង នាម"), ("sex", "ភេទ"), ("job", "តួនាទី")):
        _cell(pdf, x, y0, cw[key], 3 * h, text, font=TITLE_FONT, size=7)
        x += cw[key]
    xp = x
    _cell(pdf, xp, y0, cw["p"] * 8, h, "ហត្ថលេខា", font=TITLE_FONT, size=7)
    _cell(pdf, xp, y0 + h, cw["p"] * 4, h, "ព្រឹក", font=TITLE_FONT, size=7)
    _cell(pdf, xp + cw["p"] * 4, y0 + h, cw["p"] * 4, h, "ល្ងាច", font=TITLE_FONT, size=7)
    for i, p in enumerate(sorted(PERIOD_TIME)):
        _cell(pdf, xp + i * cw["p"], y0 + 2 * h, cw["p"], h, hour_label(p), font="lat", size=6.5)
    x = xp + cw["p"] * 8
    for key, text in (("early", "ចេញមុន"), ("late", "មកយឺត")):
        _cell(pdf, x, y0, cw[key], 3 * h, text, font=TITLE_FONT, size=7)
        x += cw[key]
    _cell(pdf, x, y0, cw["letter"], 3 * h, "")
    with pdf.rotation(90, x + cw["letter"] / 2, y0 + 1.5 * h):
        pdf.set_font(TITLE_FONT, "", 6.5)
        pdf.set_xy(x + cw["letter"] / 2 - 7.5, y0 + 1.5 * h - 2.5)
        pdf.cell(15, 5, "លិខិតបញ្ជាក់", align="C")
    x += cw["letter"]
    _cell(pdf, x, y0, cw["other"], 3 * h, "ផ្សេងៗ", font=TITLE_FONT, size=7)
    # rows
    rows = data["rows"]
    y = y0 + 3 * h
    rh = max(4.0, min(5.0, (pdf.h - 10 - 34 - y) / max(len(rows), 1)))
    for r in rows:
        if y + rh > pdf.h - 12:
            pdf.add_page(orientation="P", format="A4")
            y = 12
        x = L
        for key, v, al in (("no", r["no"], "C"), ("name", r["name"], "L"), ("sex", r["sex"], "C"), ("job", r["job"], "C")):
            _cell(pdf, x, y, cw[key], rh, v, size=6.5, align=al)
            x += cw[key]
        for p in sorted(PERIOD_TIME):
            text, grey = r["cells"].get(p, ("", False))
            _cell(pdf, x, y, cw["p"], rh, text, size=6, grey=grey)
            x += cw["p"]
        for key in ("early", "late", "letter", "other"):
            v = {"early": "", "late": r["late"], "letter": r["letter"], "other": r["other"]}[key]
            _cell(pdf, x, y, cw[key], rh, v, size=6)
            x += cw[key]
        y += rh
    # footer
    if y + 30 > pdf.h - 8:
        pdf.add_page(orientation="P", format="A4")
        y = 12
    pdf.set_font(BODY_FONT, "", 8.5)
    pdf.set_xy(pdf.w - L - 80, y + 2)
    pdf.cell(80, 5, f"{TOWN},{kdate(d)}", align="C")
    pdf.set_font(TITLE_FONT, "", 9)
    pdf.set_xy(pdf.w - L - 80, y + 7)
    pdf.cell(80, 6, "នាយកសាលា", align="C")
    pdf.set_font(BODY_FONT, "", 8.5)
    for i, (label, n) in enumerate((("អវត្តមានសរុប", data["absent"]), ("មានច្បាប់", data["excused"]),
                                    ("ទំនេរគ្មានបៀវត្សន៍", None), ("ផ្សេងៗ", None))):
        pdf.set_xy(L + 18, y + 4 + i * 6)
        pdf.cell(60, 5, f"{label}{'.' * 6} {kh(n) if n is not None else '......'}  នាក់")


# ================================================================ Excel
def _xl(ws, r, c, v, title=False, size=9, border=True, align="center", fill=None, rotate=0, grey=False):
    cell = ws.cell(r, c, v)
    cell.font = Font(name=XL_TITLE if title else XL_BODY, size=size, color="999999" if grey else None)
    cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True, text_rotation=rotate)
    if border:
        cell.border = BOX
    if fill:
        cell.fill = PatternFill("solid", fgColor=fill)
    return cell


def _merge(ws, r1, c1, r2, c2):
    ws.merge_cells(start_row=r1, start_column=c1, end_row=r2, end_column=c2)
    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            ws.cell(r, c).border = BOX


def student_form_xlsx(wb, data):
    d = data["d"]
    ws = wb.create_sheet(f"អវត្តមាន {data['cls']}"[:31])
    last = 3 + 31 + 2
    _xl(ws, 1, 1, SCHOOL, title=True, size=10, border=False, align="left")
    _xl(ws, 1, 20, f"អវត្តមានខែ{MONTHS[d.month]} ឆ្នាំ{kh(d.year)}", title=True, size=10, border=False, align="right")
    ws.merge_cells(start_row=1, start_column=20, end_row=1, end_column=last)
    _xl(ws, 2, 1, f"ថ្នាក់ទី{data['cls']}", title=True, size=10, border=False, align="left")
    _xl(ws, 2, 20, f"ឆ្នាំសិក្សា {school_year(d)}", title=True, size=10, border=False, align="right")
    ws.merge_cells(start_row=2, start_column=20, end_row=2, end_column=last)
    heads = ["ល.រ", "គោត្តនាម និងនាម", "ភេទ"] + list(range(1, 32)) + ["ច្បាប់", "ឥ.ច្បាប់"]
    for j, t in enumerate(heads, 1):
        _xl(ws, 4, j, t, title=j <= 3 or j > 34, size=8)
    for i, r in enumerate(data["rows"], 5):
        vals = [r["no"], r["name"], r["sex"]] + [r["days"].get(x, "") for x in range(1, 32)] + [r["E"] or None, r["A"] or None]
        for j, v in enumerate(vals, 1):
            day = j - 3
            fill = "BEBEBE" if 1 <= day <= 31 and day > data["days"] else ("E8E8E8" if day in data["sundays"] else None)
            _xl(ws, i, j, v, size=8, align="left" if j == 2 else "center", fill=fill)
    end = 5 + len(data["rows"])
    _xl(ws, end + 1, 2, f"សិស្សសរុប   {kh(len(data['rows']))} នាក់      ស្រី   {kh(data['girls'])} នាក់", border=False, align="left")
    ws.column_dimensions["A"].width = 4.5
    ws.column_dimensions["B"].width = 22
    ws.column_dimensions["C"].width = 4.5
    for j in range(4, 35):
        ws.column_dimensions[openpyxl.utils.get_column_letter(j)].width = 3.2
    for j in (35, 36):
        ws.column_dimensions[openpyxl.utils.get_column_letter(j)].width = 6.5
    ws.freeze_panes = "D5"
    _print_setup(ws, landscape=False, paper=ws.PAPERSIZE_LETTER)


def teacher_form_xlsx(wb, data):
    d = data["d"]
    ws = wb.create_sheet(f"គ្រូ {d:%d-%m}")
    _xl(ws, 1, 10, "ព្រះរាជាណាចក្រកម្ពុជា", title=True, size=10, border=False)
    ws.merge_cells("J1:P1")
    _xl(ws, 2, 10, "ជាតិ សាសនា ព្រះមហាក្សត្រ", title=True, size=10, border=False)
    ws.merge_cells("J2:P2")
    _xl(ws, 3, 1, OFFICE, title=True, size=8, border=False, align="left")
    _xl(ws, 4, 1, "វិទ្យាល័យ ក្រូចឆ្មារ", title=True, size=8, border=False, align="left")
    _xl(ws, 5, 1, f"បញ្ជីសម្រង់អវត្តមានប្រចាំថ្ងៃរបស់មន្ត្រីរាជការស៊ីវិលក្នុងខែ{MONTHS[d.month]}", title=True, size=11, border=False)
    ws.merge_cells("A5:P5")
    _xl(ws, 6, 1, f"ថ្ងៃ{WEEKDAYS.get(d.isoweekday(), 'អាទិត្យ')} ទី{kh(d.day)} ខែ{MONTHS[d.month]} ឆ្នាំ{kh(d.year)}",
        title=True, size=9, border=False)
    ws.merge_cells("A6:P6")
    h = 8
    for c, t in ((1, "ល.រ"), (2, "គោត្តនាម និង នាម"), (3, "ភេទ"), (4, "តួនាទី")):
        _xl(ws, h, c, t, title=True, size=8)
        _merge(ws, h, c, h + 2, c)
    _xl(ws, h, 5, "ហត្ថលេខា", title=True, size=8)
    _merge(ws, h, 5, h, 12)
    _xl(ws, h + 1, 5, "ព្រឹក", title=True, size=8)
    _merge(ws, h + 1, 5, h + 1, 8)
    _xl(ws, h + 1, 9, "ល្ងាច", title=True, size=8)
    _merge(ws, h + 1, 9, h + 1, 12)
    for i, p in enumerate(sorted(PERIOD_TIME)):
        _xl(ws, h + 2, 5 + i, hour_label(p), size=8)
    for c, t, rot in ((13, "ចេញមុន", 0), (14, "មកយឺត", 0), (15, "លិខិតបញ្ជាក់", 90), (16, "ផ្សេងៗ", 0)):
        _xl(ws, h, c, t, title=True, size=8, rotate=rot)
        _merge(ws, h, c, h + 2, c)
    r = h + 3
    for row in data["rows"]:
        vals = [row["no"], row["name"], row["sex"], row["job"]]
        for c, v in enumerate(vals, 1):
            _xl(ws, r, c, v, size=8, align="left" if c == 2 else "center")
        for i, p in enumerate(sorted(PERIOD_TIME)):
            text, grey = row["cells"].get(p, ("", False))
            _xl(ws, r, 5 + i, text, size=8, grey=grey)
        for c, v in ((13, ""), (14, row["late"]), (15, row["letter"]), (16, row["other"])):
            _xl(ws, r, c, v, size=8)
        r += 1
    _xl(ws, r + 1, 10, f"{TOWN},{kdate(d)}", size=9, border=False)
    ws.merge_cells(start_row=r + 1, start_column=10, end_row=r + 1, end_column=16)
    _xl(ws, r + 2, 10, "នាយកសាលា", title=True, size=9, border=False)
    ws.merge_cells(start_row=r + 2, start_column=10, end_row=r + 2, end_column=16)
    for i, (label, n) in enumerate((("អវត្តមានសរុប", data["absent"]), ("មានច្បាប់", data["excused"]),
                                    ("ទំនេរគ្មានបៀវត្សន៍", None), ("ផ្សេងៗ", None))):
        _xl(ws, r + 2 + i, 2, f"{label}...... {kh(n) if n is not None else '......'} នាក់", size=9, border=False, align="left")
    for c, w in zip("ABCDEFGHIJKLMNOP", (4.5, 20, 5.5, 9, 6, 6, 6, 6, 6, 6, 6, 6, 7, 7, 5, 12)):
        ws.column_dimensions[c].width = w
    ws.row_dimensions[h + 2].height = 16
    _print_setup(ws, landscape=False, paper=ws.PAPERSIZE_A4)


def _print_setup(ws, landscape, paper):
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.paperSize = paper
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins.left = ws.page_margins.right = 0.3


# ================================================================ sections for _reports
def student_section(db, cls, d, upto):
    data = student_form_data(db, cls, d, upto)
    return {"title": f"អវត្តមាន {cls}", "draw_pdf": lambda pdf: student_form_pdf(pdf, data),
            "draw_xlsx": lambda wb: student_form_xlsx(wb, data)}


def teacher_section(db, d, style="class"):
    data = teacher_form_data(db, d, style)
    return {"title": f"គ្រូ {d}", "draw_pdf": lambda pdf: teacher_form_pdf(pdf, data),
            "draw_xlsx": lambda wb: teacher_form_xlsx(wb, data)}
