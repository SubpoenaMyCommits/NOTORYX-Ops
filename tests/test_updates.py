import hashlib
import io
import json

import pytest

from notoryx_ops import __version__, updates

BASE = "https://gitlab.com/api/v4/projects/1/packages/generic/notoryx-ops"


def api_answer(version, names):
    """What GitLab's releases API says: an add-on release, the newest app release and an old one."""
    def links(tag):
        return [{"name": n, "url": f"https://gitlab.com/x/y/-/releases/{tag}/downloads/{n}",
                 "direct_asset_url": f"{BASE}/{tag}/{n}"} for n in names]
    tag = f"v{version}-test.1"
    return json.dumps([
        {"tag_name": "meshtastic-addon-v0.1.1", "name": "Meshtastic add-on 0.1.1", "description": ""},
        {"tag_name": tag, "name": f"NOTORYX Ops {version}", "released_at": "2026-12-02T00:00:00Z",
         "description": f"Intro\n\n## New in {version}\n- **Big thing.** It works.\n- Small thing",
         "_links": {"self": f"https://gitlab.com/x/y/-/releases/{tag}"}, "assets": {"links": links(tag)}},
        {"tag_name": "v0.0.1-test.1", "name": "old", "description": "", "assets": {"links": []}},
    ])


@pytest.fixture(autouse=True)
def no_cache():
    updates._cache.update(at=0.0, releases=None)
    yield
    updates._cache.update(at=0.0, releases=None)


def serve(monkeypatch, files, version="99.0.0", sums=None, with_sums=True):
    """Answer the releases API, SHA256SUMS and downloads from memory."""
    if sums is None:
        sums = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n, b in files.items())

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout):
        url = req.full_url
        if "/releases?" in url:
            names = [*files, "SHA256SUMS"] if with_sums else list(files)
            return Resp(api_answer(version, names).encode())
        assert url.startswith(BASE), url
        name = url.rsplit("/", 1)[1]
        if name == "SHA256SUMS":
            return Resp(sums.encode())
        return Resp(files[name])

    monkeypatch.setattr(updates, "urlopen", urlopen)


def test_summary_finds_newer_version_and_addons(monkeypatch):
    serve(monkeypatch, {"notoryx-ops-99.0.0-mac.zip": b"app", "notoryx_ops_meshtastic-9.9.9-py3-none-any.whl": b"w"})
    s = updates.summary()
    assert s["current"] == __version__ and s["newer"] and s["latest"]["version"] == "99.0.0"
    assert s["mac_asset"] == "notoryx-ops-99.0.0-mac.zip"
    (addon,) = s["addons"]
    assert addon["id"] == "notoryx_ops_meshtastic" and addon["available"] == "9.9.9" and addon["name"] == "Meshtastic"


def test_notes_and_link_come_from_the_release(monkeypatch):
    serve(monkeypatch, {"notoryx-ops-99.0.0-mac.zip": b"app"})
    latest = updates.summary()["latest"]
    assert "## New in 99.0.0" in latest["notes"] and "- Big thing. It works." in latest["notes"]
    assert latest["url"] == "https://gitlab.com/x/y/-/releases/v99.0.0-test.1"


def test_a_release_without_checksums_offers_nothing_to_download(monkeypatch, tmp_path):
    serve(monkeypatch, {"notoryx-ops-99.0.0-mac.zip": b"app"}, with_sums=False)
    s = updates.summary()
    assert s["newer"] and s["mac_asset"] is None and s["addons"] == []
    with pytest.raises(updates.UpdateError, match="no file"):
        updates.download("notoryx-ops-99.0.0-mac.zip", tmp_path)


def test_checks_gitlab_not_github():
    assert updates.API.startswith("https://gitlab.com/api/v4/projects/notoryx1%2Fnotoryx-ops-releases/")


def test_download_checks_the_checksum(monkeypatch, tmp_path):
    good = b"the real app"
    sums = f"{hashlib.sha256(good).hexdigest()}  notoryx-ops-99.0.0-mac.zip\n"
    serve(monkeypatch, {"notoryx-ops-99.0.0-mac.zip": good}, sums=sums)
    path = updates.download("notoryx-ops-99.0.0-mac.zip", tmp_path)
    assert path.read_bytes() == good

    updates._cache.update(at=0.0, releases=None)
    serve(monkeypatch, {"notoryx-ops-99.0.0-mac.zip": b"tampered"}, sums=sums)
    with pytest.raises(updates.UpdateError, match="checksum"):
        updates.download("notoryx-ops-99.0.0-mac.zip", tmp_path / "again")
    assert not (tmp_path / "again" / "notoryx-ops-99.0.0-mac.zip").exists()


def test_download_refuses_files_not_in_the_release(monkeypatch, tmp_path):
    serve(monkeypatch, {"notoryx-ops-99.0.0-mac.zip": b"x"})
    with pytest.raises(updates.UpdateError, match="no file"):
        updates.download("../../etc/passwd", tmp_path)
    with pytest.raises(updates.UpdateError, match="no file"):
        updates.download("something-else.zip", tmp_path)


def test_a_failed_check_keeps_the_last_answer(monkeypatch):
    serve(monkeypatch, {"notoryx-ops-99.0.0-mac.zip": b"x"})
    assert updates.summary()["latest"]["version"] == "99.0.0"

    def down(req, timeout):
        raise OSError("HTTP Error 403: rate limit exceeded")

    monkeypatch.setattr(updates, "urlopen", down)
    assert updates.summary(force=True)["latest"]["version"] == "99.0.0"


def test_update_endpoints_need_admin(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from notoryx_ops import config
    from notoryx_ops.server import create_app

    serve(monkeypatch, {})
    cfg = config.load(tmp_path / "config.toml")
    cfg.demo = True
    cfg.admin_token = "a-long-token-123"
    with TestClient(create_app(cfg)) as c:
        assert c.get("/api/updates").status_code == 401
        assert c.post("/api/station/restart").status_code == 401
        ok = c.get("/api/updates", headers={"Authorization": "Bearer a-long-token-123"})
        assert ok.status_code == 200 and ok.json()["newer"]
        nothing = c.post("/api/updates/download", headers={"Authorization": "Bearer a-long-token-123"})
        assert nothing.status_code == 409  # no Mac app in that release


def test_download_reports_progress(monkeypatch, tmp_path):
    good = b"x" * 200_000
    serve(monkeypatch, {"notoryx-ops-99.0.0-mac.zip": good})
    seen = []
    updates.download("notoryx-ops-99.0.0-mac.zip", tmp_path, lambda done, total: seen.append(done))
    assert seen and seen[-1] == len(good) and seen == sorted(seen)
