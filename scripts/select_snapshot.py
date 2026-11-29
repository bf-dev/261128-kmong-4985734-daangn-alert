#!/usr/bin/env python3
"""Pick the newest USABLE state snapshot from the uploaded artifact copies.

`scripts/safe-deploy.sh` falls back to an uploaded `daangn-alert-state` artifact when the live
`state-export` fails or comes back empty. The app uploads a snapshot 1-2 seconds BEFORE it
imports the restored state at boot (app/state.py, poller boot order), so right after any
restart the newest artifact is an EMPTY snapshot: 248 bytes, `keywords: []`, first observed
2026-11-29T14:59:13Z. Taking "newest" blindly boots the next container with 0 keywords and the
bot sends nothing until someone restores state by hand.

A snapshot is usable only when it is a JSON object whose `keywords` list is non-empty and the
file is at least MIN_BYTES. 300 bytes sits between the empty boot snapshot (248 bytes) and the
smallest snapshot that can hold one keyword (379 bytes), so the floor only ever rejects empty
or truncated files; it never rejects real state.

usage: select_snapshot.py [--min-bytes N] [--pattern GLOB] [--customer-id ID] DIR [DIR ...]

Prints the chosen path on stdout, explains every skipped candidate on stderr, and exits 2 when
nothing is usable (the deploy then stops instead of booting with 0 keywords).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DEFAULT_PATTERN = "*-daangn-alert-state-*.json"

# See the module docstring: 248 = empty boot snapshot, 379 = smallest one-keyword snapshot.
MIN_BYTES = 300


class NoUsableSnapshot(Exception):
    """No candidate passed the usability checks."""

    def __init__(self, message: str, skipped: list[tuple[Path, str]]):
        super().__init__(message)
        self.skipped = skipped


def _order_key(path: Path) -> tuple[int, float]:
    """Newest first: the artifact row id prefixes the filename, mtime breaks ties."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    prefix = path.name.split("-", 1)[0]
    try:
        return (int(prefix), mtime)
    except ValueError:
        return (0, mtime)


def reject_reason(path: Path, min_bytes: int = MIN_BYTES,
                  customer_id: str | None = None) -> str | None:
    """Why this file is not a usable snapshot, or None when it is usable."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        return "unreadable (%s)" % exc
    if size < min_bytes:
        return "%d bytes, below the %d-byte floor" % (size, min_bytes)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        return "not valid UTF-8 JSON (%s)" % exc
    if not isinstance(data, dict):
        return "not a state snapshot (JSON %s)" % type(data).__name__
    if customer_id is not None:
        owner = data.get("customer_id")
        if owner is not None and str(owner) != str(customer_id):
            return "belongs to customer %s, not %s" % (owner, customer_id)
    keywords = data.get("keywords")
    if not isinstance(keywords, list):
        return "no keywords list"
    if not keywords:
        return "empty keywords list"
    return None


def select_snapshot(paths, min_bytes: int = MIN_BYTES,
                    customer_id: str | None = None) -> tuple[Path, list[tuple[Path, str]]]:
    """Return (chosen, skipped). Chooses the newest usable snapshot, else raises NoUsableSnapshot."""
    candidates = sorted(set(paths), key=_order_key, reverse=True)
    skipped: list[tuple[Path, str]] = []
    for path in candidates:
        reason = reject_reason(path, min_bytes, customer_id)
        if reason is None:
            return path, skipped
        skipped.append((path, reason))
    raise NoUsableSnapshot(
        "no usable state snapshot among %d candidate(s); refusing to boot with 0 keywords"
        % len(candidates),
        skipped,
    )


def _expand(dirs, pattern: str) -> list[Path]:
    found: list[Path] = []
    for raw in dirs:
        path = Path(raw)
        if path.is_dir():
            found.extend(path.glob(pattern))
        elif path.is_file():
            found.append(path)
        # An unmatched shell glob arrives literally and does not exist: silently no candidate.
    return found


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="pick the newest usable daangn state snapshot")
    parser.add_argument("dirs", nargs="+", help="artifact directories (or snapshot files)")
    parser.add_argument("--pattern", default=DEFAULT_PATTERN)
    parser.add_argument("--min-bytes", type=int, default=MIN_BYTES)
    parser.add_argument("--customer-id", default=None,
                        help="reject snapshots stamped with a different customer_id")
    args = parser.parse_args(argv)

    paths = _expand(args.dirs, args.pattern)
    try:
        chosen, skipped = select_snapshot(paths, args.min_bytes, args.customer_id)
    except NoUsableSnapshot as exc:
        for path, why in exc.skipped:
            print("skip %s: %s" % (path, why), file=sys.stderr)
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    for path, why in skipped:
        print("skip %s: %s" % (path, why), file=sys.stderr)
    print(chosen)
    return 0


if __name__ == "__main__":
    sys.exit(main())
