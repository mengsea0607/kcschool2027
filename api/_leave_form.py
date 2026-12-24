"""The teacher leave request form (ពាក្យសុំច្បាប់ឈប់សម្រាក) as PDF and Word, filled from a request."""
import datetime as dt
import io

import _khmercal
from _db import MONTHS
from _pdf import BODY_FONT, SCHOOL, TITLE_FONT, _Doc

OFFICE = "ការិយាល័យអប់រំយុវជន និងកីឡា"
DISTRICT = "ស្រុកក្រូចឆ្មារ"
SCHOOL_LINE = "វិទ្យាល័យ ក្រូចឆ្មារ"
TOWN = "ក្រូចឆ្មារ"
KH = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
DOTS = lambda n: "." * n


ZW = "\u200b"          # zero-width space: where a Khmer line may break (words are not separated by spaces)


def _w(text):
    """'a|b|c' -> words joined by zero-width spaces."""
    return text.replace("|", ZW)


def _kh(x):
    return str(x).translate(KH)


def _kdate(d):
    return f"ថ្ងៃទី{_kh(d.day)} ខែ{MONTHS[d.month]} ឆ្នាំ{_kh(d.year)}"


def _iso(s):
    return dt.date.fromisoformat(str(s)[:10]) if s else None


def _blank_lunar():
    return f"ថ្ងៃ{DOTS(14)} ខែ{DOTS(10)} ឆ្នាំ{DOTS(6)} ព.ស២៥{DOTS(6)}"


def _lunar_line(d):
    """The Khmer lunar date (ចន្ទគតិ) of the request, e.g. ថ្ងៃពុធ ១៤កើត ខែមិគសិរ ឆ្នាំមមី អដ្ឋស័ក ព.ស. ២៥៧០;
    dotted blanks to fill in by hand if it cannot be worked out."""
    try:
        return _khmercal.text(d)
    except Exception:  # noqa: BLE001
        return _blank_lunar()


def content(lv, teacher, sig=None):
    """Every text of the form. lv: leave_requests row, teacher: teachers row (or None)."""
    a, z = _iso(lv["date_from"]), _iso(lv["date_to"])
    days = (z - a).days + 1
    sex = (teacher or {}).get("sex") if teacher else None
    me = {"ប": "ខ្ញុំបាទ", "ស": "នាងខ្ញុំ"}.get(sex or "", "ខ្ញុំបាទ/នាងខ្ញុំ")
    created = _iso(lv.get("created_at")) or a
    decided = _iso(lv.get("decided_at")) if lv.get("status") == "approved" else None
    return {
        "name": (teacher or {}).get("name") or lv.get("teacher") or "",
        "intro": f"{me} ឈ្មោះ",
        "intro2": _w("គ្រូ|បង្រៀន|នៅ|") + f"{SCHOOL_LINE} ។",
        "subject": (f"សំណើសុំច្បាប់ឈប់សម្រាកចំនួន {_kh(days)} ថ្ងៃ គឺ{_kdate(a)} "
                    + (f"រហូតដល់ {_kdate(z)}" if z != a else "")).strip(),
        "reason": lv["reason"],
        "p1": _w("អាស្រ័យ|ដូច|បាន|ជម្រាប|ជូន|តាម|រយៈ|កម្មវត្ថុ និង មូលហេតុ|ខាងលើ សូម|លោកនាយក/លោកស្រី|នាយិកា|មេត្តា|"
                 "អនុញ្ញាត|ឱ្យ|") + me.replace("/", "/" + ZW) + _w("|បាន|ឈប់|សម្រាក|ដោយ|ក្តី|អនុគ្រោះ|ផង|ចុះ។"),
        "p2": _w("សូម|ទទួល|នូវ|ការ|គោរព|ដ៏|ខ្ពង់ខ្ពស់|អំពី|") + me + "។",
        "sign_date": _lunar_line(created),
        "town_date": f"{TOWN}, {_kdate(created)}",
        "approve_date": f"{TOWN}, " + (_kdate(decided) if decided else f"ថ្ងៃទី{DOTS(9)} ខែ{DOTS(12)} ឆ្នាំ២០{DOTS(6)}"),
        "approve_lunar": _lunar_line(decided) if decided else _blank_lunar(),   # blank until approved
        "approved": bool(decided),
        "file": f"leave_{lv['id']}",
        "sig": sig,                                  # PNG bytes of the teacher's signature, or None
    }


