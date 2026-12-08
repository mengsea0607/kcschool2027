"""What the Telegram bot does with incoming messages (webhook updates).

  /start              welcome + button that opens the Mini App
  /start 123456       a teacher scanned their QR code -> link the account
  <name> <student id> a parent looks up a child's absences (month by month)
"""
import calendar
import datetime as dt
import hashlib
import hmac
import re

import _tg as tg
from _db import LABEL, MONTHS, PERIOD_TIME, WEEKDAYS

ICON = {"A": "❌", "L": "🕒", "E": "📝"}
KH2EN = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
MAX_LINES = 40
HELP = ("👨‍👩‍👧 មាតាបិតា/អាណាព្យាបាល៖ ផ្ញើ ឈ្មោះសិស្ស និងលេខសម្គាល់សិស្ស ជាមួយគ្នា ដើម្បីមើលអវត្តមាន\n"
        "ឧទាហរណ៍៖  សុខ ដារា 14500\n\n"
        "👩‍🏫 គ្រូ៖ ស្កេន QR ដែលទទួលពីនាយក/លេខា ឬចុចប៊ូតុងខាងក្រោម ហើយបញ្ចូលលេខកូដ ៦ខ្ទង់")


def _norm_name(s):
    return re.sub(r"[\s​‌‍﻿]+", "", s or "").lower()


def _sign(token, payload):
    return hmac.new(token.encode(), payload.encode(), hashlib.sha256).hexdigest()[:12]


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
                "callback_data": f"m:{student_id}:{prev}:{_sign(token, f'{student_id}:{prev}')}"})
    if ym < today_ym:
        nxt = _shift(ym, 1)
        btn.append({"text": f"ខែ{MONTHS[int(nxt[5:])]} ▶️",
                    "callback_data": f"m:{student_id}:{nxt}:{_sign(token, f'{student_id}:{nxt}')}"})
    return {"inline_keyboard": [btn]}


def find_student(db, text):
    """'<name> <code>' -> (student | None, reason)"""
    t = (text or "").translate(KH2EN)
    codes = re.findall(r"\d{3,}", t)
    name = _norm_name(re.sub(r"\d+", " ", t))
    if not codes or not name:
        return None, "format"
    for code in codes:
        for s in db.find_student(code):
            if _norm_name(s["name"]) == name:
                return s, None
    return None, "not_found"


def handle(app, update, site_url, today):
    """app: api.App (db, bot_token). today: date in school time zone."""
    token, db = app.bot_token, app.db
    open_app = {"inline_keyboard": [[{"text": "📋 បើកកម្មវិធីអវត្តមាន & ពិន្ទុ",
                                      "web_app": {"url": site_url}}]]} if site_url else None

    cb = update.get("callback_query")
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
    if not chat or not text or (msg.get("chat") or {}).get("type") not in (None, "private"):
        return

    def say(t, markup=None):
        params = {"chat_id": chat, "text": t}
        if markup:
            params["reply_markup"] = markup
        tg.call(token, "sendMessage", **params)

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
    if text.startswith("/help"):
        return say(HELP, open_app)
    if text.startswith("/"):
        return

    s, why = find_student(db, text)
    if not s:
        if why == "format":
            return say("សូមផ្ញើ ឈ្មោះសិស្ស និងលេខសម្គាល់សិស្ស ជាមួយគ្នា\nឧទាហរណ៍៖  សុខ ដារា 14500")
        return say("🔍 រកមិនឃើញសិស្សដែលមានឈ្មោះ និងលេខសម្គាល់នេះទេ។\n"
                   "សូមពិនិត្យអក្ខរាវិរុទ្ធឈ្មោះ និងលេខសម្គាល់ (មាននៅលើកាតសិស្ស ឬសួរគ្រូបន្ទុកថ្នាក់)។")
    ym = today.strftime("%Y-%m")
    say(report_text(db, s, ym), report_markup(token, s["id"], ym, ym))
