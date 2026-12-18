"""Regenerate watch evidence with the released tools and verify the triage drafts."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(script, *args, code=0):
    result = subprocess.run([sys.executable, str(script), *map(str, args)], text=True,
                            capture_output=True, check=False)
    if result.returncode != code:
        raise RuntimeError(f"{script.name}: expected {code}, got {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def replay(args):
    root = args.output
    root.mkdir()
    history = root / "watch"
    run(args.watch.parent / "examples/two_site.py", "--closeout", args.closeout, "--verifier", args.verifier,
        "--stability", args.stability, "--tracker", args.tracker, "--reconciler", args.reconciler,
        "--analyzer", args.analyzer, "--evaluator", args.evaluator, "--output", history)

    reports = root / "reports"
    reports.mkdir()
    for case, paths, decision, owner in (
        ("healthy", ["closeout/newer-pack", "healthy-14-pack", "healthy-15-pack"], "no_action_needed", None),
        ("failed", ["closeout/failed-pack"], "reopen", "Routing team"),
        ("stale", ["closeout/stale-pack"], "follow_up", "Monitoring team"),
        ("drift", ["drift-pack"], "reopen", "Change owner"),
    ):
        output = reports / case
        stdout = run(ROOT / "triage.py", "--verifier", args.verifier, "--owners", ROOT / "examples/owners.json",
                     "--watch", history / "reports" / case / "verdict.json", "--output", output,
                     *[arg for path in paths for arg in ("--pack", history / path)], code=int(owner is not None))
        result = json.loads(stdout)
        assert result == json.loads((output / "actions.json").read_bytes()), case
        assert result["decision"] == decision, case
        assert [item["owner"] for item in result["actions"]] == ([owner] if owner else []), case
        draft = (output / "ticket-draft.md").read_text(encoding="utf-8")
        assert decision.replace("_", " ").upper() in draft, case
        if owner:
            assert f"Owner: {owner}" in draft, case
            item, = result["actions"]
            if case == "failed":
                assert (item["check"], item["expected"], item["observed"], item["observed_at"]) == (
                    "Site A routing neighbor", "established", "idle", "2026-12-20T04:11:15Z")
            elif case == "stale":
                assert (item["check"], item["age_seconds"], item["reason"]) == (
                    "Site B optics", 240, "Observation is stale")
            else:
                assert [(row["change"], row["report"]) for row in item["report_changes"]] == [
                    ("modified", "summary.json")]
                assert "Modified: summary.json" in draft
        print(f"{case}: {decision}" + (f" ({owner})" if owner else ""))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("watch", "closeout", "verifier", "stability", "tracker", "reconciler", "analyzer", "evaluator", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    replay(parser.parse_args())
