"""Excel downloads of the school's data, in the same layouts the import page reads back:
students (ministry list), teachers (task allocation) and schedule (the weekly timetable)."""
import datetime as dt
import io
import re

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L

import _excel as ie
from _db import PERIOD_TIME, WEEKDAYS
from _forms import KH, SCHOOL, SCHOOL_YEAR_START_MONTH, XL_BODY, XL_TITLE

THIN = Side(style="thin", color="808080")
BOX = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
HEAD, GROUP = PatternFill("solid", fgColor="DDE6F3"), PatternFill("solid", fgColor="EBEBEB")
FROM_TIMETABLE = ("", "កាលវិភាគ", "កាលវិភាគស្វ័យប្រវត្តិ")      # assignments with no official hours


def _cell(ws, r, c, v, title=False, bold=False, fill=None, align="center", border=True, size=10):
    x = ws.cell(r, c, v)
    x.font = Font(name=XL_TITLE if title else XL_BODY, size=size, bold=bold)
    x.alignment = Alignment(horizontal=align, vertical="center", wrap_text=bold)
    if border:
        x.border = BOX
    if fill:
        x.fill = fill
    return x


def _finish(wb, ws, widths, freeze, title_rows, landscape=True):
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[L(i)].width = w
    ws.freeze_panes = freeze
    ws.print_title_rows = title_rows
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _year(today):
    y = today.year if today.month >= SCHOOL_YEAR_START_MONTH else today.year - 1
    return f"{y}-{y + 1}".translate(KH)


def _show(code):
    """'he1' -> 'HE1', 'ag4' -> 'Ag4' (the spelling of the subject list)."""
    m = re.match(r"[a-z]+", code)
    p = m.group(0) if m else ""
    known = next((k for k in ie.DEFAULT_SUBJECT_NAMES if k.lower() == p), p.capitalize())
    return known + code[len(p):]


def students(db, today):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "សិស្ស"
    for c, h in enumerate(("ល.រ", "ថ្នាក់ទី", "អក្សរ", "គោត្តនាម", "នាម", "ភេទ", "អត្តលេខ", "ថ្ងៃខែឆ្នាំកំណើត"), 1):
        _cell(ws, 1, c, h, bold=True, fill=HEAD)
    r = 2
    for cls in sorted((c["name"] for c in db.classes()), key=ie.class_sort_key):
        for s in db.students(cls):
            family, _, given = s["name"].partition(" ")
            code = s["code"]
            if code and code.isdigit() and str(int(code)) == code:
                code = int(code)
            vals = (s["no"], ie.class_grade(cls), re.sub(r"^\d+", "", cls), family, given, s["sex"], code,
                    dt.date.fromisoformat(s["dob"]) if s["dob"] else None)
            for c, v in enumerate(vals, 1):
                _cell(ws, r, c, v, align="left" if c in (4, 5) else "center")
            ws.cell(r, 8).number_format = "dd/mm/yyyy"
            r += 1
    ws.auto_filter.ref = f"A1:H{max(r - 1, 1)}"
    return _finish(wb, ws, (6, 8, 7, 16, 22, 7, 12, 17), "A2", "1:1", landscape=False)


def _codes(db):
    """({code: owner id}, {teacher id: [codes]})"""
    owner = {r["code"]: r["teacher_id"] for r in db.q("SELECT * FROM teacher_codes")}
    mine = {}
    for code, tid in sorted(owner.items()):
        mine.setdefault(tid, []).append(code)
    return owner, mine


def _own_code(code, tid, owner, mine):
    """A code that leads back to teacher `tid`. In the app a lesson can be given to somebody other than
    the owner of its code; then use that teacher's code for the subject, else the bare subject code."""
    if tid is None or owner.get(code) == tid:
        return code
    prefix = re.match(r"[a-z]*", code).group(0)
    return next((c for c in mine.get(tid, ()) if re.match(r"[a-z]*", c).group(0) == prefix), prefix or code)


