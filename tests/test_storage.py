import json
import time

from notoryx_ops.store import Store


def add_packets(store: Store, n: int, at: float) -> None:
    with store._lock:
        store.db.execute("BEGIN")
        for i in range(n):
            store.db.execute(
                "INSERT INTO packets(received_at, hash, raw, route, ptype, hops, hash_size, path, observer, source)"
                " VALUES (?, ?, ?, 'flood', 'advert', 0, 1, ?, 'Obs', 'radio')",
                (at, f"h{at}-{i}", "00" * 120, json.dumps([])),
            )
        store.db.execute("COMMIT")


def test_prune_in_batches_keeps_recent(tmp_path):
    s = Store(tmp_path / "ops.sqlite")
    now = time.time()
    add_packets(s, 120, now - 40 * 86400)
    add_packets(s, 5, now - 60)
    assert s.prune(14, 30, batch=50) == 120
    assert s.storage()["packets"] == 5


def test_storage_and_forced_compact_give_space_back(tmp_path):
    s = Store(tmp_path / "ops.sqlite")
    add_packets(s, 3000, time.time() - 40 * 86400)
    s.maintain(force=True)
    before = s.storage()
    s.prune(14, 30)
    assert s.storage()["free_bytes"] > 0
    r = s.maintain(force=True)
    after = s.storage()
    assert r["ran"] and r["compacted"] and after["db_bytes"] < before["db_bytes"]
    assert after["free_bytes"] == 0 and after["maintained_at"]


def test_maintain_runs_once_a_day_unless_forced(tmp_path):
    s = Store(tmp_path / "ops.sqlite")
    assert s.maintain()["ran"] is True
    assert s.maintain()["ran"] is False
    assert s.maintain(force=True)["ran"] is True


def test_small_free_space_is_not_worth_a_vacuum(tmp_path):
    s = Store(tmp_path / "ops.sqlite")
    add_packets(s, 50, time.time() - 40 * 86400)
    s.prune(14, 30)
    assert s.maintain()["compacted"] is False
