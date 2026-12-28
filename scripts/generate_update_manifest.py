#!/usr/bin/env python3
"""Stateless per-platform update.json generator for GitHub Releases.

Walks semantic version tags (`vMAJOR.MINOR.PATCH`) <= target tag backwards from
Git history so each platform only reports the most recent release that actually
touched that platform's files. Re-running on a force-moved tag (`git tag -f`)
is 100% deterministic and idempotent.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable

REPO_SLUG_DEFAULT = "YiHoooong/Mimonitor_Toolbox"
SEMVER_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
MAX_NOTE_LINES = 12

WINDOWS_EXACT_PATHS = frozenset(
    {
        "monitor_controller.py",
        "requirements.txt",
        "requirements-build.txt",
    }
)
WINDOWS_PREFIXES = (
    "mimonitor_toolbox/",
    "assets/",
    "installer/",
)
MACOS_PREFIXES = (
    "macos/",
    "assets/",
)


def parse_semver_tag(tag: str) -> tuple[int, int, int] | None:
    """Parse strict `vMAJOR.MINOR.PATCH` tag into a comparable tuple."""
    match = SEMVER_TAG_RE.fullmatch(str(tag or "").strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def format_version(semver: tuple[int, int, int]) -> str:
    return f"{semver[0]}.{semver[1]}.{semver[2]}"


def is_windows_path(path: str) -> bool:
    normalized = path.replace("\\", "/").lstrip("./")
    if normalized in WINDOWS_EXACT_PATHS:
        return True
    return any(normalized.startswith(prefix) for prefix in WINDOWS_PREFIXES)


def is_macos_path(path: str) -> bool:
    normalized = path.replace("\\", "/").lstrip("./")
    return any(normalized.startswith(prefix) for prefix in MACOS_PREFIXES)


def _run_git(repo_dir: Path, args: list[str]) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return result.stdout


def _list_semver_tags(repo_dir: Path) -> list[tuple[tuple[int, int, int], str]]:
    out = _run_git(repo_dir, ["tag", "--list", "v*"])
    tags: list[tuple[tuple[int, int, int], str]] = []
    for line in out.splitlines():
        tag = line.strip()
        parsed = parse_semver_tag(tag)
        if parsed is not None:
            tags.append((parsed, tag))
    tags.sort(key=lambda item: item[0])
    return tags


def _resolve_target_tag(repo_dir: Path, requested_tag: str | None) -> str:
    if requested_tag:
        cleaned = requested_tag.strip()
        if parse_semver_tag(cleaned) is None:
            raise ValueError(f"Invalid semantic version tag: {requested_tag!r} (expected vX.Y.Z)")
        return cleaned
    try:
        exact = _run_git(repo_dir, ["describe", "--tags", "--exact-match", "HEAD"]).strip()
        if parse_semver_tag(exact) is not None:
            return exact
    except subprocess.CalledProcessError:
        pass
    tags = _list_semver_tags(repo_dir)
    if not tags:
        raise RuntimeError("No semantic version tags (vX.Y.Z) found in repository")
    return tags[-1][1]


def _changed_files(repo_dir: Path, prev_ref: str, curr_ref: str) -> list[str]:
    out = _run_git(repo_dir, ["diff", "--name-only", f"{prev_ref}..{curr_ref}"])
    return [line.strip() for line in out.splitlines() if line.strip()]


def _format_notes(lines: Iterable[str]) -> str:
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in lines:
        subject = raw.strip()
        if not subject or subject in seen:
            continue
        seen.add(subject)
        cleaned.append(f"- {subject}")
        if len(cleaned) >= MAX_NOTE_LINES:
            break
    return "\n".join(cleaned)


def _extract_release_notes(
    repo_dir: Path,
    prev_ref: str | None,
    curr_ref: str,
    platform_paths: tuple[str, ...],
) -> str:
    subjects: list[str] = []
    if prev_ref is not None:
        out = _run_git(
            repo_dir,
            ["log", "--no-merges", "--pretty=format:%s", f"{prev_ref}..{curr_ref}", "--", *platform_paths],
        )
        subjects = out.splitlines()
        if not any(line.strip() for line in subjects):
            out = _run_git(
                repo_dir,
                ["log", "--no-merges", "--pretty=format:%s", f"{prev_ref}..{curr_ref}"],
            )
            subjects = out.splitlines()
    if not any(line.strip() for line in subjects):
        out = _run_git(repo_dir, ["log", "-1", "--pretty=format:%s", curr_ref])
        subjects = out.splitlines()
    return _format_notes(subjects)


def generate_manifest(
    repo_dir: Path,
    target_tag: str,
    repo_slug: str = REPO_SLUG_DEFAULT,
) -> dict:
    """Compute the deterministic per-platform update manifest for `target_tag`."""
    target_semver = parse_semver_tag(target_tag)
    if target_semver is None:
        raise ValueError(f"Invalid semantic version tag: {target_tag!r} (expected vX.Y.Z)")

    existing = _list_semver_tags(repo_dir)
    chain: list[tuple[tuple[int, int, int], str, str]] = []
    target_present = False
    for semver, tag in existing:
        if semver <= target_semver:
            chain.append((semver, tag, tag))
            if tag == target_tag:
                target_present = True
    if not target_present:
        chain.append((target_semver, target_tag, "HEAD"))
    chain.sort(key=lambda item: item[0])

    win_paths = (*sorted(WINDOWS_EXACT_PATHS), *WINDOWS_PREFIXES)
    mac_paths = MACOS_PREFIXES

    matched: dict[str, dict[str, str]] = {}

    for idx in range(len(chain) - 1, -1, -1):
        if "windows" in matched and "macos" in matched:
            break
        semver, tag, ref = chain[idx]
        prev_ref = chain[idx - 1][2] if idx > 0 else None
        if prev_ref is None:
            win_changed = True
            mac_changed = True
        else:
            files = _changed_files(repo_dir, prev_ref, ref)
            win_changed = any(is_windows_path(p) for p in files)
            mac_changed = any(is_macos_path(p) for p in files)

        if "windows" not in matched and win_changed:
            matched["windows"] = {
                "notes": _extract_release_notes(repo_dir, prev_ref, ref, win_paths),
                "tag": tag,
                "url": f"https://github.com/{repo_slug}/releases",
                "version": format_version(semver),
            }
        if "macos" not in matched and mac_changed:
            matched["macos"] = {
                "notes": _extract_release_notes(repo_dir, prev_ref, ref, mac_paths),
                "tag": tag,
                "url": f"https://github.com/{repo_slug}/releases",
                "version": format_version(semver),
            }

    # Defensive fallback if chain somehow had no matching commit.
    fallback_entry = {
        "notes": _extract_release_notes(repo_dir, None, chain[-1][2], ()),
        "tag": target_tag,
        "url": f"https://github.com/{repo_slug}/releases",
        "version": format_version(target_semver),
    }

    return {
        "latest_tag": target_tag,
        "macos": matched.get("macos", fallback_entry),
        "schema_version": 1,
        "windows": matched.get("windows", fallback_entry),
    }


def serialize_manifest(manifest: dict) -> str:
    return json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate deterministic per-platform update.json")
    parser.add_argument("--tag", default=None, help="Target release tag (e.g. v3.2.3)")
    parser.add_argument("--output", default=None, help="Output JSON file path (stdout if omitted)")
    parser.add_argument("--repo-dir", default=".", help="Path to git repository root")
    parser.add_argument("--repo-slug", default=REPO_SLUG_DEFAULT, help="GitHub owner/repo slug")
    args = parser.parse_args(argv)

    repo_dir = Path(args.repo_dir).resolve()
    target_tag = _resolve_target_tag(repo_dir, args.tag)
    manifest = generate_manifest(repo_dir, target_tag, repo_slug=args.repo_slug)
    rendered = serialize_manifest(manifest)

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
