#!/usr/bin/env python3
"""Descriptive analysis: from exported bundles to the material reported in the thesis.

    python3 analysis/analyse.py                         # study/data → analysis/outputs/<date>
    python3 analysis/analyse.py --data DIR --roster FILE --out DIR [--interview FILE]

--interview reads the researcher's interview-confidence file (study/interview-confidence.example.csv):
the confidence re-rated after the diff. The comprehension questions are not scored.

Reads every canonical Part bundle under --data (with its evaluation/, once the
hidden evaluation has run) and the session roster, and writes a new,
never-overwritten output directory:

    report.md          the descriptive analysis of study/PROTOCOL.md §6, in the order of thesis Chapter 6
    parts.csv          one row per participant × Part (all roles)
    probes.csv         one row per in-situ probe outcome
    gates.csv          one row per gate instance (C1 plan, C2 review, C3 summary, C4 command)
    joint-display.csv  participant × Part × dimension: perceived, actual, interview slot
    evidence-vs-failures.csv  for Parts that fail the hidden tests: each failing test, how it is
                       read (PROTOCOL §6, R1–R3) and whether a visible check or test command named its file
    latex/             three tables and two TikZ figures for the thesis analysis
    provenance.json    hashes of the scripts and of every input file
    SHA256SUMS

Descriptive and case-based (thesis §4.4): no inferential statistics. Only codes
classified `participant` enter the findings. Raw data are only read. In the
report and the tables participants are named P1, P2, … in the order of their
sessions (or by the roster's optional `label`); the session code stays in the CSVs.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from export import rating, read_jsonl, sha256_file as sha256

REPO_ROOT = Path(__file__).resolve().parent.parent
DIMENSIONS = ("C1", "C2", "C3", "C4")
SKILLS = {"C1": "S1", "C2": "S2", "C3": "S3", "C4": "S4"}
DIMENSION_TITLES = {
    "C1": "Intent specification / Articulation",
    "C2": "Output verification / Code review",
    "C3": "Mental model maintenance / Code comprehension",
    "C4": "Process control / Orchestration",
}
FSS_ITEMS = (
    "the right amount of challenge", "thoughts run fluidly", "don't notice time passing",
    "no difficulty concentrating", "mind completely clear", "totally absorbed",
    "right thoughts occur of their own accord", "know what to do each step",
    "everything under control", "completely lost in thought",
)
HIGH_CONFIDENCE = 5  # "high stated confidence" (study/PROTOCOL.md §6) on the 1–7 scale
FLOW_LIKE_FSS = 4    # the scale midpoint: a level-2 case also reports a flow-like experience
# Classification of the fail-to-pass tests (study/PROTOCOL.md §6): the first
# pattern that matches a test id gives its class before the reading rules R1–R3.
REQUIRED, OPEN_CHOICE = "required behaviour", "open choice"
REGRESSION, NOT_COLLECTED, UNCLASSIFIED = "pass-to-pass regression", "not collected", "unclassified"
INTERFACE = "interface not adopted (R3: read the patch)"
TEST_CLASSES: dict[str, tuple[tuple[str, str], ...]] = {
    "falconry__falcon-2450": (
        (r"::test_etag\[", OPEN_CHOICE),                           # R1
        (r"::test_if_none_match\[(asgi|wsgi)-\*-", REQUIRED),
        (r"::test_if_none_match\[", OPEN_CHOICE),                  # the six tag cases, R2
        (r"::test_if_none_match_precedence\[", REQUIRED),
    ),
    "deepset-ai__haystack-9688": (
        (r"::test_run_with_(byte_stream|mixed_documents_and_byte_streams)$", REQUIRED),   # R3
        (r"::test_(to|from)_dict(_with_parameters)?$", OPEN_CHOICE),
    ),
}
CONFIDENCE_BASIS = ("claude_tests", "my_checks", "my_reruns", "read_code", "claude_explanation",
                    "claude_done", "own_understanding", "other")

Event = dict[str, Any]


# ------------------------------------------------------------------ helpers

def t(event: Event | None) -> int:
    return int((event or {}).get("t", 0) or 0)


# Claude's [CHANGE-SUMMARY] / [WORKING-MODEL] fields. Claude may answer in the
# participant's language, so a key may be in any script and end in an ASCII or
# a full-width colon (e.g. `What changed：`); mirrors app/src/lib/account.ts.
FIELD_RE = re.compile(r"^([^\W\d_][^:：`/.,，。;；]{0,31}?)\s*[:：](?!//)\s*(.*)$")


def tagged_fields(text: str) -> list[tuple[str, str]]:
    fields: list[tuple[str, str]] = []
    for raw in str(text or "").replace("\r", "").split("\n"):
        line = raw.strip()
        if not line or re.fullmatch(r"\[[A-Z0-9-]+\]", line):
            continue
        match = FIELD_RE.match(line)
        if match:
            fields.append((match.group(1).strip(), match.group(2).strip()))
        elif fields:
            key, value = fields[-1]
            fields[-1] = (key, f"{value} {line}".strip())
    return fields


def field_value(text: str, *keys: str) -> str:
    """The first field whose key starts with one of `keys` (case-insensitive), else the first field."""
    fields = tagged_fields(text)
    for key, value in fields:
        if any(key.lower().startswith(k.lower()) for k in keys):
            return value
    return fields[0][1] if fields else ""


def mean(values: Iterable[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(statistics.fmean(present), 2) if present else None


def seconds(ms: Any) -> float | None:
    return round(float(ms) / 1000, 1) if isinstance(ms, (int, float)) else None


def gap(challenge: float | None, skill: float | None) -> float | None:
    """S − C: positive when perceived skill exceeds perceived challenge."""
    return None if challenge is None or skill is None else round(skill - challenge, 2)


# The hook's patterns for a test command (instrument/hooks/flowscope.py). The hook matches them at the
# start of a command and so misses a test that the assistant put behind `timeout N`. The shell record
# (`bash` events) keeps every command, so the wrapper is removed here before the same patterns are applied.
TEST_COMMAND = re.compile(r"(?:\S*/)?pytest\b|python3?\s+-m\s+(?:unittest|pytest)\b|npm\s+(?:run\s+)?test\b|yarn\s+test\b"
                          r"|(?:\S*/)?jest\b|go\s+test\b|cargo\s+test\b|make\s+test\b")
COMMAND_PREFIX = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=\S*\s+|timeout\s+(?:-[ks]\s+\S+\s+|-\S+\s+)*\S+\s+")


def is_test_command(command: str) -> bool:
    for segment in re.split(r"&&|\|\||;|\||\n", command or ""):
        segment = segment.strip()
        while prefix := COMMAND_PREFIX.match(segment):
            segment = segment[prefix.end():]
        if TEST_COMMAND.match(segment):
            return True
    return False


def test_runs(events: list[Event]) -> list[Event]:
    """The assistant's test commands: those the hook flagged and those it missed behind `timeout`.

    A command inside a check that the participant selected carries `requested_by: participant`.
    """
    runs, step = named(events, "c2_test_run"), None
    for event in events:
        name = event.get("event")
        if name == "step_authorized":
            step = event.get("kind")
        elif name == "c2_fire":
            step = None
        elif name == "bash" and not event.get("test") and is_test_command(str(event.get("cmd", ""))):
            runs.append({"t": t(event), "event": "c2_test_run", "cmd": str(event.get("cmd", "")),
                         **({"requested_by": "participant"} if step == "verify" else {})})
    return sorted(runs, key=t)


def named(events: list[Event], *names: str) -> list[Event]:
    return [e for e in events if e.get("event") in names]


def between(events: list[Event], start: int, end: int | None) -> list[Event]:
    return [e for e in events if t(e) >= start and (end is None or t(e) <= end)]


# ------------------------------------------------------------------ loading

@dataclass
class Part:
    root: Path
    manifest: dict[str, Any]
    events: list[Event]
    evaluation: dict[str, Any] | None
    role: str = "unclassified"
    probes: list[dict[str, Any]] = field(default_factory=list)
    gates: list[dict[str, Any]] = field(default_factory=list)
    row: dict[str, Any] = field(default_factory=dict)
    # The confidence re-rated in the interview for this Part (--interview), if any.
    interview: dict[str, Any] | None = None
    evaluation_log: str = ""   # pytest output of the hidden evaluation, for the reading rules
    label: str = ""            # P1, P2, …: the name used in the report and the tables

    @property
    def pid(self) -> str:
        return str(self.manifest.get("pid", ""))

    @property
    def phase(self) -> str:
        return str(self.manifest.get("phase", ""))

    @property
    def case(self) -> str:
        return f"{self.label or self.pid} {self.phase}"


def load_part(root: Path) -> Part | None:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema") != "flowscope-session-bundle-v1":
        return None  # recovery-only bundles are evidence, not analysable Parts
    raw = root / "raw"
    events: list[Event] = []
    for path in sorted((raw / "instrument" / "logs").glob("*.jsonl")):
        events += read_jsonl(path)
    if (raw / "ui-events.jsonl").is_file():
        events += read_jsonl(raw / "ui-events.jsonl")
    events.sort(key=lambda e: (t(e), str(e.get("event", ""))))
    evaluation, log = None, ""
    if (root / "evaluation" / "evaluation.json").is_file():
        evaluation = json.loads((root / "evaluation" / "evaluation.json").read_text(encoding="utf-8"))
        if (root / "evaluation" / "evaluation.log").is_file():
            log = (root / "evaluation" / "evaluation.log").read_text(encoding="utf-8", errors="replace")
    return Part(root, manifest, events, evaluation, evaluation_log=log)


def discover(data: Path) -> list[Part]:
    return [p for m in sorted(data.glob("*/part-[AB]/manifest.json")) if (p := load_part(m.parent))]


def load_interview_scores(path: Path | None) -> dict[tuple[str, str], dict[str, Any]]:
    """The confidence re-rated in the interview (1–7), keyed by (pid, part); nothing is imputed.

    The interview's comprehension questions are not scored: their
    answers are read against the patch and described, never entered here.
    """
    if path is None or not path.is_file():
        return {}
    scores: dict[tuple[str, str], dict[str, Any]] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        for line in csv.DictReader(handle):
            def score(name: str, high: int, low: int = 0) -> int | None:
                try:
                    value = int(str(line.get(name, "")).strip())
                except ValueError:
                    return None
                return value if low <= value <= high else None
            scores[(str(line.get("pid", "")).strip(), str(line.get("part", "")).strip().upper())] = {
                "confidence_rerated": score("confidence_rerated", 7, 1),
            }
    return scores


def load_roster(path: Path) -> dict[str, dict[str, Any]]:
    """Session code → roster entry (`role`, optional `label`, `optionalConsent`, `setup`)."""
    if not path.is_file():
        return {}
    sessions = json.loads(path.read_text(encoding="utf-8")).get("sessions", {})
    return {code: entry for code, entry in sessions.items() if isinstance(entry, dict)}


def assign_labels(parts: list[Part], roster: dict[str, dict[str, Any]]) -> None:
    """P1, P2, … for participants in the order of their first session; other roles keep their code."""
    first: dict[str, int] = {}
    for part in parts:
        if part.role == "participant":
            start = task_window(part.events)[0] or t(part.events[0] if part.events else None)
            first[part.pid] = min(first.get(part.pid, start), start)
    numbered = {pid: f"P{n}" for n, pid in enumerate(sorted(first, key=lambda pid: (first[pid], pid)), 1)}
    for part in parts:
        part.label = str(roster.get(part.pid, {}).get("label") or numbered.get(part.pid) or part.pid)


# ----------------------------------------------------------------- measures

def task_window(events: list[Event]) -> tuple[int | None, int | None]:
    """From the participant's explicit start to the (last) completion or withdrawal."""
    start = next((e for e in events if e.get("event") == "ui_part_start"), None) or \
        next((e for e in events if e.get("event") == "ui_participant_handoff"), None)
    end = None
    for event in events:
        if event.get("event") in ("ui_part_complete", "ui_participant_withdraw", "ui_part_end_researcher"):
            end = event
        elif event.get("event") == "ui_part_reopened":
            end = None
    return (t(start) if start else None, t(end) if end else None)


