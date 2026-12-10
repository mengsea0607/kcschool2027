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
import time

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
DEBOUNCE = 1.5                       # seconds: a burst of uploads gets ONE status card
SHOW_LAST = 10                       # rows of the status card (a message holds 4096 chars)
PDF_HELP = ("📎 បញ្ចូល PDF ជាឯកសារតែមួយ (សម្រាប់គ្រូ និងអ្នកគ្រប់គ្រង)\n"
            "1️⃣ ផ្ញើឯកសារ PDF ឬរូបថត ទៅ bot តាមលំដាប់ដែលចង់បាន "
            f"(ច្រើនបំផុត {MAX_FILES} ឯកសារ · សរុប {MAX_TOTAL >> 20}MB)\n"
            "2️⃣ ចុច «COMBINE PDF» ឬផ្ញើ /combine\n"
            "🗑 /clear ដើម្បីលុបឯកសារដែលបានផ្ញើ")


def _mb(n):
    return f"{n / 1048576:.1f} MB"


def _pdf_markup():
    return {"inline_keyboard": [
        [{"text": "📄 COMBINE PDF", "callback_data": "pdf:go"}],
        [{"text": "➕ Add Files", "callback_data": "pdf:add"},
         {"text": "🗑 Clear All", "callback_data": "pdf:clear"}]]}


def pdf_card(items):
    """The 'Files uploaded' status card (HTML)."""
    esc = lambda x: str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    total = sum(i["size"] or 0 for i in items)
    lines = ["បញ្ចូលឯកសារ PDF ច្រើនចូលគ្នា ជា PDF តែមួយ។", "", "📁 <b>Files uploaded</b>", ""]
    if len(items) > SHOW_LAST:
        lines += [f"<i>… and {len(items) - SHOW_LAST} earlier files</i>", ""]
    for it in items[-SHOW_LAST:]:
        lines += [f"📄 <b>{esc(it['name'])}</b>", f"      {_mb(it['size'] or 0)} · ✅ Ready", ""]
    lines += [f"<i>Total: {len(items)} file{'s' if len(items) != 1 else ''} • {_mb(total)}"
              f" (max {MAX_FILES} files · {MAX_TOTAL >> 20} MB)</i>", "",
              "✔️ <b>Ready to Combine</b>"]
    return "\n".join(lines)


def show_card(app, chat):
    """Send the status card at the bottom of the chat, then remove the previous one."""
    token = app.bot_token
    old = app.db.pdf_status_msg(chat)
    res = tg.call(token, "sendMessage", chat_id=chat, text=pdf_card(app.db.pdf_list(chat)),
                  parse_mode="HTML", reply_markup=_pdf_markup())
    if isinstance(res, dict) and res.get("message_id"):
        app.db.pdf_status_msg(chat, res["message_id"])
    if old:
        try:
            tg.call(token, "deleteMessage", chat_id=chat, message_id=old)
        except Exception:  # noqa: BLE001 - already gone / too old
            pass


def _may_combine(app, user):
    return bool(app.db.teacher_by_tg(user)) or user in app.admin_ids


def _fetch(token, items):
    """Download all files (a few at a time) -> list of bytes in the original order."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=16) as ex:
        return list(ex.map(lambda it: tg.download(token, it["file_id"]), items))


def combine_pdf(token, items, blobs=None):
    """Telegram files (PDF pages / images, in order) -> one PDF (bytes, page count)."""
    from PIL import Image
    from pypdf import PdfReader, PdfWriter
    blobs = blobs if blobs is not None else _fetch(token, items)
    w = PdfWriter()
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
    items = app.db.pdf_take(chat)                 # claimed: double clicks can't run it twice
    if not items:
        return say("📎 មិនទាន់មានឯកសារទេ។\n\n" + PDF_HELP)
    parts = split_parts(items)
    old = app.db.pdf_status_msg(chat)
    say(f"⏳ កំពុងបញ្ចូល {len(items)} ឯកសារ… សូមរង់ចាំ"
        + (f"\n(ធំជាង 50MB ដូច្នេះនឹងផ្ញើជា {len(parts)} ឯកសារ)" if len(parts) > 1 else ""))
    if old:                                       # the old card's buttons are dead now
        try:
            tg.call(app.bot_token, "deleteMessage", chat_id=chat, message_id=old)
        except Exception:  # noqa: BLE001
            pass
    stamp = f"{dt.datetime.now():%Y%m%d_%H%M}"
    blobs = _fetch(app.bot_token, items)          # download everything at once, 16 in parallel
    try:
        for n, part in enumerate(parts, 1):
            lo = sum(len(p) for p in parts[:n - 1])
            data, pages = combine_pdf(app.bot_token, part, blobs[lo:lo + len(part)])
            name = f"combined_{stamp}" + (f"_part{n}" if len(parts) > 1 else "") + ".pdf"
            cap = (f"✅ PDF រួម {len(part)} ឯកសារ · {pages} ទំព័រ · {_mb(len(data))}"
                   + (f" · ផ្នែក {n}/{len(parts)}" if len(parts) > 1 else ""))
            tg.send_document(app.bot_token, chat, name, data, caption=cap)
    except Exception as e:  # noqa: BLE001 - a broken/locked file: give the files back
        for it in items:
            app.db.pdf_add(chat, it["file_id"], it["name"], it["kind"], it["size"])
        return say(f"❌ មិនអាចបញ្ចូលបានទេ ({type(e).__name__})។ ពិនិត្យថាឯកសារមិនខូច ឬមិនមានពាក្យសម្ងាត់ "
                   "ហើយចុច /combine ម្តងទៀត (ឯកសារនៅរក្សាទុក)។")
    app.db.pdf_clear(chat)                        # queue is empty; forget the card too


def receive_file(app, msg, chat, user, say):
    if not _may_combine(app, user):
        return say("មុខងារបញ្ចូល PDF សម្រាប់គ្រូ និងអ្នកគ្រប់គ្រងដែលបានចូលប្រើប៉ុណ្ណោះ។")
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
        return say(f"📎 ឯកសារនីមួយៗធំពេក (លើស {MAX_ONE >> 20}MB — ដែនកំណត់របស់ Telegram bot)។")
    queued = app.db.pdf_list(chat)
    if len(queued) >= MAX_FILES:
        return say(f"📎 អាចបញ្ចូលបានច្រើនបំផុត {MAX_FILES} ឯកសារ។ ចុច COMBINE PDF ជាមុនសិន។")
    if sum(i["size"] or 0 for i in queued) + size > MAX_TOTAL:
        return say(f"📎 ទំហំសរុបលើស {MAX_TOTAL >> 20}MB។ ចុច COMBINE PDF ជាមុនសិន។")
    mine = app.db.pdf_add(chat, file_id, name, kind, size)
    if DEBOUNCE:
        time.sleep(DEBOUNCE)                      # wait for the rest of an album / burst
    if app.db.pdf_last_id(chat) == mine:          # only the last upload of the burst answers
        show_card(app, chat)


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
            if cb["data"] == "pdf:go":
                do_combine(app, chat, say)
            elif cb["data"] == "pdf:add":
                say("➕ ផ្ញើឯកសារ PDF ឬរូបថតបន្ថែមបាន (ច្រើនឯកសារក្នុងពេលតែមួយក៏បាន)")
            elif cb["data"] == "pdf:clear":
                db.pdf_clear(chat)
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
        return say("🗑 បានលុបឯកសារទាំងអស់")
    if text.startswith("/pdf"):
        return say(PDF_HELP)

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
