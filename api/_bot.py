"""What the Telegram bot does with incoming messages (webhook updates).

  /start              welcome + button that opens the Mini App
  /start 123456       a teacher scanned their QR code -> link the account
  <student name>      a parent looks up a child's absences (month by month)
  PDF / photo files   teachers and admins: collect files, then /combine -> one PDF
"""
import calendar
import datetime as dt
import hashlib
import hmac
import io
import re

import _pdftools as pt
import _tg as tg
from _db import LABEL, MONTHS, PERIOD_TIME, WEEKDAYS

ICON = {"A": "❌", "L": "🕒", "E": "📝"}
KH2EN = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
MAX_LINES = 40
MAX_CHOICES = 8
HELP = ("👨‍👩‍👧 មាតាបិតា/អាណាព្យាបាល៖ ផ្ញើ ឈ្មោះសិស្ស ដើម្បីមើលអវត្តមាន\n"
        "ឧទាហរណ៍៖  សុខ ដារា\n\n"
        "👩‍🏫 គ្រូ៖ ស្កេន QR ដែលទទួលពីនាយក/លេខា ឬចុចប៊ូតុងខាងក្រោម ហើយបញ្ចូលលេខកូដ ៦ខ្ទង់")


def _norm_name(s):
    return re.sub(r"[\s​‌‍﻿]+", "", s or "").lower()


def _sign(token, payload):
    return hmac.new(token.encode(), payload.encode(), hashlib.sha256).hexdigest()[:12]


def _cb(token, student_id, ym):
    """Signed button data: shows that student's month, and can't be forged for another."""
    return f"m:{student_id}:{ym}:{_sign(token, f'{student_id}:{ym}')}"


def _shift(ym, n):
    y, m = map(int, ym.split("-"))
    m += n
    y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    return f"{y:04d}-{m:02d}"


def report_text(db, student, ym):
    y, m = map(int, ym.split("-"))
    last = calendar.monthrange(y, m)[1]
    rows = db.absences(f"{ym}-01", f"{ym}-{last:02d}", student_id=student["id"])
    year = db.absences(f"{y}-01-01", f"{y}-12-31", student_id=student["id"])
    cnt = {k: sum(1 for r in rows if r["status"] == k) for k in ICON}
    ycnt = {k: sum(1 for r in year if r["status"] == k) for k in ICON}
    lines = [f"👤 {student['name']} · ថ្នាក់ {student['class_name']}",
             f"📅 ខែ{MONTHS[m]} {y}",
             f"❌ អវត្តមាន {cnt['A']} ម៉ោង · 🕒 មកយឺត {cnt['L']} · 📝 សុំច្បាប់ {cnt['E']}", ""]
    if not rows:
        lines.append("✅ គ្មានអវត្តមានក្នុងខែនេះទេ")
    for r in rows[:MAX_LINES]:
        d = dt.date.fromisoformat(r["date"])
        lines.append(f"• {d.day:02d}/{d.month:02d} {WEEKDAYS.get(d.isoweekday(), '')} · ម៉ោង{r['period']} "
                     f"({PERIOD_TIME[r['period']]}) · {r['subject'] or '-'} · គ្រូ {r['teacher'] or '-'}"
                     f" — {ICON[r['status']]} {LABEL[r['status']]}")
    if len(rows) > MAX_LINES:
        lines.append(f"… និង {len(rows) - MAX_LINES} ទៀត")
    lines += ["", f"📊 សរុបឆ្នាំ {y}៖ ❌ {ycnt['A']} · 🕒 {ycnt['L']} · 📝 {ycnt['E']}"]
    return "\n".join(lines)


def report_markup(token, student_id, ym, today_ym):
    btn = []
    prev = _shift(ym, -1)
    btn.append({"text": f"◀️ ខែ{MONTHS[int(prev[5:])]}",
                "callback_data": _cb(token, student_id, prev)})
    if ym < today_ym:
        nxt = _shift(ym, 1)
        btn.append({"text": f"ខែ{MONTHS[int(nxt[5:])]} ▶️",
                    "callback_data": _cb(token, student_id, nxt)})
    return {"inline_keyboard": [btn]}


def find_students(db, text):
    """Student name -> matching students: exact name (spaces ignored) first, else names
    that contain what was typed."""
    q = _norm_name(re.sub(r"\d+", " ", (text or "").translate(KH2EN)))
    if len(q) < 2:
        return []
    everyone = db.students_all()
    exact = [s for s in everyone if _norm_name(s["name"]) == q]
    if exact:
        return exact
    if len(q) < 4:                       # too short to guess
        return []
    return [s for s in everyone if q in _norm_name(s["name"])]


