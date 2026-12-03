"""Checks for newer NOTORYX Ops versions and add-ons, and fetches them with checksums.

Everything comes from the public notoryx-ops-releases project on GitLab, read through GitLab's
public releases API (no sign-in needed). Each release carries a SHA256SUMS file: it names the
release's files, and every download is checked against it before use.
Nothing is installed without someone pressing a button in the dashboard.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import __version__
from .net import urlopen

log = logging.getLogger(__name__)

RELEASES_PROJECT = "notoryx1/notoryx-ops-releases"
RELEASES_URL = f"https://gitlab.com/{RELEASES_PROJECT}/-/releases"
API = f"https://gitlab.com/api/v4/projects/{quote(RELEASES_PROJECT, safe='')}/releases?per_page=20"
CACHE_SECONDS = 3600

# Add-ons the dashboard can install: wheel name prefix -> package name and what it is.
KNOWN_ADDONS = {
    "notoryx_ops_meshtastic": {
        "package": "notoryx-ops-meshtastic",
        "name": "Meshtastic",
        "license": "GPL-3.0",
        "about": "The station's own Meshtastic radio, remote admin over the air, settings templates "
                 "and an optional Meshtastic ⇄ MeshCore channel bridge.",
    },
}

_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")
_cache: dict[str, Any] = {"at": 0.0, "releases": None}


class UpdateError(Exception):
    pass


def parse_version(text: str) -> tuple[int, int, int] | None:
    m = _VERSION.match(text or "")
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def installed_version(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def _get(url: str, timeout: float = 15) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "notoryx-ops"})
    with urlopen(req, timeout=timeout) as r:
        return r.read()


def _notes_text(md: str) -> str:
    """Release notes as the dashboard shows them: headings and bullets kept, bold and links plain."""
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", md.replace("\r\n", "\n"))
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def _sums(url: str) -> dict[str, str]:
    """A release's SHA256SUMS: file name -> checksum. Also the list of its files."""
    text = _get(url, timeout=30).decode()
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2:
            out[parts[1].lstrip("*")] = parts[0].lower()
    return out


def _links(rel: dict[str, Any]) -> dict[str, str]:
    """A GitLab release's attached files: name -> download URL."""
    out = {}
    for link in (rel.get("assets") or {}).get("links") or []:
        name, url = link.get("name") or "", link.get("direct_asset_url") or link.get("url") or ""
        if name and url.startswith("https://"):
            out[name] = url
    return out


def releases(force: bool = False) -> list[dict[str, Any]]:
    """App releases (tags starting with v), newest first, from GitLab. Cached for an hour;
    a failed check keeps showing the last good answer."""
    fresh = time.time() - _cache["at"] < CACHE_SECONDS
    if _cache["releases"] is not None and (fresh and not force):
        return _cache["releases"]
    try:
        data = json.loads(_get(API))
        if not isinstance(data, list):
            raise ValueError("unexpected answer")
    except Exception as exc:  # noqa: BLE001
        if _cache["releases"] is not None:
            return _cache["releases"]
        raise UpdateError(f"Couldn't reach GitLab to check for updates: {exc}") from exc
    out = []
    for r in data:
        tag = r.get("tag_name") or ""
        v = parse_version(tag)
        if not v:
            continue
        url = ((r.get("_links") or {}).get("self")) or f"{RELEASES_URL}/{tag}"
        out.append({"tag": tag, "version": ".".join(map(str, v)), "key": v, "name": r.get("name") or tag,
                    "url": url, "notes": _notes_text(r.get("description") or ""),
                    "published": r.get("released_at") or r.get("created_at") or "",
                    "assets": None, "links": _links(r)})
    out.sort(key=lambda r: r["key"], reverse=True)
    if out:
        newest = out[0]
        links = newest.pop("links")
        if "SHA256SUMS" not in links:
            newest["assets"], newest["sums"] = {}, {}
        else:
            try:
                sums = _sums(links["SHA256SUMS"])
            except Exception as exc:  # noqa: BLE001
                if _cache["releases"] is not None:
                    return _cache["releases"]
                raise UpdateError(f"Couldn't read the newest release's file list: {exc}") from exc
            newest["assets"] = {name: links[name] for name in [*sums, "SHA256SUMS"] if name in links}
            newest["sums"] = sums
        for r in out[1:]:
            r.pop("links", None)
    _cache.update(at=time.time(), releases=out)
    return out


