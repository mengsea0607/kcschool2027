"""PDF tables with correctly shaped Khmer text (fpdf2 + HarfBuzz + Noto Sans Khmer)."""
import os

from fpdf import FPDF
from fpdf.fonts import FontFace

FONTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "fonts")
HEAD_BG = (221, 230, 243)


class _Doc(FPDF):
    def __init__(self, title, orientation):
        super().__init__(orientation=orientation, unit="mm", format="A4")
        self.doc_title = title
        self.add_font("kh", "", os.path.join(FONTS, "NotoSansKhmer-Regular.ttf"))
        self.add_font("kh", "B", os.path.join(FONTS, "NotoSansKhmer-Bold.ttf"))
        self.add_font("lat", "", os.path.join(FONTS, "NotoSans-Regular.ttf"))
        self.add_font("lat", "B", os.path.join(FONTS, "NotoSans-Bold.ttf"))
        self.set_fallback_fonts(["lat"], exact_match=False)   # digits / Latin letters
        self.set_text_shaping(True)
        self.set_auto_page_break(True, margin=12)
        self.set_margins(10, 10, 10)
        self.set_title(title)

    def footer(self):
        self.set_y(-10)
        self.set_font("kh", "", 7)
        self.set_text_color(120, 120, 120)
        self.cell(0, 5, f"{self.doc_title} · ទំព័រ {self.page_no()}", align="R")
        self.set_text_color(0, 0, 0)


def build_pdf(title, sections, landscape=False):
    """sections: [{"title", "subtitle"?, "header": [...], "rows": [[...]], "widths": [...],
    "font_size"?}]. Returns PDF bytes."""
    pdf = _Doc(title, "L" if landscape else "P")
    for i, sec in enumerate(sections):
        if i == 0 or sec.get("new_page", True):
            pdf.add_page()
        pdf.set_font("kh", "B", 13)
        pdf.multi_cell(0, 8, sec.get("title") or title, new_x="LMARGIN", new_y="NEXT")
        if sec.get("subtitle"):
            pdf.set_font("kh", "", 9)
            pdf.multi_cell(0, 6, sec["subtitle"], new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1)
        rows = sec["rows"]
        fs = sec.get("font_size", 8.5)
        pdf.set_font("kh", "", fs)
        if not rows:
            pdf.set_font("kh", "", 10)
            pdf.cell(0, 8, "— គ្មានទិន្នន័យ —", new_x="LMARGIN", new_y="NEXT")
            continue
        with pdf.table(col_widths=sec.get("widths"), text_align="CENTER", line_height=fs * 0.62,
                       headings_style=FontFace(emphasis="BOLD", fill_color=HEAD_BG),
                       padding=0.8, repeat_headings=1) as table:
            table.row([soft_wrap(str(h)) for h in sec["header"]])
            for r in rows:
                table.row(["" if v is None else _fmt(v) for v in r])
    return bytes(pdf.output())


# Khmer has no spaces between words, so long headers would break in the middle of a
# syllable. Offer line breaks between the words we use in table headers instead.
_BREAKS = ["វិទ្យា", "សាស្ត្រ", "សេចក្ដី", "តាមអាន", "ពលរដ្ឋ", "សុខភាព", "ភាគ", "ថ្នាក់",
           "វត្តមាន", "ច្បាប់", "មកយឺត", "ម៉ោង", "ខ្មែរ"]


def soft_wrap(text):
    if " " in text or len(text) < 7:
        return text
    for w in _BREAKS:
        i = text.find(w)
        if i > 0:
            return text[:i] + " " + text[i:]
    return text


def _fmt(v):
    if isinstance(v, float):
        return f"{v:.2f}".rstrip("0").rstrip(".")
    return str(v)