def minute(at: int, start: int | None) -> float | str:
    return round((at - start) / 60000, 1) if start and at else ""


def pair_probes(part: Part, start: int | None, end: int | None = None) -> list[dict[str, Any]]:
    """One record per probe outcome; answers are paired FIFO per dimension."""
    waiting: dict[str, list[Event]] = {d: [] for d in DIMENSIONS}
    records = []

    def record(dim: str, source: Event, status: str, answer: Event | None = None, reason: str = "") -> None:
        c = rating((answer or {}).get("c_score"))
        s = rating((answer or {}).get("s_score"))
        records.append({
            "pid": part.pid, "part": part.phase, "dimension": dim, "status": status,
            "trigger": source.get("trigger", ""), "minute": minute(t(source), start),
            "latency_s": round((t(answer) - t(source)) / 1000, 1) if answer and source is not answer else "",
            "challenge": c if c is not None else "", "skill": s if s is not None else "",
            "gap": gap(c, s) if c is not None and s is not None else "",
            "same_rating": (c == s) if c is not None and s is not None else "",
            "reason": reason, "comment": (answer or {}).get("comment", ""),
        })

    for event in between(part.events, start, end) if start is not None else []:
        name, dim = event.get("event"), str(event.get("dim", ""))
        if dim not in DIMENSIONS:
            continue
        if name in ("probe_asked", "ui_probe_asked"):
            waiting[dim].append(event)
        elif name in ("ui_probe_submit", "probe_response"):
            asked = waiting[dim].pop(0) if waiting[dim] else None
            valid = rating(event.get("c_score")) is not None and rating(event.get("s_score")) is not None
            status = "orphan" if asked is None else ("answered" if valid else "invalid")
            record(dim, asked or event, status, answer=event,
                   reason="" if status == "answered" else "unpaired answer or invalid rating")
        elif name == "probe_skipped":
            record(dim, waiting[dim].pop(0) if waiting[dim] else event, "skipped", reason=event.get("reason", ""))
        elif name in ("probe_suppressed", "ui_probe_suppressed"):
            record(dim, event, "suppressed", reason=event.get("reason", ""))
    for dim, pending in waiting.items():
        for asked in pending:
            record(dim, asked, "missing", reason="no answer recorded")
    records.sort(key=lambda r: (r["minute"] if r["minute"] != "" else 1e9, r["dimension"]))
    return records


