import json
from datetime import datetime

import pytest
import requests
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

import services.broadcast_service as bs
import services.chat_demo as cd
import services.delivery_log as dl
from services.wa_client import ConsoleClient, GreenApiClient, WhatsAppError

EMPLOYEES = [
    {"employee_id": "EMP-001", "full_name": "Budi Santoso", "whatsapp_number": "6281111111111", "division": "IT"},
    {"employee_id": "EMP-002", "full_name": "Siti Aminah", "whatsapp_number": "0812-2222-222", "division": "HR"},
    {"employee_id": "EMP-003", "full_name": "Candra", "whatsapp_number": "", "division": "IT"},
]
ALL = '{"type":"all", "values": []}'

DDL_SQLITE = """CREATE TABLE broadcast_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT, broadcast_id INT, employee_id VARCHAR(64),
    whatsapp_number VARCHAR(32) NOT NULL, status VARCHAR(16) NOT NULL, error VARCHAR(500), provider VARCHAR(32),
    provider_message_id VARCHAR(128), attachment_type VARCHAR(16), file_path VARCHAR(500), message TEXT,
    created_at DATETIME NOT NULL)"""

@pytest.fixture(autouse=True)
def db(monkeypatch):
    """Autouse: SEMUA test memakai sqlite memori. Tanpa ini, test yang mengirim sungguhan
    (dry_run=False) akan menulis ke database MySQL asli bila DATABASE_URL terisi."""
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.begin() as c:
        c.execute(text(DDL_SQLITE))
        c.execute(text("""
            CREATE TABLE broadcast_schedules (
                id INTEGER PRIMARY KEY,
                scheduled_time TEXT,
                message TEXT,
                attachment_type TEXT,
                file_path TEXT,
                target_audience TEXT,
                status TEXT
            )
        """))
        c.execute(text("""
            CREATE TABLE employees (
                employee_id TEXT,
                full_name TEXT,
                whatsapp_number TEXT,
                division TEXT
            )
        """))
        for e in EMPLOYEES:
            c.execute(text("""
                INSERT INTO employees VALUES (
                    :employee_id, :full_name, :whatsapp_number, :division
                )
            """), e)
    monkeypatch.setattr(bs, "_get_engine", lambda: engine)
    monkeypatch.setattr(dl, "_get_engine", lambda: engine)
    monkeypatch.setattr(dl, "_ready", False)
    monkeypatch.setattr(dl, "DDL", "SELECT 1")  # tabel sqlite sudah dibuat di atas
    return engine

def make(**kw):
    base = {
        "id": 1,
        "scheduled_time": "2026-11-10 09:00:00",
        "message": "Halo semua",
        "attachment_type": "teks",
        "file_path": "",
        "target_audience": "ALL",
        "status": "pending"
    }
    base.update(kw)
    return base

def ids(recipients):
    return [e["employee_id"] for e in recipients]

def test_clean_phone():
    assert bs.clean_phone("0812-2222-222") == "628122222222"
    assert bs.clean_phone("+62 811 1111 1111") == "6281111111111"
    assert bs.clean_phone(None) == ""

def test_resolve_all_division_ids_and_unmatched():
    assert len(bs.resolve_recipients("ALL", EMPLOYEES)[0]) == 3
    assert ids(bs.resolve_recipients("IT", EMPLOYEES)[0]) == ["EMP-001", "EMP-003"]
    assert ids(bs.resolve_recipients("EMP-001, EMP-002", EMPLOYEES)[0]) == ["EMP-001", "EMP-002"]
    assert ids(bs.resolve_recipients('["EMP-002"]', EMPLOYEES)[0]) == ["EMP-002"]
    rec, unmatched = bs.resolve_recipients("IT, Keuangan", EMPLOYEES)
    assert ids(rec) == ["EMP-001", "EMP-003"] and unmatched == ["Keuangan"]

