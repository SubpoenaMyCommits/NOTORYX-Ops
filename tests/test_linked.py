"""Linked stations: encryption, the relay round trip, merging and the API."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from notoryx_ops import linked
from notoryx_ops.config import Config
from notoryx_ops.server import create_app

NOW = 1_800_000_000.0
K1, K2, K3 = "aa" * 32, "bb" * 32, "cc" * 32


class Relay:
    """Stands in for the relay Worker: stores blobs per group, nothing else."""

    def __init__(self):
        self.groups: dict[str, dict[str, dict]] = {}
        self.calls: list[tuple[str, str]] = []
        self.down = False
        self.keys_seen: list[str | None] = []
        self.owners: dict[str, str] = {}

    def __call__(self, method: str, url: str, body: bytes | None = None, station_key: str | None = None) -> dict:
        self.calls.append((method, url))
        self.keys_seen.append(station_key)
        if self.down:
            raise RuntimeError("The relay answered HTTP 503.")
        m = re.search(r"/linked/v1/([0-9a-f]{32})(?:/([0-9a-f]{16}))?$", url)
        assert m, url
        group = self.groups.setdefault(m.group(1), {})
        if method in ("PUT", "DELETE"):
            slot = f"{m.group(1)}/{m.group(2)}"
            if self.owners.get(slot) not in (None, station_key):
                raise RuntimeError("this slot belongs to another station")
            if station_key:
                self.owners[slot] = station_key
        if method == "PUT":
            group[m.group(2)] = {"updated_at": NOW, "blob": json.loads(body)["blob"]}
            return {"ok": True}
        if method == "DELETE":
            group.pop(m.group(2), None)
            return {"ok": True}
        return {"stations": [{"id": i, **v} for i, v in group.items()]}


def rep(key, name, checked=None, mv=None, hours=None, state="steady", **kw):
    return {"public_key": key, "name": name, "enabled": 1, "watch_only": 0, "password": "hunter2-secret",
            "notes": "gate code 4411", "has_password": True,
            "last_ok": {"polled_at": checked, "battery_mv": mv} if checked else None,
            "last_poll": {"ok": 1 if checked else 0}, "last_heard": checked,
            "node": {"lat": 40.1, "lon": -74.2}, "firmware": "v1.11.0", "alerts": kw.get("alerts", []),
            "battery": {"pct": 80, "state": state, "text": "Steady.", "hours_left": hours, "empty_at": None, "solar": False},
            "clock": {"offset_s": 0, "text": None}}


def station(tmp_path, name, code, relay, fleet):
    d = tmp_path / name
    d.mkdir()
    cfg = Config(path=d / "c.toml", data_dir=d, name=name, linked_enabled=True, linked_code=code)
    return linked.LinkedStations(cfg, lambda: fleet, fetch=relay)


def test_codes_are_readable_and_checked():
    code = linked.new_code()
    assert re.fullmatch(r"([a-z2-9]{5}-){4}[a-z2-9]{5}", code) and linked.clean_code(f"  {code.upper()} ") == code
    for bad in ("short", "x" * 90, "has spaces and $ymbols!!"):
        with pytest.raises(ValueError):
            linked.clean_code(bad)


def test_only_the_group_code_opens_a_blob():
    key, gid = linked.keys("alpha-bravo-charlie-delta")
    other, gid2 = linked.keys("alpha-bravo-charlie-delt4")
    assert gid != gid2 and len(gid) == 32
    blob = linked.seal(key, {"v": 1, "x": "secret"})
    assert "secret" not in blob and linked.unseal(key, blob) == {"v": 1, "x": "secret"}
    assert linked.unseal(other, blob) is None
    assert linked.unseal(key, blob[:-6] + "AAAAAA") is None and linked.unseal(key, "not base64 !") is None


def test_summary_leaves_out_passwords_notes_and_positions(tmp_path):
    cfg = Config(path=tmp_path / "c.toml", data_dir=tmp_path, name="Brick")
    text = json.dumps(linked.summary(cfg, [rep(K1, "Tower", NOW - 60, 3900)], NOW))
    for private in ("hunter2", "gate code", "40.1", "-74.2", "lat", "password", "notes"):
        assert private not in text
    assert '"battery_mv": 3900' in text and "Tower" in text


def test_two_stations_see_each_others_repeaters(tmp_path):
    relay = Relay()
    code = linked.new_code()
    brick = station(tmp_path, "Brick", code, relay, [rep(K1, "Tower", NOW - 600, 3900), rep(K2, "Shore", None)])
    ac = station(tmp_path, "Atlantic City", code, relay,
                 [rep(K2, "Shore", NOW - 120, 3650, hours=30, state="draining"), rep(K3, "Pier", NOW - 300, 4100)])
    for s in (brick, ac):
        s.send_once(NOW)
    assert brick.pull_once(NOW) == 1 and ac.pull_once(NOW) == 1
    v = brick.view(NOW)
    assert [s["name"] for s in v["stations"]] == ["Brick", "Atlantic City"]
    rows = {r["name"]: r for r in v["repeaters"]}
    assert set(rows) == {"Tower", "Shore", "Pier"}
    # Brick couldn't reach Shore; the reading comes from Atlantic City, and the row says so.
    assert rows["Shore"]["source"] == "Atlantic City" and rows["Shore"]["covered"] and rows["Shore"]["mine"]
    assert rows["Shore"]["battery_mv"] == 3650 and rows["Shore"]["seen_by"] == ["Atlantic City", "Brick"]
    assert rows["Tower"]["source_me"] and not rows["Tower"]["covered"]
    assert not rows["Pier"]["mine"]
    assert v["repeaters"][0]["name"] == "Shore"  # running out soonest comes first
    # What crossed the relay is unreadable without the code.
    stored = json.dumps(relay.groups)
    assert "Shore" not in stored and "Brick" not in stored and K2 not in stored


def test_a_station_with_another_code_sees_nothing(tmp_path):
    relay = Relay()
    a = station(tmp_path, "A", linked.new_code(), relay, [rep(K1, "Tower", NOW, 3900)])
    b = station(tmp_path, "B", linked.new_code(), relay, [rep(K2, "Shore", NOW, 3900)])
    a.send_once(NOW)
    b.send_once(NOW)
    assert a.pull_once(NOW) == 0 and len(a.view(NOW)["repeaters"]) == 1


def test_bad_data_from_a_member_is_dropped(tmp_path):
    relay = Relay()
    code = linked.new_code()
    a = station(tmp_path, "A", code, relay, [])
    key, gid = linked.keys(code)
    relay.groups[gid] = {
        "11" * 8: {"updated_at": NOW, "blob": linked.seal(key, {"v": 1, "station": "Odd", "sent_at": NOW, "repeaters": [
            {"key": "zz", "name": "bad key"}, "nonsense", {"key": K1, "name": "N" * 500, "battery_mv": "lots", "pct": 50}]})},
        "22" * 8: {"updated_at": NOW, "blob": "garbage"},
        "33" * 8: {"updated_at": NOW, "blob": linked.seal(key, {"v": 99})},
    }
    assert a.pull_once(NOW) == 1
    rows = a.view(NOW)["repeaters"]
    assert len(rows) == 1 and len(rows[0]["name"]) == 40 and rows[0]["battery_mv"] is None and rows[0]["pct"] == 50


async def test_relay_trouble_is_reported_not_raised(tmp_path):
    relay = Relay()
    a = station(tmp_path, "A", linked.new_code(), relay, [])
    relay.down = True
    await a.sync()
    assert a.info()["state"] == "error" and "503" in a.info()["error"]
    relay.down = False
    await a.sync()
    assert a.info()["state"] == "ok" and a.info()["error"] is None


def test_station_id_is_random_and_kept(tmp_path):
    relay = Relay()
    a = station(tmp_path, "A", linked.new_code(), relay, [])
    sid = a.station_id
    assert re.fullmatch(r"[0-9a-f]{16}", sid)
    again = linked.LinkedStations(a.cfg, lambda: [], fetch=relay)
    assert again.station_id == sid


def test_api_create_join_leave(tmp_path, monkeypatch):
    relay = Relay()
    monkeypatch.setattr(linked.LinkedStations, "_http", lambda self, m, u, b=None, k=None: relay(m, u, b, k))
    cfg = Config(path=tmp_path / "c.toml", data_dir=tmp_path, demo=True, stagger_seconds=0)
    with TestClient(create_app(cfg)) as c:
        v = c.get("/api/linked").json()
        assert v["enabled"] is False and not relay.calls  # off: nothing sent
        assert v["demo"] and len(v["stations"]) == 3  # demo mode shows two invented stations
        assert any(r["covered"] and r["name"] == "Demo Ridge Top" for r in v["repeaters"])
        code = c.post("/api/linked/create").json()["code"]
        assert c.get("/api/linked/code").json()["code"] == code
        assert c.get("/api/settings").json()["linked"] == {
            "enabled": True, "code_set": True, "relay_url": "https://stats.meshmayhem.org"}
        assert code not in c.get("/api/settings").text
        assert f'group_code = "{code}"' in (tmp_path / "c.toml").read_text()
        v = c.get("/api/linked").json()
        assert v["state"] == "ok" and v["last_sent"] and len(relay.groups) == 1
        assert not v["demo"] and len(v["stations"]) == 1  # a real group replaces the invented one
        assert c.post("/api/linked/join", json={"code": "tooshort"}).status_code == 422
        assert c.post("/api/linked/join", json={"code": "bad code with $ymbols"}).status_code == 400
        other = linked.new_code()
        assert c.post("/api/linked/join", json={"code": other}).json()["state"] == "ok"
        assert len(relay.groups) == 2
        left = c.post("/api/linked/leave").json()
        assert left["enabled"] is False and left["code_set"] is False
        assert not relay.groups[linked.keys(other)[1]]  # our summary is gone from the relay
        assert c.post("/api/linked/sync").status_code == 400


def test_a_member_cannot_overwrite_or_remove_another_stations_slot(tmp_path):
    relay = Relay()
    code = linked.new_code()
    a = station(tmp_path, "A", code, relay, [rep(K1, "Tower", NOW, 3900)])
    b = station(tmp_path, "B", code, relay, [rep(K2, "Shore", NOW, 3900)])
    a.send_once(NOW)
    assert re.fullmatch(r"[0-9a-f]{32}", a.station_key) and a.station_key != b.station_key
    assert relay.keys_seen == [a.station_key]
    # B knows the group and A's slot id (the relay lists it) but not A's key.
    b._id = a.station_id
    with pytest.raises(RuntimeError, match="another station"):
        b.send_once(NOW)
    with pytest.raises(RuntimeError, match="another station"):
        b.leave_once()
    # The key is kept on disk, so A still owns its slot after a restart, and it is never in a summary.
    again = linked.LinkedStations(a.cfg, lambda: [], fetch=relay)
    assert again.station_key == a.station_key and again.send_once(NOW) == 0
    assert a.station_key not in json.dumps(linked.summary(a.cfg, [rep(K1, "Tower", NOW, 3900)], NOW))
    assert a.station_key not in json.dumps(relay.groups)
