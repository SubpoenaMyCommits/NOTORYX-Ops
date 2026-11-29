import asyncio
import json
import struct

from notoryx_ops import decoder, netshare, privacy, settings
from notoryx_ops.config import Config
from notoryx_ops.ingest import Hub, Ingest
from notoryx_ops.station import Station
from notoryx_ops.store import Store

OWN_KEY = bytes([0xAB]) + bytes(31)
OWN = {"public_key": OWN_KEY.hex(), "name": "Station Radio"}


def key(n: int) -> bytes:
    return struct.pack(">I", n) + bytes([0x11]) * 28


def advert(pubkey: bytes, route: int = 1, path: list[bytes] | None = None, name: str = "Some Node") -> decoder.Packet:
    payload = pubkey + struct.pack("<I", 1700000000) + bytes(64) + decoder.encode_advert_app_data(2, name, 41.5, -73.5)
    return decoder.decode(decoder.encode_packet(route, 0x04, path or [], payload))


def text(route: int = 1, path: list[bytes] | None = None, src: int = 0x22) -> decoder.Packet:
    return decoder.decode(decoder.encode_packet(route, 0x02, path or [], bytes([0x33, src]) + b"secret words"))


def channel_text() -> decoder.Packet:
    return decoder.decode(decoder.encode_packet(1, 0x05, [b"\x01"], bytes([0x44]) + b"encrypted words"))


class Timers:
    """Stands in for the event loop's call_later."""

    def __init__(self):
        self.armed: list[tuple[float, object]] = []
        self.cancelled = 0

    def __call__(self, delay, callback):
        self.armed.append((delay, callback))
        return self

    def cancel(self):
        self.cancelled += 1


class Server:
    """A fake summary server: remembers every body and answers with a chosen status."""

    def __init__(self, status: int = 204):
        self.status = status
        self.raw: list[bytes] = []

    def __call__(self, body: bytes) -> int:
        self.raw.append(body)
        if self.status == 0:
            raise OSError("no route to host")
        return self.status

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(b) for b in self.raw]


def make(tmp_path, on=True, status=204, own=None):
    cfg = Config(path=tmp_path / "c.toml", data_dir=tmp_path, network_share_enabled=on)
    clock = [1_000_000.0]
    server, timers = Server(status), Timers()
    share = netshare.NetworkShare(cfg, send=server, clock=lambda: clock[0], call_later=timers,
                                  own=lambda: own if own is not None else OWN)
    return share, server, timers, clock, cfg


def flush(share) -> bool:
    return asyncio.run(share.flush())


def test_node_hash_check_value():
    assert netshare.node_hash(bytes(range(1, 33)).hex()) == "da755f2f"
    assert netshare.node_hash(bytes(range(1, 33)).hex().upper()) == "da755f2f"


def test_off_counts_nothing_and_sends_nothing(tmp_path):
    share, server, timers, _, _ = make(tmp_path, on=False)
    for n in range(5):
        share.record(advert(key(n)), 5.0)
    assert share.info()["packets_waiting"] == 0 and not share._waiting and not timers.armed
    assert flush(share) is False and server.raw == []
    assert share.info()["state"] == "off"


def test_summary_has_counts_signal_hops_and_hashes_only(tmp_path):
    share, server, timers, _, _ = make(tmp_path)
    share.record(advert(key(1), path=[b"\x01", b"\x02"], name="Hilltop Repeater"), -3.25)
    share.record(text(path=[b"\x01"]), 7.5)
    share.record(text(), None)
    assert len(timers.armed) == 1 and timers.armed[0][0] == 300  # one timer, started by the first packet
    assert flush(share) is True
    body = server.bodies[0]
    assert body == {"network": "meshcore", "packets": 3, "bestSnrDb": 7.5, "maxHops": 2,
                    "nodes": [netshare.node_hash(key(1).hex())]}
    sent = server.raw[0].decode()
    assert "Hilltop" not in sent and key(1).hex() not in sent and "secret" not in sent and "41.5" not in sent
    assert OWN["name"] not in sent and OWN["public_key"] not in sent
    info = share.info()
    assert info["state"] == "ok" and info["last_packets"] == 3 and info["last_nodes"] == 1


def test_nothing_heard_sends_nothing_and_no_idle_timer(tmp_path):
    share, server, timers, _, _ = make(tmp_path)
    assert flush(share) is False and server.raw == [] and not timers.armed
    share.record(text(), 1.0)
    assert flush(share) is True
    assert len(timers.armed) == 1  # no new timer until another packet is heard
    assert flush(share) is False and len(server.raw) == 1
    share.record(text(), 1.0)
    assert len(timers.armed) == 2


