import logging
from datetime import datetime
from typing import List, Optional, Tuple

from sqlalchemy import text

log = logging.getLogger("broadcast.delivery")

_ready = False
_warned = False

DDL = """
CREATE TABLE IF NOT EXIST broadcast_deliveries (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    broadcast_id INT NULL,
    employee_id VARCHAR(64) NULL,
    whatsapp_number VARCHAR(32) NOT NULL,
    status VARCHAR(14) NOT NULL,
    error VARCHAR(500) NULL,
    provider VARCHAR(32) NULL,
    provider_message_id VARCHAR(128) NULL,
    attachment_type VARCHAR(16) NULL,
    file_path VARCHAR(500) NULL,
    message TEXT NULL,
    created_at DATETIME NOT NULL,
    INDEX idx_bd_phone (whatsapp_number, id),
    INDEX idx_bd_broadcast (broadcast_id)
) DEFAULT CHARSET=utf8mb4
"""

def _get_engine():
    from services.broadcast_service import _get_engine as get
    return get()

def _warn(msg: str) -> None:
    global _warned
    if not _warned:
        log.warning("%s (pencatatan pengiriman dilewati; broadcast tetap berjalan)", msg)
        _warned = True

def ensure_table() -> bool:
    global _ready
    if _ready: 
        return True
    try:
        with _get_engine().begin() as conn:
            conn.execute(text(DDL))
        _ready = True
    except Exception as e:
        _warn(f"tabel broadcast_deliveries tidak tersedia: {e}")
    return _ready

def record(
        broadcast_id, employee_id, 
        phone: str, 
        status: str, 
        *, 
        error: Optional[str] = None,
        provider: Optional[str] = None, 
        provider_message_id: Optional[str] = None,
        attachment_type: Optional[str] = None, 
        file_path: Optional[str] = None,
        message: Optional[str] = None
    ) -> None:
    if not ensure_table():
        return
    try:
        with _get_engine().begin() as conn:
            conn.execute(text(
                "INSERT INTO broadcast_deliveries (broadcast_id, employee_id, whatsapp_number, status, error, "
                "provider, provider_message_id, attachment_type, file_path, message, created_at) "
                "VALUES (:bid, :eid, :phone, :status, :error, :provider, :pmid, :atype, :fpath, :msg, :ts)"
            ), {
                "bid": broadcast_id, 
                "eid": None if employee_id is None else str(employee_id), 
                "phone": phone,
                "status": status, 
                "error": (error or None) and error[:500], 
                "provider": provider,
                "pmid": provider_message_id and str(provider_message_id)[:128], 
                "atype": attachment_type,
                "fpath": file_path, 
                "msg": message, 
                "ts": datetime.now(),
            })
    except Exception as e:
        _warn(f"gagal mencatat pengiriman: {e}")

def fetch_for_phone(phone: str,after_id: Optional[int] = None, limit: int = 5) -> Tuple[List[dict], int]:
    if not ensure_table():
        return [], after_id or 0
    with _get_engine().connect() as conn:
        if after_id is None:
            rows = conn.execute(text(
                "SELECT * FROM broadcast_deliveries WHERE whatsapp_number = :p ORDER BY id DESC LIMIT :n"
            ), {"p": phone, "n": limit}).fetchall()
            rows = list(reversed(rows))
        else:
            rows = conn.execute(text(
                "SELECT * FROM broadcast_deliveries WHERE whatsapp_number = :p AND id > :a ORDER BY id ASC LIMIT 50"
            ), {"p": phone, "a": after_id}).fetchall()
    items = []
    for r in rows:
        d = dict(r._mapping)
        d["created_at"] = str(d.get("created_at"))[:19]
        items.append(d)
    return items, (items[-1]["id"] if items else (after_id or 0))

def get_delivery(delivery_id: int) -> Optional[dict]:
    if not ensure_table():
        return None
    with _get_engine().connect() as conn:
        row = conn.execute(text("SELECT * FROM broadcast_deliveries WHERE id = :id"),
                           {"id": delivery_id}).fetchone()
    return dict(row._mapping) if row else None