# ---------------------------------------------------------------- combine PDF
MAX_FILES = 100
MAX_TOTAL = 200 * 1024 * 1024        # all queued files together
MAX_ONE = 20 * 1024 * 1024           # Telegram lets a bot download at most 20 MB per file
PART_BUDGET = 40 * 1024 * 1024       # one result PDF stays below Telegram's 50 MB upload limit
PDF_HELP = ("📎 បញ្ចូល PDF ជាឯកសារតែមួយ (សម្រាប់គ្រូ និងអ្នកគ្រប់គ្រង)\n"
            "1️⃣ ផ្ញើឯកសារ PDF ឬរូបថត ទៅ bot តាមលំដាប់ដែលចង់បាន\n"
            "2️⃣ ចុច «✅ បញ្ចូលគ្នា» ឬផ្ញើ /combine\n"
            "🗑 /clear ដើម្បីលុបឯកសារដែលបានផ្ញើ\n\n"
            "✂️ /split បំបែក PDF · ✏️ /edit កែ PDF (បង្វិល លុប តម្រៀបទំព័រ លេខទំព័រ ទឹកសញ្ញា បង្រួមទំហំ)\n"
            "🗜 /compress បង្រួមទំហំ PDF\n"
            "🧰 /pdf ម៉ឺនុយឧបករណ៍ PDF")


def _pdf_markup(n):
    return {"inline_keyboard": [[{"text": f"✅ បញ្ចូលគ្នាជា PDF ({n})", "callback_data": "pdf:go"},
                                 {"text": "🗑 លុបចោល", "callback_data": "pdf:clear"}]]}


def _may_combine(app, user):
    return bool(app.db.teacher_by_tg(user)) or user in app.admin_ids


def combine_pdf(token, items):
    """Telegram files (PDF pages / images, in order) -> one PDF (bytes, page count)."""
    from PIL import Image
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter()
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as ex:
        blobs = list(ex.map(lambda it: tg.download(token, it["file_id"]), items))
    for it, data in zip(items, blobs):
        if it["kind"] == "image":
            img = Image.open(io.BytesIO(data))
            img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, "PDF", resolution=150)
            data = buf.getvalue()
        r = PdfReader(io.BytesIO(data))
        if r.is_encrypted:
            r.decrypt("")
        for page in r.pages:
            w.add_page(page)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue(), len(w.pages)


def split_parts(items, budget=PART_BUDGET):
    """Keep the order; start a new part when the next file would push this one over the budget."""
    parts, cur, size = [], [], 0
    for it in items:
        sz = it["size"] or 0
        if cur and size + sz > budget:
            parts.append(cur)
            cur, size = [], 0
        cur.append(it)
        size += sz
    return parts + ([cur] if cur else [])


def do_combine(app, chat, say):
    items = app.db.pdf_list(chat)
    if not items:
        return say("📎 មិនទាន់មានឯកសារទេ។\n\n" + PDF_HELP)
    say(f"⏳ កំពុងបញ្ចូល {len(items)} ឯកសារ…")
    parts = split_parts(items)
    stamp = f"{dt.datetime.now():%Y%m%d_%H%M}"
    try:
        for n, part in enumerate(parts, 1):
            data, pages = combine_pdf(app.bot_token, part)
            name = f"combined_{stamp}" + (f"_part{n}" if len(parts) > 1 else "") + ".pdf"
            tg.send_document(app.bot_token, chat, name, data,
                             caption=f"✅ PDF រួម {len(part)} ឯកសារ · {pages} ទំព័រ"
                                     + (f" · ផ្នែក {n}/{len(parts)}" if len(parts) > 1 else ""))
    except Exception as e:  # noqa: BLE001 - a broken/locked file
        return say(f"❌ មិនអាចបញ្ចូលបានទេ ({type(e).__name__})។ ពិនិត្យថាឯកសារមិនខូច ឬមិនមានពាក្យសម្ងាត់។")
    app.db.pdf_clear(chat)


