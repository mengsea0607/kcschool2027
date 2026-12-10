"""The only Vercel function. vercel.json sends every /api/* request here.

  /api/me, /api/att/... ...   JSON API used by the Mini App (public/index.html)
  /api/telegram               Telegram webhook (answers /start)
  /api/status                 check-up page: shows what is configured and what is missing

Settings (Vercel → Project → Settings → Environment Variables):
  BOT_TOKEN   from @BotFather                                  (required)
  ADMIN_IDS   Telegram ids of director/secretary, comma separated
  DATABASE_URL is added automatically when you connect Neon (Vercel → Storage).
The Telegram webhook is set automatically on the first request of the production site.
"""
import hashlib
import hmac
import json
import logging
import os
import sys
import threading
import traceback
from urllib.parse import parse_qsl

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import _bot  # noqa: E402
import _db  # noqa: E402
import _excel  # noqa: E402
import _handlers as api  # noqa: E402
import _tg as tg  # noqa: E402

log = logging.getLogger("school")
logging.basicConfig(level=logging.INFO)

DATA = os.path.join(ROOT, "data")
STATUS_TEXT = {200: "200 OK", 400: "400 Bad Request", 401: "401 Unauthorized", 403: "403 Forbidden",
               404: "404 Not Found", 405: "405 Method Not Allowed", 409: "409 Conflict",
               500: "500 Internal Server Error"}


# ------------------------------------------------------------------ settings
def env(name):
    return os.getenv(name, "").strip()


def bot_token():
    return env("BOT_TOKEN")


def admin_ids():
    out = set()
    for x in env("ADMIN_IDS").replace(" ", "").split(","):
        if x.isdigit():
            out.add(int(x))
    return out


def site_url():
    """WEBAPP_URL if set, else the project's production address on Vercel."""
    url = env("WEBAPP_URL") or (f"https://{env('VERCEL_PROJECT_PRODUCTION_URL')}"
                                if env("VERCEL_PROJECT_PRODUCTION_URL") else "")
    return url.rstrip("/")


def webhook_secret():
    return hashlib.sha256(("webhook:" + bot_token()).encode()).hexdigest()[:40]


# ------------------------------------------------------------------ database (opened once per instance)
_lock = threading.Lock()
_app = None


def open_db():
    db = _db.DB()
    if not db.has_teachers():
        db.seed_from_excel(_excel.parse_workbook(os.path.join(DATA, "teachers.xlsx")))
    if not db.has_schedule():
        db.seed_schedule(_excel.parse_schedule(os.path.join(DATA, "schedule.xlsx")))
    if not db.meta_get("staff_list_v1"):           # data/staff.csv: sex, job, order on the sheet
        import csv
        with open(os.path.join(DATA, "staff.csv"), encoding="utf-8") as f:
            rows = [(int(r["ល.រ"]), r["ឈ្មោះ"].strip(), r["ភេទ"].strip(), r["តួនាទី"].strip())
                    for r in csv.DictReader(f)]
        db.apply_staff_list(rows)
        db.meta_set("staff_list_v1", True)
    if db.student_count() == 0:
        rows, _warnings = _excel.read_ministry_students(os.path.join(DATA, "students.xlsx"))
        db.add_students(rows)
    return db


def get_app():
    global _app
    if _app is None:
        with _lock:
            if _app is None:
                if not bot_token():
                    raise RuntimeError("BOT_TOKEN is not set")
                app_ = api.App(open_db(), bot_token(), admin_ids())
                app_.start_link = start_link
                app_.notify = lambda chat, text: tg.call(bot_token(), "sendMessage", chat_id=chat, text=text)
                app_.notify_doc = lambda chat, name, data, caption, markup=None: tg.send_document(
                    bot_token(), chat, name, data, caption, markup)
                _app = app_
    return _app


_username = None


def start_link(code):
    """t.me link that opens the bot with /start <code> (teacher QR login)."""
    global _username
    if not _username:
        _username = tg.call(bot_token(), "getMe").get("username")
    return f"https://t.me/{_username}?start={code}" if _username else None


# ------------------------------------------------------------------ telegram
_hook_checked = False


def ensure_webhook(force=False):
    """Point the bot at this site (only from the production deployment)."""
    global _hook_checked
    if (_hook_checked and not force) or not bot_token() or not site_url():
        return None
    if not force and env("VERCEL") and env("VERCEL_ENV") != "production":
        return None
    _hook_checked = True
    want = site_url() + "/api/telegram"
    info = tg.call(bot_token(), "getWebhookInfo")
    if force or info.get("url") != want or set(info.get("allowed_updates") or []) != set(UPDATES):
        tg.call(bot_token(), "setWebhook", url=want, secret_token=webhook_secret(),
                allowed_updates=UPDATES)
        tg.call(bot_token(), "setMyCommands", commands=[
            {"command": "start", "description": "បើកកម្មវិធី"},
            {"command": "help", "description": "របៀបស្វែងរកអវត្តមានសិស្ស"},
            {"command": "combine", "description": "បញ្ចូល PDF/រូបថតដែលបានផ្ញើ ជា PDF តែមួយ"},
            {"command": "pdf", "description": "របៀបបញ្ចូល PDF"},
            {"command": "logout", "description": "គ្រូចាកចេញពីគណនី"}])
        tg.call(bot_token(), "setChatMenuButton", menu_button={
            "type": "web_app", "text": "📋 កម្មវិធី", "web_app": {"url": site_url()}})
        info = tg.call(bot_token(), "getWebhookInfo")
    return info


