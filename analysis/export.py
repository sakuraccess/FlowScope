#!/usr/bin/env python3
"""Export one retained study container into a sealed session bundle.

    python3 analysis/export.py PID PART [--out study/data]
    python3 analysis/export.py --rederive study/data/P001/part-A [--output DIR]

Export copies the bridge and instrument data out of the stopped container
`study-<PID>-part<PART>`, validates the protocol, and writes

    <out>/<PID>/part-<PART>/
      manifest.json        outcome COMPLETE | INCOMPLETE | WITHDRAWN, issues, counts
      SHA256SUMS           binds manifest, raw/ and derived/ checksums and context/
      raw/                 evidence, never rewritten: ui-events.jsonl,
                           terminal-output.jsonl, terminal-capture.json,
                           participant.patch, git-status.txt, instrument/,
                           claude-code/ (Claude Code's own transcript of each
                           recorded session; never its login files)
      derived/             readable, lossy: terminal.txt; report.html and report.md (the
                           participant's own steps, shown in the interview); researcher-log.md
                           (researcher-only: ratings and their dimensions)
      context/             TASK.md, runtime-manifest.json, docker inspect output

Missing probes, questionnaire fields or gate decisions never block export: the
bundle is sealed as INCOMPLETE with explicit `dataQualityIssues`. If the capture
cannot be packaged at all (a raw file is missing or corrupt), every readable
file is sealed instead as `part-<PART>-recovery-<time>` (schema
flowscope-session-recovery-v1) and the command exits 3. Nothing is overwritten
and the container is never removed.

`--rederive` rebuilds derived/ into a NEW sibling bundle; the source and its
evaluation stay untouched. `--verify PATH` checks every bundle below PATH (e.g.
after copying to backup).
"""

from __future__ import annotations

import argparse
import base64
import codecs
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vt_replay  # noqa: E402

PID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
SESSION_RE = re.compile(r"^[A-Za-z0-9-]{1,80}$")
TRANSCRIPT_ROOT = "/home/dev/.claude/projects/"
BUNDLE_SCHEMA = "flowscope-session-bundle-v1"
RECOVERY_SCHEMA = "flowscope-session-recovery-v1"


