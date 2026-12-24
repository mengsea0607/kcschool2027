"""Parse the school's teacher-assignment workbook (and student lists).

Sheet 1 ("2026-2027") is the source of truth: teacher, subject code, classes
taught per grade (7..12), homeroom class (column Q) and role (column U).
"""
import csv
import io
import re
from difflib import SequenceMatcher

import openpyxl

KH2EN = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")

# columns (0-based) of the class cells for grades 7..12; hours is the next col
CLASS_COLS = [3, 5, 7, 9, 11, 13]
HOMEROOM_COL = 16
ROLE_COL = 20

# subject-code prefix -> Khmer name. Unknown prefixes fall back to the code
# itself (e.g. "I.2", "S.3", "HE.1") - edit here once you know their names.
SUBJECT_NAMES = {
    "M": "គណិតវិទ្យា",
    "K": "ខ្មែរ",
    "P": "រូបវិទ្យា",
    "C": "គីមីវិទ្យា",
    "B": "ជីវវិទ្យា",
    "Es": "ផែនដីវិទ្យា",
    "H": "ប្រវត្តិវិទ្យា",
    "G": "ភូមិវិទ្យា",
    "E": "អង់គ្លេស",
    "EC": "សេដ្ឋកិច្ច",
    "Ed": "កីឡា",
    "Lap": "កុំព្យូទ័រ",
    "Ag": "កសិកម្ម",
    "S": "សីលធម៌-ពលរដ្ឋ",
    "HE": "គេហវិទ្យា",
    "I": "អប់រំសុខភាព",
}

# Columns of the homeroom score sheet, in this order. A teaching subject is scored in one
# or more of these columns (Khmer has three). Subjects not listed here (e.g. economics)
# are appended after them.
SCORE_SUBJECTS = [
    "អក្សរសាស្ត្រខ្មែរ", "តែងសេចក្ដី", "សរសេរតាមអាន", "សីលធម៌-ពលរដ្ឋ", "ប្រវត្តិវិទ្យា",
    "ភូមិវិទ្យា", "គណិតវិទ្យា", "រូបវិទ្យា", "គីមីវិទ្យា", "ជីវវិទ្យា", "ផែនដីវិទ្យា",
    "អង់គ្លេស", "កុំព្យូទ័រ", "គេហវិទ្យា", "កសិកម្ម", "កីឡា", "អប់រំសុខភាព",
]
SCORE_PARTS = {"ខ្មែរ": ["អក្សរសាស្ត្រខ្មែរ", "តែងសេចក្ដី", "សរសេរតាមអាន"]}


# Built-in defaults; the live tables above are reloaded from the database (admins can edit).
DEFAULT_SUBJECT_NAMES = dict(SUBJECT_NAMES)
DEFAULT_SCORE_PARTS = {k: list(v) for k, v in SCORE_PARTS.items()}


# Score columns whose full mark is 1.5x the exam's (exam out of 100 -> these out of 150).
SCORE_MAX_FACTOR = {"គណិតវិទ្យា": 1.5, "អក្សរសាស្ត្រខ្មែរ": 1.5}


def part_max(part, exam_max):
    """Full mark of one score column: 150 for maths and Khmer literature, else the exam's."""
    return exam_max * SCORE_MAX_FACTOR.get(part, 1)


def score_parts(subject):
    """Score columns a teaching subject fills: 'ខ្មែរ' -> 3 columns, others -> itself."""
    return SCORE_PARTS.get(subject, [subject])

CLASS_RE = re.compile(r"^(\d{1,2})([A-Za-z]+)$")


def norm(s):
    return re.sub(r"\s+", " ", str(s)).strip() if s is not None else ""


def norm_code(c):
    """'Ag.4' / 'AG4' / 'ag4' -> 'ag4'"""
    return re.sub(r"[\s.]", "", str(c)).lower()


CODE_RE = re.compile(r"^[a-z]+\d+$")
DAY_NAMES = {"ចន្ទ": 1, "អង្គារ": 2, "ពុធ": 3, "ព្រហស្បតិ៍": 4, "សុក្រ": 5, "សៅរ៍": 6}


