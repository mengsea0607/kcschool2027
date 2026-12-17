"""PDF split / edit helpers used by the Telegram bot (pure functions: bytes in, bytes out)."""
import io
import re

from pypdf import PdfReader, PdfWriter

KH2EN = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")


class PdfError(ValueError):
    """A problem the user can fix (bad page range, locked file...): the message is shown to them."""


def reader(data):
    try:
        r = PdfReader(io.BytesIO(data))
        if r.is_encrypted and not r.decrypt(""):
            raise PdfError("ឯកសារនេះមានពាក្យសម្ងាត់ មិនអាចកែបានទេ")
        len(r.pages)
    except PdfError:
        raise
    except Exception as e:  # noqa: BLE001 - broken file
        raise PdfError("ឯកសារ PDF ខូច ឬអានមិនបាន") from e
    return r


def page_count(data):
    return len(reader(data).pages)


def parse_pages(text, n):
    """'1-3, 5, 8-' -> [0, 1, 2, 4, 7, ...] (0-based, in the order written). 'all'/'ទាំងអស់' = every page."""
    t = (text or "").translate(KH2EN).lower().replace("–", "-").replace("—", "-").replace("،", ",")
    t = t.replace("ដល់", "-").strip()
    if t in ("all", "ទាំងអស់", "*"):
        return list(range(n))
    out = []
    for part in re.split(r"[,\s]+", t):
        if not part:
            continue
        m = re.fullmatch(r"(\d*)-(\d*)", part)
        if m and (m.group(1) or m.group(2)):
            a, z = int(m.group(1) or 1), int(m.group(2) or n)
            if a > z:
                a, z = z, a
        elif part.isdigit():
            a = z = int(part)
        else:
            raise PdfError(f"មិនយល់ «{part}» — សរសេរជា 1-3,5,8-")
        if a < 1 or z > n:
            raise PdfError(f"ទំព័រ {a if a < 1 else z} ក្រៅចន្លោះ (ឯកសារមាន {n} ទំព័រ)")
        out += range(a - 1, z)
    if not out:
        raise PdfError("សូមបញ្ជាក់ទំព័រ ឧ. 1-3,5")
    return out


def _write(r, idxs, rotate=None):
    w = PdfWriter()
    for i in idxs:
        page = w.add_page(r.pages[i])
        if rotate and i in rotate:
            page.rotate(rotate[i])
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def pick(data, idxs):
    """A new PDF with these pages (0-based, in this order)."""
    return _write(reader(data), idxs)


def split_groups(data, groups):
    """groups: [[idx, ...], ...] -> [(pdf bytes, label)]."""
    r = reader(data)
    return [(_write(r, g), _label(g)) for g in groups]


def _label(idxs):
    """[0, 1, 2, 4] -> 'p1-3_5'"""
    runs, start = [], None
    for k, i in enumerate(idxs):
        if start is None:
            start = prev = i
        elif i == prev + 1:
            prev = i
        else:
            runs.append((start, prev))
            start = prev = i
        if k == len(idxs) - 1:
            runs.append((start, prev))
    return "p" + "_".join(f"{a + 1}" if a == b else f"{a + 1}-{b + 1}" for a, b in runs)


def chunks(n, size):
    return [list(range(i, min(i + size, n))) for i in range(0, n, size)]


def delete_pages(data, idxs):
    r = reader(data)
    drop = set(idxs)
    keep = [i for i in range(len(r.pages)) if i not in drop]
    if not keep:
        raise PdfError("មិនអាចលុបគ្រប់ទំព័របានទេ")
    return _write(r, keep)


def rotate_pages(data, degrees, idxs=None):
    r = reader(data)
    n = len(r.pages)
    return _write(r, range(n), {i: degrees for i in (range(n) if idxs is None else idxs)})


def _overlay(r, draw):
    """A PDF with one page per page of r (same size) drawn by draw(pdf, i, w_mm, h_mm)."""
    from _pdf import _Doc
    pdf = _Doc("overlay", "P")
    pdf.set_auto_page_break(False)
    for i, page in enumerate(r.pages):
        w, h = float(page.mediabox.width), float(page.mediabox.height)
        if page.rotation in (90, 270):
            w, h = h, w
        wm, hm = w * 25.4 / 72, h * 25.4 / 72
        pdf.add_page(format=(wm, hm))
        draw(pdf, i, wm, hm)
    return PdfReader(io.BytesIO(bytes(pdf.output())))


