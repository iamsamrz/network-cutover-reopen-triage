import contextlib
import hashlib
import io
import json
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

import triage

START = "2026-12-20T04:10:00Z"
AT = "2026-12-20T04:15:00Z"
HASH = "a" * 64


class TriageTests(unittest.TestCase):
    def setUp(self):
        self.report = {
            "watch_started_at": START, "watch_due_at": AT, "latest_evaluated_at": AT,
            "approval_verdict_sha256": "b" * 64, "approved_baseline_sha256": "c" * 64,
            "maximum_gap_seconds": 180, "snapshots": [{"evaluated_at": AT, "manifest_sha256": HASH}],
            "findings": [], "status": "watch_complete",
        }
        self.pack = {**self.report, "evaluated_at": AT, "active_baseline_sha256": "c" * 64,
                     "report_changes": [], "checks": [
                         {"check": "Site A routing neighbor", "reason": "Matches expectation", "status": "pass",
                          "expected": "established", "observed": "established", "observed_at": AT, "age_seconds": 0},
                     ]}
        self.owners = {"checks": {"Site A routing neighbor": "Routing team"},
                       "baseline_drift": "Change owner", "evidence_gap": "Monitoring team"}

    def draft(self):
        return triage.triage(self.report, [(HASH, self.pack)], self.owners)

    def test_healthy_watch_produces_no_actions(self):
        result = self.draft()
        self.assertEqual(result["decision"], "no_action_needed")
        self.assertEqual(result["actions"], [])
        self.assertIn("No follow-up actions", triage.markdown(result))

    def test_routing_check_drafts_observed_values_for_owner(self):
        self.pack["checks"][0].update(status="fail", observed="idle", reason="Differs from expectation")
        self.report.update(status="reopen_required", findings=[{"at": AT, "kind": "failed_check", "check": "Site A routing neighbor"}])
        result = self.draft()
        item, = result["actions"]
        self.assertEqual((result["decision"], item["owner"], item["expected"], item["observed"]),
                         ("reopen", "Routing team", "established", "idle"))
        self.assertIn("Observed: idle", triage.markdown(result))
        self.owners["checks"].clear()
        with self.assertRaisesRegex(ValueError, "missing owner mapping"):
            self.draft()

    def test_gap_routes_to_monitoring(self):
        self.report.update(status="follow_up_required", findings=[{"at": AT, "kind": "gap"}])
        item, = self.draft()["actions"]
        self.assertEqual((item["owner"], item["gap_seconds"]), ("Monitoring team", 300))

    def test_mismatched_pack_or_finding_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "digest, timestamp, or order"):
            triage.triage(self.report, [("d" * 64, self.pack)], self.owners)
        self.report.update(status="reopen_required", findings=[{"at": AT, "kind": "failed_check", "check": "Site A routing neighbor"}])
        with self.assertRaisesRegex(ValueError, "disagrees with verified check"):
            self.draft()

    def test_inconsistent_watch_status_and_missing_pack_are_rejected(self):
        self.report["status"] = "reopen_required"
        with self.assertRaisesRegex(ValueError, "status disagrees"):
            self.draft()
        with self.assertRaisesRegex(ValueError, "exactly the ordered evidence packs"):
            triage.triage(self.report, [], self.owners)

    def test_cli_verifies_packs_and_writes_draft_and_action_list(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pack = root / "pack"
            pack.mkdir()
            manifest = b"test manifest"
            (pack / "SHA256SUMS").write_bytes(manifest)
            digest = hashlib.sha256(manifest).hexdigest()
            self.report["snapshots"][0]["manifest_sha256"] = digest
            watch = root / "watch.json"
            owners = root / "owners.json"
            watch.write_text(json.dumps(self.report))
            owners.write_text(json.dumps(self.owners))
            output = root / "result"
            args = ["--verifier", str(root / "verifier.py"), "--watch", str(watch), "--owners", str(owners),
                    "--pack", str(pack), "--output", str(output)]
            response = CompletedProcess([], 0, json.dumps({**self.pack, "status": "ready_to_file"}), "")
            with patch.object(triage.subprocess, "run", return_value=response) as verifier:
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(triage.main(args), 0, stdout.getvalue())
            self.assertEqual(verifier.call_args.args[0][-4:], ["--pack", str(pack), "--manifest-sha256", digest])
            self.assertEqual(json.loads(stdout.getvalue()), json.loads((output / "actions.json").read_bytes()))
            self.assertIn("NO ACTION NEEDED", (output / "ticket-draft.md").read_text())
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(triage.main(args), 2)
            self.assertIn("output must be new", json.loads(stdout.getvalue())["error"])

    def test_failed_export_cleans_up_partial_draft(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "out"
            write_text = Path.write_text

            def fail_json(path, data, **kwargs):
                if path.name == "actions.json":
                    raise OSError("simulated write failure")
                return write_text(path, data, **kwargs)

            args = ["--verifier", "verify.py", "--watch", "watch.json", "--owners", "owners.json",
                    "--output", str(output)]
            with patch.object(triage, "load"), patch.object(triage, "triage", return_value=self.draft()):
                with patch.object(Path, "write_text", fail_json), contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(triage.main(args), 2)
            self.assertIn("simulated write failure", json.loads(stdout.getvalue())["error"])
            self.assertFalse(output.exists())

    def test_rejects_failed_or_inconsistent_verifier_results(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "SHA256SUMS").write_text("fixture")
            for code, payload, reason in [
                (2, '{"error":"checksum mismatch"}', "offline verification failed"),
                (0, '{"status":"keep_open"}', "inconsistent verifier verdict"),
            ]:
                with self.subTest(code=code), patch.object(
                    triage.subprocess, "run", return_value=CompletedProcess([], code, payload, "")
                ), self.assertRaisesRegex(ValueError, reason):
                    triage.read_pack(root / "verifier.py", root)

    def test_invalid_mapping_timestamps_duplicate_keys_and_foreign_approval(self):
        for value in (None, "2026-12-20T04:15:00"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "UTC offset"):
                triage.timestamp(value)
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            json.loads('{"decision":"reopen","decision":"follow_up"}', object_pairs_hook=triage.unique_keys)
        with self.assertRaisesRegex(ValueError, "requires a checks object"):
            triage.triage(self.report, [(HASH, self.pack)], {})
        self.pack["approval_verdict_sha256"] = "d" * 64
        with self.assertRaisesRegex(ValueError, "different approved restore"):
            self.draft()

    def test_baseline_drift_requires_matching_changes_and_routes_to_change_owner(self):
        changes = [{"change": "modified", "report": "summary.json"}]
        self.report.update(status="reopen_required", findings=[{"at": AT, "kind": "baseline_drift",
                                                               "report_changes": changes}])
        with self.assertRaisesRegex(ValueError, "baseline changes disagree"):
            self.draft()
        self.pack["report_changes"] = changes
        report = self.draft()
        self.assertEqual(report["actions"][0]["owner"], "Change owner")
        self.assertIn("Modified: summary.json", triage.markdown(report))

    def test_checks_finding_timestamps_freshness_and_gap(self):
        self.report.update(status="follow_up_required", findings=[{"at": AT, "kind": "reused_observation",
                                                                 "check": "Site A routing neighbor"}])
        with self.assertRaisesRegex(ValueError, "newer than the previous"):
            self.draft()
        self.pack["checks"][0]["observed_at"] = START
        self.assertEqual(self.draft()["actions"][0]["reason"], "The observation was reused.")
        self.report["findings"] = [{"at": AT, "kind": "gap"}]
        self.report["maximum_gap_seconds"] = 300
        with self.assertRaisesRegex(ValueError, "within the allowed limit"):
            self.draft()
        self.report["findings"] = [{"at": AT, "kind": "unknown"}]
        with self.assertRaisesRegex(ValueError, "unsupported watch finding"):
            self.draft()
        self.report["findings"] = [{"at": START, "kind": "gap"}]
        with self.assertRaisesRegex(ValueError, "no matching evidence pack"):
            self.draft()

    def test_ongoing_watch_produces_completion_instructions(self):
        self.report.update(status="watching", watch_due_at="2026-12-20T04:16:00Z")
        report = self.draft()
        self.assertEqual(report["decision"], "continue_watch")
        self.assertIn("Keep collecting evidence", triage.markdown(report))
