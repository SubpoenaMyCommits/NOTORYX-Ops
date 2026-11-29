"""Opt-in network summary for the live network numbers on meshmayhem.org.

While it is turned on, the station adds up what its own radio hears and sends one small
summary every five minutes: how many packets, the best signal, the most hops, and a short
scrambled id for each node whose advert it heard, so a node heard by several stations is
counted once. No message text, names, keys or positions are sent, and nothing that names
this station or its radio. Nothing is counted or kept while it is off.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
import urllib.request
from collections.abc import Callable
from typing import Any

from . import __version__, decoder
from .config import Config

log = logging.getLogger(__name__)

URL = "https://sentinel.meshmayhem.org/_api/public/telemetry"
NETWORK = "meshcore"
SEND_EVERY_S = 300
NODE_RESEND_S = 6 * 3600
"""A node already reported is left out for this long, so a busy mesh isn't resent every time."""
MAX_PACKETS = 5000
MAX_NODES = 200
"""Most node ids in one summary; the rest go with the next one."""
MAX_WAITING_NODES = 2000
"""Most unsent node ids kept while the server can't be reached."""

# Packets that name their sender with the first byte of its key.
_SENDER_BYTE_TYPES = ("request", "response", "text", "path")


def node_hash(public_key: str) -> str:
    """The short scrambled id a node is counted under.

    The first 8 hex digits of SHA-256 over the public key written as lowercase hex.
    """
    return hashlib.sha256(public_key.lower().encode()).hexdigest()[:8]


def flood_hops(pkt: decoder.Packet) -> int | None:
    """Hops a flooded packet has made so far.

    None for a direct route, whose path is the way still to go, and for traces, whose
    path field holds signal readings.
    """
    if not pkt.is_flood or pkt.payload_type == "trace":
        return None
    return pkt.hops


def is_own(pkt: decoder.Packet, own_key: str | None, own_name: str | None = None, sender: str | None = None) -> bool:
    """Whether this is one of the station radio's own packets coming back from a repeater."""
    key = (own_key or "").lower()
    if key:
        if pkt.advert:
            return pkt.advert.public_key == key
        if pkt.payload_type in _SENDER_BYTE_TYPES and pkt.src_hash:
            return pkt.src_hash == key[:2]
    name = (own_name or "").strip()
    return bool(name and sender and sender.strip() == name)


def _loop_later(delay: float, callback: Callable[[], None]):
    try:
        return asyncio.get_running_loop().call_later(delay, callback)
    except RuntimeError:  # no event loop here; the next packet tries again
        return None