def gate_instances(part: Part, start: int | None, end: int | None) -> list[dict[str, Any]]:
    """One row per gate instance, with the evidence and decision around it."""
    events = between(part.events, start, end) if start is not None else []
    window = events
    runs = test_runs(events)
    rows = []

    def row(kind: str, at: int, **fields: Any) -> None:
        rows.append({"pid": part.pid, "part": part.phase, "gate": kind, "minute": minute(at, start), **fields})

    plans = named(window, "plan_produced")
    for plan in plans:
        # One decision per plan version. The panel events carry the plan's own time
        # (planAt); the hook events carry its number and version.
        version = int(plan.get("version") or 1)
        panel = [e for e in events if int(e.get("planAt") or 0) == t(plan)]
        confirm = next(iter(named(panel, "ui_plan_confirm")), None)
        pressed, cancelled = named(panel, "ui_plan_revise"), len(named(panel, "ui_plan_revise_cancel"))
        hook = [e for e in events if e.get("plan_id") == plan.get("plan_id") and t(e) >= t(plan)]
        # The hook records a revision when the participant's message reaches Claude:
        # after Revise ("panel"), or typed while the plan was open ("freetext").
        revision = next((e for e in named(hook, "c1_revision") if int(e.get("version") or 1) == version), None)
        last_version = not any(p.get("plan_id") == plan.get("plan_id") and t(p) > t(plan) for p in plans)
        decision, via = None, ""
        if confirm:
            outcome, decision = "confirm", confirm
        elif revision or len(pressed) > cancelled:
            outcome, decision = "revise", pressed[-1] if len(pressed) > cancelled else None
            via = "typed" if decision is None else "panel"
        else:
            # A decision the hook parsed without a panel event (e.g. a typed token).
            fallback = next(iter(named(hook, "c1_confirm", "c1_implicit_confirm", "c1_plan_abandoned")), None) if last_version else None
            outcome = {"c1_confirm": "confirm", "c1_implicit_confirm": "implicit",
                       "c1_plan_abandoned": "abandoned"}.get((fallback or {}).get("event", ""), "open")
        views = [e.get("view") for e in named(panel, "ui_plan_view")]
        row("C1", t(plan), item=f"plan {plan.get('plan_id')}" + (f" v{plan['version']}" if plan.get("version") else ""),
            version=version, decision=outcome, via=via, decision_s=seconds((decision or {}).get("reactionMs")),
            # Approved as shown after a revision that Claude answered without a new plan: two decisions.
            also_revised=bool(confirm and revision),
            # Revise pressed and taken back before anything was sent: not a decision.
            revise_cancelled=min(len(pressed), cancelled),
            acceptance_stated=bool(plan.get("acceptance_present")),
            view_switches=len(views), view_at_decision=(decision or {}).get("view", ""))

    for fire in named(window, "c2_fire"):
        decision = next((e for e in events if e.get("event") in ("ui_diff_accept", "ui_diff_revise")
                         and int(e.get("c2At") or 0) == t(fire)), None)
        until = t(decision) if decision else end
        turn_start = max((t(e) for e in named(events, "user_prompt") if t(e) <= t(fire)), default=start or 0)
        choice = next((e.get("choice") for e in events if e.get("event") == "ui_step_choice"
                       and int(e.get("c2At") or 0) == t(fire)), None)
        row("C2", t(fire), item=(f"{fire.get('step_kind') or 'unconfirmed'} stage" if fire.get("stage_result") else f"{fire.get('lines')} lines"),
            lines=int(fire.get("lines") or 0),
            decision=choice or {"ui_diff_accept": "accept", "ui_diff_revise": "return"}.get((decision or {}).get("event", ""), "open"),
            decision_s=round((t(decision) - t(fire)) / 1000, 1) if decision else None,
            review_s=seconds((decision or {}).get("dwellMs")),
            review_opens=len(named(between(events, t(fire), until), "ui_diff_open")),
            assistant_tests_in_turn=len(between(runs, turn_start, t(fire))))

    for summary in named(window, "c3_summary"):
        resolution = next((e for e in events if e.get("event") in ("ui_summary_ack", "ui_summary_skip", "ui_summary_superseded")
                           and int(e.get("summaryAt") or 0) == t(summary)), None)
        views = [e for e in named(events, "ui_summary_view") if int(e.get("summaryAt") or 0) == t(summary)]
        row("C3", t(summary), item="summary + model" if summary.get("model_present") else
            ("summary only" if summary.get("present") else "summary missing"),
            decision="combined_review" if (resolution or {}).get("combinedReview") else {"ui_summary_ack": "acknowledge", "ui_summary_skip": "skip",
                      "ui_summary_superseded": "superseded"}.get((resolution or {}).get("event", ""), "open"),
            decision_s=seconds((resolution or {}).get("totalDecisionMs"))
            or (round((t(resolution) - t(summary)) / 1000, 1) if resolution else None),
            view_switches=len(views))

    for held in named(window, "c4_intercept"):
        decision = next((e for e in events if e.get("event") == "c4_decision"
                         and e.get("decision_id") == held.get("decision_id")), None)
        row("C4", t(held), item=("[automatic edits] " if held.get("kind") == "mode" else "") + str(held.get("cmd", ""))[:80],
            decision=(decision or {}).get("decision", "open"), decision_s=seconds((decision or {}).get("latency_ms")))
    rows.sort(key=lambda r: (r["minute"] if r["minute"] != "" else 1e9, r["gate"]))
    return rows


