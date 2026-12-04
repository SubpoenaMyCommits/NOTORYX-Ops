import json
import time

from notoryx_ops import doctor, netgraph
from notoryx_ops.store import Store


def node(s: Store, key: str, name: str, kind="repeater", lat=44.0, lon=-72.0):
    s.x("INSERT INTO nodes(public_key, prefix, name, node_type, lat, lon, first_seen, last_seen)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (key, key[:2], name, kind, lat, lon, time.time(), time.time()))


def packet(s: Store, h: str, path: list[str], observer="Station radio", hops=None, ptype="text", node_key=None,
           snr=None, route="flood", at=None):
    s.x("INSERT INTO packets(hash, received_at, observer, source, route, ptype, hops, hash_size, path, snr, raw, node_key)"
        " VALUES (?, ?, ?, 'radio', ?, ?, ?, 1, ?, ?, '00', ?)",
        (h, at or time.time(), observer, route, ptype, len(path) if hops is None else hops, json.dumps(path), snr,
         node_key))


def test_articulation_finds_the_bridge_node():
    adj = {"a": {"b"}, "b": {"a", "c"}, "c": {"b", "d", "e"}, "d": {"c", "e"}, "e": {"c", "d"}}
    assert netgraph.articulation(adj) == {"b", "c"}
    ring = {"a": {"b", "d"}, "b": {"a", "c"}, "c": {"b", "d"}, "d": {"c", "a"}}
    assert netgraph.articulation(ring) == set()


def test_graph_reports_who_is_cut_off():
    s = Store(":memory:")
    # station hears A directly; A relays for B; B relays for C. Lose A and B+C are gone.
    for k, n in (("aa" + "0" * 62, "Hill"), ("bb" + "0" * 62, "Barn"), ("cc" + "0" * 62, "Creek")):
        node(s, k, n)
    for i in range(3):
        packet(s, f"h{i}", ["cc", "bb", "aa"], snr=4)
    g = netgraph.graph(s)
    spof = {x["name"]: x["cuts_off"] for x in g["single_points"]}
    assert spof == {"Hill": 2, "Barn": 1}
    assert g["summary"]["observers"] == 1


def chain(s: Store):
    keys = {"Hill": "aa" + "0" * 62, "Barn": "bb" + "0" * 62, "Creek": "cc" + "0" * 62}
    for n, k in keys.items():
        node(s, k, n)
    for i in range(3):
        packet(s, f"h{i}", ["cc", "bb", "aa"], snr=4)
    return keys


def test_what_if_repeater_gives_the_far_end_a_backup_route():
    s = Store(":memory:")
    k = chain(s)
    # a new repeater that hears the station and Creek closes the chain into a ring
    w = netgraph.what_if(s, ["obs:Station radio", k["Creek"]])
    assert (w["single_points_before"], w["single_points_after"]) == (2, 0)
    assert {p["name"]: p["status"] for p in w["points"]} == {"Hill": "fixed", "Barn": "fixed"}
    assert {g["name"]: g["safe"] for g in w["gained"]} == {"Barn": True, "Creek": True}
    assert (w["at_risk_before"], w["at_risk_after"]) == (2, 0)
    # the real graph is untouched
    assert len(netgraph.graph(s)["single_points"]) == 2


def test_what_if_partial_help_and_bad_links():
    s = Store(":memory:")
    k = chain(s)
    # hears the station and Barn: Hill no longer matters, Barn still cuts off Creek
    w = netgraph.what_if(s, ["obs:Station radio", k["Barn"], "ff" * 32])
    assert w["unknown_links"] == 1
    assert {p["name"]: p["status"] for p in w["points"]} == {"Hill": "fixed", "Barn": "same"}
    assert {g["name"]: g["safe"] for g in w["gained"]} == {"Barn": True, "Creek": False}
    # a repeater that only hears one node changes nothing, and is never itself counted as critical
    w = netgraph.what_if(s, [k["Creek"]])
    assert (w["single_points_before"], w["single_points_after"], w["gained_total"]) == (2, 2, 0)
    assert netgraph.what_if(s, [])["single_points_after"] == 2


def test_quality_labels():
    assert [netgraph.quality(x) for x in (None, 8, 0, -5, -12)] == ["unknown", "strong", "good", "fair", "weak"]


def test_doctor_with_no_traffic_has_no_grade_but_says_why():
    r = doctor.examine(Store(":memory:"))
    assert r["grade"] in (None, "A")  # only the ID check can score on an empty mesh
    nodata = [c for c in r["checks"] if c["status"] == "nodata"]
    assert len(nodata) >= 6 and all(c["summary"] for c in nodata)


def test_doctor_flags_a_chatty_node_and_heavy_echo():
    s = Store(":memory:")
    for k, n in (("aa" + "0" * 62, "Loud"), ("bb" + "0" * 62, "Quiet"), ("cc" + "0" * 62, "Calm")):
        node(s, k, n, kind="companion")
    now = time.time()
    for i in range(60):  # Loud adverts every 24 minutes
        packet(s, f"adv{i}", [], hops=0, ptype="advert", node_key="aa" + "0" * 62, at=now - i * 1400)
    for k in ("bb", "cc"):
        packet(s, f"adv-{k}", [], hops=0, ptype="advert", node_key=k + "0" * 62)
    for i in range(30):  # every flood heard 8 times
        for c in range(8):
            packet(s, f"f{i}", ["aa"], hops=1, at=now - i * 60 - c)
    r = doctor.examine(s)
    by = {c["id"]: c for c in r["checks"]}
    assert by["chatty"]["status"] != "ok" and "Loud advertised 60 times" in by["chatty"]["findings"][0]["text"]
    assert by["echo"]["status"] != "ok" and by["echo"]["advice"]
    assert r["fix_first"] and r["grade"] in ("B", "C", "D", "F")


def test_firmware_versions_sort_numerically():
    assert doctor._ver("v1.10.0") > doctor._ver("v1.9.3") and doctor._ver("nothing") == ()


def test_grades():
    assert [doctor.grade(x) for x in (95, 85, 75, 65, 10)] == list("ABCDF")