def parse_schedule(path):
    """Timetable sheet -> [(class, weekday 1-6, period 1-8, code)]. Empty cells and
    'X' (free period) are skipped; odd codes ('K-', 'Kb', ...) are kept as-is so the
    caller can flag them."""
    ws = openpyxl.load_workbook(path, data_only=True).worksheets[0]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    day_row, per_row = rows[1], rows[2]
    cols, day = {}, None
    for j in range(1, len(per_row)):
        if j < len(day_row) and norm(day_row[j]) in DAY_NAMES:
            day = DAY_NAMES[norm(day_row[j])]
        if day and isinstance(per_row[j], int):
            cols[j] = (day, per_row[j])
    entries = []
    for r in rows[3:]:
        cls = expand_classes(r[0]) if isinstance(r[0], str) else []
        if len(cls) != 1:
            continue
        for j, (d, p) in cols.items():
            v = r[j] if j < len(r) else None
            if v is None or not norm(v):
                continue
            code = norm_code(v)
            if code == "x":
                continue
            entries.append((cls[0], d, p, code))
    return entries


def subject_name(code):
    m = re.match(r"[A-Za-z]+", code or "")
    prefix = m.group(0) if m else code
    for key in SUBJECT_NAMES:
        if key.lower() == prefix.lower():
            return SUBJECT_NAMES[key]
    return norm(code).replace(" ", "")


def expand_classes(cell):
    """'10ABCD' -> ['10A','10B','10C','10D']; invalid -> []"""
    if cell is None:
        return []
    s = str(cell).translate(KH2EN).replace(" ", "").upper()
    m = CLASS_RE.match(s)
    if not m:
        return []
    return [f"{m.group(1)}{ch}" for ch in m.group(2)]


def class_grade(name):
    return int(re.match(r"\d+", name).group(0))


def class_sort_key(name):
    m = CLASS_RE.match(name)
    return (int(m.group(1)), m.group(2)) if m else (99, name)


def parse_workbook(path):
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.worksheets[0]
    teachers = []
    cur = None
    for row in ws.iter_rows(min_row=6, values_only=True):
        row = list(row) + [None] * (21 - len(row))
        a, b, c = row[0], row[1], row[2]
        if b is None and c is None:
            continue  # subject-group header, blank or footer line
        if b is not None and norm(b):
            cur = {
                "name": norm(b),
                "role": norm(row[ROLE_COL]),
                "homeroom": None,
                "assignments": [],
                "codes": set(),
            }
            hr = expand_classes(row[HOMEROOM_COL])
            if hr:
                cur["homeroom"] = hr[0]
            teachers.append(cur)
        if cur is None or not c or not norm(c):
            continue
        code = norm(c).replace(" ", "")
        if not re.fullmatch(r"[a-z]+", norm_code(code)):    # a bare subject code ('M') belongs to nobody
            cur["codes"].add(norm_code(code))
        for col in CLASS_COLS:
            for cls in expand_classes(row[col]):
                cur["assignments"].append(
                    {"code": code, "subject": subject_name(code),
                     "class": cls, "hours": norm(row[col + 1])}
                )
    classes = set()
    for t in teachers:
        if t["homeroom"]:
            classes.add(t["homeroom"])
        for a in t["assignments"]:
            classes.add(a["class"])
    return {"teachers": teachers, "classes": sorted(classes, key=class_sort_key)}


def cross_check_homerooms(path, parsed):
    """Compare homeroom in sheet 1 with the 'គ្រូបន្ទុកថ្នាក់' sheet; return warnings."""
    wb = openpyxl.load_workbook(path, data_only=True)
    if len(wb.worksheets) < 2:
        return []
    ws = wb.worksheets[1]
    by_name = {t["name"]: t for t in parsed["teachers"]}
    warnings = []
    for row in ws.iter_rows(min_row=8, values_only=True):
        name = norm(row[1])
        if not name:
            continue
        other = next((norm(x) for x in row[3:] if x and str(x).startswith("បន្ទុក")), None)
        if not other:
            continue
        cls2 = expand_classes(other.replace("បន្ទុក", ""))
        cls2 = cls2[0] if cls2 else None
        best = max(by_name, key=lambda n: SequenceMatcher(None, n, name).ratio())
        if SequenceMatcher(None, best, name).ratio() < 0.75:
            warnings.append(f"រកមិនឃើញគ្រូ '{name}' ក្នុងសន្លឹកទី១")
            continue
        cls1 = by_name[best]["homeroom"]
        if cls1 != cls2:
            warnings.append(
                f"{best}: សន្លឹកទី១ បន្ទុក {cls1 or '-'} ប៉ុន្តែសន្លឹក 'គ្រូបន្ទុកថ្នាក់' បន្ទុក {cls2}"
            )
    return warnings


