import concurrent.futures
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from time import monotonic, sleep
import unittest


ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "example/project.json"


class ClaimsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="claims-fixture-")
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "state"

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "-m", "theatre_list.claims", "--project", str(PROJECT),
             "--state-dir", str(self.state), *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def success(self, *args):
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def refuse(self, message, *args):
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 1)
        self.assertIn(message, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_parallel_claimants_have_exactly_one_winner(self):
        contenders = 16
        gate = threading.Barrier(contenders)

        def race(number):
            gate.wait(timeout=5)
            return self.run_cli("claim", "Tools #42", "--owner", f"coordinator-{number}",
                                "--ttl", "120", "--next", "check the required contexts")

        with concurrent.futures.ThreadPoolExecutor(max_workers=contenders) as pool:
            responses = list(pool.map(race, range(contenders)))
        winners = [json.loads(item.stdout) for item in responses if item.returncode == 0]
        self.assertEqual(len(winners), 1)
        self.assertEqual(sum(item.returncode == 1 for item in responses), contenders - 1)
        self.assertTrue(all("is claimed by" in item.stderr for item in responses if item.returncode == 1))
        self.assertEqual(self.success("list", "--json"), [{
            key: winners[0][key] for key in ("task", "owner", "expires", "next")
        }])

    def test_expired_claim_requires_matching_explicit_reconciliation(self):
        live = self.success("claim", "Queue #12", "--owner", "first", "--ttl", "120", "--next", "read logs")
        self.refuse("still active", "reconcile", live["task"], "--owner", live["owner"], "--expires",
                    live["expires"], "--reason", "Attempt while live")
        self.success("release", live["task"], "--claim-id", live["claim_id"])
        initial = self.success("claim", "Queue #12", "--owner", "first", "--ttl", "1", "--next", "read logs")
        stale = ("reconcile", initial["task"], "--owner", initial["owner"], "--expires", initial["expires"],
                 "--reason", "Verified the original checkout is idle")
        deadline = monotonic() + 5
        expires = datetime.fromisoformat(initial["expires"].replace("Z", "+00:00"))
        while datetime.now(timezone.utc) < expires:
            self.assertLess(monotonic(), deadline)
            sleep(.05)
        self.refuse("Reconcile it explicitly", "claim", initial["task"], "--owner", "second",
                    "--ttl", "120", "--next", "read the original handoff")
        self.refuse("Reconcile it explicitly", "renew", initial["task"], "--claim-id", initial["claim_id"], "--ttl", "120")
        self.refuse("Reconcile it explicitly", "release", initial["task"], "--claim-id", initial["claim_id"])
        self.refuse("changed", "reconcile", initial["task"], "--owner", "wrong",
                    "--expires", initial["expires"], "--reason", "Wrong owner in fixture")
        self.refuse("changed", "reconcile", initial["task"], "--owner", initial["owner"],
                    "--expires", "2000-01-01T00:00:00Z", "--reason", "Stale observation")
        shown = self.success("list", "--json")
        self.assertEqual(shown[0]["expires"], initial["expires"])
        self.assertNotIn("claim_id", shown[0])
        self.success(*stale)
        self.assertEqual(self.success("list", "--json"), [])
        replacement = self.success("claim", initial["task"], "--owner", "second", "--ttl", "120",
                                   "--next", "read the original handoff")
        self.assertNotEqual(replacement["claim_id"], initial["claim_id"])
        saved = json.loads(next((self.state / "claims").glob("*.json")).read_text())
        self.assertEqual(saved["last_reconciliation"]["reason"], "Verified the original checkout is idle")
        self.refuse("different claim identity", "release", initial["task"], "--claim-id", initial["claim_id"])

    def test_other_tasks_can_proceed_during_a_claim_lock(self):
        self.assertEqual(self.success("list", "--json"), [])
        key = sha256(b"held task").hexdigest()
        with (self.state / "claims" / f"{key}.lock").open("wb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = self.success("claim", "separate task", "--owner", "reviewer", "--ttl", "30",
                                  "--next", "read the review")
        self.assertEqual(result["task"], "separate task")

    def test_renewal_release_and_json_contract(self):
        alpha = self.success("claim", "app/42", "--owner", "alpha", "--ttl", "30", "--next", "review")
        beta = self.success("claim", "app/43", "--owner", "beta", "--ttl", "30", "--next", "test")
        self.assertNotEqual(alpha["claim_id"], beta["claim_id"])
        for action in ("renew", "release"):
            args = [action, alpha["task"], "--claim-id", beta["claim_id"]]
            if action == "renew":
                args.extend(("--ttl", "30"))
            self.refuse("different claim identity", *args)
        renewed = self.success("renew", alpha["task"], "--claim-id", alpha["claim_id"], "--ttl", "120",
                               "--next", "review the updated patch")
        self.assertEqual(renewed["claim_id"], alpha["claim_id"])
        self.assertGreater(renewed["expires"], alpha["expires"])
        rows = self.success("list", "--json")
        self.assertEqual([row["task"] for row in rows], ["app/42", "app/43"])
        self.assertEqual(set(rows[0]), {"task", "owner", "expires", "next"})
        self.assertEqual(rows[0]["next"], "review the updated patch")
        self.assertTrue(rows[0]["expires"].endswith("Z"))
        self.success("release", alpha["task"], "--claim-id", alpha["claim_id"])
        new = self.success("claim", alpha["task"], "--owner", "gamma", "--ttl", "30", "--next", "verify")
        self.assertNotEqual(new["claim_id"], alpha["claim_id"])
        self.refuse("different claim identity", "release", alpha["task"], "--claim-id", alpha["claim_id"])
        self.success("release", new["task"], "--claim-id", new["claim_id"])
        self.success("release", beta["task"], "--claim-id", beta["claim_id"])
        self.assertEqual(self.success("list", "--json"), [])


if __name__ == "__main__":
    unittest.main()