def test_dry_run_sends_nothing():
    client = ConsoleClient()
    r = bs.process_broadcast(make(), EMPLOYEES,  client, dry_run=True)
    assert client.sent == []
    assert r["ok"] == 2 and r["failed"] == 1
    assert r["recipients"][2]["result"].startswith("skipped")

def test_real_send_text_normalizes_numbers(monkeypatch):
    calls = []
    monkeypatch.setattr(bs, "_set_status", lambda i, s: calls.append((i, s)))
    client = ConsoleClient()
    r = bs.process_broadcast(make(), EMPLOYEES, client, dry_run=False, update_status=True)
    assert [m["to"] for m in client.sent] == ["6281111111111", "628122222222"]
    assert r["status_after"] == "sukses" and calls == [(1, "sukses")]

def test_send_with_file(tmp_path):
    f = tmp_path / "pengumuman.pdf"
    f.write_bytes(b"%PDF-1.4")
    client = ConsoleClient()
    bs.process_broadcast(make(
        attachment_type="pdf",
        file_path=str(f),
        target_audience="HR"
    ), EMPLOYEES, client, dry_run=False)
    assert client.sent[0]["type"] == "file" and client.sent[0]["caption"] == "Halo semua"

def test_missing_file_blocks_sending(monkeypatch):
    monkeypatch.setattr(bs, "_set_status", lambda i, s: None)
    client = ConsoleClient()
    r = bs.process_broadcast(make(
        attachment_type="pdf",
        file_path="tidak_ada.pdf"
    ), EMPLOYEES, client, dry_run=False, update_status=True)
    assert client.sent == [] and r["status_after"] == "gagal"

def test_no_recipients_marks_failed(monkeypatch):
    calls = []
    monkeypatch.setattr(bs, "_set_status", lambda i, s: calls.append((i, s)))
    r = bs.process_broadcast(make(
        target_audience="Keuangan"
    ), EMPLOYEES, ConsoleClient(), dry_run=False, update_status=True)
    assert r["ok"] == 0 and calls == [(1, "gagal")]

def tgt(type_, *values):
    return json.dumps({"type": type_, "values": list(values)})

def test_form_format_targets():
    assert len(bs.resolve_recipients(tgt("all"), EMPLOYEES)[0]) == 3
    assert ids(bs.resolve_recipients(tgt("divisions", "IT"), EMPLOYEES)[0]) == ["EMP-001", "EMP-003"]
    assert ids(bs.resolve_recipients(tgt("employees", "EMP-002"), EMPLOYEES)[0]) == ["EMP-002"]
    rec, unmatched = bs.resolve_recipients(tgt("divisions", "IT", "Keuangan"),EMPLOYEES)
    assert ids(rec) == ["EMP-001", "EMP-003"] and unmatched == ["Keuangan"]
    assert bs.resolve_recipients(tgt("divisions"), EMPLOYEES) == ([], [])

def test_form_format_end_to_end():
    client = ConsoleClient()
    r = bs.process_broadcast(make(
        target_audience=tgt("divisions", "HR")
    ), EMPLOYEES, client, dry_run=False)
    assert [m["to"] for m in client.sent] == ["628122222222"] and r["ok"] == 1


# ======================= test tambahan: perilaku baru broadcast =======================

def add_schedule(db, **kw):
    b = make(**kw)
    with db.begin() as c:
        c.execute(text("INSERT INTO broadcast_schedules VALUES (:id, :scheduled_time, :message, "
                       ":attachment_type, :file_path, :target_audience, :status)"), b)


def schedule_status(db, bid=1):
    with db.connect() as c:
        return c.execute(text("SELECT status FROM broadcast_schedules WHERE id = :i"), {"i": bid}).scalar()


def test_clean_phone_edge_cases():
    assert bs.clean_phone("+62 0812 2222 222") == "628122222222"  # salah ketik "+62 0..."
    assert bs.clean_phone("00628122222222") == "628122222222"     # awalan internasional