def receive_file(app, msg, chat, user, say):
    if not _may_combine(app, user):
        return say("មុខងារបញ្ចូល PDF សម្រាប់គ្រូ និងអ្នកគ្រប់គ្រងដែលបានចូលប្រើប៉ុណ្ណោះ។")
    tool = app.db.pdf_tool(chat)
    if tool and tool["mode"] in ("split", "edit", "compress"):
        return receive_tool_pdf(app, msg, chat, say)
    doc, photo = msg.get("document"), msg.get("photo")
    if doc:
        mime, name = doc.get("mime_type") or "", doc.get("file_name") or "file"
        if mime == "application/pdf" or name.lower().endswith(".pdf"):
            kind = "pdf"
        elif mime.startswith("image/"):
            kind = "image"
        else:
            return say("📎 ទទួលតែឯកសារ PDF ឬរូបភាពប៉ុណ្ណោះ។")
        size = doc.get("file_size") or 0
        file_id = doc["file_id"]
    else:
        kind, name, file_id, size = "image", "photo.jpg", photo[-1]["file_id"], photo[-1].get("file_size") or 0
    if size > MAX_ONE:
        return say(f"📎 ឯកសារធំពេក (លើស {MAX_ONE >> 20}MB — ដែនកំណត់របស់ Telegram bot)។")
    queued = app.db.pdf_list(chat)
    if len(queued) >= MAX_FILES:
        return say(f"📎 អាចបញ្ចូលបានច្រើនបំផុត {MAX_FILES} ឯកសារ។ ចុច ✅ បញ្ចូលគ្នា ជាមុនសិន។")
    if sum(i["size"] or 0 for i in queued) + size > MAX_TOTAL:
        return say(f"📎 ទំហំសរុបលើស {MAX_TOTAL >> 20}MB។ ចុច ✅ បញ្ចូលគ្នា ជាមុនសិន។")
    app.db.pdf_add(chat, file_id, name, kind, size)
    n = len(queued) + 1
    say(f"📎 បានទទួល៖ {name}\nសរុប {n} ឯកសារ · ផ្ញើបន្ថែម ឬចុចប៊ូតុងខាងក្រោម", _pdf_markup(n))


# ---------------------------------------------------------------- split / edit PDF
PDF_MENU = {"inline_keyboard": [
    [{"text": "📎 បញ្ចូល (Combine)", "callback_data": "pdf:mode:combine"}],
    [{"text": "✂️ បំបែក (Split)", "callback_data": "pdf:mode:split"},
     {"text": "✏️ កែ (Edit)", "callback_data": "pdf:mode:edit"}],
    [{"text": "🗜 បង្រួមទំហំ (Compress)", "callback_data": "pdf:mode:compress"}]]}
COMPRESS_MARKUP = {"inline_keyboard": [
    [{"text": "🗜 ស្រាល (គុណភាពដដែល)", "callback_data": "pdf:c:light"}],
    [{"text": "🗜 មធ្យម (បង្រួមរូបភាព)", "callback_data": "pdf:c:mid"}],
    [{"text": "🗜 ខ្លាំង", "callback_data": "pdf:c:strong"},
     {"text": "🗜 ខ្លាំងណាស់", "callback_data": "pdf:c:xstrong"},
     {"text": "🗜 តូចបំផុត", "callback_data": "pdf:c:ultra"}],
    [{"text": "🎯 ≤ 1MB", "callback_data": "pdf:c:t1"}, {"text": "🎯 ≤ 2MB", "callback_data": "pdf:c:t2"},
     {"text": "🎯 ≤ 5MB", "callback_data": "pdf:c:t5"}],
    [{"text": "🎯 កំណត់ទំហំគោលដៅ (ឧ. 200MB → 100MB)", "callback_data": "pdf:t:target"}],
    [{"text": "✅ ចប់", "callback_data": "pdf:t:done"}]]}
TOOL_MARKUP = {"inline_keyboard": [
    [{"text": "✂️ ទាញទំព័រ", "callback_data": "pdf:t:extract"},
     {"text": "📚 ១ ទំព័រ ១ ឯកសារ", "callback_data": "pdf:t:each"}],
    [{"text": "🧩 ចែកតាមចំនួនទំព័រ", "callback_data": "pdf:t:chunk"}],
    [{"text": "🔄 បង្វិល", "callback_data": "pdf:t:rotate"}, {"text": "🗑 លុបទំព័រ", "callback_data": "pdf:t:delete"}],
    [{"text": "🔀 តម្រៀបទំព័រ", "callback_data": "pdf:t:order"}, {"text": "↕️ បញ្ច្រាស់លំដាប់", "callback_data": "pdf:t:reverse"}],
    [{"text": "🔢 លេខទំព័រ", "callback_data": "pdf:t:number"}, {"text": "💧 ទឹកសញ្ញា", "callback_data": "pdf:t:wm"}],
    [{"text": "🗜 បង្រួមទំហំ", "callback_data": "pdf:t:compress"}],
    [{"text": "✅ ចប់", "callback_data": "pdf:t:done"}]]}
