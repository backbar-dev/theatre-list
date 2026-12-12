#!/usr/bin/env python3
"""Coordinate task claims between local sessions using one lock per task."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile

from .project import file_lock, load_project, project_state, state_directory


FIELDS = ("task", "owner", "expires", "next")


class ClaimError(Exception):
    """A state or ownership conflict that leaves the existing claim intact."""


def text_value(value):
    if not value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise argparse.ArgumentTypeError("use non-empty text without control characters")
    return value


def positive_seconds(value):
    try:
        seconds = int(value)
        if seconds > 0:
            return seconds
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("use a positive whole number of seconds")


def utc_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise argparse.ArgumentTypeError("use a UTC ISO timestamp") from None
    if parsed.utcoffset() != timedelta(0):
        raise argparse.ArgumentTypeError("use a UTC ISO timestamp")
    return parsed


def format_time(value):
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def expires_at(now, seconds):
    try:
        return format_time(now + timedelta(seconds=seconds))
    except OverflowError:
        raise ClaimError("TTL exceeds the supported timestamp range") from None


def public_row(record):
    return {name: record[name] for name in FIELDS}


def task_key(task):
    return sha256(task.encode()).hexdigest()


@contextmanager
def task_lock(directory, key):
    # Keep the lock file even when the claim is cleared. Removing it would
    # let two processes lock different inodes for the same task.
    with file_lock(directory / f"{key}.lock"):
        yield directory / f"{key}.json"


def read_state(path):
    try:
        with path.open(encoding="utf-8") as handle:
            state = json.load(handle)
    except FileNotFoundError:
        return {"claim": None}
    except (UnicodeError, ValueError):
        raise ClaimError(f"Invalid saved claim at {path}") from None
    if not isinstance(state, dict) or "claim" not in state:
        raise ClaimError(f"Invalid saved claim at {path}")
    record = state["claim"]
    if record is not None:
        if not isinstance(record, dict) or not all(isinstance(record.get(k), str) for k in (*FIELDS, "claim_id")):
            raise ClaimError(f"Invalid saved claim at {path}")
        try:
            utc_time(record["expires"])
        except argparse.ArgumentTypeError:
            raise ClaimError(f"Invalid saved expiry at {path}") from None
        if path.stem != task_key(record["task"]):
            raise ClaimError(f"Saved claim identity does not match {path}")
    return state


def write_state(path, state):
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".write-", mode="w", encoding="utf-8",
                                         delete=False) as handle:
            staged = Path(handle.name)
            json.dump(state, handle, ensure_ascii=True, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def acquire(args, state, now):
    old = state["claim"]
    if old is not None:
        if utc_time(old["expires"]) <= now:
            raise ClaimError(f"{args.task} expired for {old['owner']} at {old['expires']}. Reconcile it explicitly.")
        raise ClaimError(f"{args.task} is claimed by {old['owner']} until {old['expires']}.")
    state["claim"] = {
        "task": args.task,
        "owner": args.owner,
        "expires": expires_at(now, args.ttl),
        "next": args.next,
        "claim_id": secrets.token_hex(16),
    }
    return state["claim"]


def change_active(args, state, now):
    record = state["claim"]
    if record is None:
        raise ClaimError(f"{args.task} has no claim.")
    if not hmac.compare_digest(args.claim_id.encode(), record["claim_id"].encode()):
        raise ClaimError(f"{args.task} has a different claim identity.")
    if utc_time(record["expires"]) <= now:
        raise ClaimError(f"{args.task} expired at {record['expires']}. Reconcile it explicitly.")
    if args.action == "release":
        state["claim"] = None
        return public_row(record)
    record["expires"] = expires_at(now, args.ttl)
    if args.next is not None:
        record["next"] = args.next
    return record


def reconcile(args, state, now):
    record = state["claim"]
    if record is None:
        raise ClaimError(f"{args.task} has no claim to reconcile.")
    expiry = utc_time(record["expires"])
    if record["owner"] != args.owner or expiry != args.expires:
        raise ClaimError(f"{args.task} changed. Read the current owner and expiry before reconciling.")
    if expiry > now:
        raise ClaimError(f"{args.task} is still active until {record['expires']}.")
    result = public_row(record)
    state["last_reconciliation"] = {
        **result,
        "reason": args.reason,
        "reconciled_at": format_time(now),
    }
    state["claim"] = None
    return result


def list_rows(directory):
    # Writers replace an entire record atomically. Rows reflect individual
    # tasks at read time and do not claim a single instant across all tasks.
    rows = []
    for path in directory.glob("*.json"):
        record = read_state(path)["claim"]
        if record is not None:
            rows.append(public_row(record))
    return sorted(rows, key=lambda row: row["task"])


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--project", type=Path, required=True)
    cli.add_argument("--state-dir", type=Path, required=True)
    commands = cli.add_subparsers(dest="action", required=True)

    claim = commands.add_parser("claim", help="acquire an unclaimed task")
    claim.add_argument("task", type=text_value)
    claim.add_argument("--owner", required=True, type=text_value)
    claim.add_argument("--ttl", required=True, type=positive_seconds, help="lease duration in seconds")
    claim.add_argument("--next", required=True, type=text_value)

    renew = commands.add_parser("renew", help="extend an active claim using its identity")
    renew.add_argument("task", type=text_value)
    renew.add_argument("--claim-id", required=True, type=text_value)
    renew.add_argument("--ttl", required=True, type=positive_seconds, help="new duration from now, in seconds")
    renew.add_argument("--next", type=text_value)

    release = commands.add_parser("release", help="clear an active claim using its identity")
    release.add_argument("task", type=text_value)
    release.add_argument("--claim-id", required=True, type=text_value)

    stale = commands.add_parser("reconcile", help="explicitly clear an expired claim after checking its task")
    stale.add_argument("task", type=text_value)
    stale.add_argument("--owner", required=True, type=text_value)
    stale.add_argument("--expires", required=True, type=utc_time)
    stale.add_argument("--reason", required=True, type=text_value)

    listing = commands.add_parser("list", help="show current rows, including expired claims")
    listing.add_argument("--json", action="store_true", help="emit a JSON array")
    return cli


def main():
    args = parser().parse_args()
    try:
        project = load_project(args.project)
        root = project_state(args.state_dir, project)
        directory = state_directory(root / "claims")
        if args.action == "list":
            rows = list_rows(directory)
            if args.json:
                print(json.dumps(rows))
            else:
                for row in rows:
                    print("\t".join(row[name] for name in FIELDS))
            return 0
        with task_lock(directory, task_key(args.task)) as path:
            state = read_state(path)
            now = datetime.now(timezone.utc)
            if args.action == "claim":
                result = acquire(args, state, now)
            elif args.action == "reconcile":
                result = reconcile(args, state, now)
            else:
                result = change_active(args, state, now)
            write_state(path, state)
        print(json.dumps(result))
        return 0
    except (ClaimError, OSError, ValueError, TypeError, KeyError) as error:
        print(f"claims: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
