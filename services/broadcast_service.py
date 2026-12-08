import os
import json
import re
import time
import logging
from datetime import datetime
from typing import List, Optional, Tuple

from services import delivery_log
from services.wa_client import ConsoleClient

log = logging.getLogger("broadcast")
_engine = None
_claim_warned = False

ALL_KEYWORDS = {"all", "semua", "semua karyawan", "all employees", "*"}
PREFIXES = ("divisi:", "division:", "div:", "karyawan:", "employee:")

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_OK = "sukses"
STATUS_FAILED = "gagal"

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp")
CAPTION_LIMIT = 1024
 
def _get_engine():
    global _engine
    if _engine is None:
        from sqlalchemy import create_engine
        _engine = create_engine(os.getenv("DATABASE_URL"), pool_pre_ping=True, pool_recycle=1800)
    return _engine

def _now() -> datetime:
    tzname = os.getenv("APP_TIMEZONE")
    if tzname:
        try: 
            from zoneinfo import ZoneInfo
            return datetime.now(ZoneInfo(tzname)).replace(tzinfo=None)
        except Exception:
            log.warning("APP_TIMEZONE '%s' tidak valid; memakai jam server", tzname)
    return datetime.now()

def clean_phone(raw) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    if digits.startswith("620"):
        digits = "62" + digits[3:]
    return digits

def _tokens(target) -> List[str]:
    t = (target or "").strip()
    if not t:
        return []
    if t.startswith("["):
        try:
            data = json.loads(t)
            if isinstance(data, list):
                return [str(x).strip() for x in data if str(x).strip()]
        except ValueError:
            pass
    return [x.strip() for x in re.split(r"[,;\n]",t) if x.strip()]

def _parse_form_target(target):
    t = (target or "").strip()
    if not t.startswith("{"):
        return None
    try:
        data = json.loads(t)
    except ValueError:
        return None
    if not isinstance(data, dict) or "type" not in data:
        return None
    values = data.get("values") or []
    return str(data["type"]).lower(), [str(v).strip() for v in values if str(v).strip()]

def resolve_recipients(target, employees: List[dict]) -> Tuple[List[dict], List[str]]:
    form = _parse_form_target(target)
    if form is not None:
        ttype, values = form
        if ttype == "all":
            return list(employees), []
        if ttype not in ("divisions", "employees"):
            return [], [f"type tidak dikenal: {ttype}"]
        field = "division" if ttype == "divisions" else "employee_id"
        matched, seen, unmatched = [], set(), []
        for v in values:
            hits = [e for e in employees if str(e.get(field, "")).strip().lower() == v.lower()]
            if not hits:
                unmatched.append(v)
            for e in hits:
                if e.get("employee_id") not in seen:
                    seen.add(e.get("employee_id"))
                    matched.append(e)
        return matched, unmatched
    tokens = _tokens(target)
    if not tokens:
        return [], []
    if any(tok.lower() in ALL_KEYWORDS for tok in tokens):
        return list(employees), []

    matched, seen, unmatched = [], set(), []
    for tok in tokens:
        key = tok.lower()
        for p in PREFIXES:
            if key.startswith(p):
                key = key[len(p):].strip()
        hits = [
            e for e in employees
            if key in (str(e.get("employee_id", "")).lower(),
                       str(e.get("full_name", "")).lower(),
                       str(e.get("division", "")).lower())
        ]
        if not hits:
            unmatched.append(tok)
            continue
        for e in hits:
            if e.get("employee_id") not in seen:
                seen.add(e.get("employee_id"))
                matched.append(e)
    return matched, unmatched

def _set_status(broadcast_id: int, status: str) -> None:
    from sqlalchemy import text
    with _get_engine().begin() as conn:
        conn.execute(text("UPDATE broadcast_schedules SET status = :s WHERE id = :id"),
                     {"s": status, "id": broadcast_id})

def _claim(broadcast_id: int) -> bool:
    global _claim_warned
    from sqlalchemy import text
    try:
        with _get_engine().begin() as conn:
            res = conn.execute(text(
                "UPDATE broadcast_schedules SET status = :new WHERE id = :id AND status = :old"
            ), {"new": STATUS_PROCESSING, "id": broadcast_id, "old": STATUS_PENDING})
            return res.rowcount == 1
    except Exception as e:
        if not _claim_warned:
            log.warning("Tidak bisa mengisi status 'processing' (%s). Jika kolom status bertipe ENUM, jalankan: "
                        "ALTER TABLE broadcast_schedules MODIFY status " 
                        "ENUM('pending', 'processing', 'sukses', 'gagal') NOT NULL DEFAULT 'pending'", e)
            _claim_warned = True
        return True
            
