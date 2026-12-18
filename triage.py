"""Draft owner-routed actions from a cutover watch verdict and its verified packs."""

import argparse
from datetime import datetime, timezone
import hashlib
from html import escape
import json
from pathlib import Path
import shutil
import subprocess
import sys

CHECK_STATUSES = {"failed_check": "fail", "pending_check": "pending", "reused_observation": "pass"}
REOPEN = {"failed_check", "baseline_drift"}


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_keys)


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamps require a UTC offset")
    date = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if date.utcoffset() is None:
        raise ValueError("timestamps require a UTC offset")
    return date.astimezone(timezone.utc)


def read_pack(verifier, folder):
    digest = hashlib.sha256((folder / "SHA256SUMS").read_bytes()).hexdigest()
    result = subprocess.run([sys.executable, "-I", str(verifier.resolve()), "verify", "--pack",
                             str(folder), "--manifest-sha256", digest],
                            capture_output=True, text=True, timeout=90, check=False)
    if result.returncode not in (0, 1):
        raise ValueError(f"{folder}: offline verification failed: {(result.stdout or result.stderr).strip()}")
    report = json.loads(result.stdout, object_pairs_hook=unique_keys)
    if report["status"] != ("ready_to_file" if result.returncode == 0 else "keep_open"):
        raise ValueError(f"{folder}: inconsistent verifier verdict")
    return digest, report


def owner_for(owners, key):
    owner = owners.get(key)
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError(f"missing owner mapping for {key}")
    return owner.strip()


def evidence_by_time(watch, packs):
    entries = {}
    previous = timestamp(watch["watch_started_at"])
    for snapshot, (digest, evidence) in zip(watch["snapshots"], packs):
        evaluated = timestamp(snapshot["evaluated_at"])
        if (snapshot["manifest_sha256"] != digest or evaluated != timestamp(evidence["evaluated_at"])
                or evaluated <= previous):
            raise ValueError("evidence pack digest, timestamp, or order differs from the watch verdict")
        if (evidence["approval_verdict_sha256"] != watch["approval_verdict_sha256"]
                or evidence["approved_baseline_sha256"] != watch["approved_baseline_sha256"]):
            raise ValueError("evidence pack belongs to a different approved restore")
        entries[evaluated] = (digest, evidence, previous)
        previous = evaluated
    if len(packs) != len(watch["snapshots"]) or previous != timestamp(watch["latest_evaluated_at"]):
        raise ValueError("supply exactly the ordered evidence packs listed in the watch verdict")
    return entries


def action_for(finding, entry, owners, maximum_gap):
    digest, evidence, previous = entry
    at, kind = timestamp(finding["at"]), finding["kind"]
    action = {"at": at.isoformat(), "kind": kind, "priority": "reopen" if kind in REOPEN else "follow_up",
              "evidence_manifest_sha256": digest}
    if kind in CHECK_STATUSES:
        name = finding["check"]
        check = next((row for row in evidence["checks"] if row["check"] == name), None)
        if check is None or check["status"] != CHECK_STATUSES[kind]:
            raise ValueError(f"{name}: watch finding disagrees with verified check evidence")
        if kind == "reused_observation" and timestamp(check["observed_at"]) > previous:
            raise ValueError(f"{name}: verified observation is newer than the previous evaluation")
        action.update(owner=owner_for(owners["checks"], name), check=name,
                      reason=check["reason"] if kind != "reused_observation" else "The observation was reused.",
                      expected=check["expected"], observed=check["observed"], observed_at=check["observed_at"],
                      age_seconds=check["age_seconds"],
                      next_step="Investigate the failed check and capture a new observation." if kind == "failed_check"
                      else "Collect a fresh observation and rerun the check.")
    elif kind == "baseline_drift":
        changes = evidence["report_changes"]
        if not changes or finding["report_changes"] != changes:
            raise ValueError("watch baseline changes disagree with the verified evidence pack")
        action.update(owner=owner_for(owners, "baseline_drift"), reason="Active baseline differs from the approved restore.",
                      approved_baseline_sha256=evidence["approved_baseline_sha256"],
                      active_baseline_sha256=evidence["active_baseline_sha256"], report_changes=changes,
                      next_step="Compare changed reports with the approved baseline and record the cause.")
    elif kind == "gap":
        gap = (at - previous).total_seconds()
        if gap <= maximum_gap:
            raise ValueError("watch evidence gap is within the allowed limit")
        action.update(owner=owner_for(owners, "evidence_gap"), gap_seconds=gap,
                      reason=f"Evidence gap of {gap:g} seconds exceeds {maximum_gap} seconds.",
                      next_step="Collect fresh checks and review the gap before closing the follow-up.")
    else:
        raise ValueError(f"unsupported watch finding: {kind}")
    return action


