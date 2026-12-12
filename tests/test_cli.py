from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "example"
PROJECT = SAMPLE / "project.json"


class TheatreListCLI(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state"
        self.env = {
            **os.environ,
            "PATH": str(SAMPLE / "bin") + os.pathsep + os.environ["PATH"],
            "THEATRE_LIST_FIXTURE": "",
        }

    def cli(self, action, scenario="", project=PROJECT):
        return subprocess.run(
            [
                sys.executable, "-B", "-m", "theatre_list",
                "--project", str(project), "--state-dir", str(self.state), action,
            ],
            cwd=ROOT,
            env={**self.env, "THEATRE_LIST_FIXTURE": scenario},
            capture_output=True,
            text=True,
            timeout=15,
        )

    def claim(self, project=PROJECT, action=None):
        if action is None:
            action = ["claim", "example-studio/queue#1", "--owner", "Fixture coordinator",
                      "--ttl", "900", "--next", "Read the current checks"]
        return subprocess.run(
            [
                sys.executable, "-B", "-m", "theatre_list.claims", "--project",
                str(project), "--state-dir", str(self.state), *action,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        )

    def run_with(self, rows):
        self.project = Path(self.temp.name) / "checkpoints.json"
        project = json.loads(PROJECT.read_text())
        project["checkpoints"] = rows
        self.project.write_text(json.dumps(project))
        return self.cli("render", project=self.project)

    def test_next_action_survives_markdown_table(self):
        self.assertEqual(self.cli("refresh").returncode, 0)
        result = self.run_with([["Booking", "Storage", "Reviewed", "Prove a single winner | restore\nagain"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (self.state / "BOARD.md").read_text()
        self.assertIn("| Task | Owner | Status | Next action and evidence |", text)
        self.assertIn("| Booking | Storage | Reviewed | Prove a single winner &#124; restore again |", text)

    def test_bad_row_preserves_last_board(self):
        self.assertEqual(self.cli("refresh").returncode, 0)
        self.assertEqual(self.cli("render").returncode, 0)
        board = self.state / "BOARD.md"
        previous = board.read_bytes()
        for bad in (None, "text", ["abcd"], [["Task", "Owner", "Status"]],
                    [["Task", "Owner", "Status", 0]], [["Task", "Owner", "Status", " "]]):
            with self.subTest(bad=bad):
                result = self.run_with(bad)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("checkpoints", result.stderr)
                self.assertEqual(board.read_bytes(), previous)

    def test_actual_refresh_and_render_deduplicate_issues_per_repository(self):
        fresh = self.cli("refresh")
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        claim = self.claim()
        self.assertEqual(claim.returncode, 0, claim.stderr)
        claim_id = json.loads(claim.stdout)["claim_id"]
        rendered = self.cli("render")
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        markdown = (self.state / "BOARD.md").read_text()
        self.assertIn("3 open PRs · 2/2 repositories read.", markdown)
        self.assertIn("2 open issues · 2/2 repositories read.", markdown)
        self.assertIn("1 draft in total, 1 held.", markdown)
        self.assertEqual(markdown.count("https://github.com/example-studio/queue/issues/9"), 1)
        self.assertEqual(markdown.count("https://github.com/example-studio/tools/issues/9"), 1)
        self.assertIn("Improve search", markdown)
        self.assertNotIn("Stale title", markdown)
        self.assertIn("merged · last PR head cccccccccc", markdown)
        self.assertIn("Force-pushed after label", markdown)
        self.assertIn("Current tests timed&#95;out", markdown)
        self.assertNotIn("Old tests", markdown)
        self.assertIn("Fixture coordinator", markdown)
        self.assertNotIn(claim_id, markdown)

    def test_issue_only_failure_is_visible(self):
        fresh = self.cli("refresh", "issue_read_fails")
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        rendered = self.cli("render")
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        markdown = (self.state / "BOARD.md").read_text()
        self.assertIn("3 open PRs · 2/2 repositories read.", markdown)
        self.assertIn("1 open issue · 1/2 repositories read.", markdown)
        self.assertIn("**Issue reads unavailable** · example-studio/tools", markdown)

    def test_failed_refresh_keeps_prior_snapshot(self):
        fresh = self.cli("refresh")
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        previous = (self.state / "open.json").read_bytes()
        failed = self.cli("refresh", "all_pull_reads_fail")
        self.assertEqual(failed.returncode, 1)
        self.assertIn("Prior snapshot retained", failed.stderr)
        self.assertEqual(previous, (self.state / "open.json").read_bytes())

    def test_render_rejects_snapshot_for_different_repository_set(self):
        fresh = self.cli("refresh")
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        rendered = self.cli("render")
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        previous = (self.state / "BOARD.md").read_bytes()
        other_project = Path(self.temp.name) / "other.json"
        project = json.loads(PROJECT.read_text())
        project["repositories"] = ["example-studio/other"]
        project["baseline"] = []
        project["reviews"] = []
        other_project.write_text(json.dumps(project))
        failed = self.cli("render", project=other_project)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("Snapshot repositories differ", failed.stderr)
        self.assertEqual(previous, (self.state / "BOARD.md").read_bytes())


    def test_different_project_cannot_reuse_state_even_with_same_repositories(self):
        claimed = self.claim()
        self.assertEqual(claimed.returncode, 0, claimed.stderr)
        claim_id = json.loads(claimed.stdout)["claim_id"]
        self.assertEqual(self.cli("refresh").returncode, 0)
        self.assertEqual(self.cli("render").returncode, 0)
        before = {
            path.relative_to(self.state): path.read_bytes()
            for path in self.state.rglob("*") if path.is_file()
        }
        project = json.loads(PROJECT.read_text())
        project["project_id"] = "0091c8ec-8cda-4990-a044-545626832ca4"
        other_project = Path(self.temp.name) / "other.json"
        other_project.write_text(json.dumps(project))

        actions = [
            self.cli("refresh", project=other_project),
            self.cli("render", project=other_project),
            self.claim(project=other_project, action=["list", "--json"]),
            self.claim(project=other_project, action=[
                "release", "example-studio/queue#1", "--claim-id", claim_id,
            ]),
        ]
        for refused in actions:
            self.assertEqual(refused.returncode, 1)
            self.assertIn("State directory is bound to a different project", refused.stderr)
            self.assertEqual(refused.stdout, "")
        self.assertEqual(before, {
            path.relative_to(self.state): path.read_bytes()
            for path in self.state.rglob("*") if path.is_file()
        })

    def test_unbound_existing_state_is_not_adopted(self):
        self.state.mkdir(mode=0o700)
        old = self.state / "open.json"
        old.write_text("Previous contents")
        refused = self.cli("refresh")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("Unbound state directory is non-empty", refused.stderr)
        self.assertEqual(old.read_text(), "Previous contents")

    def test_malformed_baseline_or_review_is_rejected_before_creation_or_overwrite(self):
        altered = Path(self.temp.name) / "altered.json"
        self.assertEqual(self.cli("refresh").returncode, 0)
        self.assertEqual(self.cli("render").returncode, 0)
        baseline = (self.state / "open.json").read_bytes()
        board = (self.state / "BOARD.md").read_bytes()
        fresh_state = self.state.with_name("fresh")
        for field in ("baseline", "reviews"):
            for identity, value, message in (
                ("number", "3/extra", "number must be a positive integer"),
                ("number", True, "number must be a positive integer"),
                ("repository", "example-studio/unselected", "must be a selected repository"),
                ("head", "short", "head must be a full lowercase SHA"),
                (None, None, f"{field} contains duplicate PR"),
            ):
                with self.subTest(field=field, identity=identity, value=value):
                    project = json.loads(PROJECT.read_text())
                    if identity is None:
                        project[field].append(project[field][0])
                    else:
                        project[field][0][identity] = value
                    altered.write_text(json.dumps(project))
                    refresh = self.cli("refresh", project=altered)
                    render = self.cli("render", project=altered)
                    for refused in (refresh, render):
                        self.assertEqual(refused.returncode, 1)
                        self.assertIn(message, refused.stderr)
                        self.assertEqual(refused.stdout, "")
                    self.assertEqual(baseline, (self.state / "open.json").read_bytes())
                    self.assertEqual(board, (self.state / "BOARD.md").read_bytes())

        state = self.state
        self.state = fresh_state
        try:
            refused = self.cli("refresh", project=altered)
            self.assertEqual(refused.returncode, 1)
            self.assertFalse(fresh_state.exists())
        finally:
            self.state = state

    def test_optional_review_data_is_validated_and_timeline_order_is_chronological(self):
        project = json.loads(PROJECT.read_text())
        review = project["reviews"][0]
        review["timeline"][0]["time"] = "2030-01-02T09:00:00+01:00"
        review["timeline"][1]["time"] = "2030-01-02T08:00:00.100Z"
        altered = Path(self.temp.name) / "altered.json"
        altered.write_text(json.dumps(project))
        self.assertEqual(self.cli("refresh", project=altered).returncode, 0)
        rendered = self.cli("render", project=altered)
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        self.assertIn("Force-pushed after label", (self.state / "BOARD.md").read_text())

        review["check_results"][0] = ["Missing head", "completed", "failure"]
        altered.write_text(json.dumps(project))
        refused = self.cli("render", project=altered)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("check_results entries", refused.stderr)

    def test_two_projects_racing_to_bind_a_fresh_state_have_one_owner(self):
        project = json.loads(PROJECT.read_text())
        project["project_id"] = "0091c8ec-8cda-4990-a044-545626832ca4"
        other = Path(self.temp.name) / "other.json"
        other.write_text(json.dumps(project))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda path: self.claim(project=path, action=["list", "--json"]),
                (PROJECT, other),
            ))
        self.assertEqual(sorted(result.returncode for result in results), [0, 1])
        self.assertIn("State directory is bound to a different project",
                      next(result.stderr for result in results if result.returncode))
        winner = PROJECT if results[0].returncode == 0 else other
        saved = json.loads((self.state / "project.json").read_text())
        self.assertEqual(saved["project_id"], json.loads(winner.read_text())["project_id"])