def test_own_packets_left_out(tmp_path):
    share, server, timers, _, _ = make(tmp_path)
    share.record(advert(OWN_KEY), 9.0)              # our advert, repeated back to us
    share.record(text(src=0xAB), 9.0)               # a direct message we sent
    share.record(channel_text(), 9.0, sender="Station Radio")  # a channel message we sent
    assert share.info()["packets_waiting"] == 0 and not timers.armed
    assert flush(share) is False and server.raw == []
    share.record(advert(key(7)), 2.0)
    share.record(channel_text(), 2.0, sender="Someone Else")
    assert flush(share) is True
    assert server.bodies[0]["packets"] == 2 and server.bodies[0]["nodes"] == [netshare.node_hash(key(7).hex())]


def test_nothing_is_own_before_the_radio_says_who_it_is(tmp_path):
    share, server, _, _, _ = make(tmp_path, own={})
    share.record(advert(OWN_KEY), 1.0)
    share.record(text(src=0xAB), 1.0)
    share.record(channel_text(), 1.0, sender="Station Radio")
    assert flush(share) is True and server.bodies[0]["packets"] == 3


def test_hops_only_from_floods(tmp_path):
    share, server, _, _, _ = make(tmp_path)
    share.record(text(route=2, path=[b"\x01"] * 9), 1.0)   # direct: its path is the way still to go
    share.record(text(route=3, path=[b"\x01"] * 8), 1.0)   # transport direct
    assert flush(share) is True and "maxHops" not in server.bodies[0]
    share.record(text(route=1, path=[b"\x01"] * 3), 1.0)   # flood
    share.record(text(route=0, path=[b"\x01"] * 5), 1.0)   # transport flood
    share.record(text(route=2, path=[b"\x01"] * 9), 1.0)
    share.record(text(route=1), 1.0)                       # heard first hand
    assert flush(share) is True and server.bodies[1]["maxHops"] == 5
    share.record(text(route=1), 1.0)
    assert flush(share) is True and server.bodies[2]["maxHops"] == 0
    assert netshare.flood_hops(text(route=2, path=[b"\x01"])) is None


def test_node_resent_only_after_six_hours(tmp_path):
    share, server, _, clock, _ = make(tmp_path)
    h = netshare.node_hash(key(1).hex())
    share.record(advert(key(1)), 1.0)
    assert flush(share) is True and server.bodies[0]["nodes"] == [h]
    clock[0] += 3600
    share.record(advert(key(1)), 1.0)
    assert flush(share) is True and server.bodies[1] == {"network": "meshcore", "packets": 1, "bestSnrDb": 1.0,
                                                          "maxHops": 0, "nodes": []}
    clock[0] += 5 * 3600 - 1
    share.record(advert(key(1)), 1.0)
    assert flush(share) is True and server.bodies[2]["nodes"] == []
    clock[0] += 1  # six hours since it was reported
    share.record(advert(key(1)), 1.0)
    assert flush(share) is True and server.bodies[3]["nodes"] == [h]


def test_failed_send_drops_counts_but_keeps_nodes(tmp_path):
    for status in (500, 429, 0):  # server error, rate limit, no connection
        share, server, timers, _, _ = make(tmp_path, status=status)
        share.record(advert(key(1), path=[b"\x01"] * 4), 9.0)
        share.record(advert(key(2)), 1.0)
        assert flush(share) is False
        assert share.info()["state"] == "error" and share.info()["packets_waiting"] == 0
        assert len(server.raw) == 1 and len(timers.armed) == 1  # no retry on its own
        server.status = 204
        share.record(text(), -5.0)
        assert flush(share) is True
        assert server.bodies[1] == {"network": "meshcore", "packets": 1, "bestSnrDb": -5.0, "maxHops": 0,
                                    "nodes": [netshare.node_hash(key(1).hex()), netshare.node_hash(key(2).hex())]}
        assert share.info()["state"] == "ok" and share.info()["error"] is None


def test_at_most_200_nodes_per_summary_and_the_rest_carry_over(tmp_path):
    share, server, _, _, _ = make(tmp_path)
    for n in range(450):
        share.record(advert(key(n)), 1.0)
    assert flush(share) is True and len(server.bodies[0]["nodes"]) == 200 and server.bodies[0]["packets"] == 450
    share.record(text(), 1.0)
    assert flush(share) is True and len(server.bodies[1]["nodes"]) == 200
    share.record(text(), 1.0)
    assert flush(share) is True and len(server.bodies[2]["nodes"]) == 50
    every = [h for b in server.bodies for h in b["nodes"]]
    assert len(set(every)) == 450 and all(len(h) == 8 and h == h.lower() for h in every)
    assert every[0] == netshare.node_hash(key(0).hex())  # oldest first