class NetworkShare:
    """Adds up what the station radio hears and sends a summary SEND_EVERY_S after the first packet."""

    def __init__(self, cfg: Config, send: Callable[[bytes], int] | None = None, clock: Callable[[], float] = time.time,
                 call_later=None, own: Callable[[], dict[str, Any]] | None = None):
        self.cfg = cfg
        self._send = send or self._post
        self._now = clock
        self._call_later = call_later or _loop_later
        self._own = own or (lambda: {})
        self.error: str | None = None
        self.last_sent: float | None = None
        self.last_packets: int | None = None
        self.last_nodes: int | None = None
        self._failed = False
        self._packets = 0
        self._best_snr: float | None = None
        self._max_hops: int | None = None
        self._waiting: dict[str, None] = {}   # unsent node ids, oldest first
        self._sent_at: dict[str, float] = {}  # node id -> when it was last reported
        self._timer = None
        self._task: asyncio.Task | None = None

    @property
    def on(self) -> bool:
        return bool(self.cfg.network_share_enabled)

    def info(self) -> dict[str, Any]:
        state = "off" if not self.on else "error" if self._failed else "ok" if self.last_sent else "waiting"
        return {"enabled": self.on, "state": state, "error": self.error if self.on else None,
                "last_sent": self.last_sent, "last_packets": self.last_packets, "last_nodes": self.last_nodes,
                "packets_waiting": self._packets}

    # ---- counting ---------------------------------------------------------------------------
    def record(self, pkt: decoder.Packet, snr: float | None = None, sender: str | None = None) -> None:
        """Count one packet the station radio heard. Does nothing, and keeps nothing, while off."""
        if not self.on:
            self.clear()
            return
        own = self._own() or {}
        if is_own(pkt, own.get("public_key"), own.get("name"), sender):
            return
        self._packets += 1
        if isinstance(snr, int | float) and not isinstance(snr, bool) and math.isfinite(snr):
            self._best_snr = snr if self._best_snr is None else max(self._best_snr, snr)
        hops = flood_hops(pkt)
        if hops is not None:
            self._max_hops = hops if self._max_hops is None else max(self._max_hops, hops)
        if pkt.advert:  # only adverts carry the sender's full key
            h = node_hash(pkt.advert.public_key)
            sent = self._sent_at.get(h)
            if (h not in self._waiting and len(self._waiting) < MAX_WAITING_NODES
                    and (sent is None or self._now() - sent >= NODE_RESEND_S)):
                self._waiting[h] = None
        if self._timer is None:
            self._timer = self._call_later(SEND_EVERY_S, self._fire)

    def clear(self) -> None:
        """Drop everything counted and waiting. Called when sharing is turned off."""
        self._cancel_timer()
        self._packets, self._best_snr, self._max_hops = 0, None, None
        self._waiting.clear()
        self._sent_at.clear()
        self._failed, self.error = False, None

    def stop(self) -> None:
        self._cancel_timer()

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _fire(self) -> None:
        self._timer = None
        self._task = asyncio.ensure_future(self.flush())

    # ---- sending ----------------------------------------------------------------------------
    def _post(self, body: bytes) -> int:
        from .net import tls_context

        req = urllib.request.Request(
            URL, data=body, method="POST",
            headers={"Content-Type": "application/json", "User-Agent": f"notoryx-ops/{__version__}"})
        with urllib.request.urlopen(req, timeout=20, context=tls_context()) as resp:  # noqa: S310 (fixed https address)
            return resp.status

    def _try_send(self, body: bytes) -> str | None:
        """None when the server took the summary, else a short reason."""
        try:
            status = self._send(body)
        except Exception as exc:  # noqa: BLE001 - offline, DNS, TLS, HTTP 4xx and 5xx all land here
            return (str(exc).split("\n")[0] or exc.__class__.__name__)[:300]
        return None if 200 <= status < 300 else f"the server answered HTTP {status}"

    async def flush(self) -> bool:
        """Send what was heard since the last summary, if anything. True when the server took it."""
        self._cancel_timer()
        if not self.on:
            self.clear()
            return False
        if self._packets == 0:
            return False
        body: dict[str, Any] = {"network": NETWORK, "packets": min(self._packets, MAX_PACKETS)}
        if self._best_snr is not None:
            body["bestSnrDb"] = round(min(max(self._best_snr, -60.0), 60.0), 2)
        if self._max_hops is not None:
            body["maxHops"] = min(max(self._max_hops, 0), 64)
        nodes = list(self._waiting)[:MAX_NODES]
        body["nodes"] = nodes
        for h in nodes:
            del self._waiting[h]
        packets = self._packets
        self._packets, self._best_snr, self._max_hops = 0, None, None

        problem = await asyncio.to_thread(self._try_send, json.dumps(body, separators=(",", ":")).encode())

        if not self.on:  # turned off while the summary was on its way
            self.clear()
            return False
        now = self._now()
        self._sent_at = {h: at for h, at in self._sent_at.items() if now - at < NODE_RESEND_S}
        if problem is None:
            for h in nodes:
                self._sent_at[h] = now
            self._failed, self.error = False, None
            self.last_sent, self.last_packets, self.last_nodes = now, packets, len(nodes)
            return True
        # The counts from a failed send are dropped; its node ids wait for the next summary.
        back = dict.fromkeys(nodes)
        back.update(self._waiting)
        self._waiting = dict.fromkeys(list(back)[:MAX_WAITING_NODES])
        if not self._failed:
            log.warning("network summary wasn't sent: %s", problem)
        self._failed, self.error = True, problem
        return False
