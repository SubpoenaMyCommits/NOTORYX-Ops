import asyncio
import json
import time
from types import SimpleNamespace

from notoryx_ops import selfcheck
from notoryx_ops.config import Config


def station(tmp_path, transport="ble", state="connected", since=None, error=None, mqtt=(), demo=False):
    cfg = Config(path=tmp_path / "c.toml", data_dir=tmp_path)
    cfg.radio_transport = transport
    cfg.demo = demo
    radio = SimpleNamespace(state=state, disconnected_since=since, error=error, shared=False)
    feeds = [SimpleNamespace(info=lambda i=i: i) for i in mqtt]
    return SimpleNamespace(cfg=cfg, radio=radio, mqtt=feeds)


def test_healthy_station_has_no_issues(tmp_path):
    r = selfcheck.report(station(tmp_path))
    assert r["ok"] is True
    assert [i["key"] for i in r["issues"] if i["key"] not in ("disk",)] == []


def test_radio_away_only_after_grace(tmp_path):
    now = time.time()
    quick = selfcheck.report(station(tmp_path, state="disconnected", since=now - 20), now)
    assert not [i for i in quick["issues"] if i["key"] == "radio-away"]
    long = selfcheck.report(station(tmp_path, state="disconnected", since=now - 600, error="no answer"), now)
    away = [i for i in long["issues"] if i["key"] == "radio-away"][0]
    assert away["level"] == "bad" and "10 min" in away["title"] and "no answer" in away["detail"]
    assert long["ok"] is False and long["issues"][0]["key"] == "radio-away"


def test_no_radio_is_info_not_error(tmp_path):
    r = selfcheck.report(station(tmp_path, transport="none", state="off"))
    assert [i["key"] for i in r["issues"]][:1] == ["radio-none"] and r["ok"] is True


def test_demo_never_complains_about_the_radio(tmp_path):
    r = selfcheck.report(station(tmp_path, transport="none", demo=True))
    assert not [i for i in r["issues"] if i["key"].startswith("radio")]


def test_mqtt_feed_down(tmp_path):
    r = selfcheck.report(station(tmp_path, mqtt=[{"name": "Region", "state": "disconnected", "error": "refused"}]))
    assert [i["title"] for i in r["issues"]] == ["MQTT feed Region is down"]


def test_crash_log_counts_restarts_and_keeps_newest(tmp_path):
    now = time.time()
    selfcheck.record(tmp_path, "restart", "stopped unexpectedly (code 1)", now - 3 * 86400)
    for n in range(3):
        selfcheck.record(tmp_path, "restart", f"stopped unexpectedly (code {n})", now - 60 * n)
    rows = selfcheck.recent(tmp_path, 24, now)
    assert len(rows) == 3 and rows[0]["detail"].endswith("(code 0)")
    issue = [i for i in selfcheck.report(station(tmp_path), now)["issues"] if i["key"] == "crashes"][0]
    assert issue["title"] == "The station restarted itself 3 times today"
    for n in range(selfcheck.KEEP + 10):
        selfcheck.record(tmp_path, "task", str(n))
    lines = (tmp_path / selfcheck.CRASH_FILE).read_text().splitlines()
    assert len(lines) == selfcheck.KEEP and json.loads(lines[-1])["detail"] == str(selfcheck.KEEP + 9)


def test_bad_lines_are_skipped(tmp_path):
    row = json.dumps({"at": time.time(), "kind": "crash", "detail": "x"})
    (tmp_path / selfcheck.CRASH_FILE).write_text(f"nonsense\n{row}\n")
    assert [r["kind"] for r in selfcheck.recent(tmp_path)] == ["crash"]


def test_install_records_app_restart_reason(tmp_path, monkeypatch):
    import sys
    import threading

    monkeypatch.setenv("NOTORYX_OPS_RESTART_REASON", "stopped answering")
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    selfcheck.install(tmp_path)
    assert selfcheck.recent(tmp_path)[0]["detail"] == "stopped answering"
    import os

    assert "NOTORYX_OPS_RESTART_REASON" not in os.environ


def test_loop_handler_records_task_errors(tmp_path):
    loop = asyncio.new_event_loop()
    try:
        handler = selfcheck.loop_handler(tmp_path)
        try:
            raise RuntimeError("boom")
        except RuntimeError as exc:
            handler(loop, {"message": "Task exception was never retrieved", "exception": exc})
        handler(loop, {"message": "dropped", "exception": ConnectionResetError()})
    finally:
        loop.close()
    rows = selfcheck.recent(tmp_path)
    assert len(rows) == 1 and "boom" in rows[0]["detail"]