def triage(watch, packs, owners):
    if not isinstance(owners, dict) or not isinstance(owners.get("checks"), dict):
        raise ValueError("owner mapping requires a checks object")
    entries = evidence_by_time(watch, packs)
    actions = []
    for finding in watch["findings"]:
        entry = entries.get(timestamp(finding["at"]))
        if entry is None:
            raise ValueError("watch finding has no matching evidence pack")
        actions.append(action_for(finding, entry, owners, watch["maximum_gap_seconds"]))

    if any(action["priority"] == "reopen" for action in actions):
        expected, decision = "reopen_required", "reopen"
    elif actions:
        expected, decision = "follow_up_required", "follow_up"
    elif timestamp(watch["latest_evaluated_at"]) >= timestamp(watch["watch_due_at"]):
        expected, decision = "watch_complete", "no_action_needed"
    else:
        expected, decision = "watching", "continue_watch"
    if watch["status"] != expected:
        raise ValueError("watch status disagrees with its findings or duration")
    return {"decision": decision, "watch_status": expected, "watch_due_at": watch["watch_due_at"],
            "latest_evaluated_at": watch["latest_evaluated_at"],
            "approval_verdict_sha256": watch["approval_verdict_sha256"], "actions": actions}


def markdown(report):
    def safe(value):
        return "".join("\\" + c if c in "\\`*_{}[]|~" else c
                       for c in escape(" ".join(str(value).split()), quote=False))

    lines = ["# Cutover reopen triage ticket draft", "",
             f"**{report['decision'].replace('_', ' ').upper()}**", "",
             f"- Latest watch evaluation: {safe(report['latest_evaluated_at'])}",
             f"- Watch due: {safe(report['watch_due_at'])}",
             f"- Approval verdict SHA-256: `{safe(report['approval_verdict_sha256'])}`"]
    if report["decision"] == "no_action_needed":
        lines.extend(["", "The watch completed healthy. No follow-up actions are needed."])
    elif report["decision"] == "continue_watch":
        lines.extend(["", "Keep collecting evidence through the end of the watch period."])
    for item in report["actions"]:
        subject = item.get("check", item["kind"].replace("_", " ").capitalize())
        lines.extend(["", f"## {safe(subject)}", "", f"- Owner: {safe(item['owner'])}",
                      f"- Evidence time: {item['at']}",
                      f"- Evidence manifest SHA-256: `{item['evidence_manifest_sha256']}`",
                      f"- Finding: {safe(item['reason'])}", f"- Next step: {safe(item['next_step'])}"])
        if "check" in item:
            lines.extend([f"- Expected: {safe(item['expected'])}",
                          f"- Observed: {safe(item['observed'] if item['observed'] is not None else 'unavailable')}",
                          f"- Observation time: {safe(item['observed_at'] or 'unavailable')}",
                          f"- Age in seconds: {safe(item['age_seconds'] if item['age_seconds'] is not None else 'unavailable')}"])
        if "report_changes" in item:
            lines.append(f"- Approved baseline SHA-256: `{safe(item['approved_baseline_sha256'])}`")
            lines.extend(f"- {safe(row['change'].title())}: {safe(row['report'])}" for row in item["report_changes"])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("verifier", "watch", "owners", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--pack", action="append", type=Path, default=[], help="repeat in watch evaluation order")
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        if output.exists() or any(output.is_relative_to(path.resolve()) for path in args.pack):
            raise ValueError("output must be new and outside the evidence packs")
        report = triage(load(args.watch), [read_pack(args.verifier, path) for path in args.pack], load(args.owners))
        output.mkdir()
        try:
            (output / "ticket-draft.md").write_text(markdown(report), encoding="utf-8")
            (output / "actions.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        except (OSError, ValueError):
            shutil.rmtree(output)
            raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError,
            subprocess.TimeoutExpired) as exc:
        print(json.dumps({"decision": "invalid_evidence", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return int(report["decision"] != "no_action_needed")


if __name__ == "__main__":
    raise SystemExit(main())