# ---------------------------------------------------------------- students
HEADER_ALIASES = {
    "class": {"class", "ថ្នាក់"},
    "no": {"no", "ល.រ", "លរ", "លេខរៀង", "#"},
    "name": {"name", "ឈ្មោះ", "គោត្តនាម នាម", "គោត្តនាមនាម", "គោត្តនាម និង នាម"},
    "sex": {"sex", "gender", "ភេទ"},
}


def _col_map(header):
    mapping = {}
    for i, h in enumerate(header):
        key = norm(h).lower().replace(" ", "") if h is not None else ""
        for field, aliases in HEADER_ALIASES.items():
            if key in {x.lower().replace(" ", "") for x in aliases}:
                mapping.setdefault(field, i)
    return mapping


def clean_student_name(s):
    s = norm(s)
    return re.sub(r"^\d+\s*[.)\-]\s*", "", s).strip()


def read_students_file(data: bytes, filename: str):
    """Return [(class, no|None, name, sex|None)] from .xlsx or .csv bytes."""
    if filename.lower().endswith(".csv"):
        text = data.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text)))
    else:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
        rows = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    if not rows:
        return []
    cm = _col_map(rows[0])
    if "class" not in cm or "name" not in cm:
        raise ValueError("ត្រូវមានជួរឈរ 'ថ្នាក់' និង 'ឈ្មោះ' នៅជួរទី១")
    out = []
    for r in rows[1:]:
        def get(f):
            i = cm.get(f)
            return r[i] if i is not None and i < len(r) else None
        cls = expand_classes(norm(get("class")).replace(" ", ""))
        name = clean_student_name(get("name"))
        if len(cls) != 1 or not name:
            continue
        no = get("no")
        try:
            no = int(str(no).translate(KH2EN)) if no not in (None, "") else None
        except ValueError:
            no = None
        sex = norm(get("sex")) or None
        out.append((cls[0], no, name, sex))
    return out


def read_ministry_students(path):
    """Ministry-format sheet: A no, B grade, C letter, D family name, E given name,
    F sex (ប/ស), G student code, H date of birth. Parents/address/phone are
    deliberately NOT imported. Returns (rows, warnings)."""
    ws = openpyxl.load_workbook(path, data_only=True).worksheets[0]
    rows, warnings, seen = [], [], {}
    for i, r in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        r = list(r) + [None] * (8 - len(r))
        if not isinstance(r[1], int) or not r[2]:
            continue
        cls = f"{r[1]}{str(r[2]).strip().upper()}"
        name = norm(f"{norm(r[3])} {norm(r[4])}")
        if not name:
            continue
        code = str(r[6]).strip() if r[6] not in (None, "") else None
        dob = r[7].date().isoformat() if hasattr(r[7], "date") else None
        if code and code in seen:
            warnings.append(f"លេខសម្គាល់ស្ទួន {code}: {seen[code]} និង {cls} {name}")
        elif code:
            seen[code] = f"{cls} {name}"
        no = r[0] if isinstance(r[0], int) else None
        rows.append((cls, no, name, norm(r[5]) or None, code, dob))
    return rows, warnings


def students_template_bytes():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "students"
    ws.append(["ថ្នាក់", "ល.រ", "ឈ្មោះ", "ភេទ"])
    ws.append(["7A", 1, "ឈ្មោះសិស្សគំរូ", "ប"])
    for col, w in zip("ABCD", (10, 8, 32, 8)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


if __name__ == "__main__":
    import sys

    p = sys.argv[1] if len(sys.argv) > 1 else "data/teachers.xlsx"
    parsed = parse_workbook(p)
    print(f"គ្រូ: {len(parsed['teachers'])} · ថ្នាក់: {len(parsed['classes'])}")
    print(" ".join(parsed["classes"]))
    for w in cross_check_homerooms(p, parsed):
        print("⚠️", w)
