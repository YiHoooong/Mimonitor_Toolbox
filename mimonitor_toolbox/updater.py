"""Pure stdlib update manifest parser and policy helper (no Qt dependency)."""

from __future__ import annotations

import json
import re
import time
import urllib.request
from dataclasses import dataclass

from ._version import APP_VERSION

REPO_SLUG = "YiHoooong/Mimonitor_Toolbox"
ALLOWED_URL_PREFIX = f"https://github.com/{REPO_SLUG}/"
UPDATE_MANIFEST_URL = f"{ALLOWED_URL_PREFIX}releases/latest/download/update.json"
RELEASES_PAGE_URL = f"{ALLOWED_URL_PREFIX}releases"
AUTO_CHECK_INTERVAL_SECONDS = 24 * 3600
HTTP_TIMEOUT_SECONDS = 6
MAX_MANIFEST_BYTES = 256 * 1024

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    tag: str
    url: str
    notes: str
    latest_tag: str


def get_app_version() -> str:
    """Return the current embedded app version string."""
    raw = str(APP_VERSION or "").strip()
    return raw or "0.0.0-dev"


def normalize_version(raw: str | None) -> str:
    """Strip whitespace and optional leading `v` from a version string."""
    text = str(raw or "").strip()
    if text.startswith("v") and len(text) > 1 and text[1].isdigit():
        return text[1:]
    return text


def parse_semver(raw: str | None) -> tuple[int, int, int] | None:
    """Parse strict `MAJOR.MINOR.PATCH` or `vMAJOR.MINOR.PATCH`."""
    match = _SEMVER_RE.fullmatch(str(raw or "").strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def is_newer_version(remote_version: str | None, current_version: str | None) -> bool:
    """Return True only when both parse as strict semver and remote > current."""
    remote = parse_semver(remote_version)
    current = parse_semver(current_version)
    if remote is None or current is None:
        return False
    return remote > current


def parse_update_manifest(raw: str | bytes, platform: str = "windows") -> UpdateInfo:
    """Parse and validate `update.json` for the given platform."""
    if isinstance(raw, bytes):
        text = raw.decode("utf-8")
    else:
        text = str(raw)
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("更新清单格式无效：根节点不是对象")
    entry = data.get(platform)
    if not isinstance(entry, dict):
        raise ValueError(f"更新清单缺少 {platform} 信息")

    version_raw = str(entry.get("version") or "").strip()
    semver = parse_semver(version_raw)
    if semver is None:
        raise ValueError(f"更新清单版本号无效: {version_raw!r}")
    version = f"{semver[0]}.{semver[1]}.{semver[2]}"

    tag = str(entry.get("tag") or f"v{version}").strip() or f"v{version}"
    url = str(entry.get("url") or "").strip()
    if not url.startswith(ALLOWED_URL_PREFIX):
        raise ValueError(f"更新链接不在受信任仓库域名下: {url!r}")
    notes = str(entry.get("notes") or "").strip()
    latest_tag = str(data.get("latest_tag") or tag).strip() or tag
    return UpdateInfo(
        version=version,
        tag=tag,
        url=url,
        notes=notes,
        latest_tag=latest_tag,
    )


def should_auto_check(settings: dict | None, now: float | None = None) -> bool:
    """Return True when automatic update check is enabled and >=24h elapsed."""
    cfg = settings if isinstance(settings, dict) else {}
    if not cfg.get("auto_check_updates", True):
        return False
    current_ts = time.time() if now is None else float(now)
    try:
        last_ts = float(cfg.get("last_update_check_ts", 0) or 0)
    except (TypeError, ValueError):
        last_ts = 0.0
    if last_ts <= 0:
        return True
    return (current_ts - last_ts) >= AUTO_CHECK_INTERVAL_SECONDS


def evaluate_update(
    info: UpdateInfo,
    current_version: str | None,
    skipped_version: str | None = "",
    manual: bool = False,
) -> str:
    """Return one of: `update_available`, `up_to_date`, `skipped`, `dev_build`."""
    if parse_semver(current_version) is None:
        return "dev_build" if manual else "up_to_date"
    if not is_newer_version(info.version, current_version):
        return "up_to_date"
    if not manual and normalize_version(skipped_version) == normalize_version(info.version):
        return "skipped"
    return "update_available"


def fetch_update_manifest(
    url: str = UPDATE_MANIFEST_URL,
    timeout: float = HTTP_TIMEOUT_SECONDS,
    opener=None,
) -> UpdateInfo:
    """Download and parse the latest Windows update manifest."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"MimonitorToolbox/{get_app_version()}",
            "Accept": "application/json",
        },
    )
    open_fn = urllib.request.urlopen if opener is None else opener
    with open_fn(req, timeout=timeout) as resp:
        data = resp.read(MAX_MANIFEST_BYTES + 1)
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError("更新清单超出大小限制")
    return parse_update_manifest(data, platform="windows")