def test_duplicate_number_is_sent_once():
    emps = EMPLOYEES + [{"employee_id": "EMP-004", "full_name": "Budi Kedua",
                         "whatsapp_number": "0811-1111-1111", "division": "IT"}]  # nomor sama dengan EMP-001
    client = ConsoleClient()
    r = bs.process_broadcast(make(target_audience=ALL), emps, client, dry_run=False)
    assert [m["to"] for m in client.sent] == ["6281111111111", "628122222222"]
    assert r["recipients"][3]["result"] == "skipped: nomor duplikat"


def test_invalid_number_is_skipped():
    emps = [{"employee_id": "EMP-009", "full_name": "Salah", "whatsapp_number": "12345", "division": "IT"}]
    client = ConsoleClient()
    r = bs.process_broadcast(make(target_audience=ALL), emps, client, dry_run=False)
    assert client.sent == [] and r["recipients"][0]["result"].startswith("skipped: nomor tidak valid")


def test_real_send_records_delivery_per_recipient(db):
    bs.process_broadcast(make(), EMPLOYEES, ConsoleClient(), dry_run=False)
    msgs, _ = dl.fetch_for_phone("6281111111111")
    assert len(msgs) == 1 and msgs[0]["status"] == "sent" and msgs[0]["provider"] == "ConsoleClient"
    assert msgs[0]["broadcast_id"] == 1 and msgs[0]["provider_message_id"].startswith("console-")
    assert dl.fetch_for_phone("628122222222")[0][0]["message"] == "Halo semua"


def test_dry_run_records_nothing(db):
    bs.process_broadcast(make(), EMPLOYEES, ConsoleClient(), dry_run=True)
    assert dl.fetch_for_phone("6281111111111")[0] == []


def test_file_delivery_keeps_type_and_path(tmp_path):
    f = tmp_path / "pengumuman.pdf"
    f.write_bytes(b"%PDF-1.4")
    bs.process_broadcast(make(attachment_type="dokumen", file_path=str(f), target_audience="HR"),
                         EMPLOYEES, ConsoleClient(), dry_run=False)
    msgs, _ = dl.fetch_for_phone("628122222222")
    assert msgs[0]["attachment_type"] == "dokumen" and msgs[0]["file_path"] == str(f)


def test_missing_file_is_recorded_as_failed_for_everyone():
    client = ConsoleClient()
    bs.process_broadcast(make(attachment_type="dokumen", file_path="tidak_ada.pdf"), EMPLOYEES, client,
                         dry_run=False)
    msgs, _ = dl.fetch_for_phone("628122222222")
    assert client.sent == [] and msgs[0]["status"] == "failed" and "file tidak ditemukan" in msgs[0]["error"]


def test_one_failure_does_not_stop_the_rest():
    class Flaky(ConsoleClient):
        def send_text(self, to, text):
            if to == "6281111111111":
                raise WhatsAppError("Green API HTTP 466: kuota habis")
            return super().send_text(to, text)

    r = bs.process_broadcast(make(), EMPLOYEES, Flaky(), dry_run=False)
    assert r["ok"] == 1 and any("gagal" in n for n in r["notes"])
    msgs, _ = dl.fetch_for_phone("6281111111111")
    assert msgs[0]["status"] == "failed" and "kuota habis" in msgs[0]["error"]


def test_long_caption_and_wrong_extension_are_flagged(tmp_path):
    f = tmp_path / "dokumen.pdf"
    f.write_bytes(b"x")
    r = bs.process_broadcast(make(attachment_type="gambar", file_path=str(f), message="x" * 1100),
                             EMPLOYEES, ConsoleClient(), dry_run=True)
    assert any("1100 karakter" in n for n in r["notes"]) and any("bukan gambar" in n for n in r["notes"])


def test_claim_is_atomic(db):
    add_schedule(db)
    assert bs._claim(1) is True
    assert bs._claim(1) is False  # proses kedua tidak boleh mengirim lagi
    assert schedule_status(db) == "processing"


