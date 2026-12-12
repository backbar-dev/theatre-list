"""Project inputs and private local file persistence."""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from uuid import UUID

REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")

LABELS = {"hold": "hold", "reviewed": "reviewed", "dependencies": "dependencies"}


def read_json(path):
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def utc_timestamp(value, field):
    try:
        time = datetime.fromisoformat(value)
        if time.tzinfo is not None:
            return time.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, TypeError, OverflowError):
        pass
    raise ValueError(f"{field} must be an ISO timestamp with an explicit offset")


def validate_review(row, field):
    for name in ("timeline", "reviews", "check_results"):
        if not isinstance(row.get(name, []), list):
            raise ValueError(f"{field}.{name} must be a list")
    for event in row.get("timeline", []):
        if not isinstance(event, dict) or not isinstance(event.get("event"), str):
            raise ValueError(f"{field}.timeline entries must provide an event name")
        if event["event"] == "labeled" and not isinstance(event.get("label"), str):
            raise ValueError(f"{field}.timeline labeled events must provide a label")
        event["time"] = utc_timestamp(event.get("time"), f"{field}.timeline time")
    for check in row.get("check_results", []):
        if (
            not isinstance(check, list) or len(check) != 4
            or not all(isinstance(value, str) and value for value in check[:2])
            or (check[2] is not None and not isinstance(check[2], str))
            or not isinstance(check[3], str) or not SHA.fullmatch(check[3])
        ):
            raise ValueError(f"{field}.check_results entries must give name, state, conclusion and full head SHA")
    if row.get("mergeable_state") is not None and not isinstance(row["mergeable_state"], str):
        raise ValueError(f"{field}.mergeable_state must be text or null")
    if "observed_utc" in row:
        utc_timestamp(row["observed_utc"], f"{field}.observed_utc")


def validate_pr_records(project, name):
    rows = project.get(name, [])
    if not isinstance(rows, list):
        raise ValueError(f"{name} must be a list")
    identities = set()
    for index, row in enumerate(rows, start=1):
        field = f"{name} row {index}"
        if not isinstance(row, dict):
            raise ValueError(f"{field} must be an object")
        repo, number, head = row.get("repository"), row.get("number"), row.get("head")
        if repo not in project["repositories"]:
            raise ValueError(f"{field}.repository must be a selected repository")
        if type(number) is not int or number <= 0:
            raise ValueError(f"{field}.number must be a positive integer")
        if not isinstance(head, str) or not SHA.fullmatch(head):
            raise ValueError(f"{field}.head must be a full lowercase SHA")
        key = (repo, number)
        if key in identities:
            raise ValueError(f"{name} contains duplicate PR {repo}#{number}")
        identities.add(key)
        if name == "reviews":
            validate_review(row, field)
        else:
            if row.get("state") not in ("open", "closed"):
                raise ValueError(f"{field}.state must be open or closed")
            if not isinstance(row.get("next", ""), str):
                raise ValueError(f"{field}.next must be text")


def load_project(path):
    project = read_json(path)
    if not isinstance(project, dict) or not isinstance(project.get("project_id"), str):
        raise ValueError("project_id must be a UUID")
    project["project_id"] = str(UUID(project["project_id"]))
    repos = project["repositories"]
    if (
        not isinstance(repos, list)
        or not repos
        or not all(isinstance(repo, str) and REPO.fullmatch(repo) for repo in repos)
        or len(repos) != len({repo.lower() for repo in repos})
    ):
        raise ValueError("repositories must be a non-empty list of unique owner/name values")
    labels = project.get("labels", {})
    if not isinstance(labels, dict) or not labels.keys() <= LABELS.keys() or any(
        not isinstance(label, str) or not label.strip() for label in labels.values()
    ):
        raise ValueError("labels must map hold, reviewed or dependencies to non-empty names")
    project["labels"] = {**LABELS, **labels}
    checkpoints = project.get("checkpoints", [])
    if not isinstance(checkpoints, list):
        raise ValueError("checkpoints must be a list")
    for number, row in enumerate(checkpoints, 1):
        if not isinstance(row, list) or len(row) != 4 or not all(
            isinstance(cell, str) and cell.strip() for cell in row
        ):
            raise ValueError(
                f"checkpoints row {number} needs task, owner, status and next action as text"
            )
    validate_pr_records(project, "baseline")
    validate_pr_records(project, "reviews")
    return project


def atomic_write(path, content):
    staged = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".write-", delete=False
        ) as handle:
            staged = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def resource_url(repo, resource, number):
    return f"https://github.com/{repo}/{resource}/{number}"


def indexed_records(rows):
    return {(row["repository"], row["number"]): row for row in rows}


def state_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError(f"{path} must be a private directory owned by the current user")
    return path


@contextmanager
def file_lock(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{path} is not a regular lock file")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def project_state(path, project):
    root = state_directory(path)
    binding = root / "project.json"
    lock = root / ".project.lock"
    expected = {"project_id": project["project_id"]}
    with file_lock(lock):
        if binding.is_symlink():
            raise ValueError("Invalid project state binding")
        if binding.exists():
            if not stat.S_ISREG(binding.lstat().st_mode) or read_json(binding) != expected:
                raise ValueError("State directory is bound to a different project")
        else:
            if any(entry != lock for entry in root.iterdir()):
                raise ValueError("Unbound state directory is non-empty. Use a fresh directory")
            atomic_write(binding, json.dumps(expected) + "\n")
    return root
