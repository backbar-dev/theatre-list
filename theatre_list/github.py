"""Read pull requests and issues through the read-only GitHub CLI."""

import concurrent.futures
import datetime as dt
import json
import subprocess

from .project import SHA

SELECTORS = {
    "pulls": ".[]|[.number,.title,.draft,[.labels[].name],.head.sha,.updated_at,.html_url]",
    "issues": ".[]|select(.pull_request==null)|[.number,.title,.updated_at,.html_url]",
}


def fetch(path, selector, timeout, paginate=False):
    args = ["gh", "api", "--method", "GET"]
    if paginate:
        args.append("--paginate")
    args.extend([path, "--jq", selector])
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    if result.returncode:
        return None
    try:
        return [json.loads(line) for line in result.stdout.splitlines()]
    except ValueError:
        return None


def read_lists(repos, resource, pool):
    def read(repo):
        return fetch(
            f"repos/{repo}/{resource}?state=open&per_page=100",
            SELECTORS[resource],
            timeout=60,
            paginate=True,
        )

    return dict(zip(repos, pool.map(read, repos), strict=True))


def closed_dispositions(baseline, pulls):
    closed = {}
    for row in baseline:
        repo, number = row["repository"], row["number"]
        records = pulls.get(repo)
        if row["state"] != "open" or records is None or any(
            record[0] == number for record in records
        ):
            continue
        details = fetch(
            f"repos/{repo}/pulls/{number}",
            "[.state,.merged,.head.sha]",
            timeout=30,
        )
        if not details or len(details) != 1:
            continue
        state, merged, head = details[0]
        if state == "closed" and type(merged) is bool and isinstance(head, str) and SHA.fullmatch(head):
            closed[f"{repo}#{number}"] = {
                "merged": merged,
                "last_head": head,
            }
    return closed


def refresh(project):
    repos = project["repositories"]
    started = dt.datetime.now(dt.timezone.utc)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        pulls = read_lists(repos, "pulls", pool)
        if all(rows is None for rows in pulls.values()):
            raise ValueError("No pull request repository could be read. Prior snapshot retained")
        issues = read_lists(repos, "issues", pool)
    closed = closed_dispositions(project.get("baseline", []), pulls)
    return {
        "started": started.isoformat(timespec="seconds"),
        "observed": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "pulls": pulls,
        "issues": issues,
        "closed": closed,
    }