# ------------------------------------------------------------------ PDF
def to_pdf(c):
    pdf = _Doc("ពាក្យសុំច្បាប់ឈប់សម្រាក", "P")
    pdf.set_margins(20, 15, 20)
    pdf.set_auto_page_break(True, 12)
    pdf.add_page()
    W = pdf.w - 40
    ln = dict(new_x="LMARGIN", new_y="NEXT")
    y0 = pdf.get_y()
    pdf.set_x(20 + W * 0.45)
    pdf.set_font(TITLE_FONT, "", 11)
    pdf.cell(W * 0.55, 7, "ព្រះរាជាណាចក្រកម្ពុជា", align="C", **ln)
    pdf.set_x(20 + W * 0.45)
    pdf.cell(W * 0.55, 7, "ជាតិ សាសនា ព្រះមហាក្សត្រ", align="C", **ln)
    mid = 20 + W * 0.725
    pdf.line(mid - 14, pdf.get_y() + 1, mid + 14, pdf.get_y() + 1)
    pdf.set_xy(20, y0 + 9)
    pdf.set_font(TITLE_FONT, "", 10)
    for t in (OFFICE, DISTRICT, SCHOOL_LINE):
        pdf.cell(W * 0.5, 7, t, **ln)
    pdf.ln(5)
    pdf.set_font(TITLE_FONT, "", 13)
    pdf.cell(0, 9, "ពាក្យសុំច្បាប់ឈប់សម្រាក", align="C", **ln)
    pdf.ln(2)
    pdf.set_font(BODY_FONT, "", 11)
    indent = pdf.get_string_width(" " * 10)            # the same indent as the កម្មវត្ថុ / មូលហេតុ lines

    def body(text, h=8):
        """A paragraph whose first line is indented; the other lines use the full width."""
        pdf.set_font(BODY_FONT, "", 11)
        lines = pdf.multi_cell(W - indent, h, text, dry_run=True, output="LINES")
        pdf.set_x(20 + indent)
        pdf.cell(W - indent, h, lines[0], **ln)
        rest = text[len(lines[0]):].strip()
        if rest:
            pdf.multi_cell(0, h, rest, **ln)
    body(f"{c['intro']} {c['name']} {c['intro2']}")
    pdf.ln(1)
    pdf.set_font(TITLE_FONT, "", 11)
    pdf.cell(0, 8, "សូមគោរពចូលមក", align="C", **ln)
    pdf.cell(0, 8, "លោកនាយក/លោកស្រីនាយិកានៃ" + SCHOOL_LINE.replace(" ", ""), align="C", **ln)
    pdf.ln(1)
    pdf.set_font(TITLE_FONT, "", 10)
    pdf.write(8, " " * 10 + "កម្មវត្ថុ៖ ")
    pdf.set_font(BODY_FONT, "", 11)
    pdf.multi_cell(0, 8, c["subject"], **ln)
    pdf.set_font(TITLE_FONT, "", 10)
    pdf.write(8, " " * 10 + "មូលហេតុ៖ ")
    pdf.set_font(BODY_FONT, "", 11)
    pdf.multi_cell(0, 8, c["reason"], **ln)
    pdf.ln(1)
    body(c["p1"])
    body(c["p2"])
    pdf.ln(6)
    right = lambda t, bold=False: (pdf.set_x(20 + W * 0.42), pdf.set_font(TITLE_FONT if bold else BODY_FONT, "", 11),
                                   pdf.cell(W * 0.58, 8, t, align="C", **ln))
    right(c["sign_date"])
    right(c["town_date"])
    right("ហត្ថលេខា")
    if c.get("sig"):                                    # the teacher's own signature picture
        import io as _io
        from PIL import Image
        w_px, h_px = Image.open(_io.BytesIO(c["sig"])).size
        h_mm = min(18.0, 45.0 * h_px / w_px)
        pdf.image(_io.BytesIO(c["sig"]), x=20 + W * 0.42 + (W * 0.58 - h_mm * w_px / h_px) / 2,
                  y=pdf.get_y() + 1, h=h_mm)
        pdf.ln(h_mm + 3)
    else:
        pdf.ln(18)
    right(c["name"])                                    # the applicant's name under the signature
    if pdf.get_y() > pdf.h - 55:
        pdf.add_page()
    bw = W * 0.62                                       # the director's block: every line centred
    pdf.set_font(BODY_FONT, "", 11)
    pdf.cell(bw, 8, "បានឃើញ និងឯកភាព", align="C", **ln)
    pdf.cell(bw, 8, c["approve_lunar"], align="C", **ln)     # lunar date, as on the applicant's side
    pdf.cell(bw, 8, c["approve_date"], align="C", **ln)
    pdf.set_font(TITLE_FONT, "", 11)
    pdf.cell(bw, 8, "នាយកវិទ្យាល័យ", align="C", **ln)
    if c["approved"]:
        pdf.ln(2)
        pdf.set_font(BODY_FONT, "", 11)
        pdf.set_text_color(0, 110, 40)
        pdf.cell(bw, 8, "✔ អនុម័តរួចរាល់ក្នុងប្រព័ន្ធ", align="C", **ln)
        pdf.set_text_color(0, 0, 0)
    return bytes(pdf.output())


