# Theatre List

Theatre List is a provisional local engineering board. It gathers GitHub PR and issue metadata for selected repositories and renders it next to project evidence and local task claims. It runs with Python 3.11 or later on macOS and Linux. A real refresh also needs an authenticated `gh` CLI.

Read the [Backbar engineering handbook](https://github.com/backbar-dev/engineering) for the shared workflow. With [Induction](https://github.com/backbar-dev/cli) installed, run `backbar guide engineering`.

## Run the synthetic example

From this directory, use the offline GitHub fixture for refresh and the normal renderer for the board.

```sh
theatre_state="$(mktemp -d)"
PATH="$PWD/example/bin:$PATH" python3 -B -m theatre_list \
  --project example/project.json --state-dir "$theatre_state" refresh
python3 -B -m theatre_list \
  --project example/project.json --state-dir "$theatre_state" render
cat "$theatre_state/BOARD.md"
python3 -B -m unittest discover -v
```

The example should show three open PRs and two distinct open issues. The first repository returns the same issue three times, including an older title. Its current observation appears once. The second repository has a different issue with the same number and retains its own row. The example also includes overlapping PR flags, exact-head review evidence, and a merged PR that has left the open list.

For real use, supply your own project JSON and a fresh state directory outside the source tree. Use your ordinary `PATH` for refresh. Keep the project input, snapshot, board, and claims private when they contain private project metadata. The owner-only state directory binds to the project UUID on first use. Refresh, render, and claims reject an existing directory bound to another UUID, even when the repository sets match. Render works offline from the last successful snapshot. Check the two coverage counts and read times before relying on the view.

## Project inputs

Start from `example/project.json`. Set a unique `project_id` for each project and keep it stable as the project changes. Generate it with `python3 -c 'import uuid; print(uuid.uuid4())'`. Set `repositories` to unique GitHub `owner/name` values using the spelling of their canonical GitHub URLs. The remaining fields are optional.

| Field | Shape |
|---|---|
| `title` | Board title. Defaults to Theatre List. |
| `labels` | Mapping from `hold`, `reviewed`, and `dependencies` to the project's actual labels. Omitted labels keep their matching names. |
| `baseline` | Prior PR records with `repository`, `number`, `state` (open or closed), full `head`, and optional text `next`. Use this to track changed heads and investigate previously open PRs absent from the current list. |
| `reviews` | Archived receipts with `repository`, `number`, and full `head`. The fixture shows timeline, review presence, mergeability, checks, and observation time. Use ISO timestamps with an explicit UTC offset or `Z`. |
| `owner_waiting` | `count` and `observed` from the project's current decision record. |
| `checkpoints` | Four non-empty text fields per row. Give the task, owner, recorded status and next action with any evidence reference. For completed work record the closing evidence. The renderer escapes Markdown in these fields. |
| `releases` | Rows with target, version, observed time, status, and evidence reference. |
| `capabilities` | Rows with component, source pin, and description. |

The project maintains these observations and any acceptance decisions. Baseline and review identities must refer to selected repositories and use positive integer PR numbers and full lowercase GitHub SHAs. Each PR appears at most once in each list. Render displays the supplied context and flags an archived review when its head differs from the current PR head. Lane counts are exclusive. Draft status and label flags can overlap.

## Local claims

Use the same project UUID, state directory, and task key in each local session. An existing issue or PR is a good task key when both coordinators use the same string.

```sh
python3 -B -m theatre_list.claims --project example/project.json --state-dir "$theatre_state" \
  claim 'example-studio/queue#1' --owner coordinator-a --ttl 1800 \
  --next 'Read the checks for the current head'
python3 -B -m theatre_list.claims --project example/project.json --state-dir "$theatre_state" list --json
```

The claim command returns an opaque claim identity. Store it privately for renew and release. The list and rendered board omit it. An expired lease remains visible until a coordinator checks the prior work and runs `reconcile` with the listed owner, expiry, and a reason. Run `python3 -m theatre_list.claims --help` for all options.

## Scope and limits

The prototype reuses the local board's lane order, issue and PR coverage, exact-head review checks, absent-PR lookup, and per-task claims. Project-specific workflow rules, paths, repository names, and release-proof interpretation live in the caller's records. The supplied data is synthetic.

Refresh makes explicit GitHub GET requests through `gh`. It saves available coverage and retains the prior snapshot when every PR listing fails. If paginated issue responses overlap, the newest returned observation for each repository and issue number wins. Reads may span multiple instants. Earlier open PRs with an unavailable individual lookup still need disposition. The board and snapshot are independently replaced atomically. A refresh may be followed by an offline render at any time.

This is a local CLI pilot. A claim coordinates local sessions sharing one filesystem and grants no authority to merge or deploy. Project-specific acceptance, release verification, distributed coordination, scheduling, and installation are outside the current prototype. The synthetic test exercises the real entry points with a fake `gh`. Real GitHub behavior and project integration remain unverified in this prototype.