ROTATE_MARKUP = {"inline_keyboard": [[
    {"text": "↻ 90°", "callback_data": "pdf:rot:90"}, {"text": "🔃 180°", "callback_data": "pdf:rot:180"},
    {"text": "↺ 270°", "callback_data": "pdf:rot:270"}]]}
PROMPTS = {
    "extract": "✂️ ផ្ញើទំព័រដែលចង់ទាញ\n• 1-3,5 → ១ ឯកសារ (ទំព័រ ១ ដល់ ៣ និង ៥)\n• 1-3;4-6 → ២ ឯកសារ (ប្រើ ; បំបែកឯកសារ)\n• 8- → ពីទំព័រ ៨ ដល់ចុង",
    "chunk": "🧩 ផ្ញើចំនួនទំព័រក្នុងមួយឯកសារ ឧ. 5",
    "delete": "🗑 ផ្ញើទំព័រដែលចង់លុប ឧ. 2,4-6",
    "order": "🔀 ផ្ញើលំដាប់ទំព័រថ្មី ឧ. 3,1,2 (ទំព័រដែលមិនសរសេរ នឹងត្រូវដកចេញ)",
    "rotate": "🔄 ជ្រើសមុំ (គ្រប់ទំព័រ) ឬផ្ញើ «មុំ ទំព័រ» ឧ. 90 1-3,5",
    "wm": "💧 ផ្ញើអក្សរសម្រាប់ទឹកសញ្ញា ឧ. សម្ងាត់",
    "target": "🎯 ផ្ញើទំហំគោលដៅ\n• 10 → ត្រឹម 10 MB\n• 50% → កន្លះនៃទំហំដើម\nbot សាកល្បងកម្រិតពីស្រាលទៅខ្លាំង រហូតដល់ដល់ទំហំនោះ",
}


def _mb(n):
    return f"{n / 1048576:.1f} MB"


def _stem(name):
    return re.sub(r"\.pdf$", "", name or "file", flags=re.I)[:60] or "file"


def tool_card_text(st):
    mode = {"split": "✂️ បំបែក PDF", "compress": "🗜 បង្រួមទំហំ PDF"}.get(st["mode"], "✏️ កែ PDF")
    hint = ("ជ្រើសកម្រិតបង្រួម ពីធំទៅតូច៖ (ស្រាល = មិនប៉ះរូបភាព · 🎯 = បង្រួមរហូតដល់ទំហំដែលចង់បាន)" if st["mode"] == "compress" else
            "ជ្រើសរើសសកម្មភាព៖ (ឯកសារដែលកែរួច អាចកែបន្តទៀតបាន)")
    return f"{mode}\n📄 {st['name']} · {st['pages']} ទំព័រ · {_mb(st['size'] or 0)}\n\n{hint}"


def show_tool_card(app, chat):
    st = app.db.pdf_tool(chat)
    if st and st["file_id"]:
        tg.call(app.bot_token, "sendMessage", chat_id=chat, text=tool_card_text(st),
                reply_markup=COMPRESS_MARKUP if st["mode"] == "compress" else TOOL_MARKUP)


def set_pdf_mode(app, chat, mode, say):
    if mode == "combine":
        app.db.pdf_tool_clear(chat)
        return say(PDF_HELP)
    app.db.pdf_tool_set(chat, mode=mode, file_id=None, name=None, pages=None, size=None, awaiting=None)
    say({"split": "✂️ បំបែក PDF", "compress": "🗜 បង្រួមទំហំ PDF"}.get(mode, "✏️ កែ PDF") +
        f"\nផ្ញើឯកសារ PDF មួយមក (មិនលើស {MAX_ONE >> 20}MB)\n/pdf ដើម្បីប្តូរមុខងារ")