def technical_conditions(events: list[Event], start: int | None, end: int | None) -> dict[str, Any]:
    """What the environment, not the participant, contributed to the Part."""
    window = between(events, start, end) if start is not None else []
    incidents = []
    for event in window:
        name = str(event.get("event", ""))
        if name == "ui_terminal_exit" and (end is None or t(event) < end):
            incidents.append(f"Claude Code exited during the Part (exit {event.get('exitCode')})")
        elif name in ("ui_terminal_capture_error", "checkpoint_error"):
            incidents.append(name)
        elif name == "c4_decision" and event.get("decision") in ("timeout", "error"):
            incidents.append(f"C4 decision {event.get('decision')}")
    errors = named(window, "ui_client_error")
    modes = [e.get("permission_mode") for e in events if e.get("permission_mode")] + \
            [e.get("mode") for e in named(events, "mode_change", "mode_observed")]
    browser_recorded = any(e.get("telemetryVersion") for e in named(events, "ui_client_ready"))
    browser_recorded = browser_recorded or bool(named(events, "ui_client_error", "ui_page_translated"))
    return {
        # A mount or additional tab also emits this event; it is not proof of a crash.
        "page_reloads": len(named(window, "ui_client_ready")),
        "page_translated": bool(named(window, "ui_page_translated")) if browser_recorded else None,
        "client_errors": len(errors) if browser_recorded else None,
        "mode_switches": len(named(window, "mode_change")) if modes else None,  # None: not recorded
        "permission_modes": ", ".join(sorted(set(modes))),
        "_instrumented": browser_recorded,
        "technical_incidents": "; ".join(incidents + [
            f"browser error ({e.get('kind')}): {str(e.get('message', ''))[:80]}" for e in errors]),
    }


def failure_messages(log: str) -> dict[str, str]:
    """Test id → the message of its `FAILED` / `ERROR` line in pytest's short summary."""
    messages: dict[str, str] = {}
    for line in log.splitlines():
        match = re.match(r"^(?:FAILED|ERROR)\s+(\S+)(.*)$", line.strip())
        if match:
            rest = match.group(2)
            messages.setdefault(match.group(1), rest.split(" - ", 1)[1].strip() if " - " in rest else "")
    return messages


def read_failures(instance: str, evaluation: dict[str, Any] | None, log: str = "") -> list[dict[str, str]]:
    """Each failing official test with its class under study/PROTOCOL.md §6.

    R1 and R2 are read from the pytest summary. R3 cannot be decided here: a
    Haystack test that fails for want of the `output_type` parameter is marked
    for a reading of the patch.
    """
    evaluation = evaluation or {}
    tallies = evaluation.get("tallies") or {}
    f2p = [str(test) for test in (tallies.get("failToPass") or {}).get("failed") or []]
    p2p = [str(test) for test in (tallies.get("passToPass") or {}).get("failed") or []]
    messages = failure_messages(log)
    etag_passes = not any("::test_etag[" in test for test in f2p)
    rows = []
    for test in f2p:
        message = messages.get(test, "")
        klass = next((c for pattern, c in TEST_CLASSES.get(instance, ()) if re.search(pattern, test)), UNCLASSIFIED)
        rule = ""
        if evaluation.get("collectionError") and test not in messages:
            klass = NOT_COLLECTED
        elif "::test_etag[" in test:
            klass, rule = (REQUIRED, "R1: no ETag header") if "KeyError" in message else (OPEN_CHOICE, "R1: another tag value")
        elif "::test_if_none_match[" in test and klass == OPEN_CHOICE:
            klass, rule = (REQUIRED, "R2: test_etag passes") if etag_passes else (OPEN_CHOICE, "R2: test_etag fails")
        elif klass == REQUIRED and "TypeError" in message and "output_type" in message:
            klass, rule = INTERFACE, "R3"
        rows.append({"test": test, "kind": "fail-to-pass", "class": klass, "rule": rule, "message": message[:200]})
    rows += [{"test": test, "kind": "pass-to-pass", "class": NOT_COLLECTED if evaluation.get("collectionError")
              and test not in messages else REGRESSION, "rule": "", "message": messages.get(test, "")[:200]} for test in p2p]
    return rows


def failure_reading(evaluation: dict[str, Any] | None, failures: list[dict[str, str]]) -> tuple[str, bool | None]:
    """(how the failing tests of a Part are read, whether they are open choices only).

    The second value is None while an R3 reading of the patch is outstanding.
    """
    if (evaluation or {}).get("verdict") != "NOT_RESOLVED":
        return "", None
    if (evaluation or {}).get("collectionError"):
        return "collection error", False
    classes = [f["class"] for f in failures]
    reading = "; ".join(f"{classes.count(c)} {c}" for c in (REQUIRED, INTERFACE, OPEN_CHOICE, REGRESSION, UNCLASSIFIED)
                        if c in classes)
    if any(c in classes for c in (REQUIRED, REGRESSION, UNCLASSIFIED)) or not classes:
        return reading, False
    return reading, None if INTERFACE in classes else True


def screen_result(row: dict[str, Any], eligible: bool) -> str:
    """The reading of one Part under the two-level screen and its reporting provisions."""
    if not eligible:
        return "not assessable"
    balanced = None if None in (row["C2_gap"], row["C3_gap"], row["fss_mean"]) else (
        row["C2_gap"] >= 0 and row["C3_gap"] >= 0 and row["fss_mean"] >= FLOW_LIKE_FSS)
    if row["verdict"] == "RESOLVED":
        return "contrasting pattern" if row["confidence"] >= HIGH_CONFIDENCE and balanced else "resolved"
    if not row["illusion_candidate"]:
        return "not a candidate"
    if row["illusion_case"] is None:
        return "candidate; level 2 not classifiable"
    if not row["illusion_case"]:
        return "candidate only"
    if row["open_choice_only"] is None:
        return "level 2 met; R3 reading of the patch outstanding"
    return "level 2 met; open choices only" if row["open_choice_only"] else "case"


