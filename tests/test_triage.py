import unittest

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
