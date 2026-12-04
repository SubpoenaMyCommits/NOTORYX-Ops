"""The mesh as a graph: who hears whom, how well, and which nodes hold it together.

Links come from consecutive hops in packet paths, repeater neighbour lists, and what each observer hears
directly. A node is a single point of failure when taking it away splits the graph; the nodes it would cut
off are the ones on the far side from the observers (where the station is listening).
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from typing import Any

from .analytics import _resolve, links
from .store import NODE_NOT_IGNORED, Store


def quality(snr: float | None) -> str:
    """Plain label for a link's signal-to-noise ratio."""
    if snr is None:
        return "unknown"
    if snr >= 5:
        return "strong"
    if snr >= -2:
        return "good"
    if snr >= -8:
        return "fair"
    return "weak"


def _observer_links(store: Store, by_prefix, hours: int, now: float) -> list[dict[str, Any]]:
    """Each observer's direct neighbours: the advertiser of a 0-hop advert, or the last hop of a path."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    rows = store.q(
        "SELECT observer, node_key, hops, path, snr FROM packets WHERE received_at >= ? AND ptype != 'trace'",
        (now - hours * 3600,))
    hidden = store.ignored_keys()
    for r in rows:
        key = None
        if r["hops"] == 0 and r["node_key"]:
            key = r["node_key"]
        elif r["hops"] > 0:
            path = json.loads(r["path"])
            hit = _resolve(path[-1], by_prefix) if path else None
            key = hit["public_key"] if hit else None
        if not key or key in hidden:
            continue
        k = (f"obs:{r['observer']}", key)
        e = out.setdefault(k, {"a": k[0], "b": key, "count": 0, "snr": None, "source": "heard"})
        e["count"] += 1
        if r["snr"] is not None:
            e["snr"] = r["snr"] if e["snr"] is None else max(e["snr"], r["snr"])
    return list(out.values())


def articulation(adj: dict[str, set[str]]) -> set[str]:
    """Nodes whose removal disconnects the graph (Tarjan, iterative so a big mesh can't blow the stack)."""
    disc: dict[str, int] = {}
    low: dict[str, int] = {}
    cut: set[str] = set()
    timer = 0
    for root in adj:
        if root in disc:
            continue
        disc[root] = low[root] = timer
        timer += 1
        children = 0
        stack = [(root, None, iter(adj[root]))]
        while stack:
            v, parent, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                if parent is not None:
                    low[parent] = min(low[parent], low[v])
                    if stack[-1][1] is not None and low[v] >= disc[parent]:
                        cut.add(parent)
                continue
            if nxt == parent:
                continue
            if nxt in disc:
                low[v] = min(low[v], disc[nxt])
            else:
                disc[nxt] = low[nxt] = timer
                timer += 1
                if v == root:
                    children += 1
                stack.append((nxt, v, iter(adj[nxt])))
        if children > 1:
            cut.add(root)
    return cut


def _reach(adj: dict[str, set[str]], starts: list[str], without: str | None = None) -> set[str]:
    seen = {s for s in starts if s != without and s in adj}
    todo = list(seen)
    while todo:
        v = todo.pop()
        for w in adj[v]:
            if w != without and w not in seen:
                seen.add(w)
                todo.append(w)
    return seen


def _build(store: Store, hours: int, now: float):
    """Known nodes, every link in the window, and who is next to whom."""
    nodes = {n["public_key"]: n for n in store.q(
        f"SELECT public_key, prefix, name, node_type, lat, lon, last_seen FROM nodes WHERE {NODE_NOT_IGNORED}")}
    by_prefix: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for n in store.q("SELECT public_key, prefix, name, node_type, lat, lon FROM nodes"):
        by_prefix[n["prefix"][:2].lower()].append(n)

    edges = links(store, hours, now) + _observer_links(store, by_prefix, hours, now)
    adj: dict[str, set[str]] = defaultdict(set)
    for e in edges:
        adj[e["a"]].add(e["b"])
        adj[e["b"]].add(e["a"])
        e["quality"] = quality(e["snr"])
    return nodes, edges, adj


def _cuts(adj: dict[str, set[str]], skip: str | None = None) -> tuple[dict[str, list[str]], set[str]]:
    """Each single point of failure with everything it would cut off from the observers, and what they reach now."""
    observers = sorted(k for k in adj if k.startswith("obs:"))
    reachable = _reach(adj, observers)
    out: dict[str, list[str]] = {}
    for c in articulation(adj):
        if c.startswith("obs:") or c == skip:
            continue
        lost = sorted(reachable - _reach(adj, observers, without=c) - {c, skip})
        if lost:
            out[c] = lost
    return out, reachable


def graph(store: Store, hours: int = 24, now: float | None = None) -> dict[str, Any]:
    """Nodes, links with quality, and the single points of failure, for the link map and the Mesh Doctor."""
    now = now or time.time()
    nodes, edges, adj = _build(store, hours, now)

    observers = sorted(k for k in adj if k.startswith("obs:"))
    out_nodes = []
    for k in adj:
        if k.startswith("obs:"):
            out_nodes.append({"id": k, "name": k[4:], "kind": "observer", "lat": None, "lon": None, "degree": len(adj[k])})
        else:
            n = nodes.get(k)
            if n is None:
                continue
            out_nodes.append({"id": k, "name": n["name"] or k[:8], "kind": n["node_type"] or "node", "lat": n["lat"],
                              "lon": n["lon"], "degree": len(adj[k]), "last_seen": n["last_seen"]})

    cuts = articulation(adj)
    reachable = _reach(adj, observers)
    spof = []
    for c in cuts:
        if c.startswith("obs:"):
            continue
        after = _reach(adj, observers, without=c)
        lost = sorted(reachable - after - {c})
        if lost:
            spof.append({"id": c, "name": (nodes.get(c) or {}).get("name") or c[:8], "cuts_off": len(lost),
                         "cut_off": [{"id": x, "name": (nodes.get(x) or {}).get("name") or x[:8]} for x in lost[:30]]})
    spof.sort(key=lambda s: -s["cuts_off"])
    weak = [e for e in edges if e["quality"] == "weak"]
    return {
        "hours": hours,
        "nodes": out_nodes,
        "links": edges,
        "single_points": spof,
        "summary": {"nodes": len(out_nodes), "links": len(edges), "weak_links": len(weak),
                    "single_points": len(spof), "observers": len(observers),
                    "reachable": len([r for r in reachable if not r.startswith("obs:")])},
    }
