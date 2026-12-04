"""Linked stations: several stations pool what they know about repeaters.

Stations that share a group code each send a summary of their fleet (battery, forecast,
clock, last check) to a relay and read the others' summaries back. A repeater one station
can't reach shows up with the reading from a station that can.

Everything is encrypted on the station with a key made from the group code before it
leaves, and the group id the relay sees is a hash of that key. The relay stores blobs it
can't read. Admin passwords, channel keys, positions and message text are never sent.
Nothing is sent or fetched while it is off.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from Crypto.Cipher import AES

from . import __version__
from .config import Config
from .net import urlopen

log = logging.getLogger(__name__)

DEFAULT_URL = "https://stats.meshmayhem.org"
SYNC_EVERY_S = 300
SEND_EVERY_S = 900
STALE_AFTER_S = 2 * 3600      # a station that hasn't sent for this long is shown as out of date
MAX_REPEATERS = 150
MIN_CODE_LEN = 16
_SALT = b"notoryx-ops-linked-stations-v1"


def new_code() -> str:
    """A fresh group code: 25 letters and digits in groups of five, easy to read out or paste."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes
    raw = "".join(secrets.choice(alphabet) for _ in range(25))
    return "-".join(raw[i:i + 5] for i in range(0, 25, 5))


def clean_code(code: str) -> str:
    code = "".join(str(code or "").split()).lower()
    if len(code.replace("-", "")) < MIN_CODE_LEN:
        raise ValueError(f"A group code has at least {MIN_CODE_LEN} letters and digits.")
    if len(code) > 80 or not all(c.isalnum() or c == "-" for c in code):
        raise ValueError("A group code is letters, digits and dashes only.")
    return code


def keys(code: str) -> tuple[bytes, str]:
    """(encryption key, group id) for a group code. Slow on purpose, so a short code can't be guessed quickly."""
    raw = hashlib.scrypt(clean_code(code).encode(), salt=_SALT, n=2 ** 14, r=8, p=1, dklen=64)
    return raw[:32], hashlib.sha256(b"group:" + raw[32:]).hexdigest()[:32]


def seal(key: bytes, payload: dict[str, Any]) -> str:
    nonce = secrets.token_bytes(12)
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    body, tag = cipher.encrypt_and_digest(json.dumps(payload, separators=(",", ":")).encode())
    return base64.b64encode(nonce + tag + body).decode()


def unseal(key: bytes, blob: str) -> dict[str, Any] | None:
    """The payload, or None when the blob wasn't made with this key or was changed on the way."""
    try:
        raw = base64.b64decode(blob, validate=True)
        cipher = AES.new(key, AES.MODE_GCM, nonce=raw[:12])
        out = json.loads(cipher.decrypt_and_verify(raw[28:], raw[12:28]))
        return out if isinstance(out, dict) else None
    except Exception:  # noqa: BLE001 (wrong key, damaged or hostile blob: all the same to us)
        return None


