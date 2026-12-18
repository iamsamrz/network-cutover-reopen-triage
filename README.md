# Network Cutover Reopen Triage

[![Tests](https://github.com/iamsamrz/network-cutover-reopen-triage/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/iamsamrz/network-cutover-reopen-triage/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/iamsamrz/network-cutover-reopen-triage)](https://github.com/iamsamrz/network-cutover-reopen-triage/releases/latest)
[![MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Turn a trusted [Post-Closeout Watch](https://github.com/iamsamrz/network-cutover-post-closeout-watch) verdict into a ticket draft and an owner-routed JSON action list. The tool runs offline, verifies the exact evidence packs listed by the watch, and includes observation values and timestamps or changed baseline reports. The operator reviews the draft before updating a ticket.

| Fictional case | Decision | Owner |
| --- | --- | --- |
| Site A routing neighbor is idle | Reopen | Routing team |
| Site B optics reading is stale | Follow up | Monitoring team |
| The active baseline drifts | Reopen | Change owner |
| Healthy watch completes | No action needed | — |

## Quick start

From this checkout with Python 3.9 or later, fetch the released dependencies and recreate all four cases:

```bash
tools=$(mktemp -d)
for project in post-closeout-watch restore-closeout-gate restore-evidence-pack restore-stability-gate restore-follow-up-tracker restore-reconciler restore-impact-analyzer check-evaluator; do
  git clone --depth 1 --branch v1.0.0 "https://github.com/iamsamrz/network-cutover-$project.git" "$tools/$project" || break
done
python3 examples/two_site.py --watch "$tools/post-closeout-watch/watch.py" \
  --closeout "$tools/restore-closeout-gate/closeout.py" --verifier "$tools/restore-evidence-pack/evidence_pack.py" \
  --stability "$tools/restore-stability-gate/stability.py" --tracker "$tools/restore-follow-up-tracker/tracker.py" \
  --reconciler "$tools/restore-reconciler/reconciler.py" --analyzer "$tools/restore-impact-analyzer/analyzer.py" \
  --evaluator "$tools/check-evaluator/evaluator.py" --output demo
cat demo/reports/failed/ticket-draft.md
```

For your own draft, run `python3 triage.py --help`. Use a pinned verifier, a trusted watch verdict, the exact packs in the order recorded by the watch, and an [owner mapping](examples/owners.json). Map check names under `checks` and assign owners for `baseline_drift` and `evidence_gap`. Missing mappings and mismatched packs return an error.

Valid runs save `ticket-draft.md` and `actions.json`. Exit 0 means no action is needed. Exit 1 means reopen, follow up, or continue watching. Exit 2 means the inputs or export are invalid.

Run unit tests with `python3 -m unittest discover -s tests -v`. GitHub Actions tests Python 3.9 and 3.14 and uploads all four demo drafts and action lists.

CI also enforces 95% combined line and branch coverage for the triage CLI. To inspect coverage locally with Python 3.14, install `coverage==7.15.4`, run `python -m coverage run --branch --source=triage -m unittest discover -s tests -v`, then run `python -m coverage report -m --precision=2`.

[Changelog](CHANGELOG.md)