def process_broadcast(b: dict, employees: List[dict], client, dry_run: bool = True,
                      update_status: bool = False, delay: float = 0.0) -> dict:
    recipients, unmatched = resolve_recipients(b.get("target_audience"), employees)
    message = b.get("message") or ""
    atype = (b.get("attachment_type") or "teks").lower()
    path = b.get("file_path") or ""
    use_file = atype != "teks" and bool(path)
    provider = type(client).__name__

    notes = []
    if atype != "teks" and not path:
        notes.append(f"attachment_type '{atype}' tapi file_path kosong; dikirim sebagai teks")
    file_error = f"file tidak ditemukan: {path}" if use_file and not os.path.exists(path) else None
    if file_error:
        notes.append(file_error)
    if use_file and atype == "gambar" and not path.lower().endswith(IMAGE_EXT):
        notes.append("attachment_type 'gambar' tetapi extensi file bukan gambar")
    if use_file and len(message) > CAPTION_LIMIT:
        notes.append(f"caption  {len(message)} karakter; WhatsApp Cloud API membatasi {CAPTION_LIMIT}")
    if unmatched:
        notes.append(f"target tidak cocok: {', '.join(unmatched)}")
    if not recipients:
        notes.append("target tidak cocok dengan karyawan mana pun")
    if not message.strip() and not use_file:
        notes.append("pesan kosong")

    results, ok, failed = [], 0, 0
    seen_phones = set()
    for i, emp in enumerate(recipients):
        phone = clean_phone(emp.get("whatsapp_number"))
        row = {"employee_id": emp.get("employee_id"), "name": emp.get("full_name"), "phone": phone}
        duplicate = phone in seen_phones
        if phone:
            seen_phones.add(phone)
        outcome, err, msg_id, attempted = None, None, None, False

        if not phone:
            row["result"] = "skipped: nomor kosong"
            failed += 1
        elif not 8 <= len(phone) <= 15:
            row["result"] = f"skipped: nomor tidak valid ({phone})"
            failed += 1
        elif duplicate:
            row["result"] = "skipped: nomor duplikat"
        elif file_error:
            row["result"] = ("would_fail: " if dry_run else "failed: ") + file_error
            failed += 1
            outcome, err = "failed", file_error
        elif dry_run:
            row["result"] = "would_send"
            ok += 1
        else:
            attempted = True
            try:
                if use_file:
                    msg_id = client.send_file(phone, path, caption=message)
                else:
                    msg_id = client.send_text(phone, message)
                row["result"] = "sent"
                outcome = "sent"
                ok += 1
            except Exception as e:
                err = str(e) or type(e).__name__
                row["result"] = f"failed: {err}"
                outcome = "failed"
                failed += 1

        if outcome and not dry_run:
            delivery_log.record(
                b.get("id"), emp.get("employee_id"), phone, outcome, error=err, provider=provider,
                provider_message_id=msg_id, attachment_type=atype if use_file else "teks",
                file_path=path if use_file else None, message=message
            )
        results.append(row)
        if attempted and delay and i < len(recipients) - 1:
            time.sleep(delay)

    if not dry_run and failed and ok:
        notes.append(f"{failed} dari {ok + failed} penerima gagal")

    status_after = None
    if not dry_run and update_status:
        status_after = STATUS_OK if ok > 0 else STATUS_FAILED
        try:
            _set_status(b["id"], status_after)
        except Exception as e:
            notes.append(f"gagal update status: {e}")
            status_after = None

    return {
        "id": b.get("id"),
        "scheduled_time": str(b.get("scheduled_time")),
        "status_before": b.get("status"),
        "status_after": status_after,
        "attachment_type": atype,
        "target_audience": b.get("target_audience"),
        "message": message,
        "ok": ok,
        "failed": failed,
        "recipients": results,
        "notes": notes,
    }

def run_due(client, dry_run: bool = True, broadcast_id: Optional[int] = None, only_due: bool = True,
            update_status: bool = True, force: bool = False) -> List[dict]:
    from sqlalchemy import text
    with _get_engine().connect() as conn:
        if broadcast_id is not None:
            rows = conn.execute(text(
                "SELECT * FROM broadcast_schedules WHERE id = :id"
            ),{"id": broadcast_id}).fetchall()
        else:
            q = "SELECT * FROM broadcast_schedules WHERE status = 'pending'"
            params = {}
            if only_due:
                q += " AND scheduled_time <= :now"
                params["now"] = _now()
            rows = conn.execute(text(
                q + " ORDER BY scheduled_time ASC"
            ), params).fetchall()
        employees = [dict(r._mapping) for r in conn.execute(text(
            "SELECT employee_id, full_name, whatsapp_number, division FROM employees"
        )).fetchall()] if rows else []

    if broadcast_id is not None and not rows:
        return [{"id": broadcast_id, "skipped": "broadcast tidak ditemukan"}]
    if not rows:
        return []

    delay = 0.0 if isinstance(client, ConsoleClient) else float(os.getenv("BROADCAST_DELAY_SECONDS", "2"))
    results = []
    for r in rows:
        b = dict(r._mapping)
        status = str(b.get("status")).lower()
        if not dry_run and update_status and status != STATUS_PENDING and not force:
            results.append({
                "id": b.get("id"),
                "skipped": f"status '{b.get('status')}' bukan pending (pakai force=true untuk kirim ulang)"
            })
            continue
        claimed = False
        if not dry_run and update_status and status == STATUS_PENDING:
            if not _claim(b["id"]):
                results.append({"id": b.get("id"), "skipped": "sudah diambil proses lain"})
                continue
            claimed = True
        try:
            results.append(process_broadcast(b, employees, client, dry_run, update_status, delay))
        except Exception as e:
            log.exception("Broadcast #%s gagal diproses", b.get("id"))
            if claimed:
                try:
                    _set_status(b["id"], STATUS_FAILED)
                except Exception:
                    log.exception("Broadcast #%s: gagal mengembalikan status", b.get("id"))
            results.append({"id": b.get("id"), "error": f"{type(e).__name__}: {e}"})
    return results
        