def summary(force: bool = False) -> dict[str, Any]:
    """What is installed, what the newest release has, and which add-ons it offers."""
    rels = releases(force)
    latest = rels[0] if rels else None
    current = parse_version(__version__) or (0, 0, 0)
    addons = []
    if latest:
        for asset in latest["assets"] or {}:
            for prefix, meta in KNOWN_ADDONS.items():
                if asset.startswith(prefix + "-") and asset.endswith(".whl"):
                    avail = asset[len(prefix) + 1:].split("-")[0]
                    have = installed_version(meta["package"])
                    addons.append({"id": prefix, "asset": asset, "available": avail, "installed": have,
                                   "newer": bool(have) and (parse_version(avail) or (0,)) > (parse_version(have) or (0,)),
                                   **{k: meta[k] for k in ("name", "license", "about")}})
    return {
        "current": __version__,
        "latest": latest and {k: latest[k] for k in ("tag", "version", "name", "url", "notes", "published")},
        "newer": bool(latest) and latest["key"] > current,
        "mac_asset": latest and next((a for a in latest["assets"] or {} if a.endswith("-mac.zip")), None),
        "addons": addons,
        "releases_url": RELEASES_URL,
    }


def download(asset: str, folder: Path, progress: Callable[[int, int | None], None] | None = None) -> Path:
    """Download one file of the newest release and check it against that release's SHA256SUMS."""
    rels = releases()
    if not rels:
        raise UpdateError("No releases found.")
    rel = rels[0]
    if asset not in (rel["assets"] or {}) or "/" in asset or asset.startswith("."):
        raise UpdateError(f"The newest release has no file called {asset}.")
    want = (rel.get("sums") or {}).get(asset)
    if not want:
        raise UpdateError(f"{asset} isn't listed in SHA256SUMS, so it can't be checked.")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / asset
    tmp = folder / (asset + ".part")
    h = hashlib.sha256()
    req = urllib.request.Request(rel["assets"][asset], headers={"User-Agent": "notoryx-ops"})
    with urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        total = r.headers.get("Content-Length") if hasattr(r, "headers") else None
        total = int(total) if total and str(total).isdigit() else None
        done = 0
        while chunk := r.read(1 << 16):
            h.update(chunk)
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    if h.hexdigest() != want:
        tmp.unlink(missing_ok=True)
        raise UpdateError(f"{asset} didn't match its checksum, so it was thrown away. Try again later.")
    tmp.replace(dest)
    log.info("downloaded and checked %s", dest)
    return dest


def pip(*args: str) -> str:
    """Run pip in the station's own Python environment."""
    p = subprocess.run([sys.executable, "-m", "pip", "--disable-pip-version-check", *args],
                       capture_output=True, text=True, timeout=600)
    if p.returncode != 0:
        tail = (p.stderr or p.stdout).strip().splitlines()[-3:]
        raise UpdateError("pip failed: " + " ".join(tail))
    return p.stdout


def install_addon(addon_id: str, folder: Path) -> str:
    info = next((a for a in summary()["addons"] if a["id"] == addon_id), None)
    if not info:
        raise UpdateError("The newest release doesn't offer that add-on.")
    wheel = download(info["asset"], folder)
    pip("install", "--quiet", "--upgrade", str(wheel))
    return info["available"]


def remove_addon(addon_id: str) -> None:
    meta = KNOWN_ADDONS.get(addon_id)
    if not meta:
        raise UpdateError("Unknown add-on.")
    pip("uninstall", "--yes", meta["package"])
