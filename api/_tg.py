"""Tiny Telegram Bot API client (stdlib only)."""
import json
import uuid
import urllib.error
import urllib.request

API = "https://api.telegram.org/bot{token}/{method}"


class TelegramError(Exception):
    pass


def _open(req):
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            out = json.loads(r.read())
    except urllib.error.HTTPError as e:
        out = json.loads(e.read() or b"{}")
    if not out.get("ok"):
        raise TelegramError(out.get("description", "telegram error"))
    return out["result"]


def call(token, method, **params):
    req = urllib.request.Request(API.format(token=token, method=method),
                                 data=json.dumps(params).encode(),
                                 headers={"Content-Type": "application/json"})
    return _open(req)


def send_document(token, chat_id, filename, data, caption=None):
    boundary = uuid.uuid4().hex
    parts = []
    fields = {"chat_id": str(chat_id)}
    if caption:
        fields["caption"] = caption
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                     .encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="document"; '
                 f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode())
    parts.append(data)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(API.format(token=token, method="sendDocument"),
                                 data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    return _open(req)


def start_markup(webapp_url):
    return {"inline_keyboard": [[{"text": "📋 បើកកម្មវិធីអវត្តមាន & ពិន្ទុ",
                                  "web_app": {"url": webapp_url}}]]}


def download(token, file_id):
    """Bytes of a file a user sent to the bot (Telegram allows bots up to 20 MB)."""
    path = call(token, "getFile", file_id=file_id)["file_path"]
    with urllib.request.urlopen(f"https://api.telegram.org/file/bot{token}/{path}", timeout=60) as r:
        return r.read()