def _stamp(data, draw):
    r = reader(data)
    ov = _overlay(r, draw)
    w = PdfWriter()
    for i, page in enumerate(r.pages):
        page.transfer_rotation_to_content()
        page.merge_page(ov.pages[i])
        w.add_page(page)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def number_pages(data):
    n = page_count(data)

    def draw(pdf, i, w, h):
        pdf.set_font("lat", "", 10)
        pdf.set_text_color(70, 70, 70)
        pdf.set_xy(0, h - 12)
        pdf.cell(w, 6, f"{i + 1} / {n}", align="C")
    return _stamp(data, draw)


def watermark(data, text):
    text = (text or "").strip()[:40]
    if not text:
        raise PdfError("សូមផ្ញើអក្សរសម្រាប់ទឹកសញ្ញា")

    def draw(pdf, i, w, h):
        size = max(24, min(60, int(w * 0.9 / max(len(text), 6) * 3.2)))
        pdf.set_font("sr", "", size)
        pdf.set_text_color(150, 150, 150)
        tw = pdf.get_string_width(text)
        with pdf.local_context(fill_opacity=0.28), pdf.rotation(45, w / 2, h / 2):
            pdf.set_xy(w / 2 - tw / 2, h / 2 - size * 0.18)
            pdf.cell(tw, size * 0.4, text)
    return _stamp(data, draw)


LEVELS = {"light": None, "mid": (65, None), "strong": (40, 1400),         # (JPEG quality, longest side in px)
          "xstrong": (30, 1000), "ultra": (22, 800)}
ORDER = ["light", "mid", "strong", "xstrong", "ultra"]                        # gentlest first


def compress(data, level="mid"):
    """Smaller PDF. light: lossless (streams, duplicates); mid: images re-saved at quality 65;
    strong: images also shrunk to at most 1400 px and quality 40. -> (bytes, saved bytes)"""
    r = reader(data)
    w = PdfWriter(clone_from=r)
    img_opts = LEVELS.get(level, LEVELS["mid"])
    for page in w.pages:
        page.compress_content_streams()
        if not img_opts:
            continue
        quality, side = img_opts
        try:
            for img in page.images:
                try:
                    pil = img.image
                    if side and max(pil.size) > side:
                        k = side / max(pil.size)
                        pil = pil.resize((max(1, int(pil.width * k)), max(1, int(pil.height * k))))
                    img.replace(pil, quality=quality)
                except Exception:  # noqa: BLE001 - exotic image: leave it as it is
                    continue
        except Exception:  # noqa: BLE001
            pass
    try:
        w.compress_identical_objects(remove_duplicates=True, remove_unreferenced=True)
    except TypeError:                                    # older pypdf
        w.compress_identical_objects(remove_identicals=True, remove_orphans=True)
    buf = io.BytesIO()
    w.write(buf)
    out = buf.getvalue()
    return (out, len(data) - len(out)) if len(out) < len(data) else (data, 0)


def compress_to(data, target):
    """Gentlest level whose result is <= target bytes. -> (bytes, level, reached)."""
    best, best_level = data, None
    for level in ORDER:
        out, saved = compress(data, level)
        if saved and len(out) < len(best):
            best, best_level = out, level
        if len(best) <= target:
            return best, best_level, True
    return best, best_level, len(best) <= target


def parse_target(text, size):
    """'10' / '10mb' / '10 MB' -> bytes;  '50%' -> half of size."""
    t = (text or "").translate(KH2EN).lower().replace(",", ".").strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(%|mb|m)?", t)
    if not m or float(m.group(1)) <= 0:
        raise PdfError("សូមផ្ញើទំហំគោលដៅ ឧ. 10 (MB) ឬ 50%")
    v = float(m.group(1))
    out = int(size * v / 100) if m.group(2) == "%" else int(v * 1048576)
    if m.group(2) == "%" and v >= 100:
        raise PdfError("ភាគរយត្រូវតិចជាង 100% ឧ. 50%")
    return out