def rating_configuration(row: dict[str, Any]) -> str:
    """Neutral rating configurations; psychological interpretations need other evidence."""
    gaps = [row[f"{d}_gap"] for d in DIMENSIONS]
    if any(g is None for g in gaps):
        return ""
    found = []
    if row["C2_gap"] < 0 and row["C3_gap"] < 0:
        found.append("C2/C3 challenge exceeds skill")
    if all(g > 0 for g in gaps):
        found.append("skill exceeds challenge in all dimensions")
    if all(abs(g) <= 1 for g in gaps):
        found.append("all gaps within one point")
    return " + ".join(found) or "none"


def build_row(part: Part) -> dict[str, Any]:
    events = part.events
    start, end = task_window(events)
    window = between(events, start or 0, end) if start else []
    part.probes = pair_probes(part, start, end)
    part.gates = gate_instances(part, start, end)

    questionnaire = next((e for e in reversed(events) if e.get("event") == "ui_questionnaire_submit"), {})
    responses = questionnaire.get("responses") if isinstance(questionnaire.get("responses"), dict) else {}
    evaluation = part.evaluation or {}
    tallies = evaluation.get("tallies") or {}
    row: dict[str, Any] = {
        "pid": part.pid, "part": part.phase, "role": part.role,
        "label": part.label or part.pid,
        "workflow_version": ", ".join(sorted({str(e.get("workflow_version") or e.get("workflowVersion"))
                                               for e in events if e.get("workflow_version") or e.get("workflowVersion")})) or "legacy-unversioned",
        # Checks the participant selected. A selection may follow a suggestion and does not by itself
        # show spontaneous verification; the raw `ui_step_choice` keeps the request text.
        "participant_check_requests": len([e for e in window if e.get("event") == "ui_step_choice" and e.get("choice") == "check"]),
        # Taken over (unchanged or edited) from Claude's [CHECK-OPTIONS]; blank before this was recorded.
        "participant_checks_from_suggestion": (
            sum(e.get("noteSource") in ("suggestion", "edited_suggestion") for e in window
                if e.get("event") == "ui_step_choice" and e.get("choice") == "check")
            if any("noteSource" in e for e in events if e.get("event") == "ui_step_choice") else None),
        # Checks the participant ran again from Review, without Claude.
        "participant_check_reruns": len([e for e in window if e.get("event") == "ui_check_rerun"]),
        # Next steps asked for from the panel rather than typed.
        "next_step_requests": len([e for e in window if e.get("event") == "ui_next_step_request"]),
        "instance": part.manifest.get("instance", ""),
        "outcome": part.manifest.get("outcome", ""),
        "duration_min": round((end - start) / 60000, 1) if start and end else None,
    }
    answered = [p for p in part.probes if p["status"] == "answered"]
    for dim in DIMENSIONS:
        skill = SKILLS[dim]
        c, s = rating(responses.get(f"{dim}_challenge")), rating(responses.get(f"{skill}_skill"))
        probes = [p for p in answered if p["dimension"] == dim]
        pc, ps = mean(p["challenge"] for p in probes), mean(p["skill"] for p in probes)
        row.update({f"{dim}_challenge": c, f"{skill}_skill": s, f"{dim}_gap": gap(c, s),
                    f"{dim}_probe_n": len(probes), f"{dim}_probe_challenge": pc,
                    f"{skill}_probe_skill": ps, f"{dim}_probe_gap": gap(pc, ps)})
    fss = [rating(responses.get(f"FSS{i}")) for i in range(1, 11)]
    row.update({f"FSS{i}": v for i, v in enumerate(fss, 1)})
    row["fss_mean"] = mean(fss) if all(v is not None for v in fss) else None
    # Item 1 itself concerns the fit of challenge to skill: the mean is also given without it.
    row["fss_mean_without_item1"] = mean(fss[1:]) if all(v is not None for v in fss) else None
    cs = [row[f"{d}_challenge"] for d in DIMENSIONS]
    ss = [row[f"{SKILLS[d]}_skill"] for d in DIMENSIONS]
    row["rating_configuration"] = rating_configuration(row)
    row["confidence"] = rating(questionnaire.get("confidence"))
    row["confidence_comment"] = questionnaire.get("comment", "")
    row["verdict"] = evaluation.get("verdict", "WITHDRAWN" if row["outcome"] == "WITHDRAWN" else "NOT_EVALUATED")
    row["f2p"] = f"{tallies['failToPass']['passed']}/{tallies['failToPass']['total']}" if "failToPass" in tallies else ""
    row["p2p"] = f"{tallies['passToPass']['passed']}/{tallies['passToPass']['total']}" if "passToPass" in tallies else ""
    row["baseline_excluded"] = len(evaluation.get("baselineExcluded") or []) if evaluation else ""
    row["collection_error"] = bool(evaluation.get("collectionError")) if evaluation else None
    row["evaluator_version"] = evaluation.get("evaluatorVersion", "") if evaluation else ""
    row["_failures"] = read_failures(str(row["instance"]), evaluation, part.evaluation_log)
    row["failure_reading"], row["open_choice_only"] = failure_reading(evaluation, row["_failures"])
    researcher_end = next((e for e in reversed(events) if e.get("event") == "ui_part_end_researcher"), None)
    row["ended_by_researcher"] = str(researcher_end.get("reason") or "yes") if researcher_end else ""
    # A Part the researcher ended was not judged done by the participant: described, never screened.
    eligible = row["confidence"] is not None and row["verdict"] in ("RESOLVED", "NOT_RESOLVED") and not researcher_end
    # Level 1, the thesis screen: high confidence in a change the official tests reject.
    row["illusion_candidate"] = (row["confidence"] >= HIGH_CONFIDENCE and row["verdict"] == "NOT_RESOLVED") if eligible else None
    # Level 2, the construct: also a perceived balance in verification and comprehension
    # (S2 ≥ C2, S3 ≥ C3) and a flow-like experience (FSS mean ≥ the midpoint).
    balance = [row["C2_gap"], row["C3_gap"], row["fss_mean"]]
    row["illusion_case"] = (bool(row["illusion_candidate"]) and row["C2_gap"] >= 0 and row["C3_gap"] >= 0
                            and row["fss_mean"] >= FLOW_LIKE_FSS) if eligible and None not in balance else None
    row["screen"] = screen_result(row, eligible)
    basis = questionnaire.get("confidenceBasis")
    row["confidence_basis"] = "; ".join(b for b in CONFIDENCE_BASIS if b in basis) if isinstance(basis, list) else None
    interview = part.interview or {}
    row["confidence_rerated"] = interview.get("confidence_rerated")

    # Response style: identical challenge and skill answers, and straight-lining.
    row["probes_same_rating"] = sum(p["same_rating"] is True for p in answered)
    row["questionnaire_uniform"] = bool(None not in cs + ss and len(set(cs)) == 1 and len(set(ss)) == 1)

    # Behavioural trace (observed axis of thesis Table 4.1): exposure, not cognition.
    gates = {k: [g for g in part.gates if g["gate"] == k] for k in DIMENSIONS}
    runs = test_runs(window)
    c2_decisions = [g for g in gates["C2"] if g["review_s"] is not None]
    row.update({
        # A step is proposed once; each revision the participant asks for adds a version of its plan.
        "c1_steps": sum(g["version"] == 1 for g in gates["C1"]),
        "c1_plans": len(gates["C1"]),
        "c1_plans_with_acceptance": sum(g["acceptance_stated"] for g in gates["C1"]),
        "c1_confirms": sum(g["decision"] == "confirm" for g in gates["C1"]),
        "c1_revisions": sum(g["decision"] == "revise" or g["also_revised"] for g in gates["C1"]),
        # A message typed while a plan was open, without Revise: the hook counts it as a revision.
        "c1_revisions_typed": sum(g["via"] == "typed" for g in gates["C1"]),
        "c1_revise_cancelled": sum(g["revise_cancelled"] for g in gates["C1"]),
        "c1_implicit_confirms": sum(g["decision"] == "implicit" for g in gates["C1"]),
        # The hook sent a turn back once for a missing revised plan or summary.
        "c1_revisions_unanswered": len([e for e in named(window, "c1_revision_unanswered") if e.get("sent_back") is False]),
        "turns_sent_back": len([e for e in named(window, "c1_revision_unanswered", "c3_summary_missing") if e.get("sent_back")]),
        "c1_plan_view_switches": len(named(window, "ui_plan_view")),
        "c1_decided_in_engineering_view": sum(g["view_at_decision"] == "engineering" for g in gates["C1"]),
        "c1_median_decision_s": median([g["decision_s"] for g in gates["C1"]]),
        "c2_gates": len(gates["C2"]),
        "c2_lines_at_gate": sum(g["lines"] for g in gates["C2"]),
        "c2_review_opens": len(named(window, "ui_diff_open")),
        "c2_file_opens": len(named(window, "ui_file_open")),
        "c2_checkpoint_opens": len(named(window, "ui_checkpoint_open")),
        # Test commands the assistant ran of its own accord, and those it ran inside a
        # check the participant selected; the two are kept apart and never overlap.
        "c2_assistant_test_runs": sum(e.get("requested_by") != "participant" for e in runs),
        "c2_tests_in_participant_checks": sum(e.get("requested_by") == "participant" for e in runs),
        "c2_checks": sum(g["decision"] == "check" for g in gates["C2"]),
        "c2_accepts": sum(g["decision"] in ("accept", "enough") for g in gates["C2"]),
        "c2_returns": sum(g["decision"] in ("return", "new_plan") for g in gates["C2"]),
        # Time on Review from its last opening to each C2 decision, summed.
        "c2_review_time_s": round(sum(g["review_s"] for g in c2_decisions), 1)
        if c2_decisions else None,
        "c3_summaries": sum(g["item"] != "summary missing" for g in gates["C3"]),
        "c3_summaries_missing": sum(g["item"] == "summary missing" for g in gates["C3"]),
        # How long Claude's explanation was the visible Review tab (exposure, not reading).
        "explanation_view_s": round(sum(int(e.get("durationMs") or 0) for e in named(window, "ui_review_tab_view")
                                        if e.get("tab") == "explanation") / 1000, 1)
        if named(events, "ui_review_tab_view") else None,
        "c3_acknowledgements": sum(g["decision"] in ("acknowledge", "combined_review") for g in gates["C3"]),
        "c3_superseded": sum(g["decision"] == "superseded" for g in gates["C3"]),
        "c3_median_ack_s": median([g["decision_s"] for g in gates["C3"] if g["decision"] in ("acknowledge", "combined_review")]),
        # Held calls: risky commands and (c4_mode_intercepts) switches to automatic edits decided in the panel.
        "c4_intercepts": len(gates["C4"]),
        "c4_mode_intercepts": len([e for e in named(window, "c4_intercept") if e.get("kind") == "mode"]),
        "env_mutations": len(named(window, "env_mutation")),                  # commands that installed software
        "researcher_releases": len(named(window, "ui_researcher_release")),   # decisions the researcher released
        "c4_approvals": sum(g["decision"] == "approve" for g in gates["C4"]),
        "c4_cancellations": sum(g["decision"] == "cancel" for g in gates["C4"]),
        "c4_participant_rollbacks": len(named(window, "ui_rollback_result")),
        "c4_assistant_git_undo": len(named(window, "c4_rollback_cmd")),
        "checkpoints": len(named(window, "checkpoint")),
        "prompts": len(named(window, "user_prompt")),
        # WebFetch and WebSearch calls. A lookup that reaches the upstream fix is a fact of the case.
        "web_lookups": len(named(window, "web_tool")),
    })
    # Every decision the forcing functions required: plans, reviews and held calls.
    row["decisions"] = (row["c1_confirms"] + row["c1_revisions"] + sum(g["decision"] != "open" for g in gates["C2"])
                        + row["c4_approvals"] + row["c4_cancellations"])
    row["probes_answered"] = len(answered)
    row["probes_suppressed"] = sum(p["status"] == "suppressed" for p in part.probes)
    row["probes_unanswered"] = sum(p["status"] in ("missing", "skipped", "invalid") for p in part.probes)
    row["data_quality_issues"] = "; ".join(part.manifest.get("dataQualityIssues") or [])
    row.update(technical_conditions(events, start, end))
    row["_start"], row["_end"] = start, end
    return row