# ------------------------------------------------------------------ Word
def to_docx(c):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH as AL
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2)
    sec.top_margin, sec.bottom_margin = Cm(1.5), Cm(1.5)
    MUOL, BODY = "Khmer OS Muol Light", "Khmer OS Siemreap"

    def run(p, text, font=BODY, size=11):
        r = p.add_run(text)
        r.font.size = Pt(size)
        rpr = r._r.get_or_add_rPr()
        fonts = rpr.find(qn("w:rFonts"))
        if fonts is None:
            fonts = OxmlElement("w:rFonts")
            rpr.insert(0, fonts)
        for a in ("ascii", "hAnsi", "cs", "eastAsia"):
            fonts.set(qn(f"w:{a}"), font)
        szcs = OxmlElement("w:szCs")
        szcs.set(qn("w:val"), str(size * 2))
        rpr.append(szcs)
        return r

    def para(text="", font=BODY, size=11, align=AL.LEFT, indent=False, after=4, parent=None):
        p = (parent or doc).add_paragraph()
        p.alignment = align
        pf = p.paragraph_format
        pf.space_after, pf.space_before = Pt(after), Pt(0)
        if indent:
            pf.first_line_indent = Cm(1.25)
        if text:
            run(p, text, font, size)
        return p

    t = doc.add_table(rows=1, cols=2)
    left, right = t.rows[0].cells
    left.paragraphs[0]._p.getparent().remove(left.paragraphs[0]._p)
    right.paragraphs[0]._p.getparent().remove(right.paragraphs[0]._p)
    para("ព្រះរាជាណាចក្រកម្ពុជា", MUOL, 11, AL.CENTER, parent=right, after=0)
    para("ជាតិ សាសនា ព្រះមហាក្សត្រ", MUOL, 11, AL.CENTER, parent=right, after=0)
    para("", parent=right)
    para("", MUOL, 11, parent=left, after=2)         # drop the school block one line, as in the PDF
    for x in (OFFICE, DISTRICT, SCHOOL_LINE):
        para(x, MUOL, 10, parent=left, after=2)
    para("", after=4)
    para("ពាក្យសុំច្បាប់ឈប់សម្រាក", MUOL, 13, AL.CENTER, after=8)
    para(f"{c['intro']} {c['name']} {c['intro2']}", indent=True)
    para("សូមគោរពចូលមក", MUOL, 11, AL.CENTER, after=2)
    para("លោកនាយក/លោកស្រីនាយិកានៃ" + SCHOOL_LINE.replace(" ", ""), MUOL, 11, AL.CENTER)
    p = para(indent=True)
    run(p, "កម្មវត្ថុ៖ ", MUOL, 10)
    run(p, c["subject"])
    p = para(indent=True)
    run(p, "មូលហេតុ៖ ", MUOL, 10)
    run(p, c["reason"])
    para(c["p1"], indent=True)
    para(c["p2"], indent=True, after=18)
    for x in (c["sign_date"], c["town_date"], "ហត្ថលេខា"):
        para(x, align=AL.RIGHT, after=2)
    if c.get("sig"):
        p = para(align=AL.RIGHT, after=2)
        p.add_run().add_picture(io.BytesIO(c["sig"]), height=Cm(1.8))
    else:
        para("", after=30)
    para(c["name"], align=AL.RIGHT, after=18)             # the applicant's name under the signature
    blk = doc.add_table(rows=1, cols=2)                    # the director's block, every line centred
    cell = blk.rows[0].cells[0]
    cell.paragraphs[0]._p.getparent().remove(cell.paragraphs[0]._p)
    para("បានឃើញ និងឯកភាព", align=AL.CENTER, after=2, parent=cell)
    para(c["approve_lunar"], align=AL.CENTER, after=2, parent=cell)
    para(c["approve_date"], align=AL.CENTER, after=2, parent=cell)
    para("នាយកវិទ្យាល័យ", MUOL, 11, AL.CENTER, after=2, parent=cell)
    if c["approved"]:
        para("✔ អនុម័តរួចរាល់ក្នុងប្រព័ន្ធ", align=AL.CENTER, after=2, parent=cell)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
