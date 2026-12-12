"""Render a board from local project evidence and a normalized snapshot."""

import datetime as dt
import html

from .project import SHA, indexed_records, resource_url

LANES = ("Verify review", "Triage", "Draft", "Held", "Dependencies")


def clean(value):
    escaped = html.escape(str(value))
    punctuation = {
        "|": "&#124;", "[": "&#91;", "]": "&#93;", "`": "&#96;",
        "*": "&#42;", "_": "&#95;", "~": "&#126;", "\\": "&#92;",
        "\r": " ", "\n": " ",
    }
    return escaped.translate(str.maketrans(punctuation))


def review(receipt, head, reviewed_label):
    if not receipt or receipt["head"] != head:
        return "Current review evidence needed"
    timeline = receipt.get("timeline", [])
    applied = max(
        (
            event["time"] for event in timeline
            if event["event"] == "labeled" and event.get("label") == reviewed_label
        ),
        default="",
    )
    moved = any(
        event["event"] == "head_ref_force_pushed" and event["time"] > applied
        for event in timeline
    )
    result = ["Force-pushed after label" if applied and moved else "Verify review"]
    if not receipt.get("reviews"):
        result.append("no GitHub reviews")
    result.append(receipt.get("mergeable_state") or "merge status unknown")
    for name, state, status, checked_head in receipt.get("check_results", []):
        if checked_head != head:
            continue
        if state != "completed":
            result.append(f"{name} {state}")
        elif status not in ("success", "skipped", "neutral"):
            result.append(f"{name} {status or 'unknown'}")
    result.append("checked " + receipt.get("observed_utc", "time unknown"))
    return ", ".join(result)


def classify(draft, flags, labels):
    if labels["hold"] in flags:
        return "Held"
    if draft:
        return "Draft"
    if labels["reviewed"] in flags:
        return "Verify review"
    if labels["dependencies"] in flags:
        return "Dependencies"
    return "Triage"


def index_pulls(repos):
    pulls = {}
    for repo, rows in repos.items():
        for row in rows or []:
            number, _, _, _, head, _, url = row
            key = (repo, number)
            if (
                type(number) is not int
                or number <= 0
                or key in pulls
                or not SHA.fullmatch(head)
                or url != resource_url(repo, "pull", number)
            ):
                raise ValueError("Unexpected pull request identity")
            pulls[key] = row
    return pulls


def index_issues(repos):
    issues = {}
    for repo, rows in repos.items():
        for number, title, updated, url in rows or []:
            if type(number) is not int or number <= 0 or url != resource_url(repo, "issues", number):
                raise ValueError("Unexpected issue identity")
            key = (repo, number)
            version = (dt.datetime.fromisoformat(updated), title)
            # Results can overlap if items move between pages while GitHub
            # enumerates them. Keep the newest observation for each issue.
            if key not in issues or version > issues[key][0]:
                issues[key] = (version, [number, title, updated, url])
    return {key: row for key, (_, row) in issues.items()}


def table(out, headings, rows):
    out.extend([
        "",
        "| " + " | ".join(headings) + " |",
        "|" + "---|" * len(headings),
    ])
    out.extend("| " + " | ".join(row) + " |" for row in rows)
    out.append("")


def linked_title(repo, number, title, url):
    return f"[{clean(repo)}#{number}]({url}) {clean(title)}"


def pull_groups(pulls, baseline, reviews, labels):
    groups = {lane: [] for lane in LANES}
    changed = outside = 0
    for key, row in sorted(pulls.items(), key=lambda item: item[1][5]):
        number, title, draft, flags, head, updated, url = row
        prior = baseline.get(key)
        if prior is None:
            outside += 1
            note = "Outside baseline"
        elif prior["head"] != head:
            changed += 1
            note = "Recheck changed commit"
        else:
            note = prior.get("next", "")
        if labels["reviewed"] in flags:
            note = ". ".join(filter(None, (review(reviews.get(key), head, labels["reviewed"]), note)))
        lane = classify(draft, flags, labels)
        groups[lane].append([
            linked_title(key[0], number, title, url), clean(updated[:10]),
            clean(", ".join((["draft"] if draft else []) + flags)),
            head[:10], clean(note),
        ])
    return groups, changed, outside