class BundleError(RuntimeError):
    """A capture cannot be packaged as a canonical bundle."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------- checksums

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_checksums(root: Path, paths: list[Path] | None = None) -> Path:
    """Write root/SHA256SUMS for `paths` (default: every file below root)."""
    if paths is None:
        paths = sorted(p for p in root.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    rows = [f"{sha256_file(p)}  {p.relative_to(root).as_posix()}\n" for p in paths]
    target = root / "SHA256SUMS"
    target.write_text("".join(rows), encoding="utf-8")
    return target


def verify_checksum_file(root: Path, label: str) -> None:
    """Confirm every file listed in root/SHA256SUMS still has its hash."""
    listing = root / "SHA256SUMS"
    if not listing.is_file():
        raise BundleError(f"Missing {label} checksum file: {listing}")
    for number, line in enumerate(listing.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        expected, sep, name = line.partition("  ")
        path = root / name
        if not sep or Path(name).is_absolute() or ".." in Path(name).parts:
            raise BundleError(f"Malformed {label} checksum line {number}")
        if not path.is_file():
            raise BundleError(f"{label} checksum lists a missing file: {name}")
        if sha256_file(path) != expected:
            raise BundleError(f"{label} checksum mismatch for {name}")


def seal_bundle(bundle: Path, extra: list[Path]) -> None:
    """Root SHA256SUMS binds the manifest, nested checksum files and context."""
    context = sorted(p for p in (bundle / "context").rglob("*") if p.is_file())
    write_checksums(bundle, [bundle / "manifest.json", *extra, *context])
    for path in bundle.rglob("*"):
        try:
            path.chmod(0o700 if path.is_dir() else 0o600)
        except OSError:
            pass


# ------------------------------------------------------------------ capture

def read_jsonl(path: Path) -> list[dict[str, Any]]:
    events = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise BundleError(f"Could not read {path}: {error}") from error
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as error:
            raise BundleError(f"Invalid JSONL in {path.name} at line {number}") from error
        if not isinstance(value, dict):
            raise BundleError(f"JSONL record in {path.name} at line {number} is not an object")
        events.append(value)
    return events


def rating(value: Any) -> int | None:
    """A recorded 1–7 integer rating; never truncate a fractional answer."""
    return int(value) if str(value) in ("1", "2", "3", "4", "5", "6", "7") else None


def normalise_bridge(raw: Path, pid: str, phase: str) -> list[dict[str, Any]]:
    """Move the bridge files into their canonical raw/ names."""
    bridge = raw / "bridge"
    streams = [
        (path, events) for path in sorted(bridge.glob("*.jsonl"))
        if path.name != "terminal-output.jsonl"
        for events in [read_jsonl(path)]
        if any(e.get("event") == "ui_session_start" and e.get("pid") == pid
               and e.get("phase") == phase for e in events)
    ]
    if not streams:
        raise BundleError(f"No UI event stream for {pid} Part {phase}")
    ui_path, ui_events = streams[-1]
    for source, name in ((ui_path, "ui-events.jsonl"),
                         *((bridge / n, n) for n in ("terminal-output.jsonl", "terminal-capture.json",
                                                     "participant.patch", "git-status.txt"))):
        if not source.is_file():
            raise BundleError(f"Capture is missing {source.name}")
        source.replace(raw / name)
    leftovers = sorted(bridge.iterdir())
    if leftovers:
        (raw / "auxiliary-bridge").mkdir()
        for path in leftovers:
            path.replace(raw / "auxiliary-bridge" / path.name)
    bridge.rmdir()
    return ui_events


def verify_terminal_capture(raw: Path) -> tuple[dict[str, Any], bytes, list[dict[str, Any]]]:
    """Check the PTY stream against its metadata; return it for the replay."""
    try:
        metadata = json.loads((raw / "terminal-capture.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise BundleError(f"Invalid terminal capture metadata: {error}") from error
    if metadata.get("schema") != "flowscope-terminal-capture-v1":
        raise BundleError("Unsupported terminal capture schema")
    chunks, sequences, timestamps = [], [], []
    for number, record in enumerate(read_jsonl(raw / "terminal-output.jsonl"), 1):
        if not {"seq", "t", "data_b64"} <= record.keys():
            raise BundleError(f"Terminal JSONL line {number} is missing capture fields")
        try:
            sequence = int(record["seq"])
            chunk = base64.b64decode(str(record["data_b64"]), validate=True)
        except (TypeError, ValueError) as error:
            raise BundleError(f"Invalid terminal JSONL line {number}: {error}") from error
        if sequences and sequence <= sequences[-1]:
            raise BundleError("Terminal capture sequence is not strictly increasing")
        sequences.append(sequence)
        timestamps.append(int(record.get("t", 0) or 0))
        chunks.append(chunk)
    stream = b"".join(chunks)
    expected = {
        "firstSeq": sequences[0] if sequences else None,
        "lastSeq": sequences[-1] if sequences else None,
        "chunks": len(chunks),
        "bytes": len(stream),
        "sha256": hashlib.sha256(stream).hexdigest(),
        "jsonlBytes": (raw / "terminal-output.jsonl").stat().st_size,
    }
    mismatches = {k: (metadata.get(k), v) for k, v in expected.items() if metadata.get(k) != v}
    if mismatches:
        raise BundleError(f"Terminal capture metadata mismatch: {mismatches}")
    # Carry incomplete UTF-8 characters across PTY chunks.
    records = []
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    for timestamp, chunk in zip(timestamps, chunks):
        records.append({"t": timestamp, "text": decoder.decode(chunk)})
    tail = decoder.decode(b"", final=True)
    if tail and records:
        records[-1]["text"] += tail
    return metadata, stream, records


# ----------------------------------------------------------------- protocol

def validate_protocol(ui: list[dict[str, Any]], hook: list[dict[str, Any]],
                      pid: str, phase: str) -> tuple[str, list[str], dict[str, Any]]:
    """Return (outcome, data-quality issues, counts) for one Part."""
    def first(events: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
        return next((e for e in events if e.get("event") == name and e.get("pid") == pid), None)

    def t(event: dict[str, Any] | None) -> int:
        return int((event or {}).get("t", 0) or 0)

    issues: list[str] = []
    withdrawal = first(ui, "ui_participant_withdraw")
    required = ["ui_session_start", "ui_participant_handoff", "ui_part_start",
                "ui_terminal_capture_start", "ui_terminal_capture_finalized", "ui_bridge_shutdown"]
    if not withdrawal:
        required += ["ui_questionnaire_submit", "ui_final_artifacts"]
    found = {name: first(ui, name) for name in required}
    issues += [f"UI stream has no {name}." for name, event in found.items() if event is None]

    handoff = t(found.get("ui_participant_handoff"))
    if handoff and t(found.get("ui_terminal_capture_start")) < handoff:
        issues.append("Terminal capture started before participant handoff.")
    if handoff and not any(e.get("event") == "phase_mark" and e.get("phase") == phase
                           and t(e) >= handoff for e in hook):
        issues.append(f"Hook stream has no post-handoff phase_mark for Part {phase}.")
    if any(e.get("event") == "ui_terminal_capture_error" for e in ui):
        issues.append("Terminal capture reported a storage error.")

    asked = [e for e in hook if e.get("event") == "probe_asked"] + \
            [e for e in ui if e.get("event") == "ui_probe_asked"]
    answered = [e for e in ui if e.get("event") == "ui_probe_submit"]
    plans: dict[int, dict[str, Any]] = {}
    for event in hook:
        if event.get("event") == "plan_produced" and event.get("plan_id"):
            plans[int(event["plan_id"])] = event
    c2 = [e for e in hook if e.get("event") == "c2_fire"]
    summaries = [e for e in hook if e.get("event") == "c3_summary"]
    counts = {
        "hookEventCount": len(hook), "uiEventCount": len(ui),
        "probeAsked": len(asked), "probeSubmitted": len(answered),
        "planCount": len(plans), "c2ReviewCount": len(c2), "summaryCount": len(summaries),
    }

    if withdrawal:
        # Open gates and unanswered probes are the expected shape of a Part the
        # participant chose to leave; only recording integrity is checked.
        counts["withdrawnAt"] = t(withdrawal)
        return "WITHDRAWN", issues, counts

    complete = [e for e in ui if e.get("event") == "ui_part_complete"]
    reopened = [e for e in ui if e.get("event") == "ui_part_reopened"]
    researcher_end = first(ui, "ui_part_end_researcher")
    if researcher_end:
        # The researcher ended the Part (e.g. a frozen panel); the questionnaire
        # was still collected. The Part is kept and described, never screened.
        counts["endedByResearcher"] = str(researcher_end.get("reason") or "")
        issues.append(f"Ended by the researcher: {counts['endedByResearcher'] or 'no reason recorded'}.")
    elif not complete or (reopened and t(reopened[-1]) > t(complete[-1])):
        issues.append("The Part was never completed with Complete Part.")
    released = [e for e in ui if e.get("event") == "ui_researcher_release"]
    if released:
        counts["researcherReleases"] = len(released)
    questionnaire = found.get("ui_questionnaire_submit")
    if questionnaire:
        responses = questionnaire.get("responses") or {}
        keys = [*[f"C{i}_challenge" for i in range(1, 5)],
                *[f"S{i}_skill" for i in range(1, 5)], *[f"FSS{i}" for i in range(1, 11)]]
        missing = [key for key in keys if rating(responses.get(key)) is None]
        if rating(questionnaire.get("confidence")) is None:
            missing.append("confidence")
        # v3 asks what the confidence rested on (at least one option).
        if "confidenceBasis" in (questionnaire.get("itemOrder") or []) and not questionnaire.get("confidenceBasis"):
            missing.append("confidenceBasis")
        if missing:
            issues.append("Missing or invalid questionnaire ratings: " + ", ".join(missing) + ".")
    remaining = sorted(answered, key=t)
    for event in sorted(asked, key=t):
        answer = next((a for a in remaining if a.get("dim") == event.get("dim") and t(a) >= t(event)), None)
        if answer is None:
            issues.append(f"Unanswered {event.get('dim')} probe at {t(event)}.")
        else:
            remaining.remove(answer)
            if rating(answer.get("c_score")) is None or rating(answer.get("s_score")) is None:
                issues.append(f"Invalid {event.get('dim')} probe ratings at {t(answer)}.")
    def released_after(kind: str, at: int) -> bool:
        return any(e.get("gateKind") == kind and t(e) >= at for e in released)

    for plan_id, plan in plans.items():
        if not any(e.get("event") in ("c1_confirm", "c1_implicit_confirm", "c1_plan_abandoned")
                   and int(e.get("plan_id", 0) or 0) == plan_id and t(e) >= t(plan) for e in hook) \
                and not released_after("c1", t(plan)):
            issues.append(f"Unresolved C1 plan {plan_id} at {t(plan)}.")
    for event in c2:
        if not any(e.get("event") in ("ui_diff_accept", "ui_diff_revise")
                   and int(e.get("c2At") or -1) == t(event) for e in ui) and not released_after("c2", t(event)):
            issues.append(f"Unresolved C2 review at {t(event)}.")
    for event in summaries:
        if not any(e.get("event") in ("ui_summary_ack", "ui_summary_skip", "ui_summary_superseded")
                   and int(e.get("summaryAt") or -1) == t(event) for e in ui):
            issues.append(f"Unresolved C3 summary at {t(event)}.")
    return ("INCOMPLETE" if issues else "COMPLETE"), issues, counts


# ------------------------------------------------------------------ bundles

def write_derived(bundle: Path, stream: bytes, records: list[dict[str, Any]]) -> None:
    import analyse  # sibling module; imported late because it is optional for raw handling

    derived = bundle / "derived"
    derived.mkdir()
    (derived / "terminal.txt").write_text(vt_replay.readable_terminal(stream, records), encoding="utf-8")
    # For the participant in the interview: their own steps, no ratings or codes.
    markdown, page = analyse.participant_report(bundle)
    (derived / "report.md").write_text(markdown, encoding="utf-8")
    (derived / "report.html").write_text(page, encoding="utf-8")
    # Researcher-only: names ratings and their dimensions.
    (derived / "researcher-log.md").write_text(analyse.researcher_log(bundle), encoding="utf-8")
    write_checksums(derived)


def write_context(bundle: Path, info: dict[str, Any], files: dict[str, Path]) -> None:
    context = bundle / "context"
    context.mkdir()
    (context / "runtime-manifest.json").write_text(json.dumps(
        {"schema": "flowscope-runtime-context-v1", "capturedAt": utc_now(), **info}, indent=2) + "\n",
        encoding="utf-8")
    for name, source in files.items():
        if source.is_file():
            shutil.copy2(source, context / name)
        else:
            (context / f"{name}.unavailable").write_text(f"{name} could not be captured.\n", encoding="utf-8")


def package(capture: Path, bundle: Path, info: dict[str, Any], context_files: dict[str, Path]) -> dict[str, Any]:
    """Build a canonical bundle at `bundle` from a copy of the raw capture."""
    pid, phase = info["pid"], info["phase"]
    shutil.copytree(capture / "raw", bundle / "raw")
    raw = bundle / "raw"
    ui = normalise_bridge(raw, pid, phase)
    terminal, stream, records = verify_terminal_capture(raw)
    hook = [e for p in sorted((raw / "instrument" / "logs").glob("*.jsonl")) for e in read_jsonl(p)]
    outcome, issues, counts = validate_protocol(ui, hook, pid, phase)
    if (raw / "instrument" / "state" / "c4_pending.json").exists():
        counts["pendingC4"] = True
        if outcome != "WITHDRAWN":
            issues.append("A C4 decision is still pending.")
            outcome = "INCOMPLETE"
    errors_log = raw / "instrument" / "state" / "errors.log"
    if errors_log.is_file() and errors_log.stat().st_size:
        # Hooks fail open: a gate whose hook crashed did not hold anything.
        counts["hookErrors"] = len(errors_log.read_text(encoding="utf-8", errors="replace").splitlines())
        if outcome != "WITHDRAWN":
            issues.append(f"The instrument hook logged {counts['hookErrors']} internal error(s) "
                          "(raw/instrument/state/errors.log); a gate may not have applied then.")
            outcome = "INCOMPLETE"
    # Claude Code writes a transcript only once a session has a message, so one is
    # expected only where a prompt was recorded. A session that merely started and
    # ended — the setup conversation `/clear` closed at handoff, or the empty one
    # Claude Code opens with its agents view (← on an empty prompt) — has none.
    sessions = {p.stem for p in (raw / "instrument" / "logs").glob("*.jsonl")
                if any(e.get("event") == "user_prompt" for e in read_jsonl(p))}
    transcripts = {p.stem for p in (raw / "claude-code").glob("*.jsonl")} if (raw / "claude-code").is_dir() else set()
    counts["claudeTranscripts"] = sorted(transcripts)
    counts["claudeTranscriptsMissing"] = sorted(sessions - transcripts)
    write_checksums(raw)
    write_context(bundle, info, context_files)
    manifest = {
        "schema": BUNDLE_SCHEMA,
        "finalizedAt": utc_now(),
        **info,
        # `complete` = the protocol reached its normal end; `outcome` = how the
        # Part ended. A withdrawal is a valid outcome, never complete.
        "complete": outcome == "COMPLETE",
        "outcome": outcome,
        "dataQualityIssues": issues,
        **counts,
        "terminalCapture": terminal,
        "patchBytes": (raw / "participant.patch").stat().st_size,
    }
    (bundle / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    write_derived(bundle, stream, records)
    seal_bundle(bundle, [raw / "SHA256SUMS", bundle / "derived" / "SHA256SUMS"])
    return manifest


def seal_recovery(capture: Path, bundle: Path, info: dict[str, Any],
                  context_files: dict[str, Path], issues: list[str]) -> dict[str, Any]:
    """Checksum every readable file without claiming canonical validity."""
    if (capture / "raw").is_dir():
        shutil.copytree(capture / "raw", bundle / "raw")
    else:
        (bundle / "raw").mkdir(parents=True)
    write_context(bundle, info, context_files)
    raw_files = [p for p in (bundle / "raw").rglob("*") if p.is_file()]
    manifest = {
        "schema": RECOVERY_SCHEMA, "finalizedAt": utc_now(), **info,
        "packageStatus": "RECOVERY_ONLY", "complete": False, "outcome": "TECHNICAL_FAILURE",
        "technicalIssues": issues or ["Canonical packaging failed for an unspecified reason."],
        "rawFileCount": len(raw_files), "rawBytes": sum(p.stat().st_size for p in raw_files),
    }
    (bundle / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    write_checksums(bundle / "raw")
    write_checksums(bundle / "context")
    seal_bundle(bundle, [bundle / "raw" / "SHA256SUMS", bundle / "context" / "SHA256SUMS"])
    return manifest


def rederive(source: Path, target: Path | None = None) -> Path:
    """Rebuild derived/ of a sealed bundle into a new sibling bundle."""
    source = source.resolve()
    target = (target or source.with_name(source.name + ".rederived")).resolve()
    if target.exists():
        raise BundleError(f"Refusing to overwrite {target}")
    verify_checksum_file(source, "bundle")
    verify_checksum_file(source / "raw", "raw")
    source_root = sha256_file(source / "SHA256SUMS")
    staging = Path(tempfile.mkdtemp(prefix=".rederive-", dir=target.parent))
    try:
        bundle = staging / "bundle"
        bundle.mkdir()
        shutil.copytree(source / "raw", bundle / "raw")
        shutil.copytree(source / "context", bundle / "context")
        verify_checksum_file(bundle / "raw", "copied raw")
        manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
        manifest.update({"rederivedFrom": source_root, "rederivedAt": utc_now()})
        (bundle / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        _, stream, records = verify_terminal_capture(bundle / "raw")
        write_derived(bundle, stream, records)
        seal_bundle(bundle, [bundle / "raw" / "SHA256SUMS", bundle / "derived" / "SHA256SUMS"])
        os.rename(bundle, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if sha256_file(source / "SHA256SUMS") != source_root:
        raise BundleError("The source bundle changed during re-derivation")
    return target


def verify(root: Path) -> int:
    """Check every checksum set of every bundle below `root`; return the failure count."""
    bundles = sorted(m.parent for m in root.rglob("manifest.json") if (m.parent / "SHA256SUMS").is_file())
    if not bundles:
        print(f"No bundles under {root}", file=sys.stderr)
        return 1
    failures = 0
    for bundle in bundles:
        sets = [bundle] + [bundle / d for d in ("raw", "derived", "context", "evaluation") if (bundle / d / "SHA256SUMS").is_file()]
        try:
            for directory in sets:
                verify_checksum_file(directory, directory.name)
            print(f"OK    {bundle}  ({', '.join(d.name for d in sets[1:])})")
        except BundleError as error:
            failures += 1
            print(f"FAIL  {bundle}: {error}")
    return failures


# ------------------------------------------------------------------- docker

def docker(*args: str, output: Path | None = None) -> bool:
    if output is None:
        return subprocess.run(["docker", *args], capture_output=True, check=False).returncode == 0
    with output.open("wb") as handle:
        return subprocess.run(["docker", *args], stdout=handle, stderr=subprocess.DEVNULL, check=False).returncode == 0


def label(container: str, key: str) -> str:
    result = subprocess.run(
        ["docker", "inspect", "--format", f'{{{{ index .Config.Labels "{key}" }}}}', container],
        capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def transcript_paths(instrument: Path) -> dict[str, str]:
    """{session id: container path} of Claude Code's transcripts of the recorded sessions.

    The hook records nothing during setup, so its log files name exactly the
    sessions after handoff. Only these transcripts are copied, never the login
    files beside them.
    """
    paths: dict[str, str] = {}
    for log in sorted((instrument / "logs").glob("*.jsonl")):
        if not SESSION_RE.fullmatch(log.stem):
            continue
        try:
            logged = next((str(e["transcript_path"]) for e in read_jsonl(log)
                           if e.get("event") == "session_start" and e.get("transcript_path")), "")
        except BundleError:
            logged = ""  # package() reports the corrupt log
        safe = logged.startswith(TRANSCRIPT_ROOT) and logged.endswith(".jsonl") and "/../" not in logged
        paths[log.stem] = logged if safe else f"{TRANSCRIPT_ROOT}-testbed/{log.stem}.jsonl"
    return paths


def export(pid: str, phase: str, out: Path) -> int:
    container = f"study-{pid}-part{phase}"
    if not docker("inspect", container):
        print(f"Retained study container not found: {container}", file=sys.stderr)
        return 1
    running = subprocess.run(["docker", "inspect", "--format", "{{.State.Running}}", container],
                             capture_output=True, text=True, check=True).stdout.strip()
    if running == "true":
        print("Stop the session container before exporting its capture.", file=sys.stderr)
        return 1
    if (label(container, "flowscope.pid"), label(container, "flowscope.phase")) != (pid, phase):
        print(f"Container labels of {container} do not match {pid} Part {phase}; refusing.", file=sys.stderr)
        return 1
    target = out / pid / f"part-{phase}"
    if target.exists():
        print(f"Export target already exists; refusing to overwrite: {target}", file=sys.stderr)
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    for directory in (out, target.parent):
        directory.chmod(0o700)

    image = subprocess.run(["docker", "inspect", "--format", "{{.Config.Image}}", container],
                           capture_output=True, text=True, check=False).stdout.strip()
    image_id = subprocess.run(["docker", "inspect", "--format", "{{.Image}}", container],
                              capture_output=True, text=True, check=True).stdout.strip()
    commit = subprocess.run(
        ["docker", "image", "inspect", "--format", '{{ index .Config.Labels "flowscope.commit" }}', image_id],
        capture_output=True, text=True, check=False).stdout.strip()
    info = {"pid": pid, "phase": phase, "instance": label(container, "flowscope.instance"),
            "container": container, "image": image, "imageId": image_id, "artifactCommit": commit or None}
    staging = Path(tempfile.mkdtemp(prefix=f".part-{phase}-export-", dir=target.parent))
    capture = staging / "capture"
    (capture / "raw" / "bridge").mkdir(parents=True)
    (capture / "raw" / "instrument").mkdir()
    files = {name: capture / name for name in ("TASK.md", "container-inspect.json", "image-inspect.json")}
    errors = []
    if not docker("cp", f"{container}:/flowscope/data/.", str(capture / "raw" / "bridge")):
        errors.append("Could not copy /flowscope/data from the container.")
    if not docker("cp", f"{container}:/testbed/.claude/flowscope/.", str(capture / "raw" / "instrument")):
        errors.append("Could not copy /testbed/.claude/flowscope from the container.")
    if not docker("cp", f"{container}:/testbed/TASK.md", str(files["TASK.md"])):
        errors.append("Could not copy TASK.md from the container.")
    for session, path in transcript_paths(capture / "raw" / "instrument").items():
        (capture / "raw" / "claude-code").mkdir(exist_ok=True)
        docker("cp", f"{container}:{path}", str(capture / "raw" / "claude-code" / f"{session}.jsonl"))
    docker("inspect", container, output=files["container-inspect.json"])
    docker("image", "inspect", image_id, output=files["image-inspect.json"])

    try:
        if not errors:
            try:
                manifest = package(capture, staging / "bundle", info, files)
                os.rename(staging / "bundle", target)
            except (BundleError, OSError) as error:
                errors.append(f"Canonical packaging failed: {error}")
                shutil.rmtree(staging / "bundle", ignore_errors=True)
        if errors:
            recovery = target.with_name(f"part-{phase}-recovery-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}")
            seal_recovery(capture, staging / "recovery", info, files, errors)
            os.rename(staging / "recovery", recovery)
            print("ERROR: the capture could not be packaged canonically:", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            print(f"All readable raw evidence was sealed in {recovery}", file=sys.stderr)
            print(f"Container {container} is retained for diagnosis.", file=sys.stderr)
            return 3
    except BaseException:
        print(f"Export interrupted; the copied capture is kept at {capture}", file=sys.stderr)
        raise
    shutil.rmtree(staging)
    print(f"Exported {pid} Part {phase}: {manifest['outcome']} → {target}")
    for issue in manifest["dataQualityIssues"]:
        print(f"  data-quality issue: {issue}")
    if manifest.get("claudeTranscriptsMissing"):
        print(f"  note: no Claude Code transcript for session(s) {', '.join(manifest['claudeTranscriptsMissing'])}")
    print(f"Container {container} retained. Verify with: (cd {target} && shasum -a 256 -c SHA256SUMS)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pid", nargs="?")
    parser.add_argument("part", nargs="?", choices=("A", "B"))
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent.parent / "study" / "data")
    parser.add_argument("--rederive", type=Path, metavar="BUNDLE")
    parser.add_argument("--output", type=Path, help="target of --rederive (default <bundle>.rederived)")
    parser.add_argument("--verify", type=Path, metavar="PATH", help="check the checksums of every bundle below PATH")
    args = parser.parse_args(argv)
    if args.verify:
        return 1 if verify(args.verify) else 0
    if args.rederive:
        try:
            print(f"Re-derived bundle written: {rederive(args.rederive, args.output)}")
        except BundleError as error:
            print(f"ERROR: {error}", file=sys.stderr)
            return 1
        return 0
    if not args.pid or not args.part or not PID_RE.fullmatch(args.pid):
        parser.error("give PID (1–32 letters, digits, '-' or '_') and PART (A or B)")
    return export(args.pid, args.part, args.out.resolve())


if __name__ == "__main__":
    raise SystemExit(main())