def receive_tool_pdf(app, msg, chat, say):
    doc = msg.get("document") or {}
    name = doc.get("file_name") or "file.pdf"
    if not doc or not (doc.get("mime_type") == "application/pdf" or name.lower().endswith(".pdf")):
        return say("📎 ផ្ញើឯកសារ PDF មួយប៉ុណ្ណោះ (/pdf ដើម្បីប្តូរមុខងារ)")
    if (doc.get("file_size") or 0) > MAX_ONE:
        return say(f"📎 ឯកសារធំពេក (លើស {MAX_ONE >> 20}MB — ដែនកំណត់របស់ Telegram bot)។")
    try:
        data = tg.download(app.bot_token, doc["file_id"])
        n = pt.page_count(data)
    except pt.PdfError as e:
        return say(f"⚠️ {e}")
    app.db.pdf_tool_set(chat, file_id=doc["file_id"], name=name, pages=n, size=len(data), awaiting=None)
    show_tool_card(app, chat)


def _send_files(app, chat, files, caption_of):
    for blob, fname in files:
        tg.send_document(app.bot_token, chat, fname, blob, caption=caption_of(blob, fname))


def _send_edit(app, chat, st, blob, suffix, note):
    """Send the edited PDF (with the tool buttons) and make it the file the next edit works on."""
    name = f"{_stem(st['name'])}_{suffix}.pdf"
    res = tg.send_document(app.bot_token, chat, name, blob,
                           caption=f"✅ {note} · {pt.page_count(blob)} ទំព័រ · {_mb(len(blob))}",
                           reply_markup=TOOL_MARKUP)
    fid = ((res or {}).get("document") or {}).get("file_id") if isinstance(res, dict) else None
    app.db.pdf_tool_set(chat, file_id=fid or st["file_id"], name=name if fid else st["name"],
                        pages=pt.page_count(blob) if fid else st["pages"], size=len(blob) if fid else st["size"],
                        awaiting=None)


