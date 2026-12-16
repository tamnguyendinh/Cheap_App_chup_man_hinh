"""Strict SemVer 0..99 parsing, release tag parsing, and changelog section extraction."""

from __future__ import annotations

import re

from quickcap.updater.models import SemVer99

STRICT_SEMVER99_RE: re.Pattern[str] = re.compile(
    r"^(0|[1-9][0-9]?)\.(0|[1-9][0-9]?)\.(0|[1-9][0-9]?)$"
)
_NEXT_VERSION_HEADING_RE: re.Pattern[str] = re.compile(r"^## \[Version ")
_TRAILING_HR_RE: re.Pattern[str] = re.compile(r"(?m)(?:\r?\n)*^---\s*$")


def parse_strict_semver99(raw: str) -> SemVer99:
    """Parse strict `X.Y.Z` (0 <= X, Y, Z <= 99, no leading zeros, no prefix/suffix)."""
    if not isinstance(raw, str):
        raise ValueError(f"Version must be a string, got {type(raw).__name__}")
    match = STRICT_SEMVER99_RE.fullmatch(raw)
    if match is None:
        raise ValueError(
            f"Invalid strict SemVer 0..99 '{raw}': expected X.Y.Z with 0 <= X,Y,Z <= 99 "
            "and no leading zeros or prefixes."
        )
    return SemVer99(
        major=int(match.group(1)),
        minor=int(match.group(2)),
        patch=int(match.group(3)),
    )


def parse_release_tag(tag_name: str) -> SemVer99:
    """Parse a GitHub release tag (`vX.Y.Z`, `VX.Y.Z`, or `X.Y.Z`) into SemVer99."""
    if not isinstance(tag_name, str):
        raise ValueError(f"Tag name must be a string, got {type(tag_name).__name__}")
    cleaned = tag_name.strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    return parse_strict_semver99(cleaned)


def is_remote_newer(remote_version: str, current_version: str) -> bool:
    """Return True iff both versions are valid SemVer99 and remote > current (Fail-Closed)."""
    try:
        remote_sv = parse_strict_semver99(remote_version)
        current_sv = parse_strict_semver99(current_version)
    except (TypeError, ValueError):
        return False
    return remote_sv > current_sv


def extract_changelog_section(changelog_text: str, version: str) -> str:
    """Extract the `## [Version X.Y.Z]` body from change.md using publish_release_github.ps1 rules."""
    if not isinstance(changelog_text, str) or not changelog_text:
        return ""
    try:
        target_ver = parse_strict_semver99(version).text
    except ValueError:
        return ""

    header_re = re.compile(rf"^## \[Version {re.escape(target_ver)}\](?:\s*-\s*.*)?$")
    in_section = False
    body_lines: list[str] = []

    for line in changelog_text.splitlines():
        if not in_section:
            if header_re.match(line):
                in_section = True
        else:
            if _NEXT_VERSION_HEADING_RE.match(line):
                break
            body_lines.append(line)

    if not in_section:
        return ""

    body = "\n".join(body_lines).strip()
    body = _TRAILING_HR_RE.sub("", body).strip()
    return body
