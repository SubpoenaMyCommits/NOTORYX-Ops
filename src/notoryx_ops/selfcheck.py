"""Keeps the station healthy and says plainly when it isn't.

Every crash and automatic restart goes into ``crashes.jsonl`` in the data folder, so a station that fixed
itself in the night still tells you about it. ``report()`` turns the station's state into a short list of
issues for the banner at the top of the dashboard, each with what to do about it.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

CRASH_FILE = "crashes.jsonl"
KEEP = 50                    # crash lines kept on disk
RADIO_GRACE = 90             # seconds a radio may be away before the banner mentions it
LOW_DISK = 1 << 30           # 1 GB free
BIG_DB = 2 << 30             # 2 GB database


def _file(data_dir: Path) -> Path:
    return Path(data_dir) / CRASH_FILE


def record(data_dir: Path, kind: str, detail: str, when: float | None = None) -> None:
    """Add one crash or restart to the log, keeping only the newest lines. Never raises."""
    try:
        path = _file(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        lines.append(json.dumps({"at": when or time.time(), "kind": kind, "detail": detail[-2000:]}))
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines[-KEEP:]) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        log.exception("couldn't write the crash log")


def recent(data_dir: Path, hours: float = 24, now: float | None = None) -> list[dict[str, Any]]:
    """Crashes and restarts in the last ``hours``, newest first."""
    path = _file(data_dir)
    if not path.exists():
        return []
    cutoff = (now or time.time()) - hours * 3600
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and float(row.get("at", 0)) >= cutoff:
            out.append(row)
    return sorted(out, key=lambda r: r["at"], reverse=True)


def install(data_dir: Path) -> None:
    """Write any uncaught error to the crash log before the process goes down, and note an app restart."""
    reason = os.environ.pop("NOTORYX_OPS_RESTART_REASON", "")
    if reason:
        record(data_dir, "restart", reason)

    def on_error(exc_type, exc, tb):
        record(data_dir, "crash", "".join(traceback.format_exception(exc_type, exc, tb)))
        sys.__excepthook__(exc_type, exc, tb)

    def on_thread_error(args):
        if args.exc_type is SystemExit:
            return
        name = getattr(args.thread, "name", "thread")
        record(data_dir, "thread", f"{name}: " + "".join(traceback.format_exception(args.exc_type, args.exc_value,
                                                                                    args.exc_traceback)))

    sys.excepthook = on_error
    threading.excepthook = on_thread_error


def loop_handler(data_dir: Path):
    """An asyncio exception handler that logs background task failures instead of losing them."""

    def handle(loop, context):
        exc = context.get("exception")
        msg = context.get("message", "")
        if exc is not None:
            detail = msg + "\n" + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        else:
            detail = msg
        # Closed sockets and cancelled tasks are normal on a radio that comes and goes.
        if exc is not None and isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            log.info("connection dropped: %s", exc)
            return
        record(data_dir, "task", detail)
        loop.default_exception_handler(context)

    return handle


def _issue(key: str, level: str, title: str, detail: str = "", action: str | None = None,
           action_label: str | None = None) -> dict[str, Any]:
    return {"key": key, "level": level, "title": title, "detail": detail, "action": action,
            "action_label": action_label}


def report(station, now: float | None = None) -> dict[str, Any]:
    """What's wrong right now, worst first. An empty list means all is well."""
    now = now or time.time()
    cfg = station.cfg
    issues: list[dict[str, Any]] = []

    radio = station.radio
    state = getattr(radio, "state", "connected")
    if not cfg.demo:
        if cfg.radio_transport == "none":
            issues.append(_issue("radio-none", "info", "No station radio set up",
                                 "The station only hears what MQTT feeds send it until you pick a radio.",
                                 "/settings", "Pick a radio"))
        elif state != "connected":
            since = getattr(radio, "disconnected_since", None) or now
            away = now - since
            if away >= RADIO_GRACE:
                err = getattr(radio, "error", None)
                mins = int(away // 60)
                issues.append(_issue(
                    "radio-away", "bad", f"Station radio not connected for {mins} min" if mins else
                    "Station radio not connected",
                    (f"Last error: {err}. " if err else "")
                    + "The station keeps trying every 30 seconds. Check the radio is on, charged and not "
                      "connected to a phone app.",
                    "/settings", "Radio settings"))
        if getattr(radio, "shared", False):
            issues.append(_issue("radio-shared", "info", "Radio is lent to an app",
                                 "The station listens only while another app uses the radio through it."))

    for m in station.mqtt:
        info = m.info()
        if info.get("error") and info.get("state") != "connected":
            issues.append(_issue(f"mqtt-{info.get('name')}", "warn", f"MQTT feed {info.get('name')} is down",
                                 str(info.get("error")), "/settings", "MQTT settings"))

    crashes = recent(cfg.data_dir, 24, now)
    if crashes:
        restarts = sum(1 for c in crashes if c["kind"] == "restart")
        last = crashes[0]
        first_line = (last.get("detail") or "").strip().splitlines()
        why = (first_line[-1] if first_line else "").rstrip(". ")
        if restarts:
            title = (f"The station restarted itself {restarts} time{'s' if restarts != 1 else ''} today")
        else:
            title = f"{len(crashes)} background error{'s' if len(crashes) != 1 else ''} today"
        issues.append(_issue("crashes", "warn", title,
                             (f"Latest: {why[:200]}. " if why else "") + "It kept running. Details are in the station log.",
                             "/station", "Station page"))

    try:
        free = shutil.disk_usage(cfg.data_dir).free
        if free < LOW_DISK:
            issues.append(_issue("disk", "bad", f"Only {free / (1 << 20):.0f} MB of disk space left",
                                 "The station needs room to save packets. Free up some space or keep packets "
                                 "for fewer days.", "/settings", "Storage settings"))
    except OSError:
        pass
    try:
        db = Path(cfg.db_path)
        size = db.stat().st_size if db.exists() else 0
        if size > BIG_DB:
            issues.append(_issue("db-size", "info", f"Packet history is {size / (1 << 30):.1f} GB",
                                 "Keeping packets for fewer days makes every page faster.",
                                 "/settings", "Storage settings"))
    except OSError:
        pass

    order = {"bad": 0, "warn": 1, "info": 2}
    issues.sort(key=lambda i: order.get(i["level"], 3))
    return {"ok": not any(i["level"] in ("bad", "warn") for i in issues), "issues": issues,
            "recent": crashes[:10], "checked_at": now}
