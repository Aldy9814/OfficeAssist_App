import os
import time
from urllib.parse import quote

from services import delivery_log, vehicle_service
from services.broadcast_service import clean_phone
from services.dispatcher import handle_message
from services.wa_client import ConsoleClient

MAX_LEN = 500
INBOX_FILE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".docx", ".doc", ".pptx", ".xls", ".xlsx", ".csv", ".txt"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
REPORT_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

class ChatError(ValueError):
    """Masukan tidak valid (akan dijadikan HTTP 400)."""

def run_chat(sender, text, handler=handle_message) -> dict:
    text = (text or "").strip()
    if not text:
        raise ChatError("Pesan kosong")
    if len(text) > MAX_LEN:
        raise ChatError(f"Pesan terlalu panjang (maksimal {MAX_LEN} karakter)")
    phone = clean_phone(sender)
    if not phone:
        raise ChatError("Nomor pengiriman kosong")

    client = ConsoleClient()
    meta = {}
    t0 = time.perf_counter()
    handler(phone, text, client, meta=meta)
    duration_ms = int((time.perf_counter() - t0) * 1000)

    replies = []
    for m in client.sent:
        if m["type"] == "text":
            replies.append({"type": "text", "text": m["text"]})
        else:
            name = os.path.basename(m["path"])
            replies.append({
                "type": "file", 
                "filename": name, 
                "caption": m.get("caption", ""), 
                "url": f"/api/chat/file/{quote(name)}"
            })
    return {
        "replies": replies,
        "meta": {
            "intent": meta.get("intent"),
            "status": meta.get("status"),
            "parsed": meta.get("parsed"),
            "timings": meta.get("timings"),
            "duration_ms": duration_ms
        },
    }

def resolve_report_file(filename):
    safe = os.path.basename(filename or "")
    if not safe or safe != filename or not safe.lower().endswith(".xlsx"):
        return None
    path = os.path.join(vehicle_service.REPORT_DIR, safe)
    return path if os.path.isfile(path) else None

def _delivery_public(d: dict) -> dict:
    path = d.get("file_path") or ""
    name = os.path.basename(path) if path else None
    ext = os.path.splitext(name)[1].lower() if name else ""
    has_file = bool(name) and ext in INBOX_FILE_EXT and os.path.isfile(path)
    return {
        "id": d["id"],
        "broadcast_id": d.get("broadcast_id"),
        "status": d.get("status"),
        "error": d.get("error"),
        "provider": d.get("provider"),
        "attachment_type": d.get("attachment_type"),
        "message": d.get("message") or "",
        "created_at": d.get("created_at"),
        "filename": name,
        "is_image": ext in IMAGE_EXT,
        "file_url": f"/api/chat/inbox/file/{d['id']}" if has_file else None,
    }

def inbox_view(sender, after=None, limit=5) -> dict:
    phone = clean_phone(sender)
    if not phone:
        raise ChatError("Nomor pengiriman kosong")
    limit = max(1, min(int(limit), 20))
    rows, last_id = delivery_log.fetch_for_phone(phone, after, limit)
    return {"messages": [_delivery_public(r) for r in rows], "last_id": last_id}

def resolve_delivery_file(delivery_id):
    row = delivery_log.get_delivery(delivery_id)
    path = (row or {}).get("file_path") or ""
    if not path or os.path.splitext(path)[1].lower() not in INBOX_FILE_EXT or not os.path.isfile(path):
        return None
    return path