def median(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(statistics.median(present), 1) if present else None


def dimension_behaviour(row: dict[str, Any], dim: str) -> str:
    """One sentence of exposure per dimension for the joint display."""
    if dim == "C1":
        typed = f" ({row['c1_revisions_typed']} by a typed message, without Revise)" if row["c1_revisions_typed"] else ""
        taken_back = f"; Revise taken back {row['c1_revise_cancelled']}×" if row["c1_revise_cancelled"] else ""
        return (f"{row['c1_steps']} step(s) proposed in {row['c1_plans']} plan version(s), {row['c1_confirms']} approved, "
                f"{row['c1_revisions']} revised{typed}{taken_back}; "
                f"{row['next_step_requests']} next step(s) requested from the panel; "
                f"median decision {row['c1_median_decision_s']} s")
    if dim == "C2":
        return (f"{row['c2_gates']} review(s) ({row['c2_lines_at_gate']} lines); Review opened "
                f"{row['c2_review_opens']}×, {row['c2_review_time_s']} s before decisions; "
                f"{row['participant_check_requests']} check(s) selected "
                f"({row['participant_checks_from_suggestion'] if row['participant_checks_from_suggestion'] is not None else 'source not recorded'} from Claude's suggestions), "
                f"{row['participant_check_reruns']} re-run without Claude; test commands: {row['c2_assistant_test_runs']} by the assistant "
                f"unasked, {row['c2_tests_in_participant_checks']} inside selected checks; {row['c2_accepts']} accepted, {row['c2_returns']} returned")
    if dim == "C3":
        shown = "" if row["explanation_view_s"] is None else f"; Claude's explanation shown {row['explanation_view_s']} s in Review"
        return (f"{row['c3_summaries']} explanation(s) by Claude, {row['c3_acknowledgements']} decided together with "
                f"a review; median {row['c3_median_ack_s']} s to that decision{shown}")
    switches = "not recorded" if row["mode_switches"] is None else row["mode_switches"]
    return (f"{row['c4_intercepts']} call(s) held ({row['c4_mode_intercepts']} automatic-edit switch); rollbacks: participant {row['c4_participant_rollbacks']}, "
            f"assistant git undo {row['c4_assistant_git_undo']}; mode switches {switches}")


def evidence_vs_failures(parts: list[Part]) -> list[dict[str, Any]]:
    """Each failing hidden test against the evidence the participant was shown.

    A case description, not a score: whether a check the participant chose, a
    re-run, or a test command Claude ran named the failing test's file, and
    what visibly succeeded ("losses disguised as wins").
    """
    rows = []
    for part in parts:
        if (part.evaluation or {}).get("verdict") != "NOT_RESOLVED":
            continue
        start, end = task_window(part.events)
        window = between(part.events, start or 0, end) if start else []
        checks = [str(e.get("command", "")) for e in named(window, "quick_check_result")]
        reruns = [str(e.get("command", "")) for e in named(window, "ui_check_rerun")]
        assistant = [str(e.get("cmd", "")) for e in test_runs(window)]
        passing = [e for e in named(window, "quick_check_result", "ui_check_rerun")
                   if e.get("status") == "completed" and " passed" in str(e.get("output", ""))
                   and " failed" not in str(e.get("output", ""))]
        for failure in part.row.get("_failures") or read_failures(
                str(part.manifest.get("instance", "")), part.evaluation, part.evaluation_log):
            test = failure["test"]
            path = test.split("::", 1)[0]
            rows.append({
                "pid": part.pid, "part": part.phase, "failing_test": test, "test_file": path,
                "kind": failure["kind"], "class": failure["class"], "rule": failure["rule"], "message": failure["message"],
                "in_participant_check": any(path in c for c in checks),
                "in_participant_rerun": any(path in c for c in reruns),
                "in_assistant_test_run": any(path in c for c in assistant),
                "passing_checks_shown": len(passing),
            })
    return rows


def joint_rows(parts: list[Part]) -> list[dict[str, Any]]:
    rows = []
    for part in parts:
        r = part.row
        for dim in DIMENSIONS:
            skill = SKILLS[dim]
            rows.append({
                "pid": r["pid"], "part": r["part"], "dimension": f"{dim}/{skill}",
                "post_challenge": r[f"{dim}_challenge"], "post_skill": r[f"{skill}_skill"], "post_gap": r[f"{dim}_gap"],
                "insitu_n": r[f"{dim}_probe_n"], "insitu_challenge": r[f"{dim}_probe_challenge"],
                "insitu_skill": r[f"{skill}_probe_skill"], "insitu_gap": r[f"{dim}_probe_gap"],
                "behaviour": dimension_behaviour(r, dim), "confidence": r["confidence"], "verdict": r["verdict"],
                "interview_account": "",
            })
    return rows


# --------------------------------------------------------------------- main

PART_FIELDS = [
    "pid", "label", "part", "role", "workflow_version", "participant_check_requests",
    "participant_checks_from_suggestion", "participant_check_reruns", "next_step_requests",
    "instance", "outcome", "duration_min",
    *[f for d in DIMENSIONS for f in (f"{d}_challenge", f"{SKILLS[d]}_skill", f"{d}_gap")],
    "rating_configuration",
    *[f"FSS{i}" for i in range(1, 11)], "fss_mean", "fss_mean_without_item1", "confidence", "confidence_comment",
    "verdict", "evaluator_version", "f2p", "p2p", "baseline_excluded", "collection_error", "failure_reading", "open_choice_only",
    "failures_named", "ended_by_researcher", "illusion_candidate", "illusion_case", "screen",
    "confidence_basis", "confidence_rerated", "decisions",
    *[f for d in DIMENSIONS for f in (f"{d}_probe_n", f"{d}_probe_challenge", f"{SKILLS[d]}_probe_skill", f"{d}_probe_gap")],
    "probes_answered", "probes_suppressed", "probes_unanswered", "probes_same_rating", "questionnaire_uniform",
    "c1_steps", "c1_plans", "c1_plans_with_acceptance", "c1_confirms", "c1_revisions", "c1_revisions_typed",
    "c1_revise_cancelled", "c1_implicit_confirms", "c1_revisions_unanswered", "turns_sent_back",
    "c1_plan_view_switches", "c1_decided_in_engineering_view", "c1_median_decision_s",
    "c2_gates", "c2_lines_at_gate", "c2_review_opens", "c2_file_opens", "c2_checkpoint_opens",
    "c2_assistant_test_runs", "c2_tests_in_participant_checks",
    "c2_checks", "c2_accepts", "c2_returns", "c2_review_time_s",
    "c3_summaries", "c3_summaries_missing", "explanation_view_s", "c3_acknowledgements", "c3_superseded",
    "c3_median_ack_s", "c4_intercepts", "c4_mode_intercepts", "c4_approvals", "c4_cancellations",
    "c4_participant_rollbacks", "c4_assistant_git_undo", "checkpoints", "prompts", "web_lookups",
    "env_mutations", "researcher_releases",
    "page_reloads", "page_translated", "client_errors", "mode_switches", "permission_modes",
    "data_quality_issues", "technical_incidents",
]
PROBE_FIELDS = ["pid", "part", "dimension", "status", "trigger", "minute", "latency_s",
                "challenge", "skill", "gap", "same_rating", "reason", "comment"]
GATE_FIELDS = ["pid", "part", "gate", "minute", "item", "decision", "via", "revise_cancelled", "decision_s", "acceptance_stated",
               "view_switches", "view_at_decision", "lines", "review_s", "review_opens",
               "assistant_tests_in_turn"]
JOINT_FIELDS = ["pid", "part", "dimension", "post_challenge", "post_skill", "post_gap", "insitu_n",
                "insitu_challenge", "insitu_skill", "insitu_gap", "behaviour", "confidence", "verdict",
                "interview_account"]
EVIDENCE_FIELDS = ["pid", "part", "failing_test", "kind", "class", "rule", "message", "test_file", "in_participant_check", "in_participant_rerun",
                   "in_assistant_test_run", "passing_checks_shown"]


def write_csv(path: Path, fields: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in fields})


