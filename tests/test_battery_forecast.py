"""Battery forecasts, the early warning alerts and the clock check."""

from __future__ import annotations

import math
import time

from fastapi.testclient import TestClient

from notoryx_ops import battery, doctor
from notoryx_ops.alerts import Alerts
from notoryx_ops.config import Config
from notoryx_ops.ingest import Hub
from notoryx_ops.server import create_app
from notoryx_ops.store import Store

NOW = 1_800_000_000.0
KEY = "ab" * 32


def series(fn, days=7.0, every=1800):
    return [(NOW - days * 86400 + i * every, round(fn((days * 86400 - i * every) / 3600)))
            for i in range(int(days * 86400 / every) + 1)]


def sun(ago_h):
    t = NOW - ago_h * 3600
    return math.sin((t % 86400) / 86400 * 2 * math.pi - math.pi / 2)


def test_charge_follows_the_cell_curve():
    assert battery.charge(4200) == 100 and battery.charge(3300) == 0 and battery.charge(2900) == 0
    assert 45 < battery.charge(3840) <= 50  # a linear 3.0 to 4.2 scale would call this 70 %
    assert battery.charge(3300, "lifepo4") == 70
    assert battery.charge(3900, "other") is None and battery.charge(None) is None


def test_too_little_history_is_learning_not_a_guess():
    fc = battery.forecast([(NOW - 3600, 3900), (NOW, 3890)], NOW)
    assert fc["state"] == "learning" and fc["hours_left"] is None
    assert battery.forecast([], NOW)["state"] == "unknown"


def test_steady_battery_has_no_countdown():
    fc = battery.forecast(series(lambda h: 4150), NOW)
    assert fc["state"] == "steady" and fc["hours_left"] is None and fc["pct"] >= 90


def test_draining_battery_gets_a_time_left():
    fc = battery.forecast(series(lambda h: 3722 + 1.85 * h), NOW)
    assert fc["state"] == "draining" and not fc["solar"]
    assert 24 <= fc["hours_left"] <= 72
    assert abs(fc["empty_at"] - (NOW + fc["hours_left"] * 3600)) < 360
    assert "left at this rate" in fc["text"]


def test_solar_that_recharges_daily_is_fine():
    fc = battery.forecast(series(lambda h: 3960 + 110 * sun(h)), NOW)
    assert fc["solar"] and fc["state"] == "solar_ok" and fc["hours_left"] is None


def test_solar_with_falling_nightly_lows_is_flagged():
    fc = battery.forecast(series(lambda h: 3700 + 0.9 * h + 60 * sun(h)), NOW)
    assert fc["solar"] and fc["state"] == "solar_declining" and fc["hours_left"] > 0
    assert "through the night" in fc["text"]


def test_solar_that_stops_recharging_is_caught():
    fc = battery.forecast(series(lambda h: 3900 + 100 * sun(h) if h > 60 else 3800 - 1.2 * (60 - h)), NOW)
    assert fc["state"] == "not_recharging" and fc["solar"]
    assert fc["hours_left"] is not None and "Stopped recharging" in fc["text"]


def test_unknown_cell_type_gives_no_forecast():
    fc = battery.forecast(series(lambda h: 12600 - 5 * h), NOW, "other")
    assert fc["state"] == "unknown" and fc["pct"] is None


def test_clock_text():
    assert battery.clock_text(30) is None and battery.clock_text(None) is None
    assert battery.clock_text(-3 * 3600 - 420) == "3 h behind"
    assert battery.clock_text(900) == "15 min ahead"
    assert battery.clock_text(-5 * 86400) == "5 days behind"
    assert battery.clock_text(-20 * 365 * 86400) == "years behind"


def station(tmp_path, **kw):
    cfg = Config(path=tmp_path / "c.toml", data_dir=tmp_path, **kw)
    store = Store(tmp_path / "t.sqlite")
    return cfg, store, Alerts(cfg, store, Hub())


def add_rep(store, pts, key=KEY, name="Hill"):
    rid = store.ins("INSERT INTO repeaters(public_key, name, added_at) VALUES (?,?,?)", (key, name, NOW - 30 * 86400))
    for t, mv in pts:
        store.add_status(rid, {"polled_at": t, "ok": 1, "battery_mv": mv})
    return rid


def open_kinds(store):
    return {a["kind"] for a in store.q("SELECT kind FROM alerts WHERE resolved_at IS NULL")}


def test_early_warning_alert_fires_and_clears(tmp_path):
    cfg, store, alerts = station(tmp_path, quiet_hours=1000)
    rid = add_rep(store, series(lambda h: 3722 + 1.85 * h))
    alerts.evaluate(NOW)
    assert "battery_dying" in open_kinds(store)
    msg = store.one("SELECT message FROM alerts WHERE kind = 'battery_dying'")["message"]
    assert "will run out in about" in msg and "Hill" in msg
    for i in range(1, 60):  # someone swapped the battery
        store.add_status(rid, {"polled_at": NOW + i * 1800, "ok": 1, "battery_mv": 4150})
    alerts.evaluate(NOW + 60 * 1800)
    assert "battery_dying" not in open_kinds(store)


