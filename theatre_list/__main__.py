"""Refresh a read-only engineering queue or render a local Markdown board."""

import argparse
import json
from pathlib import Path

from . import board, claims, github
from .project import atomic_write, load_project, project_state, read_json, state_directory


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--project", required=True, type=Path)
    cli.add_argument("--state-dir", required=True, type=Path)
    cli.add_argument("action", choices=("refresh", "render"))
    args = cli.parse_args()
    try:
        project = load_project(args.project)
        state = project_state(args.state_dir, project)
        snapshot = state / "open.json"
        if args.action == "refresh":
            fresh = github.refresh(project)
            board.index_pulls(fresh["pulls"])
            board.index_issues(fresh["issues"])
            atomic_write(snapshot, json.dumps(fresh, indent=2) + "\n")
            print(snapshot)
        else:
            claim_dir = state / "claims"
            active = claims.list_rows(state_directory(claim_dir)) if claim_dir.exists() else []
            output = board.render(project, read_json(snapshot), active)
            destination = state / "BOARD.md"
            atomic_write(destination, output)
            print(destination)
    except (OSError, ValueError, TypeError, KeyError, claims.ClaimError) as error:
        cli.exit(1, f"Theatre List: {error}\n")


if __name__ == "__main__":
    main()