def run_tool(app, chat, action, arg, say):
    """Do one split/edit action on the chat's current PDF. False -> the input was wrong (try again)."""
    st = app.db.pdf_tool(chat)
    if not st or not st["file_id"]:
        say("📎 ផ្ញើឯកសារ PDF មុនសិន (/split ឬ /edit)")
        return True
    try:
        data = tg.download(app.bot_token, st["file_id"])
        n = pt.page_count(data)
        stem = _stem(st["name"])
        if action in ("extract", "each", "chunk"):
            if action == "extract":
                groups = [pt.parse_pages(g, n) for g in (arg or "").split(";") if g.strip()]
                if not groups:
                    raise pt.PdfError("សូមបញ្ជាក់ទំព័រ ឧ. 1-3,5")
            elif action == "each":
                groups = [[i] for i in range(n)]
            else:
                size = int(str(arg).strip().translate(pt.KH2EN)) if str(arg).strip().translate(pt.KH2EN).isdigit() else 0
                if size < 1:
                    raise pt.PdfError("សូមផ្ញើលេខ ឧ. 5")
                groups = pt.chunks(n, size)
            if len(groups) > 100:
                raise pt.PdfError(f"ចេញជា {len(groups)} ឯកសារ — ច្រើនពេក (អតិបរមា ១០០)។ សូមប្រើចំនួនទំព័រធំជាងនេះ")
            say(f"⏳ កំពុងបំបែកជា {len(groups)} ឯកសារ…")
            files = [(blob, f"{stem}_{label}.pdf") for blob, label in pt.split_groups(data, groups)]
            _send_files(app, chat, files, lambda b, f: f"✂️ {f[len(stem) + 1:-4]} · {pt.page_count(b)} ទំព័រ · {_mb(len(b))}")
            app.db.pdf_tool_set(chat, awaiting=None)
            show_tool_card(app, chat)
            return True
        if action == "delete":
            out = pt.delete_pages(data, pt.parse_pages(arg, n))
            _send_edit(app, chat, st, out, "trimmed", "បានលុបទំព័រ")
        elif action == "order":
            out = pt.pick(data, pt.parse_pages(arg, n))
            _send_edit(app, chat, st, out, "reordered", "បានតម្រៀបទំព័រ")
        elif action == "reverse":
            out = pt.pick(data, list(range(n))[::-1])
            _send_edit(app, chat, st, out, "reversed", "បានបញ្ច្រាស់លំដាប់ទំព័រ")
        elif action == "rotate":
            m = re.fullmatch(r"\s*(-?\d+)\s*(.*)", str(arg).translate(pt.KH2EN))
            deg = int(m.group(1)) % 360 if m else -1
            if deg not in (90, 180, 270):
                raise pt.PdfError("មុំត្រូវតែ 90, 180 ឬ 270 ឧ. 90 1-3,5")
            idxs = pt.parse_pages(m.group(2), n) if m and m.group(2).strip() else None
            out = pt.rotate_pages(data, deg, idxs)
            _send_edit(app, chat, st, out, f"rot{deg}", f"បានបង្វិល {deg}°")
        elif action == "number":
            _send_edit(app, chat, st, pt.number_pages(data), "numbered", "បានដាក់លេខទំព័រ")
        elif action == "wm":
            _send_edit(app, chat, st, pt.watermark(data, arg), "watermark", "បានដាក់ទឹកសញ្ញា")
        elif action == "target":
            want = pt.parse_target(arg, len(data))
            if want >= len(data):
                raise pt.PdfError(f"ឯកសារមានទំហំ {_mb(len(data))} រួចហើយ តូចជាងគោលដៅ — សូមផ្ញើទំហំតូចជាងនេះ")
            say(f"⏳ កំពុងបង្រួមឲ្យដល់ {_mb(want)}…")
            out, level, reached = pt.compress_to(data, want)
            names = {"light": "ស្រាល", "mid": "មធ្យម", "strong": "ខ្លាំង", "xstrong": "ខ្លាំងណាស់", "ultra": "តូចបំផុត"}
            note = (f"{_mb(len(data))} → {_mb(len(out))} (កម្រិត {names.get(level, '—')})" if level else
                    "ឯកសារនេះបង្រួមលែងកើត")
            note = ("🎯 ដល់គោលដៅ ៖ " if reached else f"⚠️ មិនទាន់ដល់ {_mb(want)} — បង្រួមបានត្រឹម ៖ ") + note
            if not reached and level:
                note += "\n(ឯកសារមានអត្ថបទ/វ៉ិចទ័រច្រើន មិនអាចបង្រួមលើសនេះបាន)"
            tg.send_document(app.bot_token, chat, f"{_stem(st['name'])}_small.pdf", out,
                             caption=note, reply_markup=COMPRESS_MARKUP)
            app.db.pdf_tool_set(chat, awaiting=None)
        elif action in ("compress", "light", "mid", "strong", "xstrong", "ultra"):
            say("⏳ កំពុងបង្រួម…")
            out, saved = pt.compress(data, "mid" if action == "compress" else action)
            note = (f"{_mb(len(data))} → {_mb(len(out))} (តូចជាងមុន {saved * 100 // len(data)}%)" if saved else
                    "ឯកសារនេះបង្រួមលែងកើតទៀតហើយ (សាកល្បងកម្រិតខ្លាំងជាងនេះ)")
            if st["mode"] == "compress":          # the original stays: try another level on it
                tg.send_document(app.bot_token, chat, f"{_stem(st['name'])}_small.pdf", out,
                                 caption=f"✅ {note}", reply_markup=COMPRESS_MARKUP)
            else:
                _send_edit(app, chat, st, out, "small", note)
        else:
            return True
    except pt.PdfError as e:
        say(f"⚠️ {e}")
        return False
    except Exception as e:  # noqa: BLE001
        say(f"❌ មានបញ្ហា ({type(e).__name__})។ សូមព្យាយាមម្តងទៀត។")
        return True
    return True


def tool_callback(app, chat, data, say):
    """pdf:mode:* / pdf:t:* / pdf:rot:* buttons."""
    parts = data.split(":")
    if parts[1] == "mode":
        return set_pdf_mode(app, chat, parts[2], say)
    st = app.db.pdf_tool(chat)
    if not st or not st["file_id"]:
        return say("📎 ផ្ញើឯកសារ PDF មុនសិន (/split ឬ /edit)")
    if parts[1] == "rot":
        return run_tool(app, chat, "rotate", parts[2], say)
    if parts[1] == "c":                                   # pdf:c:<level> / pdf:c:t<MB> (quick size targets)
        if re.fullmatch(r"t\d+", parts[2]):
            return run_tool(app, chat, "target", parts[2][1:], say)
        return run_tool(app, chat, parts[2], None, say)
    act = parts[2]
    if act == "done":
        app.db.pdf_tool_clear(chat)
        return say("✅ រួចរាល់។ /pdf ដើម្បីប្រើម្តងទៀត")
    if act in ("each", "reverse", "number", "compress"):
        return run_tool(app, chat, act, None, say)
    app.db.pdf_tool_set(chat, awaiting=act)
    tg.call(app.bot_token, "sendMessage", chat_id=chat, text=PROMPTS[act],
            **({"reply_markup": ROTATE_MARKUP} if act == "rotate" else {}))