def summary(cfg: Config, overview: list[dict[str, Any]], now: float) -> dict[str, Any]:
    """What this station shares: one small record per repeater in My fleet. No passwords, notes or positions."""
    reps = []
    for r in overview[:MAX_REPEATERS]:
        if not r.get("enabled"):
            continue
        ok = r.get("last_ok") or {}
        fc = r.get("battery") or {}
        reps.append({
            "key": r["public_key"], "name": str(r.get("name") or "")[:40],
            "checked_at": ok.get("polled_at"), "last_heard": r.get("last_heard"),
            "poll_ok": bool((r.get("last_poll") or {}).get("ok")) if r.get("last_poll") else None,
            "watch_only": bool(r.get("watch_only")),
            "battery_mv": ok.get("battery_mv"), "pct": fc.get("pct"), "state": fc.get("state"),
            "text": fc.get("text"), "hours_left": fc.get("hours_left"), "empty_at": fc.get("empty_at"),
            "solar": bool(fc.get("solar")), "clock": (r.get("clock") or {}).get("text"),
            "firmware": r.get("firmware"), "noise_floor": ok.get("noise_floor"), "uptime_s": ok.get("uptime_s"),
            "alerts": sorted({a["kind"] for a in r.get("alerts") or []}),
        })
    return {"v": 1, "station": cfg.name[:60], "version": __version__, "sent_at": now, "repeaters": reps}


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def tidy(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Keep only well-formed fields from another station's summary. A group member is trusted, not blindly."""
    if payload.get("v") != 1 or not isinstance(payload.get("repeaters"), list):
        return None
    reps = []
    for r in payload["repeaters"][:MAX_REPEATERS]:
        if not isinstance(r, dict):
            continue
        key = str(r.get("key") or "").lower()
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            continue
        reps.append({
            "key": key, "name": str(r.get("name") or key[:8])[:40],
            "checked_at": _num(r.get("checked_at")), "last_heard": _num(r.get("last_heard")),
            "poll_ok": r.get("poll_ok") if isinstance(r.get("poll_ok"), bool) else None,
            "watch_only": bool(r.get("watch_only")),
            "battery_mv": _num(r.get("battery_mv")), "pct": _num(r.get("pct")),
            "state": str(r.get("state") or "unknown")[:20], "text": str(r.get("text") or "")[:200],
            "hours_left": _num(r.get("hours_left")), "empty_at": _num(r.get("empty_at")),
            "solar": bool(r.get("solar")), "clock": str(r["clock"])[:30] if r.get("clock") else None,
            "firmware": str(r["firmware"])[:80] if r.get("firmware") else None,
            "noise_floor": _num(r.get("noise_floor")), "uptime_s": _num(r.get("uptime_s")),
            "alerts": [str(a)[:30] for a in (r.get("alerts") or [])[:12] if isinstance(a, str)],
        })
    return {"station": str(payload.get("station") or "Unnamed station")[:60],
            "version": str(payload.get("version") or "")[:20], "sent_at": _num(payload.get("sent_at")) or 0.0,
            "repeaters": reps}


def merge(stations: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """One row per repeater across every station. The freshest successful check wins; the rest are listed."""
    by_key: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for s in stations:
        for r in s["repeaters"]:
            by_key.setdefault(r["key"], []).append((s, r))
    out = []
    for key, seen in by_key.items():
        def rank(x: tuple[dict[str, Any], dict[str, Any]]) -> tuple[float, float]:
            return (x[1].get("checked_at") or 0, x[1].get("last_heard") or 0)

        st, best = max(seen, key=rank)
        mine = next((r for s, r in seen if s.get("me")), None)
        out.append({**best, "key": key, "source": st["station"], "source_me": bool(st.get("me")),
                    "mine": mine is not None,
                    # The reason linking exists: this station couldn't check it, and another one could.
                    "covered": bool(mine is not None and not st.get("me")
                                    and (best.get("checked_at") or 0) > (mine.get("checked_at") or 0)),
                    "seen_by": sorted({s["station"] for s, _ in seen}),
                    "age_s": now - best["checked_at"] if best.get("checked_at") else None})

    def order(r: dict[str, Any]) -> tuple[float, str]:
        return (r["hours_left"] if r.get("hours_left") is not None else 1e9, r["name"].lower())

    return sorted(out, key=order)


class LinkedStations:
    def __init__(self, cfg: Config, overview, fetch=None):
        self.cfg = cfg
        self._overview = overview
        self._fetch = fetch or self._http
        self.state = "off"
        self.error: str | None = None
        self.last_sent: float | None = None
        self.last_sync: float | None = None
        self.peers: dict[str, dict[str, Any]] = {}
        self._keys: tuple[str, bytes, str] | None = None
        self._task: asyncio.Task | None = None
        self._id: str | None = None
        self._secret: str | None = None
        self.demo_peers: list[dict[str, Any]] = []
        """Invented stations shown in demo mode while linking is off, so the page has something on it."""

    # ---- identity and keys ------------------------------------------------
    @property
    def ready(self) -> bool:
        return bool(self.cfg.linked_enabled and self.cfg.linked_code)

    @property
    def station_id(self) -> str:
        """A random id for this station's slot at the relay. It says nothing about the station."""
        if self._id is None:
            p = Path(self.cfg.data_dir) / "linked_station_id"
            try:
                self._id = p.read_text().strip()
            except OSError:
                self._id = ""
            if len(self._id) != 16 or any(c not in "0123456789abcdef" for c in self._id):
                self._id = secrets.token_hex(8)
                try:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(self._id)
                except OSError:
                    log.warning("couldn't save the linked station id; a new one is used after a restart")
        return self._id

    def _saved(self, filename: str, nbytes: int) -> str:
        """A random hex value kept in the data folder, made the first time it is needed."""
        p = Path(self.cfg.data_dir) / filename
        try:
            value = p.read_text().strip()
        except OSError:
            value = ""
        if len(value) != nbytes * 2 or any(c not in "0123456789abcdef" for c in value):
            value = secrets.token_hex(nbytes)
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(value)
                p.chmod(0o600)
            except OSError:
                log.warning("couldn't save %s; a new one is used after a restart", filename)
        return value

    @property
    def station_key(self) -> str:
        """This station's own secret for its slot at the relay. With it set, no other member of the group
        can overwrite or remove this station's summary. It never leaves in a summary and the relay keeps
        only a hash of it."""
        if self._secret is None:
            self._secret = self._saved("linked_station_key", 16)
        return self._secret

    def _key(self) -> tuple[bytes, str]:
        code = self.cfg.linked_code
        if self._keys is None or self._keys[0] != code:
            k, gid = keys(code)
            self._keys = (code, k, gid)
        return self._keys[1], self._keys[2]

    def _base(self) -> str:
        return (self.cfg.linked_url or DEFAULT_URL).rstrip("/")

    # ---- relay ------------------------------------------------------------
    def _http(self, method: str, url: str, body: bytes | None = None, station_key: str | None = None) -> dict[str, Any]:
        headers = {"Content-Type": "application/json", "User-Agent": f"notoryx-ops/{__version__}"}
        if station_key:
            headers["X-Station-Key"] = station_key
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urlopen(req, timeout=20) as resp:
                return json.loads(resp.read(4_000_000) or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read(2000)).get("error", "")
            except Exception:  # noqa: BLE001
                detail = ""
            raise RuntimeError(detail or f"The relay answered HTTP {exc.code}.") from exc

    def send_once(self, now: float | None = None) -> int:
        now = now or time.time()
        key, gid = self._key()
        payload = summary(self.cfg, self._overview(), now)
        self._fetch("PUT", f"{self._base()}/linked/v1/{gid}/{self.station_id}",
                    json.dumps({"blob": seal(key, payload)}).encode(), self.station_key)
        self.last_sent = now
        return len(payload["repeaters"])

    def pull_once(self, now: float | None = None) -> int:
        now = now or time.time()
        key, gid = self._key()
        got = self._fetch("GET", f"{self._base()}/linked/v1/{gid}")
        peers: dict[str, dict[str, Any]] = {}
        for s in (got.get("stations") or [])[:20]:
            if not isinstance(s, dict) or s.get("id") == self.station_id:
                continue
            data = unseal(key, str(s.get("blob") or ""))
            clean = tidy(data) if data else None
            if clean:
                peers[str(s.get("id"))[:16]] = {**clean, "received_at": _num(s.get("updated_at")) or now}
        self.peers = peers
        self.last_sync = now
        return len(peers)

    def leave_once(self) -> None:
        _key, gid = self._key()
        self._fetch("DELETE", f"{self._base()}/linked/v1/{gid}/{self.station_id}", None, self.station_key)

    # ---- views ------------------------------------------------------------
    def info(self) -> dict[str, Any]:
        return {"enabled": bool(self.cfg.linked_enabled), "code_set": bool(self.cfg.linked_code),
                "state": self.state if self.ready else "off", "error": self.error,
                "last_sent": self.last_sent, "last_sync": self.last_sync, "peers": len(self.peers),
                "relay": self._base()}

    def view(self, now: float | None = None) -> dict[str, Any]:
        """Every linked station and one merged row per repeater."""
        now = now or time.time()
        me = {**summary(self.cfg, self._overview(), now), "me": True, "id": "me", "received_at": now}
        stations = [me] + [{**p, "id": i, "me": False} for i, p in self.peers.items()] if self.ready else [me]
        demo = bool(self.demo_peers) and not self.ready
        if demo:
            stations += [{**p, "me": False, "received_at": now} for p in self.demo_peers]
        return {
            **self.info(), "demo": demo,
            "stations": [{"id": s["id"], "name": s["station"], "me": s["me"], "version": s.get("version"),
                          "sent_at": s["sent_at"], "repeaters": len(s["repeaters"]),
                          "stale": not s["me"] and now - (s.get("received_at") or 0) > STALE_AFTER_S}
                         for s in stations],
            "repeaters": merge(stations, now), "now": now,
        }

    # ---- loop -------------------------------------------------------------
    def start(self) -> None:
        if self.ready and self._task is None:
            self.state = "starting"
            self._task = asyncio.create_task(self._loop(), name="linked-stations")
        elif not self.ready:
            self.state = "off"

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        self.state = "off"
        self.peers = {}

    async def sync(self) -> None:
        """One round: send our summary when it is due, then read everyone else's."""
        try:
            if not self.last_sent or time.time() - self.last_sent >= SEND_EVERY_S:
                await asyncio.to_thread(self.send_once)
            await asyncio.to_thread(self.pull_once)
            self.state, self.error = "ok", None
        except Exception as exc:  # noqa: BLE001 (offline, relay down, bad code: show it and try again later)
            self.state, self.error = "error", str(exc) or exc.__class__.__name__
            log.info("linked stations: %s", self.error)

    async def _loop(self) -> None:
        await asyncio.sleep(15)
        while True:
            await self.sync()
            await asyncio.sleep(SYNC_EVERY_S)