def teachers(db, today):
    owner, mine = _codes(db)
    taught = {}
    for r in db.q("SELECT teacher_id, code, class_name FROM schedule WHERE teacher_id IS NOT NULL"):
        k = (r["teacher_id"], _own_code(r["code"], r["teacher_id"], owner, mine), r["class_name"])
        taught[k] = taught.get(k, 0) + 1
    plan = {}                                             # {teacher: {code: {grade: {letter: hours text}}}}
    for a in db.q("SELECT * FROM assignments ORDER BY id"):
        code = _own_code(a["code"] or "", a["teacher_id"], owner, mine)
        if not code:
            continue
        g = plan.setdefault(a["teacher_id"], {}).setdefault(code, {}).setdefault(ie.class_grade(a["class_name"]), {})
        letter = re.sub(r"^\d+", "", a["class_name"])
        if g.get(letter, "") in FROM_TIMETABLE:
            g[letter] = a["hours"] or ""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = _year(today).translate(ie.KH2EN)
    for r, text in ((1, "ព្រះរាជាណាចក្រកម្ពុជា"), (2, "ជាតិ សាសនា ព្រះមហាក្សត្រ"), (3, SCHOOL),
                    (4, f"បំណែងចែកភារកិច្ចសិក្សាឆ្នាំ {_year(today)}")):
        # never in column B or C: there the importer looks for names and codes
        _cell(ws, r, 1, text, title=True, border=False, align="left" if r == 3 else "center", size=11)
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=21)
    heads = ["ល.រ", "គោត្តនាម នាម", "មុខវិជ្ជា"]
    for g in range(7, 13):
        heads += [f"ខ្សែ {str(g).translate(KH)}", "ចំ.ម៉ោង"]
    heads += ["ម៉.សរុប", "បន្ទុក", "ម៉.បន្ទុក", "ម៉.លើស", "ចំខ្សែ", "តួនាទី"]
    for c, h in enumerate(heads, 1):
        _cell(ws, 5, c, h, bold=True, fill=HEAD, size=9)
    r, group = 6, None
    for n, t in enumerate(db.all_teachers(), 1):
        rows = plan.get(t["id"], {})
        codes = list(dict.fromkeys(list(rows) + mine.get(t["id"], [])))
        subject = ie.subject_name(codes[0]) if codes else None
        if subject and subject != group:
            group = subject
            _cell(ws, r, 1, f"មុខវិជ្ជា {subject}", bold=True, fill=GROUP, align="left")
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=21)
            r += 1
        for i, code in enumerate(codes or [None]):
            for c in range(1, 22):
                _cell(ws, r, c, None)
            if i == 0:
                total = sum(v for (tid, _, _), v in taught.items() if tid == t["id"])
                for c, v in ((1, n), (2, t["name"]), (16, total or None), (17, t["homeroom"]), (21, t["role"] or None)):
                    _cell(ws, r, c, v, align="left" if c == 2 else "center")
            ws.cell(r, 3).value = _show(code) if code else None
            for g, letters in rows.get(code, {}).items():
                col = ie.CLASS_COLS[g - 7] + 1 if 7 <= g <= 12 else None
                if col is None:
                    continue
                ws.cell(r, col).value = f"{g}{''.join(sorted(letters))}"
                official = next((h for h in letters.values() if h not in FROM_TIMETABLE), None)
                count = sum(taught.get((t["id"], code, f"{g}{x}"), 0) for x in letters)
                ws.cell(r, col + 1).value = int(official) if official and official.isdigit() else official or count or None
            r += 1
    return _finish(wb, ws, [5, 22, 9] + [9, 8] * 6 + [8, 8, 8, 8, 7, 12], "D6", "5:5")


def schedule(db, today):
    owner, mine = _codes(db)
    cells = {(r["class_name"], r["weekday"], r["period"]): _show(_own_code(r["code"], r["teacher_id"], owner, mine))
             for r in db.q("SELECT * FROM schedule")}
    days, periods = sorted(WEEKDAYS), sorted(PERIOD_TIME)
    slots = [(d, p) for d in days for p in periods
             if d != 6 or p <= 4 or any(k[1:] == (d, p) for k in cells)]        # Saturday afternoon only if used
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "កាលវិភាគសរុប (ចន្ទ-សៅរ៍)"
    _cell(ws, 1, 1, f"កាលវិភាគ{SCHOOL} (ឆ្នាំសិក្សា {_year(today)}) — ពេញមួយសប្តាហ៍", title=True, border=False, size=12)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(slots) + 1)
    _cell(ws, 2, 1, "ថ្នាក់", bold=True, fill=HEAD)
    _cell(ws, 3, 1, "ម៉ោង", bold=True, fill=HEAD)
    for c, (d, p) in enumerate(slots, 2):
        _cell(ws, 2, c, WEEKDAYS[d] if (d, p) == next(s for s in slots if s[0] == d) else None, bold=True, fill=HEAD)
        _cell(ws, 3, c, p, bold=True, fill=HEAD)
    for d in days:
        cols = [c for c, s in enumerate(slots, 2) if s[0] == d]
        if len(cols) > 1:
            ws.merge_cells(start_row=2, start_column=cols[0], end_row=2, end_column=cols[-1])
    names = sorted((c["name"] for c in db.classes()), key=ie.class_sort_key)
    for r, cls in enumerate(names, 4):
        _cell(ws, r, 1, cls, bold=True, fill=HEAD)
        for c, (d, p) in enumerate(slots, 2):
            _cell(ws, r, c, cells.get((cls, d, p)), size=9)
    # legend on its own sheet: the importer reads the first sheet only
    lg = wb.create_sheet("កូដគ្រូ")
    for c, h in enumerate(("កូដ", "មុខវិជ្ជា", "គ្រូ"), 1):
        _cell(lg, 1, c, h, bold=True, fill=HEAD)
    tname = {t["id"]: t["name"] for t in db.all_teachers()}
    for r, code in enumerate(sorted(owner, key=lambda x: (re.sub(r"\d", "", x), len(x), x)), 2):
        for c, v in enumerate((_show(code), ie.subject_name(code), tname.get(owner[code])), 1):
            _cell(lg, r, c, v, align="center" if c == 1 else "left")
    for col, w in zip("ABC", (9, 22, 24)):
        lg.column_dimensions[col].width = w
    return _finish(wb, ws, [8] + [5.5] * len(slots), "B4", "1:3")


BUILD = {"students": students, "teachers": teachers, "schedule": schedule}