def append_context(out, project, claims, now):
    out.extend(["", "## Coordination", ""])
    waiting = project.get("owner_waiting")
    if waiting is not None:
        out.append(f"Owner decisions awaiting response · {clean(waiting['count'])} as of {clean(waiting['observed'])}.")
    if claims:
        table(out, ["Task", "Owner", "Expiry UTC", "Next"], [
            [
                clean(claim["task"]), clean(claim["owner"]), clean(claim["expires"])
                + (" · reconcile" if dt.datetime.fromisoformat(claim["expires"]) <= now else ""),
                clean(claim["next"]),
            ]
            for claim in claims
        ])
    else:
        out.append("No local claims. Check existing project assignments before claiming work.")
    for key, heading, columns in (
        ("checkpoints", "Manual checkpoints", ("Task", "Owner", "Status", "Next action and evidence")),
        ("releases", "Release observations", ("Target", "Version", "Observed", "Status", "Evidence")),
        ("capabilities", "Capabilities", ("Component", "Source pin", "Description")),
    ):
        rows = project.get(key, [])
        if rows:
            out.extend(["", "### " + heading])
            table(out, columns, [[clean(cell) for cell in row] for row in rows])


def count_text(count, noun):
    return f"{count} {noun}" + ("" if count == 1 else "s")


def render(project, snapshot, claims=(), now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    missing = {}
    for resource in ("pulls", "issues"):
        collection = snapshot[resource]
        if set(collection) != set(project["repositories"]):
            raise ValueError("Snapshot repositories differ from the project. Refresh before rendering")
        missing[resource] = [repo for repo, entries in collection.items() if entries is None]

    pulls = index_pulls(snapshot["pulls"])
    issues = index_issues(snapshot["issues"])
    baseline = indexed_records(project.get("baseline", []))
    reviews = indexed_records(project.get("reviews", []))
    labels = project["labels"]
    groups, changed, outside = pull_groups(pulls, baseline, reviews, labels)
    n_repos = len(project["repositories"])
    drafts = sum(bool(row[2]) for row in pulls.values())
    held_drafts = sum(bool(row[2]) and labels["hold"] in row[3] for row in pulls.values())
    draft_count = count_text(drafts, "draft")
    out = [
        "# " + clean(project.get("title", "Theatre List")),
        "",
        f"Built {now.isoformat(timespec='seconds')}. GitHub reads {clean(snapshot['started'])} to {clean(snapshot['observed'])}.",
        "",
        f"{count_text(len(pulls), 'open PR')} · {n_repos - len(missing['pulls'])}/{n_repos} repositories read.",
        f"{count_text(len(issues), 'open issue')} · {n_repos - len(missing['issues'])}/{n_repos} repositories read.",
        "Each PR appears once. Flags overlap. "
        f"{draft_count} in total, {held_drafts} held.",
        "",
        " · ".join(f"[{lane} ({len(rows)})](#{lane.lower().replace(' ', '-')})" for lane, rows in groups.items()),
    ]
    if baseline:
        out.extend(["", f"{changed} changed heads · {outside} outside the project baseline."])
    for key, title in (("pulls", "PR reads unavailable"), ("issues", "Issue reads unavailable")):
        if missing[key]:
            out.extend(["", f"**{title}** · " + clean(", ".join(missing[key]))])

    absent = [
        (repo, number)
        for (repo, number), row in baseline.items()
        if row["state"] == "open" and snapshot["pulls"].get(repo) is not None
        and (repo, number) not in pulls
    ]
    if absent:
        out.extend(["", "Earlier open PRs absent from the current list"])
        for repo, number in absent:
            closed = snapshot.get("closed", {}).get(f"{repo}#{number}")
            status = "verify disposition"
            if closed:
                status = "merged" if closed["merged"] else "closed without merge"
                status += " · last PR head " + closed["last_head"][:10]
            out.append(f"- [{clean(repo)}#{number}]({resource_url(repo, 'pull', number)}) {clean(status)}")

    append_context(out, project, claims, now)
    out.extend([
        "", "## Pull requests", "",
        "Oldest update first within each lane. Recheck head, base, review and checks before acting.",
    ])
    for lane, rows in groups.items():
        out.append("### " + lane)
        table(out, ["Pull request", "Updated", "Flags", "Head", "Evidence or next action"], rows)
    out.extend(["## Open issues", ""])
    table(out, ["Issue", "Updated"], [
        [linked_title(repo, number, title, url), clean(updated[:10])]
        for (repo, _), (number, title, updated, url) in sorted(
            issues.items(), key=lambda item: (item[1][2], item[0])
        )
    ])
    return "\n".join(out) + "\n"