def tool_text(app, chat, text, say):
    """Text sent while the bot waits for a page list / number / watermark. True if it was used."""
    st = app.db.pdf_tool(chat)
    if not st or not st["awaiting"] or not st["file_id"]:
        return False
    run_tool(app, chat, st["awaiting"], text, say)
    return True


def leave_callback(app, cb, approve, lid):
    """An admin pressed ✅/❌ under a leave request sent to them as a PDF."""
    import _handlers as api
    user = (cb.get("from") or {}).get("id")
    r = api.leave_decide(api.Ctx(app, {"id": user}), lid, approve)
    msg = cb.get("message") or {}
    if r.status == 200:
        who = (app.db.teacher_by_tg(user) or {}).get("name") or "អ្នកគ្រប់គ្រង"
        answer = "✅ បានអនុម័ត" if approve else "❌ បានបដិសេធ"
        note = f"\n\n{answer} ដោយ {who}"
    else:
        answer = r.body.get("error", "មានបញ្ហា")
        note = f"\n\n⚪ {answer}" if r.status == 409 else ""
    tg.call(app.bot_token, "answerCallbackQuery", callback_query_id=cb["id"], text=answer)
    if msg.get("chat") and (r.status == 200 or r.status == 409):       # remove the buttons
        try:
            tg.call(app.bot_token, "editMessageCaption", chat_id=msg["chat"]["id"],
                    message_id=msg["message_id"], caption=((msg.get("caption") or "") + note)[:1024],
                    reply_markup={"inline_keyboard": []})
        except Exception:  # noqa: BLE001
            pass


