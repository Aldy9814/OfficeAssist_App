from datetime import date

import services.vehicle_service as vs

class Doc:
    def __init__(self, id, data):
        self.id, self._d = id, data

    def to_dict(self):
        return dict(self._d)

class FakeQuery:
    def __init__(self, docs):
        self.docs = docs

    def where(self, filter):
        f, op, val = filter.field_path, filter.op_string, filter.value
        ops = {"==": lambda a: a == val, "in": lambda a:a in val,
               ">=": lambda a: a is not None and a >= val, "<=": lambda a: a is not None and a <= val}
        return FakeQuery([d for d in self.docs if ops[op](d.to_dict().get(f))])

    def stream(self):
        return iter(self.docs)

class FakeDB:
    def __init__(self, data):
        self.data = data

    def collection(self, name):
        return FakeQuery([Doc(i, d) for i, d in self.data[name]])

VEHICLES = [
    ("v1", {"name":"Test Avanza", "license_plate": "L 1111 TS", "status": "Available"}),
    ("v2", {"name":"Chery Q", "license_plate": "L 8735 LO", "status": "On Trip"}),
    ("v3", {"name": "BYD Atto 1", "license_plate": "L 1984 KF", "status": "Maintenance"}),
]

LOGS = [
    ("t1", {
        "vehicle_id": "v2",
        "driver_name": "Rhasen",
        "destination": "Terminal 2",
        "log_status": "On Trip",
        "checkout_time": "2026-11-27 09:53:00",
        "start_km": 3190,
        "passengers": [
            {"name": "Aldyansyah","nik": "1"},
            {"name": "Ghazi", "nik": "2"},
        ] 
    }),
    ("t2", {
        "vehicle_id": "v1",
        "driver_name": "Pak Widodo",
        "destination": "Tuban",
        "log_status": "Completed",
        "checkout_time": "2026-11-27 08:53:00",
        "checkin_time": "2026-11-27 09:30:00",
        "start_km": 100,
        "end_km": 160,
        "passengers": [] 
    }),
]

def _db(monkeypatch, vehicles=VEHICLES, logs=LOGS):
    monkeypatch.setattr(vs.firestore, "client", lambda: FakeDB({"vehicles": vehicles, "trip_logs": logs}))

def test_status_counts_active_trip_as_in_use(monkeypatch):
    _db(monkeypatch)
    out = vs.get_status_summary()
    assert "Tersedia (1)" in out and "Sedang dipakai (1)" in out and "Maintenance (1)" in out
    assert "Chery Q (L 8735 LO) | Rhasen -> Terminal 2 | sejak 09:53 | penumpang: Aldyansyah, Ghazi" in out 

def test_status_never_drops_a_vehicle(monkeypatch):
    _db(monkeypatch, vehicles=VEHICLES + [("v9", {"name": "Aneh", "license_plate": "-", "status": "Rusak"})])
    out = vs.get_status_summary()
    assert "Lainnya (1)" in out and "Aneh (-) [Rusak]" in out

def test_status_still_supports_old_in_progress_value(monkeypatch):
    logs = [(i, dict(d, log_status="In Progress")) if d["log_status"] == "On Trip" else (i, d) for i, d in LOGS]
    _db(monkeypatch, logs=logs)
    assert "Sedang dipakai (1)" in vs.get_status_summary()

def test_usage_shows_passengers_and_state(monkeypatch):
    _db(monkeypatch)
    rows = vs.fetch_trips(date(2026, 11, 27), date(2026, 11, 27))
    assert rows[0]["passenger_names"] == "Aldyansyah, Ghazi"
    out = vs.format_usage(rows, date(2026, 11, 27), date(2026, 11, 27))
    assert "Penumpang: Aldyansyah, Ghazi" in out
    assert "(sedang berjalan)" in out and "(selesai)" in out

def test_person_filter_matches_passengers(monkeypatch):
    _db(monkeypatch)
    rows = vs.fetch_trips(date(2026, 11, 27), date(2026, 11, 27), person="Ghazi")
    assert [r["log_id"] for r in rows] == ["t1"]

def test_summary_counts_active_trips(monkeypatch):
    _db(monkeypatch)
    rows = vs.fetch_trips(date(2026, 11, 27), date(2026, 11, 27))
    out = vs.format_summary(rows, date(2026, 11, 27), date(2026, 11, 27))
    assert "Selesai: 1 | Sedang Berjalan: 1" in out and "Total jarak (selesai): 60 km" in out