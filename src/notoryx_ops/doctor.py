"""Mesh Doctor: grades the local mesh and says what to fix first.

Each check looks at the last day of what the station heard (and what the fleet reported), scores it from 0 to
100, and lists what it found with plain advice. Checks without enough data say so and don't count towards
the grade, so a quiet station is never marked down for silence.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from typing import Any

from . import analytics, battery, netgraph
from .store import NODE_NOT_IGNORED, PKT_NOT_IGNORED, Store

WINDOW_H = 24
GRADES = [(90, "A"), (80, "B"), (70, "C"), (60, "D"), (0, "F")]
WEIGHTS = {"echo": 2, "chatty": 2, "floods": 2, "links": 2, "spof": 3, "fleet": 3, "batteries": 3, "clocks": 1,
           "prefixes": 1, "decode": 1}


def grade(score: float) -> str:
    return next(g for lim, g in GRADES if score >= lim)


def _status(score: float | None) -> str:
    if score is None:
        return "nodata"
    return "ok" if score >= 85 else "warn" if score >= 60 else "bad"


def _check(cid: str, title: str, score: float | None, summary: str, advice: str = "",
           findings: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    s = None if score is None else max(0, min(100, round(score)))
    return {"id": cid, "title": title, "score": s, "status": _status(s), "summary": summary,
            "advice": advice if s is not None and s < 85 else "", "findings": findings or []}


def _scale(value: float, good: float, bad: float) -> float:
    """100 at ``good`` or better, 0 at ``bad`` or worse, straight line between."""
    if good == bad:
        return 100.0
    t = (value - good) / (bad - good)
    return 100.0 * (1 - max(0.0, min(1.0, t)))


def check_echo(store: Store, since: float, observer: str) -> dict[str, Any]:
    """How many copies of each flood the station hears: the cost of every message in airtime."""
    r = store.one(f"SELECT COUNT(*) n, COUNT(DISTINCT hash) u FROM packets WHERE received_at >= ? AND observer = ?"
                  f" AND route = 'flood' AND {PKT_NOT_IGNORED}", (since, observer))
    if not r or r["u"] < 20:
        return _check("echo", "Echo", None, "Not enough flood traffic heard yet to judge.")
    ratio = r["n"] / r["u"]
    return _check("echo", "Echo", _scale(ratio, 2.5, 7),
                  f"Each flood reaches the station {ratio:.1f} times on average ({r['u']:,} floods, {r['n']:,} copies).",
                  "Lots of repeaters re-send every flood in this area. Repeaters very close to each other can be set "
                  "to stay quiet for floods others already cover, or have their flood hop limit lowered.")


def check_chatty(store: Store, since: float) -> dict[str, Any]:
    """Nodes that advertise far more often than the mesh needs."""
    rows = store.q(f"SELECT node_key k, COUNT(DISTINCT hash) n FROM packets WHERE received_at >= ? AND ptype = 'advert'"
                   f" AND node_key IS NOT NULL AND {PKT_NOT_IGNORED} GROUP BY node_key", (since,))
    if len(rows) < 3:
        return _check("chatty", "Advert noise", None, "Too few nodes advertised today to judge.")
    names = {n["public_key"]: n["name"] for n in store.q("SELECT public_key, name FROM nodes")}
    noisy = sorted((r for r in rows if r["n"] > 24), key=lambda r: -r["n"])
    score = 100 - sum(min(40, (r["n"] - 24) / 2) for r in noisy)
    findings = [{"text": f"{names.get(r['k']) or r['k'][:8]} advertised {r['n']} times today "
                         f"(about every {max(1, round(24 * 60 / r['n']))} min)", "key": r["k"]} for r in noisy[:8]]
    summary = (f"{len(noisy)} of {len(rows)} nodes advertise more than once an hour." if noisy
               else f"All {len(rows)} advertising nodes keep it to once an hour or less.")
    return _check("chatty", "Advert noise", score, summary,
                  "Every advert floods the whole mesh. An advert every few hours is plenty for a node that doesn't move.",
                  findings)


def check_floods(store: Store, since: float) -> dict[str, Any]:
    """Floods that travel very far use airtime across the whole region."""
    r = store.one(f"SELECT COUNT(DISTINCT hash) u, COUNT(DISTINCT CASE WHEN hops >= 6 THEN hash END) far,"
                  f" MAX(hops) mx FROM packets WHERE received_at >= ? AND route = 'flood' AND {PKT_NOT_IGNORED}",
                  (since,))
    if not r or (r["u"] or 0) < 20:
        return _check("floods", "Flood reach", None, "Not enough flood traffic heard yet to judge.")
    share = r["far"] / r["u"]
    return _check("floods", "Flood reach", _scale(share, 0.05, 0.35),
                  f"{share:.0%} of floods arrive after 6 or more hops (longest {r['mx']}).",
                  "Very long floods tie up the channel for everyone along the way. Repeaters at the edge of the area "
                  "can lower their flood hop limit.")


def check_links(g: dict[str, Any]) -> dict[str, Any]:
    known = [e for e in g["links"] if e["quality"] != "unknown"]
    if len(known) < 3:
        return _check("links", "Link quality", None, "Not enough links with signal reports yet.")
    weak = [e for e in known if e["quality"] == "weak"]
    share = len(weak) / len(known)
    names = {n["id"]: n["name"] for n in g["nodes"]}
    findings = [{"text": f"{names.get(e['a'], e['a'][:8])} ↔ {names.get(e['b'], e['b'][:8])}: SNR {e['snr']:.1f} dB",
                 "key": e["b"]} for e in sorted(weak, key=lambda e: e["snr"])[:8]]
    return _check("links", "Link quality", _scale(share, 0.1, 0.5),
                  f"{len(weak)} of {len(known)} links with a signal report are weak (SNR below -8 dB).",
                  "Weak links drop packets and force retries. Raise or move the antennas on these nodes, or add a "
                  "repeater between them.", findings)


def check_spof(g: dict[str, Any]) -> dict[str, Any]:
    if g["summary"]["reachable"] < 4:
        return _check("spof", "Single points of failure", None, "The station knows too few links to judge.")
    total = max(1, g["summary"]["reachable"])
    lost = sum(s["cuts_off"] for s in g["single_points"][:5])
    findings = [{"text": f"If {s['name']} goes down, {s['cuts_off']} node{'s' if s['cuts_off'] != 1 else ''} lose "
                         f"their only path to your station", "key": s["id"]} for s in g["single_points"][:8]]
    summary = (f"{len(g['single_points'])} node{'s' if len(g['single_points']) != 1 else ''} hold parts of the mesh "
               f"together on their own." if g["single_points"] else "Every node can reach the station another way.")
    return _check("spof", "Single points of failure", _scale(lost / total, 0, 0.4), summary,
                  "A second repeater that covers the same nodes keeps them reachable when one goes down.", findings)


def check_fleet(store: Store, newest_fw: str | None = None) -> dict[str, Any]:
    reps = [r for r in store.repeaters() if r.get("enabled")]
    if not reps:
        return _check("fleet", "My fleet", None, "No repeaters in My fleet yet. Add yours to have them checked.")
    findings: list[dict[str, Any]] = []
    penalty = 0.0
    fws = Counter()
    latest = {}
    for r in reps:
        st = store.latest_status(r["id"])
        latest[r["id"]] = st
        if st and st.get("firmware"):
            fws[st["firmware"]] += 1
    top_fw = newest_fw or (max(fws, key=lambda f: _ver(f)) if fws else None)
    for r in reps:
        st = latest[r["id"]]
        name = r["name"] or r["public_key"][:8]
        if not st:
            continue
        if not st["ok"]:
            findings.append({"text": f"{name} didn't answer its last check", "key": r["public_key"]})
            penalty += 15
            continue
        if st.get("battery_mv") and st["battery_mv"] < 3500:
            findings.append({"text": f"{name} battery is low ({st['battery_mv'] / 1000:.2f} V)", "key": r["public_key"]})
            penalty += 15
        if st.get("noise_floor") is not None and st["noise_floor"] > -95:
            findings.append({"text": f"{name} hears a lot of noise ({st['noise_floor']} dBm)", "key": r["public_key"]})
            penalty += 10
        if st.get("tx_queue") and st["tx_queue"] > 5:
            findings.append({"text": f"{name} has {st['tx_queue']} packets waiting to send", "key": r["public_key"]})
            penalty += 10
        if top_fw and st.get("firmware") and _ver(st["firmware"]) < _ver(top_fw):
            findings.append({"text": f"{name} runs {st['firmware']}, others run {top_fw}", "key": r["public_key"]})
            penalty += 5
    return _check("fleet", "My fleet", 100 - penalty,
                  f"{len(findings)} thing{'s' if len(findings) != 1 else ''} to look at across {len(reps)} repeaters."
                  if findings else f"All {len(reps)} repeaters look healthy.",
                  "Check these repeaters on the My fleet page.", findings)


def check_batteries(store: Store, now: float, warn_hours: float = 48) -> dict[str, Any]:
    """How long the fleet's batteries will last, from each repeater's voltage history."""
    reps = [r for r in store.repeaters() if r.get("enabled")]
    seen = 0
    findings: list[dict[str, Any]] = []
    penalty = 0.0
    for r in reps:
        pts = [(s["polled_at"], s["battery_mv"]) for s in
               store.status_history(r["id"], now - battery.HISTORY_DAYS * 86400) if s["ok"] and s["battery_mv"]]
        fc = battery.forecast(pts, now, r.get("battery_type") or "liion")
        if fc["state"] in ("unknown", "learning"):
            continue
        seen += 1
        name = r["name"] or r["public_key"][:8]
        left = fc["hours_left"]
        if left is not None and left <= warn_hours:
            findings.append({"text": f"{name}: {fc['text']}", "key": r["public_key"], "hours_left": left})
            penalty += 40
        elif fc["state"] == "not_recharging":
            findings.append({"text": f"{name}: {fc['text']}", "key": r["public_key"], "hours_left": left})
            penalty += 25
        elif left is not None and left <= 7 * 24:
            findings.append({"text": f"{name}: {fc['text']}", "key": r["public_key"], "hours_left": left})
            penalty += 10
    if not seen:
        return _check("batteries", "Batteries", None,
                      "No battery history yet. Forecasts start after about a day of fleet checks.")
    findings.sort(key=lambda f: f["hours_left"] if f["hours_left"] is not None else 1e9)
    return _check("batteries", "Batteries", 100 - penalty,
                  f"{len(findings)} of {seen} batteries need attention." if findings
                  else f"All {seen} batteries are holding up.",
                  "Visit the ones that are running out first. A repeater that stopped recharging usually has a "
                  "covered or unplugged panel. These are estimates from voltage, so treat them as early warnings.",
                  findings)


def check_clocks(store: Store, now: float, warn_minutes: float = 10) -> dict[str, Any]:
    """Repeater clocks, read from the timestamp in each advert the station heard live."""
    rows = store.q(
        "SELECT public_key, name, clock_offset_s FROM nodes WHERE node_type IN ('repeater','room')"
        f" AND clock_offset_s IS NOT NULL AND last_advert > ? AND {NODE_NOT_IGNORED}", (now - WINDOW_H * 3600,))
    if len(rows) < 2:
        return _check("clocks", "Repeater clocks", None, "Not enough adverts heard yet to compare clocks.")
    limit = max(1.0, warn_minutes) * 60
    off = sorted((r for r in rows if abs(r["clock_offset_s"]) > limit), key=lambda r: -abs(r["clock_offset_s"]))
    if len(off) > len(rows) * 0.8:
        return _check("clocks", "Repeater clocks", 50,
                      "Nearly every repeater looks off by a lot, which points at this computer's own clock.",
                      "Check the date and time on the station computer.")
    findings = [{"text": f"{r['name'] or r['public_key'][:8]} is {battery.clock_text(r['clock_offset_s'])}",
                 "key": r["public_key"]} for r in off[:8]]
    return _check("clocks", "Repeater clocks", 100 - 100 * len(off) / len(rows) * 2,
                  f"{len(off)} of {len(rows)} repeater clocks are off by more than {round(limit / 60)} minutes." if off
                  else f"All {len(rows)} repeater clocks are close to the right time.",
                  "Other nodes can ignore adverts and messages from a repeater whose clock is wrong. If it's yours, "
                  "use Sync clock on the My fleet page, or set the time from the repeater's admin screen in your app.",
                  findings)


def _ver(s: str) -> tuple:
    """Version number in a firmware string as a tuple, so v1.10 sorts after v1.9."""
    m = re.search(r"(\d+(?:\.\d+)+)", s or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def check_prefixes(store: Store, now: float) -> dict[str, Any]:
    clashes = [p for p in analytics.prefix_usage(store, now) if p["repeaters"] > 1]
    findings = [{"text": f"Prefix {p['prefix']} is shared by {', '.join(p['names'][:4])}"} for p in clashes[:8]]
    return _check("prefixes", "Repeater IDs", 100 - 20 * len(clashes),
                  f"{len(clashes)} repeater ID{'s are' if len(clashes) != 1 else ' is'} shared." if clashes
                  else "Every repeater has its own short ID, so paths read clearly.",
                  "Paths only show the first byte of each repeater's key. When two share it, routes are ambiguous. "
                  "Giving one of them a new key fixes it.", findings)


def check_decode(counts: dict[str, int]) -> dict[str, Any]:
    total = counts.get("ok", 0) + counts.get("bad", 0)
    if total < 50:
        return _check("decode", "Clean packets", None, "Not enough packets since the station started.")
    bad = counts.get("bad", 0) / total
    return _check("decode", "Clean packets", _scale(bad, 0.01, 0.1),
                  f"{bad:.1%} of packets couldn't be decoded.",
                  "Damaged packets usually mean interference or a node on slightly wrong radio settings nearby.")


def examine(store: Store, observer: str = "Station radio", counts: dict[str, int] | None = None,
            now: float | None = None, warn_hours: float = 48, clock_minutes: float = 10) -> dict[str, Any]:
    """Run every check and grade the mesh."""
    now = now or time.time()
    since = now - WINDOW_H * 3600
    g = netgraph.graph(store, WINDOW_H, now)
    checks = [
        check_spof(g),
        check_fleet(store),
        check_batteries(store, now, warn_hours),
        check_clocks(store, now, clock_minutes),
        check_echo(store, since, observer),
        check_chatty(store, since),
        check_floods(store, since),
        check_links(g),
        check_prefixes(store, now),
        check_decode(counts or {}),
    ]
    scored = [c for c in checks if c["score"] is not None]
    total_w = sum(WEIGHTS[c["id"]] for c in scored)
    score = round(sum(c["score"] * WEIGHTS[c["id"]] for c in scored) / total_w) if total_w else None
    if score is not None:
        # An average hides a real problem, so the grade can't be better than the worst thing found.
        bad = sum(1 for c in scored if c["status"] == "bad")
        if bad:
            score = min(score, 79 if bad == 1 else 69)
        elif any(c["status"] == "warn" for c in scored):
            score = min(score, 89)
    order = {"bad": 0, "warn": 1, "ok": 2, "nodata": 3}
    checks.sort(key=lambda c: (order[c["status"]], c["score"] if c["score"] is not None else 101))
    top = [c for c in checks if c["status"] in ("bad", "warn")][:3]
    return {
        "score": score,
        "grade": grade(score) if score is not None else None,
        "window_hours": WINDOW_H,
        "checked_at": now,
        "checks": checks,
        "fix_first": [{"id": c["id"], "title": c["title"], "advice": c["advice"]} for c in top],
        "graph": g["summary"],
    }
