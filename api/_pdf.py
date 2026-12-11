"""PDF tables with correctly shaped Khmer text (fpdf2 + HarfBuzz).

Fonts: Khmer OS Muol Light for titles, Khmer OS Siemreap for text (Noto as fallback for
any character those fonts lack)."""
import logging
import os

from fpdf import FPDF
from fpdf.fonts import FontFace

logging.getLogger("fontTools.subset").setLevel(logging.ERROR)   # old fonts: harmless table notes
FONTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "fonts")
HEAD_BG = (221, 230, 243)
SHADE = (235, 235, 235)
TITLE_FONT, BODY_FONT = "muol", "sr"
SCHOOL = "វិទ្យាល័យក្រូចឆ្មារ"


class _Doc(FPDF):
    def __init__(self, title, orientation):
        super().__init__(orientation=orientation, unit="mm", format="A4")
        self.doc_title = title
        f = lambda n: os.path.join(FONTS, n)
        self.add_font(TITLE_FONT, "", f("KhmerOSmuollight.ttf"))
        self.add_font(BODY_FONT, "", f("KhmerOSsiemreap.ttf"))
        self.add_font(BODY_FONT, "B", f("KhmerOSsiemreap.ttf"))     # no bold cut: same face
        self.add_font("kh", "", f("NotoSansKhmer-Regular.ttf"))
        self.add_font("kh", "B", f("NotoSansKhmer-Bold.ttf"))
        self.add_font("lat", "", f("NotoSans-Regular.ttf"))
        self.add_font("lat", "B", f("NotoSans-Bold.ttf"))
        self.set_fallback_fonts(["lat", "kh"], exact_match=False)
        self.set_text_shaping(True, script="khmr", language="khm")   # Latin letters before Khmer must not break the clusters
        self.set_auto_page_break(True, margin=12)
        self.set_margins(10, 10, 10)
        self.set_title(title)

    def footer(self):
        self.set_y(-9)
        self.set_font(BODY_FONT, "", 7)
        self.set_text_color(120, 120, 120)
        self.cell(0, 5, f"{self.doc_title} · ទំព័រ {self.page_no()}", align="R")
        self.set_text_color(0, 0, 0)

    def official_header(self):
        """Kingdom motto (centre) and school name (left), as on official school documents."""
        y = self.get_y()
        self.set_font(TITLE_FONT, "", 11)
        self.cell(0, 7, "ព្រះរាជាណាចក្រកម្ពុជា", align="C", new_x="LMARGIN", new_y="NEXT")
        self.cell(0, 7, "ជាតិ សាសនា ព្រះមហាក្សត្រ", align="C", new_x="LMARGIN", new_y="NEXT")
        mid = self.w / 2
        self.line(mid - 14, self.get_y() + 1.5, mid + 14, self.get_y() + 1.5)
        self.ln(4)
        end = self.get_y()
        self.set_xy(self.l_margin, y + 12)
        self.set_font(TITLE_FONT, "", 9)
        self.cell(70, 6, SCHOOL, align="C")
        self.set_y(max(end, y + 18))

    def title_block(self, title, subtitle=None):
        self.set_font(TITLE_FONT, "", 12)
        self.multi_cell(0, 8, title, align="C", new_x="LMARGIN", new_y="NEXT")
        if subtitle:
            self.set_font(BODY_FONT, "", 9)
            self.multi_cell(0, 6, subtitle, align="C", new_x="LMARGIN", new_y="NEXT")
        self.ln(1)

    def signatures(self, items):
        """items: [(line1, line2, ...), ...] printed as columns under the table."""
        if self.get_y() > self.h - 45:
            self.add_page()
        self.ln(4)
        w = (self.w - self.l_margin - self.r_margin) / len(items)
        y = self.get_y()
        for i, lines in enumerate(items):
            for j, line in enumerate(lines):
                self.set_xy(self.l_margin + i * w, y + j * 6)
                self.set_font(TITLE_FONT if j == len(lines) - 1 else BODY_FONT, "", 9)
                self.cell(w, 6, line, align="C")
        self.set_y(y + 6 * max(len(x) for x in items) + 14)


def build_pdf(title, sections, landscape=False):
    """sections: [{"title", "subtitle"?, "header": [...], "rows": [[...]], "widths": [...],
    "font_size"?, "official"?, "shade_cols"?: {col index}, "signatures"?: [(lines...)],
    "align_left"?: {col index}}]. Returns PDF bytes."""
    pdf = _Doc(title, "L" if landscape else "P")
    for i, sec in enumerate(sections):
        if sec.get("draw_pdf"):                      # a school form drawn by _forms
            sec["draw_pdf"](pdf)
            continue
        if i == 0 or sec.get("new_page", True):
            pdf.add_page(orientation="L" if landscape else "P", format="A4")
        if sec.get("official", True):
            pdf.official_header()
        pdf.title_block(sec.get("title") or title, sec.get("subtitle"))
        rows = sec["rows"]
        fs = sec.get("font_size", 8.5)
        pdf.set_font(BODY_FONT, "", fs)
        if not rows:
            pdf.set_font(BODY_FONT, "", 10)
            pdf.cell(0, 8, "— គ្មានទិន្នន័យ —", align="C", new_x="LMARGIN", new_y="NEXT")
        else:
            shade = set(sec.get("shade_cols") or ())
            left = set(sec.get("align_left") or ())
            shaded, plain = FontFace(fill_color=SHADE), None
            with pdf.table(col_widths=sec.get("widths"), text_align="CENTER", line_height=fs * 0.62,
                           headings_style=FontFace(fill_color=HEAD_BG),
                           padding=0.6, repeat_headings=1) as table:
                hr = table.row()
                for j, h in enumerate(sec["header"]):
                    hr.cell(soft_wrap(str(h)))
                for r in rows:
                    row = table.row()
                    if isinstance(r, dict):               # a merged band across the whole row
                        row.cell(r["sep"], colspan=len(sec["header"]), style=FontFace(fill_color=SHADE, emphasis="BOLD"))
                        continue
                    for j, v in enumerate(r):
                        row.cell("" if v is None else _fmt(v), style=shaded if j in shade else plain,
                                 align="LEFT" if j in left else None)
        if sec.get("signatures"):
            pdf.signatures(sec["signatures"])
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