def test_run_due_sends_once_and_updates_status(db, monkeypatch):
    monkeypatch.setattr(bs, "_now", lambda: datetime(2026, 11, 30, 9, 0))
    add_schedule(db, scheduled_time="2026-11-30 08:00:00")
    add_schedule(db, id=2, scheduled_time="2026-12-25 08:00:00")  # belum jatuh tempo
    client = ConsoleClient()
    res = bs.run_due(client, False)
    assert [r["id"] for r in res] == [1] and res[0]["status_after"] == "sukses"
    assert schedule_status(db, 1) == "sukses" and schedule_status(db, 2) == "pending"
    assert bs.run_due(client, False) == []   # putaran kedua tidak mengirim ulang
    assert len(client.sent) == 2


def test_run_due_marks_failed_when_nobody_matches(db, monkeypatch):
    monkeypatch.setattr(bs, "_now", lambda: datetime(2026, 11, 30, 9, 0))
    add_schedule(db, scheduled_time="2026-11-30 08:00:00", target_audience=tgt("employees", "EMP-999"))
    res = bs.run_due(ConsoleClient(), False)
    assert res[0]["status_after"] == "gagal" and schedule_status(db) == "gagal"


def test_inbox_history_then_incremental(tmp_path):
    f = tmp_path / "foto.png"
    f.write_bytes(b"x")
    for i in range(3):
        dl.record(1, "EMP-001", "6281111111111", "sent", provider="ConsoleClient", message=f"pesan {i}")
    dl.record(2, "EMP-001", "6281111111111", "sent", provider="ConsoleClient", message="dengan foto",
              attachment_type="gambar", file_path=str(f))
    first = cd.inbox_view("6281111111111", None, limit=2)             # riwayat: 2 terakhir
    assert [m["message"] for m in first["messages"]] == ["pesan 2", "dengan foto"]
    assert first["messages"][1]["is_image"] and first["messages"][1]["file_url"].startswith("/api/chat/inbox/file/")
    assert "file_path" not in first["messages"][1]                      # path server tidak sampai ke browser
    assert cd.inbox_view("6281111111111", first["last_id"])["messages"] == []
    dl.record(3, "EMP-001", "6281111111111", "failed", error="timeout", provider="GreenApiClient", message="baru")
    nxt = cd.inbox_view("6281111111111", first["last_id"])
    assert [m["status"] for m in nxt["messages"]] == ["failed"] and nxt["last_id"] > first["last_id"]
    assert cd.inbox_view("628122222222", None)["messages"] == []        # nomor lain tidak melihatnya
    assert cd.resolve_delivery_file(first["messages"][1]["id"]) == str(f)


def test_green_api_errors_never_leak_the_token(monkeypatch):
    c = GreenApiClient("https://api.green-api.com", "1101", "SECRETTOKEN")

    def boom(*a, **k):
        raise requests.ConnectionError("Max retries exceeded with url: /waInstance1101/sendMessage/SECRETTOKEN")

    monkeypatch.setattr(c.session, "request", boom)
    with pytest.raises(WhatsAppError) as e:
        c.send_text("6281234567890", "halo")
    assert "SECRETTOKEN" not in str(e.value) and "SECRETTOKEN" not in repr(e.value.__cause__)

    class Resp:
        ok, status_code, text = False, 466, "quota SECRETTOKEN exceeded"

    monkeypatch.setattr(c.session, "request", lambda *a, **k: Resp())
    with pytest.raises(WhatsAppError) as e:
        c.send_text("6281234567890", "halo")
    assert "SECRETTOKEN" not in str(e.value) and "466" in str(e.value)


def test_green_api_returns_message_id(monkeypatch):
    c = GreenApiClient("https://api.green-api.com", "1101", "T")

    class Resp:
        ok, status_code = True, 200

        def json(self):
            return {"idMessage": "ABC123"}

    monkeypatch.setattr(c.session, "request", lambda *a, **k: Resp())
    assert c.send_text("6281234567890", "halo") == "ABC123"