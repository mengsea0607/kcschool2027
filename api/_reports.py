"""Excel export for the school bot."""
import io

import openpyxl
from openpyxl.styles import Font, PatternFill

from _db import LABEL

HEAD_FILL = PatternFill("solid", fgColor="DDE6F3")


def _sheet(wb, title, header, rows, widths):
    ws = wb.create_sheet(title)
    ws.append(header)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = HEAD_FILL
    for r in rows:
        ws.append(list(r))
    for i, w in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = w
    ws.freeze_panes = "A2"
    return ws


def build_export(db, ym):
    """ym = 'YYYY-MM'. Returns xlsx bytes."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    # --- student attendance (every record)
    rows = db.q(
        "SELECT a.date, a.session, a.class_name, s.no, s.name, a.status FROM student_att a "
        "JOIN students s ON s.id=a.student_id WHERE a.date LIKE ? "
        "ORDER BY a.date, a.session, a.class_name, s.no", (ym + "%",))
    sess = {"am": "ព្រឹក", "pm": "រសៀល"}
    _sheet(wb, "អវត្តមានសិស្ស", ["កាលបរិច្ឆេទ", "ពេល", "ថ្នាក់", "ល.រ", "ឈ្មោះ", "ស្ថានភាព"],
           [(r["date"], sess[r["session"]], r["class_name"], r["no"], r["name"],
             LABEL[r["status"]]) for r in rows],
           [14, 10, 8, 6, 30, 14])

    # --- student monthly summary
    summary = []
    for c in db.classes():
        data, days = db.month_student_report(ym, c["name"])
        for s, cnt in data:
            summary.append((c["name"], s["no"], s["name"], days,
                            cnt.get("A", 0), cnt.get("L", 0), cnt.get("E", 0)))
    _sheet(wb, "សង្ខេបសិស្ស", ["ថ្នាក់", "ល.រ", "ឈ្មោះ", "ចំនួនថ្ងៃចុះឈ្មោះ",
                                 "អវត្តមាន", "មកយឺត", "សុំច្បាប់"], summary,
           [8, 6, 30, 18, 12, 12, 12])

    # --- teacher attendance
    rows = db.q(
        "SELECT a.date, a.session, t.name, a.status FROM teacher_att a "
        "JOIN teachers t ON t.id=a.teacher_id WHERE a.date LIKE ? "
        "ORDER BY a.date, a.session, t.id", (ym + "%",))
    _sheet(wb, "អវត្តមានគ្រូ", ["កាលបរិច្ឆេទ", "ពេល", "គោត្តនាម នាម", "ស្ថានភាព"],
           [(r["date"], sess[r["session"]], r["name"], LABEL[r["status"]]) for r in rows],
           [14, 10, 30, 14])

    # --- scores
    rows = db.q(
        "SELECT s.class_name, s.no, s.name, sc.subject, e.name exam, sc.score, e.max_score, "
        "t.name AS teacher FROM scores sc JOIN students s ON s.id=sc.student_id "
        "JOIN exams e ON e.id=sc.exam_id LEFT JOIN teachers t ON t.tg_id=sc.entered_by "
        "ORDER BY s.class_name, sc.subject, e.id, s.no")
    _sheet(wb, "ពិន្ទុ", ["ថ្នាក់", "ល.រ", "ឈ្មោះ", "មុខវិជ្ជា", "ការប្រលង", "ពិន្ទុ",
                          "ពិន្ទុពេញ", "អ្នកបញ្ចូល"],
           [(r["class_name"], r["no"], r["name"], r["subject"], r["exam"], r["score"],
             r["max_score"], r["teacher"]) for r in rows],
           [8, 6, 30, 16, 14, 10, 10, 24])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