def handle(app, update, site_url, today):
    """app: api.App (db, bot_token). today: date in school time zone."""
    token, db = app.bot_token, app.db
    open_app = {"inline_keyboard": [[{"text": "📋 បើកកម្មវិធីអវត្តមាន & ពិន្ទុ",
                                      "web_app": {"url": site_url}}]]} if site_url else None

    cb = update.get("callback_query")
    lm = re.fullmatch(r"lv:(ok|no):(\d+)", (cb or {}).get("data") or "")
    if cb and lm:
        return leave_callback(app, cb, lm.group(1) == "ok", int(lm.group(2)))
    if cb and (cb.get("data") or "").startswith("pdf:"):
        tg.call(token, "answerCallbackQuery", callback_query_id=cb["id"])
        chat = ((cb.get("message") or {}).get("chat") or {}).get("id")
        user = (cb.get("from") or {}).get("id")
        say = lambda t, markup=None: tg.call(token, "sendMessage", chat_id=chat, text=t,
                                             **({"reply_markup": markup} if markup else {}))
        if chat and _may_combine(app, user or chat):
            if cb["data"].startswith(("pdf:mode:", "pdf:t:", "pdf:rot:", "pdf:c:")):
                tool_callback(app, chat, cb["data"], say)
            elif cb["data"] == "pdf:go":
                do_combine(app, chat, say)
            elif cb["data"] == "pdf:clear":
                db.pdf_clear(chat)
                db.pdf_tool_clear(chat)
                say("🗑 បានលុបឯកសារទាំងអស់")
        return
    if cb:
        m = re.fullmatch(r"m:(\d+):(\d{4}-\d{2}):([0-9a-f]{12})", cb.get("data") or "")
        msg = cb.get("message") or {}
        if m and hmac.compare_digest(m.group(3), _sign(token, f"{m.group(1)}:{m.group(2)}")):
            s = db.student(int(m.group(1)))
            ym = min(m.group(2), today.strftime("%Y-%m"))
            if s and msg:
                tg.call(token, "editMessageText", chat_id=msg["chat"]["id"],
                        message_id=msg["message_id"], text=report_text(db, s, ym),
                        reply_markup=report_markup(token, s["id"], ym, today.strftime("%Y-%m")))
        tg.call(token, "answerCallbackQuery", callback_query_id=cb["id"])
        return

    msg = update.get("message") or {}
    chat = (msg.get("chat") or {}).get("id")
    user = (msg.get("from") or {}).get("id")
    text = (msg.get("text") or "").strip()
    if not chat or (msg.get("chat") or {}).get("type") not in (None, "private"):
        return

    def say(t, markup=None):
        params = {"chat_id": chat, "text": t}
        if markup:
            params["reply_markup"] = markup
        tg.call(token, "sendMessage", **params)

    if msg.get("document") or msg.get("photo"):
        return receive_file(app, msg, chat, user, say)
    if not text:
        return
    if text.startswith("/combine"):
        return do_combine(app, chat, say) if _may_combine(app, user) else say(PDF_HELP)
    if text.startswith("/clear"):
        db.pdf_clear(chat)
        db.pdf_tool_clear(chat)
        return say("🗑 បានលុបឯកសារទាំងអស់")
    if text.startswith(("/split", "/edit", "/compress")):
        if not _may_combine(app, user):
            return say("មុខងារ PDF សម្រាប់គ្រូ និងអ្នកគ្រប់គ្រងដែលបានចូលប្រើប៉ុណ្ណោះ។")
        return set_pdf_mode(app, chat, text[1:].split()[0].split("@")[0], say)
    if text.startswith("/pdf"):
        if not _may_combine(app, user):
            return say(PDF_HELP)
        return say("🧰 ឧបករណ៍ PDF — ជ្រើសរើសមុខងារ៖", PDF_MENU)

    if text.startswith("/start"):
        payload = text[6:].strip()
        if re.fullmatch(r"\d{6}", payload):                    # teacher QR code
            t, e = db.link_teacher(payload, user)
            if e == "not_found":
                return say("❌ លេខកូដមិនត្រឹមត្រូវ ឬត្រូវបានប្តូរ។ សូមសុំ QR ថ្មីពីនាយក/លេខា។")
            if e == "taken":
                return say("⚠️ លេខកូដនេះត្រូវបានប្រើដោយគណនីផ្សេងរួចហើយ។ សូមទាក់ទងនាយក/លេខា។")
            return say(f"✅ សួស្តី {t['name']}! គណនីរបស់អ្នកត្រូវបានភ្ជាប់ហើយ។\n"
                       "ចុចប៊ូតុងខាងក្រោមដើម្បីចុះអវត្តមាន និងបញ្ចូលពិន្ទុ 👇", open_app)
        t = db.teacher_by_tg(user)
        if t:
            return say(f"សួស្តី {t['name']}! ចុចប៊ូតុងខាងក្រោមដើម្បីបើកកម្មវិធី 👇", open_app)
        return say("សួស្តី! 🙏\n\n" + HELP, open_app)
    if text.startswith("/logout"):
        t = db.teacher_by_tg(user)
        if not t:
            return say("អ្នកមិនទាន់ចូលជាគ្រូទេ។")
        db.logout_teacher(t["id"])
        return say(f"🚪 {t['name']} បានចាកចេញ។ ស្កេន QR ឬវាយលេខកូដម្តងទៀត ដើម្បីចូលវិញ។")
    if text.startswith("/help"):
        return say(HELP + ("\n\n" + PDF_HELP if _may_combine(app, user) else ""), open_app)
    if text.startswith("/"):
        return
    if _may_combine(app, user) and tool_text(app, chat, text, say):
        return

    found = find_students(db, text)
    ym = today.strftime("%Y-%m")
    if not found:
        return say("🔍 រកមិនឃើញសិស្សឈ្មោះនេះទេ។ សូមពិនិត្យអក្ខរាវិរុទ្ធ ហើយផ្ញើ គោត្តនាម និងនាម ពេញ\n"
                   "ឧទាហរណ៍៖  សុខ ដារា")
    if len(found) == 1:
        s = found[0]
        return say(report_text(db, s, ym), report_markup(token, s["id"], ym, ym))
    if len(found) > MAX_CHOICES:
        return say(f"🔍 មានសិស្ស {len(found)} នាក់ដែលមានឈ្មោះស្រដៀងនេះ។ សូមផ្ញើ គោត្តនាម និងនាម ពេញ។")
    found.sort(key=lambda s: (s["class_name"], s["name"]))
    say("🔍 មានសិស្សច្រើននាក់ដែលមានឈ្មោះនេះ។ សូមជ្រើសរើស៖", {"inline_keyboard": [
        [{"text": f"{s['name']} · ថ្នាក់ {s['class_name']}",
          "callback_data": _cb(token, s["id"], ym)}]
        for s in found]})
