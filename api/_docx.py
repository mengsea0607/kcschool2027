"""Generic Word export of a report ({"title", "landscape", "sections": [{title, subtitle, header, rows}]})."""
import io

MUOL, BODY = "Khmer OS Muol Light", "Khmer OS Siemreap"


def to_docx(rep):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH as AL
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt

    doc = Document()
    sec = doc.sections[0]
    land = rep.get("landscape", True)
    sec.orientation = WD_ORIENT.LANDSCAPE if land else WD_ORIENT.PORTRAIT
    sec.page_width, sec.page_height = (Cm(29.7), Cm(21)) if land else (Cm(21), Cm(29.7))
    sec.left_margin = sec.right_margin = Cm(1.5)
    sec.top_margin = sec.bottom_margin = Cm(1.2)

    def run(p, text, font=BODY, size=10, bold=False):
        r = p.add_run(text)
        r.font.size = Pt(size)
        r.bold = bold
        rpr = r._r.get_or_add_rPr()
        fonts = rpr.find(qn("w:rFonts"))
        if fonts is None:
            fonts = OxmlElement("w:rFonts")
            rpr.insert(0, fonts)
        for a in ("ascii", "hAnsi", "cs", "eastAsia"):
            fonts.set(qn(f"w:{a}"), font)
        szcs = OxmlElement("w:szCs")
        szcs.set(qn("w:val"), str(int(size * 2)))
        rpr.append(szcs)

    def para(text, font=BODY, size=10, align=AL.CENTER, after=2):
        p = doc.add_paragraph()
        p.alignment = align
        p.paragraph_format.space_after = Pt(after)
        p.paragraph_format.space_before = Pt(0)
        run(p, text, font, size)
        return p

    first = True
    for s in rep["sections"]:
        if s.get("draw_pdf") or not s.get("header"):
            continue
        if not first:
            doc.add_page_break()
        first = False
        if s.get("official", True):
            para("ព្រះរាជាណាចក្រកម្ពុជា", MUOL, 11, after=0)
            para("ជាតិ សាសនា ព្រះមហាក្សត្រ", MUOL, 11, after=6)
        para(s["title"], MUOL, 12, after=2)
        if s.get("subtitle"):
            para(s["subtitle"], BODY, 9, after=6)
        tbl = doc.add_table(rows=1, cols=len(s["header"]))
        tbl.style = "Table Grid"
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        left = set(s.get("align_left") or ())
        size = 9 if len(s["header"]) <= 10 else 7
        widths = s.get("widths")
        total = (29.7 if land else 21) - 3
        for j, h in enumerate(s["header"]):
            c = tbl.rows[0].cells[j]
            c.paragraphs[0].alignment = AL.CENTER
            run(c.paragraphs[0], str(h), BODY, size, bold=True)
            shd = OxmlElement("w:shd")
            shd.set(qn("w:val"), "clear")
            shd.set(qn("w:fill"), "DDE6F3")
            c._tc.get_or_add_tcPr().append(shd)
        for row in s["rows"]:
            cells = tbl.add_row().cells
            if isinstance(row, dict):                     # a merged band across the whole row
                m = cells[0].merge(cells[-1])
                m.paragraphs[0].alignment = AL.CENTER
                run(m.paragraphs[0], row["sep"], BODY, size, bold=True)
                shd = OxmlElement("w:shd")
                shd.set(qn("w:val"), "clear")
                shd.set(qn("w:fill"), "EBEBEB")
                m._tc.get_or_add_tcPr().append(shd)
                continue
            for j, v in enumerate(row):
                txt = "" if v is None else (f"{v:.2f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v))
                lines = txt.split("\n")
                p = cells[j].paragraphs[0]
                p.alignment = AL.LEFT if j in left else AL.CENTER
                for k, ln in enumerate(lines):
                    if k:
                        p = cells[j].add_paragraph()
                        p.alignment = AL.LEFT if j in left else AL.CENTER
                    run(p, ln, BODY, size)
        if widths:
            k = total / sum(widths)
            for row in tbl.rows:
                for j, c in enumerate(row.cells):
                    c.width = Cm(widths[j] * k)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