UPDATES = ["message", "callback_query"]


def telegram_update(update):
    _bot.handle(get_app(), update, site_url(), api.today())


# ------------------------------------------------------------------ status page
def status():
    ok, bad = "✅", "❌"
    out = {"BOT_TOKEN": ok if bot_token() else bad + " មិនទាន់ដាក់ (Settings → Environment Variables)",
           "ADMIN_IDS": (ok + " " + ",".join(map(str, sorted(admin_ids())))) if admin_ids()
           else "⚠️ មិនទាន់ដាក់ (គ្មានអ្នកគ្រប់គ្រង)",
           "site": site_url() or bad}
    if not _db.database_url():
        out["database"] = bad + " មិនទាន់ភ្ជាប់ (Storage → Neon → Connect)"
    else:
        try:
            db = get_app().db
            out["database"] = (f"{ok} គ្រូ {len(db.all_teachers())} · ថ្នាក់ {len(db.classes())} · "
                               f"សិស្ស {db.student_count()}")
        except Exception as e:  # noqa: BLE001
            out["database"] = f"{bad} {type(e).__name__}: {e}"
    if bot_token():
        try:
            me = tg.call(bot_token(), "getMe")
            out["bot"] = f"{ok} @{me.get('username')}"
            info = ensure_webhook(force=True)
            if info is None:
                info = tg.call(bot_token(), "getWebhookInfo")
            good = info.get("url") == site_url() + "/api/telegram"
            out["webhook"] = (ok if good else bad) + " " + (info.get("url") or "(none)")
            if info.get("last_error_message"):
                out["webhook_last_error"] = info["last_error_message"]
        except Exception as e:  # noqa: BLE001
            out["bot"] = f"{bad} {e}"
    return out


# ------------------------------------------------------------------ WSGI app
def reply(start_response, code, body, ctype="application/json; charset=utf-8", headers=()):
    if not isinstance(body, (bytes, bytearray)):
        body = json.dumps(body, ensure_ascii=False, indent=None).encode()
    start_response(STATUS_TEXT.get(code, f"{code} Error"),
                   [("Content-Type", ctype), ("Content-Length", str(len(body))),
                    ("Cache-Control", "no-store"), *headers])
    return [bytes(body)]


def read_json(environ):
    n = int(environ.get("CONTENT_LENGTH") or 0)
    return json.loads(environ["wsgi.input"].read(n) or b"{}") if n > 0 else {}


def request_path(environ, query):
    """vercel.json rewrites /api/<x> to /api/index?__path=<x>, because after a rewrite
    the function may only see /api/index. Use the original path when it is known."""
    sub = query.pop("__path", None)
    if sub is not None:
        path = "/api/" + sub.strip("/")
    else:
        path = environ.get("PATH_INFO") or "/"
    return path.rstrip("/") or "/"


def app(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET").upper()
    query = dict(parse_qsl(environ.get("QUERY_STRING", "")))
    path = request_path(environ, query)
    try:
        if path == "/api/status":
            return reply(start_response, 200, status())

        if path == "/api/telegram":
            got = environ.get("HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN", "")
            if not bot_token() or not hmac.compare_digest(got, webhook_secret()):
                return reply(start_response, 403, {"error": "forbidden"})
            try:
                telegram_update(read_json(environ))
            except Exception:  # noqa: BLE001 - always 200, or Telegram retries forever
                log.exception("telegram update failed")
            return reply(start_response, 200, {"ok": True})

        try:
            ensure_webhook()
        except Exception:  # noqa: BLE001 - never block the app because of Telegram
            log.exception("webhook setup failed")

        body = {}
        if method == "POST":
            try:
                body = read_json(environ)
            except ValueError:
                return reply(start_response, 400, {"error": "bad json"})
        init = environ.get("HTTP_X_INIT_DATA", "")
        ctx = get_app()
        r = api.handle(ctx, method, path, query, body, init)
        if r.filename:
            if query.get("send") == "1":            # send the Excel file to the user's chat
                user = api.validate_init_data(init, ctx.bot_token) or ctx.dev_user
                if not user:
                    return reply(start_response, 401, {"error": "សូមបើកតាម Telegram"})
                tg.send_document(ctx.bot_token, user["id"], r.filename, r.body)
                return reply(start_response, 200, {"ok": True, "sent": True})
            return reply(start_response, 200, r.body, r.ctype,
                         [("Content-Disposition", f'attachment; filename="{r.filename}"')])
        if r.status == 404:
            return reply(start_response, 404, {**r.body, "path": path})
        return reply(start_response, r.status, r.body)
    except Exception as e:  # noqa: BLE001
        log.error("%s %s failed\n%s", method, path, traceback.format_exc())
        return reply(start_response, 500, {"error": f"{type(e).__name__}: {e}",
                                           "help": "បើក /api/status ដើម្បីមើលបញ្ហា"})