def test_early_warning_can_be_switched_off(tmp_path):
    cfg, store, alerts = station(tmp_path, quiet_hours=1000, battery_warn_hours=0)
    add_rep(store, series(lambda h: 3722 + 1.85 * h))
    alerts.evaluate(NOW)
    assert "battery_dying" not in open_kinds(store)


def test_not_recharging_alert(tmp_path):
    cfg, store, alerts = station(tmp_path, quiet_hours=1000)
    add_rep(store, series(lambda h: 3900 + 100 * sun(h) if h > 60 else 3800 - 1.2 * (60 - h)))
    alerts.evaluate(NOW)
    assert "not_recharging" in open_kinds(store)


def test_clock_alert_from_live_adverts(tmp_path):
    cfg, store, alerts = station(tmp_path, quiet_hours=1000)
    add_rep(store, [])
    store.upsert_node(KEY, "Hill", "repeater", None, None, int(NOW) - 7200, NOW, None, clock_offset=-7200)
    alerts.evaluate(NOW)
    assert "clock_off" in open_kinds(store)
    assert "2 h behind" in store.one("SELECT message FROM alerts WHERE kind = 'clock_off'")["message"]
    store.upsert_node(KEY, "Hill", "repeater", None, None, int(NOW), NOW + 60, None, clock_offset=-3)
    alerts.evaluate(NOW + 60)
    assert "clock_off" not in open_kinds(store)


def test_replayed_adverts_leave_the_clock_reading_alone(tmp_path):
    _cfg, store, _alerts = station(tmp_path)
    store.upsert_node(KEY, "Hill", "repeater", None, None, int(NOW), NOW, None, clock_offset=-40)
    store.upsert_node(KEY, "Hill", "repeater", None, None, int(NOW), NOW + 5, None)  # no offset: not heard live
    assert store.one("SELECT clock_offset_s o FROM nodes")["o"] == -40


def test_doctor_checks_batteries_and_clocks(tmp_path):
    _cfg, store, _alerts = station(tmp_path)
    add_rep(store, series(lambda h: 3722 + 1.85 * h))
    add_rep(store, series(lambda h: 4150), key="cd" * 32, name="Mains")
    b = doctor.check_batteries(store, NOW)
    assert b["status"] != "ok" and len(b["findings"]) == 1 and b["findings"][0]["text"].startswith("Hill:")
    for i, off in enumerate((-7200, 4, -11, 20)):
        store.upsert_node(f"{i:02x}" * 32, f"R{i}", "repeater", None, None, int(NOW), NOW, None, clock_offset=off)
    c = doctor.check_clocks(store, NOW)
    assert c["findings"] == [{"text": "R0 is 2 h behind", "key": "00" * 32}]
    assert doctor.check_clocks(Store(tmp_path / "e.sqlite"), NOW)["status"] == "nodata"


def test_old_database_gains_the_new_columns(tmp_path):
    import sqlite3

    p = tmp_path / "old.sqlite"
    Store(p).db.close()
    db = sqlite3.connect(p)
    db.execute("ALTER TABLE nodes DROP COLUMN clock_offset_s")
    db.execute("ALTER TABLE repeaters DROP COLUMN battery_type")
    db.commit()
    db.close()
    store = Store(p)
    assert "clock_offset_s" in {r["name"] for r in store.q("PRAGMA table_info(nodes)")}
    assert "battery_type" in {r["name"] for r in store.q("PRAGMA table_info(repeaters)")}
    assert store.schema_version() == 4


def test_demo_fleet_shows_every_forecast_and_can_sync_a_clock(tmp_path):
    cfg = Config(path=tmp_path / "c.toml", data_dir=tmp_path, demo=True, stagger_seconds=0)
    with TestClient(create_app(cfg)) as c:
        fleet = c.get("/api/fleet").json()
        states = {r["name"]: r["battery"]["state"] for r in fleet}
        assert states["Demo Water Tower"] == "solar_ok"
        assert states["Demo Library Roof"] == "draining"
        assert states["Demo Fire Station"] == "not_recharging"
        assert all("clock" in r for r in fleet)
        rid = next(r["id"] for r in fleet if r["name"] == "Demo Water Tower")
        assert c.post(f"/api/fleet/{rid}/clock-sync").json()["ok"] is True
        assert c.patch(f"/api/fleet/{rid}", json={"battery_type": "lifepo4"}).status_code == 200
        assert c.patch(f"/api/fleet/{rid}", json={"battery_type": "potato"}).status_code >= 400
        assert "liion" in c.get("/api/fleet/battery-types").json()
        ids = {x["id"] for x in c.get("/api/doctor").json()["checks"]}
        assert {"batteries", "clocks"} <= ids
        assert time.time() > 0