def test_limits_on_waiting_nodes_packets_and_signal(tmp_path, monkeypatch):
    monkeypatch.setattr(netshare, "MAX_WAITING_NODES", 30)
    share, server, _, _, _ = make(tmp_path)
    for n in range(40):
        share.record(advert(key(n)), 99.0)
    assert len(share._waiting) == 30
    share._packets = 9000
    assert flush(share) is True
    assert server.bodies[0]["packets"] == 5000 and server.bodies[0]["bestSnrDb"] == 60.0
    share.record(text(), float("nan"))
    share.record(text(), -80)
    assert flush(share) is True and server.bodies[1]["bestSnrDb"] == -60.0


def test_turning_off_drops_everything_waiting(tmp_path):
    share, server, timers, _, cfg = make(tmp_path)
    share.record(advert(key(1)), 1.0)
    assert flush(share) is True
    share.record(advert(key(2)), 1.0)
    cfg.network_share_enabled = False
    share.record(advert(key(3)), 1.0)  # the next packet finds it off
    assert not share._waiting and not share._sent_at and share.info()["packets_waiting"] == 0
    assert timers.cancelled == 2 and share._timer is None  # one by the send above, one by turning it off
    assert flush(share) is False and len(server.raw) == 1
    cfg.network_share_enabled = True
    share.record(advert(key(1)), 1.0)  # a fresh start: nothing is remembered from before
    assert flush(share) is True and server.bodies[1]["nodes"] == [netshare.node_hash(key(1).hex())]


def test_turned_off_while_sending_keeps_nothing(tmp_path):
    share, server, _, _, cfg = make(tmp_path, status=500)
    share.record(advert(key(1)), 1.0)
    inner = share._send

    def send_then_switch_off(body):
        cfg.network_share_enabled = False
        return inner(body)

    share._send = send_then_switch_off
    assert flush(share) is False and not share._waiting and share.info()["state"] == "off"


def test_only_the_station_radio_is_counted(tmp_path):
    share, server, _, _, _ = make(tmp_path)
    ingest = Ingest(Store(tmp_path / "s.db"), [], Hub())
    ingest.netshare = share
    raw = decoder.encode_packet(1, 0x02, [b"\x01"], bytes([0x33, 0x22]) + b"hello")
    ingest.handle(raw, "Observer far away", "mqtt:feed", 3.0)
    ingest.handle(raw, "Demo", "demo", 3.0)
    assert share.info()["packets_waiting"] == 0
    ingest.handle(raw, "Station", "radio", 3.0)
    ingest.handle(raw, "Station", "radio", 4.0)  # the same packet again through another repeater still counts
    assert share.info()["packets_waiting"] == 2
    assert flush(share) is True and server.bodies[0] == {"network": "meshcore", "packets": 2, "bestSnrDb": 4.0,
                                                          "maxHops": 1, "nodes": []}


def test_station_wires_it_up_and_settings_switch_it(tmp_path):
    async def run():
        cfg = Config(path=tmp_path / "c.toml", data_dir=tmp_path, demo=True, stagger_seconds=0)
        st = Station(cfg)
        server = Server()
        st.net_share._send = server
        assert st.ingest.netshare is st.net_share and st.info()["network_share"]["state"] == "off"
        raw = decoder.encode_packet(1, 0x02, [], bytes([0x33, 0x22]) + b"hello")
        st.ingest.handle(raw, "Station", "radio", 3.0)
        assert st.net_share.info()["packets_waiting"] == 0  # off by default
        await st.apply_settings({"integrations": {"network_share": True}})
        assert "network_share = true" in (tmp_path / "c.toml").read_text()
        st.ingest.handle(raw, "Station", "radio", 3.0)
        assert st.net_share.info()["packets_waiting"] == 1 and st.net_share._timer is not None
        await st.apply_settings({"integrations": {"network_share": False}})
        assert st.net_share.info()["packets_waiting"] == 0 and st.net_share._timer is None
        assert server.raw == []

    asyncio.run(run())


def test_setting_is_off_by_default_saved_and_listed(tmp_path):
    cfg = Config(path=tmp_path / "c.toml", data_dir=tmp_path)
    assert cfg.network_share_enabled is False
    assert settings.public_view(cfg)["integrations"]["network_share"] is False
    flows = {f["id"]: f for f in privacy.view(cfg)}
    assert flows["network_share"]["radio_data"] and not flows["network_share"]["on"]
    settings.apply_changes(cfg, {"integrations": {"network_share": True}})
    assert cfg.network_share_enabled and {f["id"]: f for f in privacy.view(cfg)}["network_share"]["on"]
    settings.save(cfg)
    from notoryx_ops.config import load

    assert "network_share = true" in (tmp_path / "c.toml").read_text()
    assert load(tmp_path / "c.toml").network_share_enabled is True
    settings.apply_changes(cfg, {"integrations": {"public_title": "Somewhere"}})  # other saves leave it alone
    assert cfg.network_share_enabled