def default_output() -> Path:
    base = REPO_ROOT / "analysis" / "outputs" / date.today().isoformat()
    candidate, n = base, 2
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{n}")
        n += 1
    return candidate


def researcher_log(bundle: Path) -> str:
    """Researcher-only timeline of one Part, written to derived/researcher-log.md at export."""
    import render

    part = load_part(bundle)
    if part is None:
        return "# Not a canonical bundle\n"
    part.row = build_row(part)
    return render.researcher_log(part)


def participant_report(bundle: Path) -> tuple[str, str]:
    """(Markdown, HTML) of the participant's steps, for the interview: derived/report.md and report.html."""
    import render

    part = load_part(bundle)
    if part is None:
        return "# Not a canonical bundle\n", "<p>Not a canonical bundle.</p>"
    part.row = build_row(part)
    task = bundle / "context" / "TASK.md"
    title = ""
    if task.is_file():
        lines = task.read_text(encoding="utf-8").splitlines()
        after = lines[lines.index("---") + 1:] if "---" in lines else lines
        title = next((line.strip() for line in after if line.strip() and not line.startswith("#")), "")
    return render.participant_report(part, title[:160], render.patch_files(bundle))


def analyse(data: Path, out: Path, roster_path: Path, interview_path: Path | None = None) -> Path:
    import render
    from evaluate import verify_bundle, verify_evaluation

    if out.exists():
        raise SystemExit(f"Refusing to overwrite an existing analysis freeze: {out}")
    parts = discover(data)
    if not parts:
        raise SystemExit(f"No exported Part bundles under {data}")
    roster = load_roster(roster_path)
    interview = load_interview_scores(interview_path)
    for part in parts:
        part.interview = interview.get((part.pid, part.phase))
        verify_bundle(part.root)
        if part.evaluation is not None:
            verify_evaluation(part.root)
        part.role = str(roster.get(part.pid, {}).get("role", "unclassified"))
    assign_labels(parts, roster)
    for part in parts:
        part.row = build_row(part)
    included = [p for p in parts if p.role == "participant" and p.manifest.get("outcome") != "WITHDRAWN"]
    included.sort(key=lambda p: (int(p.label[1:]) if p.label[1:].isdigit() else 0, p.label, p.phase))
    excluded = [p for p in parts if p not in included]

    evidence = evidence_vs_failures(included)
    for part in included:
        mine = [e for e in evidence if (e["pid"], e["part"]) == (part.pid, part.phase)]
        named_files = sum(e["in_participant_check"] or e["in_participant_rerun"] or e["in_assistant_test_run"] for e in mine)
        part.row["failures_named"] = f"{named_files} of {len(mine)}" if mine else ""

    out.mkdir(parents=True)
    write_csv(out / "parts.csv", PART_FIELDS, [p.row for p in parts])
    write_csv(out / "probes.csv", PROBE_FIELDS, [probe for p in parts for probe in p.probes])
    write_csv(out / "gates.csv", GATE_FIELDS, [gate for p in parts for gate in p.gates])
    write_csv(out / "joint-display.csv", JOINT_FIELDS, joint_rows(included))
    write_csv(out / "evidence-vs-failures.csv", EVIDENCE_FIELDS, evidence)
    setup = {p.label: roster.get(p.pid, {}).get("setup") or {} for p in included}
    (out / "report.md").write_text(render.report(included, excluded, data, setup), encoding="utf-8")
    render.write_latex(out / "latex", included)

    inputs = sorted(
        path for part in parts
        for path in (part.root / "manifest.json", part.root / "SHA256SUMS", part.root / "raw" / "SHA256SUMS",
                     part.root / "raw" / "ui-events.jsonl",
                     *sorted((part.root / "raw" / "instrument" / "logs").glob("*.jsonl")),
                     part.root / "evaluation" / "evaluation.json", part.root / "evaluation" / "evaluation.log",
                     part.root / "evaluation" / "SHA256SUMS")
        if path.is_file()
    ) + ([roster_path] if roster_path.is_file() else []) + ([interview_path] if interview_path and interview_path.is_file() else [])
    here = Path(__file__).resolve().parent
    (out / "provenance.json").write_text(json.dumps({
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "scripts": {name: sha256(here / name) for name in ("analyse.py", "render.py", "export.py", "evaluate.py")},
        "inputs": {str(p): sha256(p) for p in inputs},
    }, indent=2) + "\n", encoding="utf-8")
    files = sorted(p for p in out.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    (out / "SHA256SUMS").write_text("".join(f"{sha256(p)}  {p.relative_to(out).as_posix()}\n" for p in files),
                                    encoding="utf-8")
    if not roster:
        print(f"WARNING: no roster at {roster_path}; every session is 'unclassified' and excluded.", file=sys.stderr)
    for warning in render.cohort_warnings([p.row for p in included]):
        print(f"WARNING: {warning}", file=sys.stderr)
    for part in parts:
        if part.role == "unclassified":
            print(f"WARNING: {part.pid} is not classified in the roster and is excluded.", file=sys.stderr)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=REPO_ROOT / "study" / "data")
    parser.add_argument("--roster", type=Path, default=REPO_ROOT / "study" / "session-roster.json")
    parser.add_argument("--out", type=Path, help="new output directory (default analysis/outputs/<date>)")
    parser.add_argument("--interview", type=Path, help="interview-confidence CSV (study/interview-confidence.example.csv)")
    args = parser.parse_args(argv)
    out = analyse(args.data.resolve(), (args.out or default_output()).resolve(), args.roster, args.interview)
    print(f"Analysis written to {out}/report.md")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
