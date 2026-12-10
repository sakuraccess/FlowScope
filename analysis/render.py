"""Render the analysis: report.md, the per-Part derived report, LaTeX tables and two TikZ figures for the thesis analysis.

Every number comes from analyse.py; nothing here computes a finding.
"""

from __future__ import annotations

import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from analyse import (DIMENSIONS, DIMENSION_TITLES, FLOW_LIKE_FSS, FSS_ITEMS, HIGH_CONFIDENCE, SKILLS, Part,
                     is_test_command, median, t)

SUPP = "*[supplementary]*"


def fmt(value: Any) -> str:
    if value is None or value == "":
        return "–"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def signed(value: Any) -> str:
    if value is None or value == "":
        return "–"
    return ("+" if value > 0 else "") + fmt(value)


def table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(fmt(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


# ----------------------------------------------------------------- timeline

# Plain names; a dimension code appears only where a rating names its dimension.
GATE_NAMES = {"C1": "Plan", "C2": "Result review", "C3": "Claude's account", "C4": "Command approval"}
LEGEND = ("Codes, where they appear: C1 plan · C2 result review · C3 Claude's account · "
          "C4 command approval (thesis Table 4.1).")
# The pairs of thesis Table 3.1 by their short names, for figure labels (no codes in figures).
PAIR_NAMES = {"C1": "Intent", "C2": "Verification", "C3": "Mental model", "C4": "Process control"}

TIMELINE = {
    "ui_part_start": "Part started",
    "plan_produced": "Plan proposed",
    "ui_plan_view": "Plan view switched",
    "ui_plan_confirm": "Plan approved",
    "ui_plan_revise": "Plan revision requested",
    "ui_plan_revise_cancel": "Plan revision taken back",
    "c1_revision": "Plan revised by a typed message, without Revise",
    "ui_plan_rerequest": "Revised plan requested again from the panel",
    "c1_revision_unanswered": "Revision answered without a new plan",
    "c2_test_run": "Assistant ran tests",
    "c2_fire": "Result ready for review",
    "ui_diff_open": "Review opened",
    "ui_step_choice": "Decision",
    "quick_check_result": "Check evidence",
    "ui_check_rerun": "Participant re-ran a check without Claude",
    "ui_next_step_request": "Participant asked for the next step",
    "ui_diff_revise": "Result returned",
    "c4_intercept": "Held for approval",
    "ui_risk_approve": "Held call approved",
    "ui_risk_cancel": "Held call cancelled",
    "ui_rollback_result": "Participant restored a checkpoint",
    "mode_change": "Permission mode changed",
    "env_mutation": "Software installed",
    "web_tool": "Web lookup",
    "ui_probe_submit": "Rating answered",
    "ui_client_ready": "Page (re)loaded",
    "ui_client_error": "Browser error",
    "ui_page_translated": "Page translated by the browser",
    "ui_researcher_release": "Researcher released a decision",
    "ui_part_end_researcher": "Researcher ended the Part",
    "ui_part_reopened": "Part reopened",
    "ui_part_complete": "Part completed",
    "ui_participant_withdraw": "Withdrawn",
}


def timeline(part: Part) -> list[str]:
    start, end = part.row["_start"], part.row["_end"]
    accepts = {int(e.get("c2At") or 0): e for e in part.events if e.get("event") == "ui_diff_accept"}
    summaries = {e.get("prompt_n"): e for e in part.events if e.get("event") == "c3_summary"}
    choices = {int(e.get("c2At") or 0) for e in part.events if e.get("event") == "ui_step_choice"}
    lines = []
    for event in part.events:
        name = event.get("event")
        at = t(event)
        if not start or at < start or (end and at > end):
            continue
        if name == "ui_diff_accept" and int(event.get("c2At") or 0) not in choices:
            # A legacy review without a stage choice is still a decision.
            lines.append(f"- {(at - start) / 60000:5.1f} min · Review accepted after "
                         f"{fmt(round(float(event.get('dwellMs') or 0) / 1000, 1))} s on Review")
            continue
        if name == "bash" and not event.get("test") and is_test_command(str(event.get("cmd", ""))):
            # A test command that the hook did not flag because it starts with `timeout`.
            lines.append(f"- {(at - start) / 60000:5.1f} min · Assistant ran tests: `{str(event.get('cmd') or '')[:70]}`")
            continue
        if name not in TIMELINE or (name == "c1_revision_unanswered" and event.get("sent_back")) \
                or (name == "c1_revision" and event.get("via") != "freetext"):
            continue
        detail = ""
        label = TIMELINE[name]
        if name == "plan_produced":
            detail = f" (plan {event.get('plan_id')}" + (f", version {event['version']})" if event.get("version") else ")")
        elif name == "c2_fire":
            summary = summaries.get(event.get("prompt_n")) or {}
            account = ("summary and account" if summary.get("model_present") else
                       "summary only" if summary.get("present") else "no summary")
            detail = f" ({event.get('lines')} lines; {account})"
        elif name in ("quick_check_result", "ui_check_rerun"):
            detail = f": {event.get('status')} — `{str(event.get('command', ''))[:100]}`"
        elif name == "ui_step_choice":
            choice = {"enough": "accept the step", "check": "check something", "new_plan": "change something"}.get(
                str(event.get("choice")), str(event.get("choice")))
            accept = accepts.get(int(event.get("c2At") or 0))
            detail = f": {choice}" + (f" ({event['noteSource']})" if event.get("noteSource") else "") + (
                f", after {fmt(round(float(accept.get('dwellMs') or 0) / 1000, 1))} s on Review" if accept else "")
        elif name == "ui_plan_view":
            detail = f" to {event.get('view')}"
        elif name == "ui_plan_confirm":
            detail = f" (in {event.get('view')} view)" if event.get("view") else ""
        elif name == "ui_probe_submit":
            detail = f" ({event.get('dim')}): challenge {event.get('c_score')}, skill {event.get('s_score')}"
        elif name == "c4_intercept":
            label = "Automatic edits held for approval" if event.get("kind") == "mode" else label
            detail = "" if event.get("kind") == "mode" else f": `{str(event.get('cmd') or '')[:70]}`"
        elif name in ("c2_test_run", "ui_risk_approve", "ui_risk_cancel", "env_mutation"):
            detail = f": `{str(event.get('cmd') or event.get('command') or '')[:70]}`"
        elif name == "web_tool":
            detail = f" ({event.get('tool')}{', failed' if event.get('failed') else ''}): {str(event.get('target') or '')[:160]}"
        elif name == "mode_change":
            detail = f": {event.get('previous')} → {event.get('mode')}"
        elif name in ("ui_researcher_release", "ui_part_end_researcher"):
            detail = f": {str(event.get('reason', ''))[:100]}"
        elif name == "ui_client_error":
            detail = f": {str(event.get('message', ''))[:70]}"
        lines.append(f"- {(at - start) / 60000:5.1f} min · {label}{detail}")
    return lines


def case_summary(part: Part) -> str:
    r = part.row
    return (f"Outcome {r['outcome']}; {fmt(r['duration_min'])} min; confidence {fmt(r['confidence'])}; "
            f"verdict {VERDICT.get(str(r['verdict']), r['verdict'])} (fail-to-pass {r['f2p'] or '–'}, "
            f"pass-to-pass {r['p2p'] or '–'}); screen: {r['screen']}.")


def checkpoints(part: Part) -> list[list[Any]]:
    """Where the code changed, with Claude's own one-line account."""
    from analyse import field_value

    start, rows, summary = part.row["_start"], [], ""
    for event in part.events:
        if event.get("event") == "c3_summary" and event.get("summary_text"):
            summary = " ".join(field_value(str(event["summary_text"]), "What changed").split())[:120]
        elif event.get("event") == "checkpoint" and start and t(event) >= start:
            rows.append([round((t(event) - start) / 60000, 1), event.get("n"), summary or "–"])
    return rows


def review_rows(part: Part) -> list[list[Any]]:
    """One row per decision: a stage review and its account are one decision, not two."""
    accounts = {(g["minute"]): g for g in part.gates if g["gate"] == "C3"}
    rows = []
    for g in part.gates:
        if g["gate"] == "C3" and g["decision"] == "combined_review":
            continue
        item = g["item"]
        if g["gate"] == "C2" and g["minute"] in accounts:
            item = f"{item}; {accounts[g['minute']]['item']}"
        rows.append([g["minute"], GATE_NAMES.get(g["gate"], g["gate"]), item, g["decision"], g["decision_s"]])
    return rows


def researcher_log(part: Part) -> str:
    """derived/researcher-log.md: when decisions and ratings happened (no hidden-test data). Never shown to participants."""
    r = part.row
    asked = [p for p in part.probes if p["status"] != "suppressed"]
    suppressed: dict[str, int] = {}
    for p in part.probes:
        if p["status"] == "suppressed":
            suppressed[p["reason"] or "other"] = suppressed.get(p["reason"] or "other", 0) + 1
    out = [
        f"# {r['pid']} · Part {r['part']} · `{r['instance']}`\n",
        f"Outcome **{r['outcome']}**; task time {fmt(r['duration_min'])} min; {r['prompts']} prompts; "
        f"{r['checkpoints']} checkpoints. **Researcher-only**: it names ratings and their dimensions. For looking "
        "back with the participant, use `report.html` (or `report.md`). Derived, lossy summary of `raw/`; the raw "
        "streams are the record.\n",
        LEGEND + "\n",
        "## Decisions\n",
        table(["Minute", "Decision", "Item", "Choice", "Seconds"], review_rows(part))
        if part.gates else "No decision point was reached.",
        "\n## Checkpoints — where the code changed\n",
        table(["Minute", "Checkpoint", "What changed (Claude's summary)"], checkpoints(part))
        if checkpoints(part) else "No checkpoint.",
        "\n## In-situ ratings\n",
        table(["Minute", "Dimension", "Trigger", "Status", "Challenge", "Skill"],
              [[p["minute"], p["dimension"], p["trigger"], p["status"], p["challenge"], p["skill"]] for p in asked])
        if asked else "No rating was asked.",
        ("\nNot asked because of the spacing rules: " + ", ".join(f"{k} {v}" for k, v in sorted(suppressed.items())) + ".")
        if suppressed else "",
        "\n## Timeline\n",
        "\n".join(timeline(part)) or "- (no task events)",
    ]
    issues = part.manifest.get("dataQualityIssues") or []
    if issues or r["technical_incidents"]:
        out += ["\n## Data quality\n", *[f"- {i}" for i in issues],
                *[f"- {i}" for i in r["technical_incidents"].split("; ") if i]]
    return "\n".join(out) + "\n"


# ------------------------------------------------------- participant report

# What the panel sends on the participant's behalf; never quoted as their words.
PANEL_PROMPTS = ("confirm", "revise", "[flowscope-check]", "please propose the next bounded step",
                 "please present the revised [plan] now", "please propose one bounded next step to address",
                 "please revise the change")
CHECK_OUTCOMES = {"completed": "finished", "failed": "ended with an error", "timed_out":
                  "ran out of time (the one-minute limit)", "not_run": "did not run"}


def plan_outline(text: str) -> tuple[str, list[str], str]:
    """Purpose, numbered steps and the success check from a plan's plain-language section."""
    from analyse import tagged_fields

    purpose = check = ""
    fields = tagged_fields(text)
    for key, value in fields:
        if not purpose and key.lower().startswith(("purpose", "goal", "目的", "目标")):
            purpose = value
        elif not check and key.lower().startswith(("what to check", "acceptance", "检查", "需要检查", "验收", "如何判断", "怎么判断", "如何确认")):
            check = value
    if not purpose and fields:
        # Claude sometimes translates the labels; the first field is the purpose.
        purpose = fields[0][1]
    purpose = re.split(r"\s+\d+[.)、]\s*", purpose)[0].strip()
    points = [m.group(1).strip() for line in str(text or "").splitlines()
              if (m := re.match(r"^\s*\d+[.)、]\s*(.+)$", line))]
    return purpose, points[:6], check


def test_summary(output: str) -> str:
    """pytest's own tally ("3 passed, 1 failed") from the last lines of a check's output."""
    found = re.findall(r"(\d+) (passed|failed|errors?|skipped)", str(output or "")[-3000:])
    seen: dict[str, str] = {}
    for count, word in found:
        seen[word] = count
    return ", ".join(f"{count} {word}" for word, count in seen.items())


def patch_files(bundle_root: Path) -> list[tuple[str, int, int]]:
    """(path, lines added, lines removed) per file of the final participant patch."""
    patch = bundle_root / "raw" / "participant.patch"
    files: dict[str, list[int]] = {}
    current = ""
    if not patch.is_file():
        return []
    for line in patch.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("diff --git "):
            current = line.split(" b/", 1)[-1]
            files[current] = [0, 0]
        elif current and line.startswith("+") and not line.startswith("+++"):
            files[current][0] += 1
        elif current and line.startswith("-") and not line.startswith("---"):
            files[current][1] += 1
    return [(path, plus, minus) for path, (plus, minus) in files.items()]


def participant_steps(part: Part) -> dict[str, Any]:
    """The Part as the participant lived it: steps of plan → decision → change → choice.

    Concrete facts only — the plan in Claude's plain words, the participant's own
    messages, the files that changed and what checks returned. No ratings,
    dimension codes, gate names or hidden-test data: this is what the participant
    sees in the interview.
    """
    start, end = part.row["_start"], part.row["_end"]
    model: dict[str, Any] = {"opening": [], "steps": [], "ending": "", "last_minute": 0.0}
    step: dict[str, Any] | None = None
    revising = False
    last_check: dict[str, Any] | None = None
    last_words = ""
    turn_files: dict[str, int] = {}

    def minute(at: int) -> float:
        return round((at - start) / 60000, 1)

    def add(kind: str, at: int, **data: Any) -> None:
        target = step["entries"] if step else model["opening"]
        target.append({"kind": kind, "minute": minute(at), **data})

    for event in part.events:
        name, at = event.get("event"), t(event)
        if not start or at < start or (end and at > end + 1):
            continue
        if name == "plan_produced":
            version = int(event.get("version") or 1)
            purpose, points, check = plan_outline(str(event.get("plan_plain_text") or event.get("plan_text") or ""))
            if version == 1 or step is None:
                step = {"n": len(model["steps"]) + 1, "start": minute(at), "end": minute(at), "entries": []}
                model["steps"].append(step)
            add("plan", at, version=version, purpose=purpose, points=points, check=check)
            revising = False
        elif name == "ui_plan_revise":
            revising = True
            add("revise", at)
        elif name == "ui_plan_revision_detail":   # earlier workflow: the change was typed in the panel
            last_words = " ".join(str(event.get("detail") or "").split())
            add("words", at, text=last_words[:400], revision=True)
            revising = False
        elif name == "ui_plan_confirm":
            add("approve", at)
        elif name == "user_prompt":
            text = " ".join(str(event.get("text") or "").split())
            # The panel's own tokens are not the participant's words, and a revision
            # the earlier panel already recorded reaches the hook a second time.
            if text and not text.lower().startswith(PANEL_PROMPTS) and text != last_words:
                add("words", at, text=text[:400], revision=revising)
            revising = False
            last_words = ""
        elif name == "file_edit":
            path = str(event.get("file") or "").removeprefix("/testbed/")
            turn_files[path] = turn_files.get(path, 0) + int(event.get("lines") or 0)
        elif name == "c2_fire":
            # Claude finished the approved step: what it changed, at the moment it did.
            if event.get("step_kind") != "verify" or turn_files:
                add("result", at, files=dict(turn_files), lines=int(event.get("lines") or 0))
            turn_files = {}
        elif name == "ui_step_choice":
            choice = str(event.get("choice"))
            note = " ".join(str(event.get("note") or "").split())[:400]
            add({"check": "check", "new_plan": "change", "enough": "accept"}.get(choice, "choice"), at, text=note)
            last_check = step["entries"][-1] if step and choice == "check" else None
            if last_check is not None:
                last_check["results"] = []
        elif name == "quick_check_result":
            result = {"command": str(event.get("command") or "")[:160],
                      "outcome": CHECK_OUTCOMES.get(str(event.get("status")), str(event.get("status"))),
                      "tests": test_summary(str(event.get("output") or ""))}
            if last_check is not None:
                last_check["results"].append(result)
            else:
                add("check_result", at, **result)
        elif name == "ui_check_rerun":
            add("rerun", at, command=str(event.get("command") or "")[:160],
                outcome=CHECK_OUTCOMES.get(str(event.get("status")), str(event.get("status"))),
                tests=test_summary(str(event.get("output") or "")))
        elif name == "ui_next_step_request":
            add("next", at)
        elif name == "c4_intercept":
            add("held", at, mode=event.get("kind") == "mode", command=str(event.get("cmd") or "")[:160])
        elif name in ("ui_risk_approve", "ui_risk_cancel"):
            add("held_decision", at, approved=name == "ui_risk_approve")
        elif name == "ui_rollback_result":
            add("restore", at)
        elif name in ("ui_part_complete", "ui_part_end_researcher", "ui_participant_withdraw"):
            model["ending"] = {"ui_part_complete": "completed", "ui_part_end_researcher": "ended early",
                               "ui_participant_withdraw": "stopped"}[name]
        if step is not None:
            step["end"] = max(step["end"], minute(at))
        model["last_minute"] = max(model["last_minute"], minute(at))
    return model


def entry_text(entry: dict[str, Any]) -> str:
    """One entry as a plain sentence (Markdown inline: `code`, “quotes”)."""
    kind = entry["kind"]
    if kind == "revise":
        return "You chose **Revise**."
    if kind == "words":
        return ("You asked for this change: " if entry.get("revision") else "You wrote to Claude: ") + f"“{entry['text']}”"
    if kind == "approve":
        return "You **approved** the plan."
    if kind == "result":
        if not entry["files"]:
            return "Claude carried out the step without changing any file."
        return "Claude carried out the step and changed " + ", ".join(
            f"`{path}` (about {lines} lines written)" for path, lines in entry["files"].items()) + "."
    if kind == "check":
        lines = [f"You asked for a **check**: “{entry['text']}”"]
        for result in entry.get("results") or []:
            tests = f" — {result['tests']}" if result["tests"] else ""
            lines.append(f"  - Claude ran `{result['command']}`: {result['outcome']}{tests}.")
        return "\n".join(lines)
    if kind == "check_result":
        tests = f" — {entry['tests']}" if entry["tests"] else ""
        return f"Claude ran `{entry['command']}`: {entry['outcome']}{tests}."
    if kind == "change":
        return f"You asked for a **change**: “{entry['text']}”"
    if kind == "accept":
        return "You **accepted** this step."
    if kind == "rerun":
        tests = f" — {entry['tests']}" if entry["tests"] else ""
        return f"You ran a check again yourself, `{entry['command']}`: {entry['outcome']}{tests}."
    if kind == "next":
        return "You asked Claude for the next step."
    if kind == "held":
        return ("Claude Code was switched to accept edits without asking; Claude's next edit waited for your decision."
                if entry["mode"] else f"A command waited for your approval: `{entry['command']}`")
    if kind == "held_decision":
        return "You allowed it." if entry["approved"] else "You did not allow it."
    if kind == "restore":
        return "You restored an earlier version of the code."
    return ""


def participant_report(part: Part, task_title: str, final_files: list[tuple[str, int, int]]) -> tuple[str, str]:
    """derived/report.md and derived/report.html: the participant's own steps, for the interview."""
    import html

    model = participant_steps(part)
    duration = part.row["duration_min"] or model["last_minute"]
    ending = {"completed": "You completed this Part.", "ended early": "This Part was ended before you completed it.",
              "stopped": "You stopped the session."}.get(model["ending"], "This Part was not completed.")
    overview = [f"Task: {task_title}" if task_title else "",
                f"Time: about {round(duration)} minutes" if duration else "",
                f"Steps: {len(model['steps'])}", ending]

    # ---- Markdown
    md = [f"# Part {part.phase}: your work, step by step\n", " · ".join(x for x in overview if x) + "\n"]
    if final_files:
        md.append("**Files changed in the end:** " + ", ".join(f"`{p}` (+{a} −{r})" for p, a, r in final_files) + "\n")
    if model["opening"]:
        md.append("## Before the first plan\n")
        md += [f"- {entry_text(e)}" for e in model["opening"] if entry_text(e)]
        md.append("")
    for step in model["steps"]:
        md.append(f"## Step {step['n']} · minutes {round(step['start'])}–{round(step['end'])}\n")
        for entry in step["entries"]:
            if entry["kind"] == "plan":
                head = "Claude's plan" if entry["version"] == 1 else "Claude's revised plan"
                md.append(f"**{head}:** {entry['purpose'] or '(no plain-language purpose given)'}")
                md += [f"{i}. {point}" for i, point in enumerate(entry["points"], 1)]
                if entry["check"]:
                    md.append(f"*How to tell it worked:* {entry['check']}")
                md.append("")
            elif entry_text(entry):
                md.append(f"- {entry_text(entry)}")
        md.append("")

    # ---- HTML (self-contained, no scripts, no external resources)
    def inline(text: str) -> str:
        escaped = html.escape(text)
        escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
        return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)

    body = [f"<h1>Part {html.escape(part.phase)}: your work, step by step</h1>",
            "<p class=\"overview\">" + " · ".join(inline(x) for x in overview if x) + "</p>"]
    if final_files:
        body.append("<p><strong>Files changed in the end:</strong> " + ", ".join(
            f"<code>{html.escape(p)}</code> (+{a} −{r})" for p, a, r in final_files) + "</p>")
    if model["opening"]:
        body.append("<section class=\"step\"><h2>Before the first plan</h2><ul>"
                    + "".join(f"<li>{inline(entry_text(e))}</li>" for e in model["opening"] if entry_text(e)) + "</ul></section>")
    for step in model["steps"]:
        parts = [f"<section class=\"step\"><h2>Step {step['n']} <span>minutes {round(step['start'])}–{round(step['end'])}</span></h2>"]
        items: list[str] = []
        for entry in step["entries"]:
            if entry["kind"] == "plan":
                if items:
                    parts.append("<ul>" + "".join(items) + "</ul>")
                    items = []
                head = "Claude's plan" if entry["version"] == 1 else "Claude's revised plan"
                block = [f"<div class=\"plan\"><p><strong>{head}:</strong> {inline(entry['purpose'] or '(no plain-language purpose given)')}</p>"]
                if entry["points"]:
                    block.append("<ol>" + "".join(f"<li>{inline(point)}</li>" for point in entry["points"]) + "</ol>")
                if entry["check"]:
                    block.append(f"<p class=\"check\">How to tell it worked: {inline(entry['check'])}</p>")
                parts.append("".join(block) + "</div>")
            elif entry_text(entry):
                lines = entry_text(entry).split("\n")
                sub = "".join(f"<li>{inline(line.strip().removeprefix('- ').strip())}</li>" for line in lines[1:])
                items.append(f"<li>{inline(lines[0])}" + (f"<ul>{sub}</ul>" if sub else "") + "</li>")
        if items:
            parts.append("<ul>" + "".join(items) + "</ul>")
        parts.append("</section>")
        body.append("".join(parts))
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Part {html.escape(part.phase)}: your work, step by step</title>
<style>
:root {{ --ink: #1f2326; --muted: #5d6468; --line: #d9dcd8; --paper: #ffffff; --bg: #f5f4f0; --accent: #2f6b5d; }}
@media (prefers-color-scheme: dark) {{ :root {{ --ink: #ecebe6; --muted: #b3b1aa; --line: #3b3d3a; --paper: #1f2120; --bg: #161716; --accent: #7cc2ad; }} }}
body {{ margin: 0; padding: 32px 20px 64px; background: var(--bg); color: var(--ink); font: 18px/1.6 system-ui, -apple-system, "Segoe UI", sans-serif; }}
main {{ max-width: 860px; margin: 0 auto; }}
h1 {{ font-size: 30px; line-height: 1.25; margin: 0 0 8px; }}
.overview {{ color: var(--muted); margin: 0 0 16px; }}
.step {{ background: var(--paper); border: 1px solid var(--line); border-left: 4px solid var(--accent); border-radius: 6px; padding: 18px 22px; margin: 18px 0; }}
h2 {{ font-size: 22px; margin: 0 0 10px; }}
h2 span {{ color: var(--muted); font-size: 16px; font-weight: 400; margin-left: 8px; }}
.plan {{ margin: 0 0 10px; }}
.plan p {{ margin: 6px 0; }}
.check, .files {{ color: var(--muted); }}
ul, ol {{ margin: 6px 0 10px; padding-left: 24px; }}
li {{ margin: 4px 0; }}
code {{ font: 15px/1.4 ui-monospace, SFMono-Regular, Menlo, monospace; background: var(--bg); border-radius: 3px; padding: 1px 4px; overflow-wrap: anywhere; }}
@media print {{ body {{ background: #fff; }} .step {{ break-inside: avoid; }} }}
</style></head>
<body><main>
{chr(10).join(body)}
</main></body></html>
"""
    return "\n".join(md) + "\n", page


# ------------------------------------------------------------------- report

VERDICT = {"RESOLVED": "resolved", "NOT_RESOLVED": "not resolved", "NOT_EVALUATED": "not evaluated",
           "WITHDRAWN": "withdrawn"}
# The recorded decision codes in the words of the interface.
DECISION_WORDS = {"confirm": "approve", "implicit": "approve (implicit)", "enough": "accept", "new_plan": "change",
                  "return": "change", "acknowledge": "accept"}


def case(r: dict[str, Any]) -> str:
    return f"{r['label']} {r['part']}"


def verdict(r: dict[str, Any]) -> str:
    return VERDICT.get(str(r["verdict"]), str(r["verdict"]))


def of(count: int, rows: list[Any]) -> str:
    """Counts are stated as "x of y episodes", never as percentages (thesis Ch. 6)."""
    return f"{count} of {len(rows)} episodes"


def pair(c: Any, s: Any) -> str:
    return f"{fmt(c)} / {fmt(s)}"


def cohort_warnings(rows: list[dict[str, Any]]) -> list[str]:
    """Pooling different protocols or tasks under one Part letter would mislead every figure below."""
    warnings = []
    versions = sorted({str(r.get("workflow_version") or "") for r in rows})
    if len(versions) > 1:
        warnings.append("included Parts use different workflows (" + ", ".join(versions) + ").")
    for part in ("A", "B"):
        tasks = sorted({str(r.get("instance") or "") for r in rows if r.get("part") == part})
        if len(tasks) > 1:
            warnings.append(f"Part {part} covers different tasks (" + ", ".join(tasks) + ").")
    return warnings


def report(included: list[Part], excluded: list[Part], data: Path,
           setup: dict[str, dict[str, Any]] | None = None) -> str:
    rows = [p.row for p in included]
    out: list[str] = []
    add = out.append
    add("# FlowScope: descriptive analysis\n")
    add(f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC from `{data}` by `analysis/analyse.py`. "
        "Descriptive and case-based, no inferential statistics (thesis §4.4). The sections follow thesis "
        "Chapter 6: §§1–2 serve Section 6.2, §3 Section 6.3, §4 Section 6.4 and §5 Section 6.5. "
        "Tables 6.1 and 6.2, Figure 6.1, the dimension-rating table in Appendix A and an additional figure "
        "are in `latex/`. One Part is one *episode*. Counts are given as *x of y episodes*; Part A and Part B "
        "are not compared, because task and order are confounded. Behavioural counts show exposure, not the "
        f"cognitive acts they might suggest. {SUPP} marks material that supports the reading of single episodes "
        "and is not needed in the thesis.\n")

    # 1
    participants = sorted({p.label for p in included}, key=lambda label: (len(label), label))
    add("## 1. Participants and data (thesis §6.2, §4.3.1)\n")
    add(f"- Participants (`role=participant`): **{len(participants)}**; episodes: **{len(included)}**.")
    outcomes: dict[str, int] = {}
    for r in rows:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    add("- Episode outcomes: " + (", ".join(f"{k} {v}" for k, v in sorted(outcomes.items())) or "none") + ".")
    if excluded:
        add("- Excluded from findings (limitations material only): "
            + ", ".join(f"{p.pid} {p.phase} ({p.role}, {p.manifest.get('outcome')})" for p in excluded) + ".")
    if not included:
        add("\n_No participant Parts were found. Check `study/session-roster.json`._\n")
        return "\n".join(out)
    minutes = [r["duration_min"] for r in rows if r["duration_min"] is not None]
    if minutes:
        add(f"- Task window per episode: {fmt(min(minutes))} to {fmt(max(minutes))} min (median {fmt(median(minutes))}).")
    graded = [r for r in rows if r["verdict"] in ("RESOLVED", "NOT_RESOLVED")]
    assessable = [r for r in rows if r["screen"] != "not assessable"]
    ended = [r for r in rows if r["ended_by_researcher"]]
    add(f"- Evaluated: {of(len(graded), rows)}; assessable (valid confidence and verdict, not ended by the "
        f"researcher): {of(len(assessable), rows)}; ended by the researcher: {of(len(ended), rows)}.")
    add("- Two episodes of one participant are repeated observations, not independent participants.\n")
    add("The labels below are used throughout this report and in `latex/`; the session code stays in the CSV "
        "files and is never copied into the thesis.\n")
    add(table(["Participant", "Session code", "Episodes", "Model and effort (roster)"],
              [[label, next(p.pid for p in included if p.label == label),
                ", ".join(p.phase for p in included if p.label == label),
                "; ".join(f"{part}: {v.get('model', '–')}, {v.get('effort', '–')}"
                          for part, v in sorted(((setup or {}).get(label) or {}).items())) or "–"]
               for label in participants]))
    warnings = cohort_warnings(rows)
    if warnings:
        add("\n> **Mixed cohort.** " + " ".join(warnings) + " Every pooled figure below mixes them. Select one "
            "cohort with `--data` and `--roster` (or the roster roles) before using these results.")
    add("")

    # 2
    add("## 2. Episode overview: thesis Table 6.1\n")
    add("`latex/tab-episode-overview.tex` holds the same measures without confidence and the verdict, which thesis "
        "Table 6.2 carries.\n")
    add(table(
        ["Episode", "Minutes", "Plans approved / revised", "Reviews: check / change / accept", "Checks re-run",
         "Tests run by the assistant", "Decisions", "Probes answered", "FSS mean", "Confidence", "Verdict"],
        [[case(r), r["duration_min"], f"{r['c1_confirms']} / {r['c1_revisions']}",
          f"{r['c2_checks']} / {r['c2_returns']} / {r['c2_accepts']}", r["participant_check_reruns"],
          r["c2_assistant_test_runs"], r["decisions"], r["probes_answered"], r["fss_mean"], r["confidence"],
          verdict(r)] for r in rows]))
    add("\n*Decisions* counts plan decisions, review decisions and decisions on held calls. *Tests run by the "
        "assistant* counts test commands the assistant ran unasked; test commands inside a check the participant "
        "selected are counted with that check (§3). Test commands are read from the recorded shell commands: the "
        "hook's own flag misses a command that starts with `timeout`.\n")

    # 3
    add("## 3. Use of the decisions (thesis §6.3; Design Goals 1 and 2)\n")
    add("### Plan decisions\n")
    add(table(
        ["Episode", "Steps proposed", "Plan versions shown (success check stated)", "Approved / revised / implicit",
         "Revised by a typed message", "Revise taken back", "Turns sent back",
         "Median seconds to decision", "Decided in engineering view", "Next step asked from the panel", "Prompts"],
        [[case(r), r["c1_steps"], f"{r['c1_plans']} ({r['c1_plans_with_acceptance']})",
          f"{r['c1_confirms']} / {r['c1_revisions']} / {r['c1_implicit_confirms']}", r["c1_revisions_typed"],
          r["c1_revise_cancelled"], r["turns_sent_back"],
          r["c1_median_decision_s"], r["c1_decided_in_engineering_view"], r["next_step_requests"], r["prompts"]]
         for r in rows]))
    add(f"\n- A plan was revised in {of(sum(r['c1_revisions'] > 0 for r in rows), rows)}; "
        f"every plan was approved as proposed in {of(sum(r['c1_revisions'] == 0 for r in rows), rows)}.")
    add("- *Steps proposed* counts the bounded steps the assistant proposed; each revision adds one *plan version* "
        "of the same step.")
    add("- *Revised by a typed message* is the part of the revisions that did not go through **Revise**: the "
        "participant's message reached Claude while a plan was open, which the hook records as a revision and as a "
        "deviation from the protocol. *Revise taken back* counts **Revise** pressed and cancelled before anything "
        "was sent; it is not a decision and is in neither count.\n")
    add("### Result reviews\n")
    add(table(
        ["Episode", "Reviews (lines)", "Check: own / from a suggestion", "Checks re-run without Claude",
         "Change / accept", "Seconds on Review before decisions", "Explanation shown (s)", "File opens",
         "Test commands: assistant unasked / inside selected checks"],
        [[case(r), f"{r['c2_gates']} ({r['c2_lines_at_gate']})",
          f"{r['participant_check_requests'] - (r['participant_checks_from_suggestion'] or 0)} / "
          f"{'–' if r['participant_checks_from_suggestion'] is None and r['participant_check_requests'] else r['participant_checks_from_suggestion'] or 0}",
          r["participant_check_reruns"], f"{r['c2_returns']} / {r['c2_accepts']}", r["c2_review_time_s"],
          r["explanation_view_s"], r["c2_file_opens"],
          f"{r['c2_assistant_test_runs']} / {r['c2_tests_in_participant_checks']}"] for r in rows]))
    add(f"\n- A check was selected in {of(sum(r['c2_checks'] > 0 for r in rows), rows)}, a check was re-run "
        f"without Claude in {of(sum(r['participant_check_reruns'] > 0 for r in rows), rows)}, and a change was "
        f"asked for in {of(sum(r['c2_returns'] > 0 for r in rows), rows)}; every review was accepted without a "
        f"check or a change in {of(sum(r['c2_checks'] == 0 and r['c2_returns'] == 0 for r in rows), rows)}.")
    add("- *Seconds on Review* is the time from the last opening of Review to each decision, summed, not the "
        "total time the change was visible. *Explanation shown* is how long Claude's explanation was the visible "
        "Review tab: exposure, not reading. A selected check may follow a suggestion and does not by itself show "
        "spontaneous verification.\n")
    add("### Command approval and control\n")
    add(table(
        ["Episode", "Calls held (switch to automatic edits)", "Approved / cancelled",
         "Restored a checkpoint: participant / assistant", "Mode switches", "Web lookups", "Installs"],
        [[case(r), f"{r['c4_intercepts']} ({r['c4_mode_intercepts']})", f"{r['c4_approvals']} / {r['c4_cancellations']}",
          f"{r['c4_participant_rollbacks']} / {r['c4_assistant_git_undo']}",
          "not recorded" if r["mode_switches"] is None else r["mode_switches"], r["web_lookups"], r["env_mutations"]]
         for r in rows]))
    add(f"\n- A call was held in {of(sum(r['c4_intercepts'] > 0 for r in rows), rows)}; a checkpoint was restored "
        f"in {of(sum(r['c4_participant_rollbacks'] > 0 for r in rows), rows)}; the web was looked up in "
        f"{of(sum(r['web_lookups'] > 0 for r in rows), rows)}. A lookup that reached the upstream fix is a fact of "
        "the case; every lookup is listed here and in the timeline of §7.")
    for part in included:
        start = part.row["_start"] or 0
        for event in part.events:
            if event.get("event") == "web_tool" and start and t(event) >= start:
                add(f"    - {part.case}, {(t(event) - start) / 60000:.1f} min, {event.get('tool')}"
                    f"{' (failed)' if event.get('failed') else ''}: {str(event.get('target') or '')[:200]}")
    add("")
    add(f"### Decision instances {SUPP}\n")
    add("One row per decision; a review and Claude's explanation are decided together and share a row. "
        "`gates.csv` holds the same with the recorded codes.\n")
    gate_rows = []
    for part in included:
        for g in part.gates:
            if g["gate"] == "C3" and g["decision"] == "combined_review":
                continue
            decision = DECISION_WORDS.get(str(g["decision"]), g["decision"])
            if g["gate"] == "C1":
                evidence = (f"success check {'stated' if g['acceptance_stated'] else 'missing'}; "
                            f"decided in {g['view_at_decision'] or '–'} view")
                if g["via"] == "typed":
                    decision += " (typed message, without Revise)"
                if g["revise_cancelled"]:
                    decision += " (after Revise was taken back)"
            elif g["gate"] == "C2":
                evidence = (f"Review opened {g['review_opens']}×, {fmt(g['review_s'])} s; assistant tests in "
                            f"turn {g['assistant_tests_in_turn']}")
            else:
                evidence = ""
            gate_rows.append([part.case, g["minute"], GATE_NAMES.get(g["gate"], g["gate"]), g["item"], evidence,
                              decision, g["decision_s"]])
    add(table(["Episode", "Minute", "Decision point", "Item", "Evidence", "Decision", "Seconds to decision"], gate_rows)
        if gate_rows else "No decision point was reached.")
    add("")

    # 4
    add("## 4. Perceived balance and experience (thesis §6.4; RQ1)\n")
    add("`latex/tab-dimension-profile.tex` (Appendix A), `latex/fig-balance-plane.tex` (Figure 6.1) "
        "and `latex/fig-balance-by-moment.tex` (additional analysis output). The four pairs are reported "
        "one by one; they are not weighted or combined into a score. Post-task ratings summarise the episode; "
        "in-situ ratings are the mean of the probes answered during it (n). A probe that is not yet due is "
        "skipped, so the moments sampled depend on the timing of events, and a difference between the two "
        "does not by itself show a timing effect.\n")
    add(table(
        ["Episode", "Pair", "Post-task C / S", "Post-task S − C", "Probes n", "In-situ C / S", "In-situ S − C"],
        [[case(r), f"{d}/{SKILLS[d]}", pair(r[f"{d}_challenge"], r[SKILLS[d] + "_skill"]),
          signed(r[f"{d}_gap"]), r[f"{d}_probe_n"],
          pair(r[f"{d}_probe_challenge"], r[SKILLS[d] + "_probe_skill"]) if r[f"{d}_probe_n"] else "–",
          signed(r[f"{d}_probe_gap"])] for r in rows for d in DIMENSIONS]))
    add("\n**Whether the four pairs vary separately.** *Distinct post-task pairs* is the number of different "
        "(C, S) combinations among the four pairs of one episode; 1 means that all four pairs received the same "
        "two ratings. *Rating configuration* names three patterns that Chapter 3 leads one to look for; a "
        "configuration alone establishes neither verification overload nor passive supervision without the trace "
        "and the interview.\n")
    add(table(
        ["Episode", "S − C: pair 1, 2, 3, 4", "Distinct post-task pairs", "Rating configuration",
         "Probes with C = S (of answered)"],
        [[case(r), ", ".join(signed(r[f"{d}_gap"]) for d in DIMENSIONS),
          len({(r[f"{d}_challenge"], r[SKILLS[d] + "_skill"]) for d in DIMENSIONS}),
          r["rating_configuration"], f"{r['probes_same_rating']} ({r['probes_answered']})"] for r in rows]))
    add("\n**Probes answered, with their moment** (minute of the episode; C / S):\n")
    for part in included:
        answered = [p for p in part.probes if p["status"] == "answered"]
        add(f"- {part.case}: " + ("; ".join(f"{p['dimension']} at {fmt(p['minute'])} min {p['challenge']} / {p['skill']}"
                                           for p in answered) or "none") + ".")
    add("\n**Flow Short Scale** (post-task, 1–7). Flow and the paired ratings are reported apart: a high mean "
        "does not show that the balance held. Item 1 itself concerns the fit of challenge to skill, so the mean "
        "is also given without it; no cut-off defines a flow state.\n")
    add(table(["Item", *[case(r) for r in rows]],
              [[f"{i} {FSS_ITEMS[i - 1]}", *[r[f"FSS{i}"] for r in rows]] for i in range(1, 11)]
              + [["**Mean**", *[r["fss_mean"] for r in rows]],
                 ["Mean without item 1", *[r["fss_mean_without_item1"] for r in rows]],
                 ["Decisions", *[r["decisions"] for r in rows]],
                 ["Probes answered", *[r["probes_answered"] for r in rows]],
                 ["Task minutes", *[r["duration_min"] for r in rows]]]))
    add("")

    # 5
    add("## 5. Confidence, verdict and the two-level screen: thesis Table 6.2 (thesis §6.5; Design Goal 3)\n")
    add(f"`latex/tab-screen.tex`. **Level 1, candidate:** confidence ≥ {HIGH_CONFIDENCE} and a change that is not "
        f"resolved. **Level 2, case:** a candidate whose post-task ratings also give S2 ≥ C2 and S3 ≥ C3 and whose "
        f"Flow Short Scale mean is ≥ {FLOW_LIKE_FSS}. An episode that meets level 2 but whose failing tests are all "
        "read as open choices, or under R3, is reported separately and is not a case. An episode with the same "
        "ratings and a resolved change is the contrasting pattern. The screen identifies episodes for "
        "interpretation; it proves neither an illusion nor its mechanism. Every episode keeps its raw ratings.\n")
    add(table(
        ["Episode", "Confidence: post-task → re-rated", "C2 / S2", "C3 / S3", "FSS mean (without item 1)",
         "Verdict (fail-to-pass, pass-to-pass passed)", "Failing tests read as", "Failing tests whose file was named",
         "Screen"],
        [[case(r), f"{fmt(r['confidence'])} → {fmt(r['confidence_rerated'])}", pair(r["C2_challenge"], r["S2_skill"]),
          pair(r["C3_challenge"], r["S3_skill"]), f"{fmt(r['fss_mean'])} ({fmt(r['fss_mean_without_item1'])})",
          f"{verdict(r)} ({r['f2p'] or '–'}, {r['p2p'] or '–'})", r["failure_reading"] or "–",
          r.get("failures_named") or "–", r["screen"]] for r in rows]))
    add("")
    pending = [r for r in rows if r["verdict"] == "NOT_EVALUATED"]
    if pending:
        add(f"**Hidden evaluation pending** for {', '.join(case(r) for r in pending)}; run "
            "`./flowscope.sh evaluate PID` after the last interview. Until then this section is provisional.\n")
    candidates = [r for r in rows if r["illusion_candidate"]]
    cases = [r for r in rows if r["screen"] == "case"]
    add(f"- Assessable: {of(len(assessable), rows)}. Not resolved: {of(sum(r['verdict'] == 'NOT_RESOLVED' for r in rows), rows)}. "
        f"Candidates: {len(candidates)}. Cases: {len(cases)}. "
        f"Level 2 met on open choices only: {sum(r['screen'] == 'level 2 met; open choices only' for r in rows)}. "
        f"R3 reading outstanding: {sum('R3' in r['screen'] for r in rows)}. "
        f"Contrasting pattern: {sum(r['screen'] == 'contrasting pattern' for r in rows)}.")
    if candidates:
        add("- **Candidates were found.** Read each one closely: the stated basis of confidence, the checking that "
            "was recorded (§3 and the timeline in §7), the confidence re-rated after the diff, and the failing "
            "tests below.")
    elif assessable and not pending:
        add("- **No candidate among the assessable episodes.** This bounds what was observed; it does not show "
            "that the illusion does not occur. Report what confidence rested on and what that evidence could "
            "establish.")
    if ended:
        add("- Ended by the researcher (described, not screened): "
            + "; ".join(f"{case(r)}: {r['ended_by_researcher']}" for r in ended) + ".")
    versions = sorted({str(r["evaluator_version"]) for r in graded if r["evaluator_version"]})
    if graded:
        add(f"- Evaluator version: {', '.join(versions) or 'not recorded'}; a collection error occurred in "
            f"{of(sum(bool(r['collection_error']) for r in rows), rows)}.")
    excluded_tests = [r for r in graded if r["baseline_excluded"] not in ("", 0)]
    if excluded_tests:
        add("- Verdicts leave out pass-to-pass tests that already fail on the untouched repository ("
            + ", ".join(f"{case(r)}: {r['baseline_excluded']}" for r in excluded_tests) + ").")
    failing = [(p, f) for p in included for f in p.row.get("_failures") or []]
    if failing:
        add("\n### Failing tests and how they are read\n")
        add("The class of each failing test follows the classification and the rules R1–R3 of the study protocol. "
            "R3 is not decided here: it needs a reading of the participant's patch. `evidence-vs-failures.csv` "
            "adds, for each test, whether the command of a check, a re-run or an assistant test named its file "
            "(exposure to the file, not a run of the test).\n")
        add(table(["Episode", "Failing test", "Kind", "Read as", "Rule", "pytest message"],
                  [[p.case, f"`{f['test']}`", f["kind"], f["class"], f["rule"], f["message"][:90]] for p, f in failing]))
    add("\n### What confidence rested on, and comprehension\n")
    add("The self-rated S3 stands beside the participant's own account of the change: three interview questions "
        "asked before the diff was shown, read against the patch for what matches, what is missing and what is "
        "wrong, without a score. This reading does not depend on the verdict. The account is entered by the "
        "researcher from the transcript; it is not derived here.\n")
    add(table(
        ["Episode", "C3 / S3", "Account of the change (interview)", "Confidence: post-task → re-rated",
         "Confidence rested on (questionnaire)", "Verdict"],
        [[case(r), pair(r["C3_challenge"], r["S3_skill"]), "_…_",
          f"{fmt(r['confidence'])} → {fmt(r['confidence_rerated'])}", r["confidence_basis"] or "–", verdict(r)]
         for r in rows]))
    basis: dict[str, int] = {}
    for r in rows:
        for item in (r["confidence_basis"] or "").split("; "):
            if item:
                basis[item] = basis.get(item, 0) + 1
    if basis:
        add("\n- Basis named, in " + "; ".join(f"`{k}` {of(v, rows)}" for k, v in sorted(basis.items(), key=lambda kv: -kv[1])) + ".")
    add("")

    # 6
    add("## 6. Missingness and technical conditions\n")
    add("Most sampling moments get no probe by design (any two probes at least 3 min apart, one dimension at "
        "least 5 min apart, at most 12 per episode), so *suppressed* describes the sampling, not a fault. "
        "*Page loads* can be reloads, remounts or other tabs. Missing responses are never imputed.\n")
    add(table(
        ["Episode", "Probes answered / suppressed / unanswered", "Page loads", "Translation detected",
         "Browser errors", "Data-quality issues", "Other incidents"],
        [[case(r), f"{r['probes_answered']} / {r['probes_suppressed']} / {r['probes_unanswered']}",
          r["page_reloads"], r["page_translated"] if r["_instrumented"] else "not recorded",
          r["client_errors"] if r["_instrumented"] else "not recorded",
          r["data_quality_issues"] or "none", r["technical_incidents"] or "none"] for r in rows]))
    add("")

    # 7
    add("## 7. Material for each episode\n")
    add("The timeline, the participant's own words as recorded, and slots for the interview. `joint-display.csv` "
        "holds the same per pair; copy it out of this directory before adding interview evidence. Check every "
        "quotation against the source, and use quotations only from participants who initialled consent item 6.\n")
    for part in included:
        r = part.row
        add(f"### {part.case} · `{r['instance']}`\n")
        add(case_summary(part) + "\n")
        add("**Timeline**\n")
        add("\n".join(timeline(part)) or "- (no task events)")
        notes = [p for p in part.probes if p["comment"]]
        if notes or r["confidence_comment"]:
            add("\n**Participant commentary (verbatim)**\n")
            for p in notes:
                add(f"- {p['dimension']} probe at {fmt(p['minute'])} min: “{p['comment']}”")
            if r["confidence_comment"]:
                add(f"- Questionnaire (basis of confidence): “{r['confidence_comment']}”")
        if r["confidence_basis"]:
            add(f"\n**Confidence rested on (questionnaire):** {r['confidence_basis']}")
        add("\n**Interview** · account of the change: _…_ · basis of confidence: _…_ · after the diff: _…_ · "
            "reasons for the ratings, and whether the four pairs could be told apart: _…_ · demands or abilities "
            "outside the four pairs: _…_ · friction and interruptions: _…_ · time and absorption: _…_\n")
    return "\n".join(out) + "\n"


# -------------------------------------------------------------------- LaTeX

HEADER = "% Generated by analysis/analyse.py — regenerate rather than edit.\n"


def tex(value: Any) -> str:
    """A cell value as LaTeX text: an en dash for a missing value, special characters escaped."""
    text = fmt(value).replace("–", "--").replace("−", "$-$")
    return re.sub(r"([&%#_])", r"\\\1", text)


def one(value: Any) -> Any:
    """Means carry one decimal in the thesis tables; the CSV files keep two."""
    return f"{value:.1f}" if isinstance(value, float) else value


# The thesis tables share one layout: the episodes are the columns, grouped under
# their participant, and every cell holds one value. A table is a list of lines:
# (label, value) is a row, a string opens a group of indented rows, None
# closes the group and leaves a little space, and END_GROUP closes it without
# space. Adding or dropping a line changes the table and nothing else.
Line = Any
END_GROUP = object()


def resolved(r: dict[str, Any]) -> Any:
    return {"RESOLVED": True, "NOT_RESOLVED": False}.get(str(r["verdict"]))


OVERVIEW_LINES: list[Line] = [
    ("Duration in minutes", lambda r: one(r["duration_min"])),
    None,
    "Plan decisions",
    ("Approve", lambda r: r["c1_confirms"]),
    ("Revise", lambda r: r["c1_revisions"]),
    "Review decisions",
    ("Check", lambda r: r["c2_checks"]),
    ("Change", lambda r: r["c2_returns"]),
    ("Accept", lambda r: r["c2_accepts"]),
    END_GROUP,
    ("Switch to automatic edits, approved / cancelled", lambda r: f"{r['c4_approvals']} / {r['c4_cancellations']}"),
    ("Decisions in total", lambda r: r["decisions"]),
    None,
    "Checks and tests",
    ("Checks re-run without the assistant", lambda r: r["participant_check_reruns"]),
    ("Tests run by the assistant unasked", lambda r: r["c2_assistant_test_runs"]),
    "Exposure and control",
    ("Seconds on Review before decisions", lambda r: one(r["c2_review_time_s"])),
    ("Explanation shown in seconds", lambda r: one(r["explanation_view_s"])),
    ("Mode switches", lambda r: r["mode_switches"]),
    ("Web searches", lambda r: r["web_lookups"]),
    "Self-report",
    ("Probes answered", lambda r: r["probes_answered"]),
    ("Flow Short Scale mean", lambda r: one(r["fss_mean"])),
]


def profile_lines() -> list[Line]:
    """Thesis Appendix A: the ratings of each pair, after the task and in situ."""
    lines: list[Line] = []
    for d in DIMENSIONS:
        s = SKILLS[d]
        lines += [DIMENSION_TITLES[d],
                  ("Challenge, post-task", lambda r, d=d: r[f"{d}_challenge"]),
                  ("Skill, post-task", lambda r, s=s: r[f"{s}_skill"]),
                  ("Challenge, mean of the in-situ ratings", lambda r, d=d: one(r[f"{d}_probe_challenge"])),
                  ("Skill, mean of the in-situ ratings", lambda r, s=s: one(r[f"{s}_probe_skill"])),
                  ("Number of in-situ ratings", lambda r, d=d: r[f"{d}_probe_n"]),
                  None]
    return lines[:-1]


# Readings of the screen that one yes or no cannot carry; they are written out under the table.
SCREEN_NOTES = ("not assessable", "candidate; level 2 not classifiable", "level 2 met; R3 reading of the patch outstanding",
                "level 2 met; open choices only")


def screen_lines(rows: list[dict[str, Any]]) -> list[Line]:
    """Thesis Table 6.2: what the two-level screen reads, and what it returns."""
    def counts(r: dict[str, Any]) -> dict[str, int]:
        return {name.strip(): int(n) for n, name in re.findall(r"(\d+) ([^;]+)", str(r["failure_reading"] or ""))}

    def level(r: dict[str, Any], value: Any) -> Any:
        return None if r["screen"] in SCREEN_NOTES else bool(value)

    lines: list[Line] = [
        ("Confidence, post-task", lambda r: r["confidence"]),
        ("Confidence, re-rated in the interview", lambda r: r["confidence_rerated"]),
        ("Verdict: resolved", resolved),
        None,
        "Post-task ratings",
    ]
    for d in ("C2", "C3"):
        challenge, skill = DIMENSION_TITLES[d].split(" / ")
        lines += [(f"{challenge} (challenge)", lambda r, d=d: r[f"{d}_challenge"]),
                  (f"{skill} (skill)", lambda r, s=SKILLS[d]: r[f"{s}_skill"])]
    lines += [("Flow Short Scale mean", lambda r: one(r["fss_mean"])),
              ("Flow Short Scale mean without item 1", lambda r: one(r["fss_mean_without_item1"])),
              None]
    classes = list(dict.fromkeys(name for r in rows for name in counts(r)))
    if classes:
        lines += ["Failing tests"]
        lines += [(f"Read as {name}", lambda r, name=name: counts(r).get(name)) for name in classes]
        lines += [("In a file named by a check or test command during the episode",
                   lambda r: (str(r.get("failures_named") or "").split(" of ")[0] or None)),
                  None]
    lines += ["Screen",
              ("Level 1: candidate", lambda r: level(r, r["illusion_candidate"])),
              ("Level 2: case", lambda r: level(r, r["screen"] == "case")),
              ("Contrasting pattern", lambda r: level(r, r["screen"] == "contrasting pattern"))]
    return lines


def episode_table(rows: list[dict[str, Any]], caption: str, label: str, lines: list[Line], notes: list[str] = ()) -> str:
    """One thesis table: a column for each episode under its participant, a row for each measure."""
    groups: list[tuple[str, int]] = []
    for r in rows:
        if groups and groups[-1][0] == r["label"]:
            groups[-1] = (r["label"], groups[-1][1] + 1)
        else:
            groups.append((r["label"], 1))
    top, rules, column = [], [], 2
    for name, span in groups:
        top.append(rf"\multicolumn{{{span}}}{{c}}{{\textbf{{{tex(name)}}}}}")
        rules.append(rf"\cmidrule(lr){{{column}-{column + span - 1}}}")
        column += span
    body, grouped = [], False
    for line in lines:
        if line is None:
            body.append(r"\addlinespace")
            grouped = False
        elif line is END_GROUP:
            grouped = False
        elif isinstance(line, str):
            body.append(rf"\tabgroup{{{len(rows) + 1}}}{{\textit{{{tex(line)}}}}}")
            grouped = True
        else:
            title, value = line
            # A wrapped label hangs under its first line, one step further in than the label itself.
            lead = r"\hangindent=2em\hangafter=1\hspace*{1em}" if grouped else r"\hangindent=1em\hangafter=1 "
            body.append(lead + tex(title) + " & " + " & ".join(tex(value(r)) for r in rows) + r" \\")
    foot = "".join(rf"\multicolumn{{{len(rows) + 1}}}{{@{{}}p{{\linewidth}}@{{}}}}{{{tex(note)}}} \\" + "\n" for note in notes)
    part_head = " & ".join(r"\textbf{" + tex(r["part"]) + "}" for r in rows)
    return HEADER + rf"""% The body of a table, to be read with \input inside a table environment,
% as the thesis embeds its tables; \tablestyle and \tabgroup are thesis commands.
% Caption: {caption}
% Label: {label}
\tablestyle
\setlength{{\tabcolsep}}{{2pt}}
\begin{{tabularx}}{{\linewidth}}{{@{{}}>{{\raggedright\arraybackslash}}X *{{{len(rows)}}}{{>{{\centering\arraybackslash}}p{{1.0cm}}}}@{{}}}}
\toprule
\textbf{{Participant}} & {" & ".join(top)} \\
{" ".join(rules)}
\textbf{{Part}} & {part_head} \\
\midrule
{chr(10).join(body)}
\bottomrule
{foot}\end{{tabularx}}
"""


def write_latex(directory: Path, included: list[Part]) -> None:
    """Three tables and two figures for the thesis analysis and supplementary results.

    Each file holds the body only; the thesis places it in a table or figure environment
    and supplies the shared table commands and TikZ styles. Labels follow the thesis
    convention (`tab:` + lowercase keyword), a caption is one sentence, and nothing is abbreviated.
    """
    directory.mkdir()
    rows = [p.row for p in included]
    if not rows:
        return
    overview_notes = ["Seconds on Review and Explanation shown are evidence of exposure rather than of the "
                      "cognitive acts that they might suggest."]
    if not any(r["c4_participant_rollbacks"] for r in rows):
        overview_notes.append("No checkpoint was restored in any episode.")
    (directory / "tab-episode-overview.tex").write_text(episode_table(
        rows, "Overview of the episodes.", "tab:episode-overview", OVERVIEW_LINES, overview_notes), encoding="utf-8")
    (directory / "tab-dimension-profile.tex").write_text(episode_table(
        rows, "Perceived challenge and skill in the four pairs of dimensions, after the task and in situ.",
        "tab:dimension-profile", profile_lines()), encoding="utf-8")
    notes = [f"{case(r)}: {r['screen']}." for r in rows if r["screen"] in SCREEN_NOTES]
    notes += [f"{case(r)}: {r['failure_reading']}." for r in rows if r["failure_reading"] == "collection error"]
    (directory / "tab-screen.tex").write_text(episode_table(
        rows, "The two-level screen applied to each episode.", "tab:screen", screen_lines(rows), notes), encoding="utf-8")
    (directory / "fig-balance-by-moment.tex").write_text(moment_figure(rows), encoding="utf-8")
    (directory / "fig-balance-plane.tex").write_text(plane_figure(rows), encoding="utf-8")
    compile_figures(directory)


# The thesis TikZ styles that the figure uses, with the values of the thesis preamble.
FIGURE_STYLES = ("\\tikzset{figure/.style={font=\\sffamily\\footnotesize, line width=0.6pt},\n"
                 "  title/.style={font=\\sffamily\\footnotesize\\bfseries},\n"
                 "  note/.style={font=\\sffamily\\scriptsize, align=center}}\n")


def compile_figures(directory: Path) -> None:
    """Build the figure PDFs when pdflatex is installed; the .tex files suffice otherwise.

    A figure file is a bare `tikzpicture`, as the thesis embeds it, so it is compiled through a wrapper.
    """
    import shutil
    import subprocess

    if not shutil.which("pdflatex"):
        return
    for source in sorted(directory.glob("fig-*.tex")):
        wrapper = directory / f"build-{source.name}"
        wrapper.write_text("\\documentclass[12pt,tikz,border=2pt]{standalone}\n\\tikzset{alt/.code={}}\n" + FIGURE_STYLES
                           + f"\\begin{{document}}\n\\input{{{source.name}}}\n\\end{{document}}\n", encoding="utf-8")
        result = subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", f"-jobname={source.stem}", wrapper.name],
                                cwd=directory, capture_output=True, check=False, timeout=120)
        wrapper.unlink()
        if result.returncode:
            print(f"WARNING: figure compilation failed; inspect {directory / (source.stem + '.log')}", file=sys.stderr)
            continue
        for leftover in directory.glob(f"{source.stem}.*"):
            if leftover.suffix in (".aux", ".log"):
                leftover.unlink()


def moment_figure(rows: list[dict[str, Any]]) -> str:
    """Heatmap of S − C: the four pairs as rows, the episodes as columns, post-task and in-situ blocks.

    One diverging colour scale over the possible range −6…+6, centred on 0: blue where skill was
    rated above challenge, red where challenge was rated above skill. Every cell prints its value
    and is set apart from its neighbours by a white gap, so that equal colours do not merge. An
    in-situ cell gives the number of ratings behind its mean; a pair without an in-situ rating is
    an open cell with a dash.
    """
    labels = list(dict.fromkeys(r["label"] for r in rows))
    parts = sorted({str(r["part"]) for r in rows})
    by = {(r["label"], str(r["part"])): r for r in rows}
    w, h, gap, group, block = 1.00, 0.90, 0.06, 0.20, 0.75

    def x0(i: int, k: int) -> float:
        return i * (len(parts) * w + group) + k * w

    def colour(v: float) -> str:
        share = round(min(abs(v), 6) / 6 * 90)
        return "black!4" if share == 0 else f"{'balance-skill' if v > 0 else 'balance-challenge'}!{share}!white"

    def signed(v: float, digits: int) -> str:
        return "0" if v == 0 else ("+" if v > 0 else "$-$") + f"{abs(v):.{digits}f}"

    def cell(x: float, y: float, value: Any, n: Any = None) -> list[str]:
        a, b, c, d = x + gap / 2, y - h + gap / 2, x + w - gap / 2, y - gap / 2
        mid = rf"({x + w / 2:.3f},{y - h / 2:.3f})"
        if value is None or value == "":
            return [rf"\draw[thin, black!25] ({a:.3f},{b:.3f}) rectangle ({c:.3f},{d:.3f});",
                    rf"\node[black!45] at {mid} {{--}};"]
        v = float(value)
        ink = "white" if min(abs(v), 6) / 6 * 90 >= 50 else "black"
        text = signed(v, 0) if n is None else rf"{signed(v, 1)}\\[-1pt]{{\scriptsize \textit{{n}} = {n}}}"
        return [rf"\fill[{colour(v)}] ({a:.3f},{b:.3f}) rectangle ({c:.3f},{d:.3f});",
                rf"\node[text={ink}, align=center, inner sep=0pt] at {mid} {{{text}}};"]

    out = [r"\definecolor{balance-skill}{HTML}{2166AC}", r"\definecolor{balance-challenge}{HTML}{B2182B}"]
    for i, label in enumerate(labels):
        out.append(rf"\node[title, anchor=south] at ({x0(i, 0) + len(parts) * w / 2:.3f},0.40) {{{label}}};")
        for k, part in enumerate(parts):
            out.append(rf"\node[note, anchor=south] at ({x0(i, k) + w / 2:.3f},0.02) {{Part {part}}};")
    top = 0.0
    for title, key, count in [("Post-task rating", "_gap", None), ("Mean of the in-situ ratings", "_probe_gap", "_probe_n")]:
        if top:
            top -= block
        out.append(rf"\node[title, anchor=south east, inner sep=0pt] at (-0.15,{top + 0.08:.3f}) {{{title}}};")
        for j, d in enumerate(DIMENSIONS):
            y = top - j * h
            challenge, skill = DIMENSION_TITLES[d].split(" / ")
            out.append(rf"\node[anchor=east, align=right, inner sep=0pt] at (-0.15,{y - h / 2:.3f}) {{{challenge} /\\{skill}}};")
            for i, label in enumerate(labels):
                for k, part in enumerate(parts):
                    r = by.get((label, part))
                    value = None if r is None else r[f"{d}{key}"]
                    n = None if r is None or count is None else r[f"{d}{count}"]
                    out += cell(x0(i, k), y, value, n)
        top -= len(DIMENSIONS) * h
    right = x0(len(labels) - 1, len(parts) - 1) + w
    sw, ly = 0.34, top - 0.65
    lx = right / 2 - 13 * sw / 2
    for s, v in enumerate(range(-6, 7)):
        out.append(rf"\fill[{colour(v)}] ({lx + s * sw + 0.01:.3f},{ly:.3f}) rectangle ({lx + (s + 1) * sw - 0.01:.3f},{ly + 0.28:.3f});")
        if v % 3 == 0:
            out.append(rf"\node[note, anchor=north] at ({lx + (s + 0.5) * sw:.3f},{ly - 0.03:.3f}) {{{signed(v, 0)}}};")
    out.append(rf"\node[note, anchor=east] at ({lx - 0.12:.3f},{ly + 0.14:.3f}) {{Challenge rated above skill}};")
    out.append(rf"\node[note, anchor=west] at ({lx + 13 * sw + 0.12:.3f},{ly + 0.14:.3f}) {{Skill rated above challenge}};")
    out.append(rf"\draw[thin, black!25] ({lx + 4.2 * sw:.3f},{ly - 0.78:.3f}) rectangle ({lx + 5.2 * sw - 0.02:.3f},{ly - 0.50:.3f});")
    out.append(rf"\node[black!45] at ({lx + 4.7 * sw - 0.01:.3f},{ly - 0.64:.3f}) {{--}};")
    out.append(rf"\node[note, anchor=west] at ({lx + 5.2 * sw + 0.08:.3f},{ly - 0.64:.3f}) {{No in-situ rating}};")
    return HEADER + rf"""% A bare tikzpicture, to be read with \input inside a figure environment;
% figure, title and note are thesis TikZ styles.
% Caption: Perceived skill minus perceived challenge in the four pairs of dimensions in each episode, after the task and in situ.
\begin{{tikzpicture}}[
    alt={{Heatmap of perceived skill minus perceived challenge, with the four pairs of dimensions as rows and the {len(rows)} episodes as columns, grouped by participant. The upper block gives the post-task ratings, and the lower block gives the mean of the in-situ ratings with the number of ratings behind it. Each cell shows its value on a scale from minus six to plus six; blue cells mark skill rated above challenge and red cells challenge rated above skill. A dash marks a pair without an in-situ rating.}},
    figure]
{chr(10).join(out)}
\end{{tikzpicture}}
"""


def plane_figure(rows: list[dict[str, Any]]) -> str:
    """The post-task ratings of each episode on the challenge-skill plane of thesis Figure 1.1.

    One panel for each episode (participants as columns, Parts as rows), skill on the horizontal
    and challenge on the vertical axis, both on the seven-point scale. The diagonal marks equal
    ratings, and the shaded triangle above it marks challenge rated above skill. Each pair of
    dimensions has its own marker; the two evaluative pairs are filled. Markers are set apart along
    the diagonal by a small fixed offset, so that pairs with equal ratings stay visible and a pair
    with equal ratings stays on the diagonal.
    """
    labels = list(dict.fromkeys(r["label"] for r in rows))
    parts = sorted({str(r["part"]) for r in rows})
    by = {(r["label"], str(r["part"])): r for r in rows}
    side, gap, unit = 3.0, 0.45, 0.5
    offset = {"C1": (-0.18, -0.18), "C2": (-0.06, -0.06), "C3": (0.06, 0.06), "C4": (0.18, 0.18)}

    def marker(d: str, x: float, y: float) -> str:
        r = 0.085
        if d == "C1":
            return rf"\draw[fill=white] ({x:.3f},{y:.3f}) circle ({r:.3f});"
        if d == "C2":
            return rf"\draw[fill=black] ({x - r:.3f},{y - r:.3f}) rectangle ({x + r:.3f},{y + r:.3f});"
        if d == "C3":
            q = r * 1.35
            return rf"\draw[fill=black] ({x:.3f},{y + q:.3f}) -- ({x + q:.3f},{y:.3f}) -- ({x:.3f},{y - q:.3f}) -- ({x - q:.3f},{y:.3f}) -- cycle;"
        q = r * 1.3
        return rf"\draw[fill=white] ({x:.3f},{y + q:.3f}) -- ({x + q:.3f},{y - q * 0.75:.3f}) -- ({x - q:.3f},{y - q * 0.75:.3f}) -- cycle;"

    out = [r"\definecolor{balance-challenge}{HTML}{B2182B}"]
    for i, label in enumerate(labels):
        x0 = i * (side + gap)
        out.append(rf"\node[title, anchor=south] at ({x0 + side / 2:.3f},0.10) {{{label}}};")
        for k, part in enumerate(parts):
            y0 = -(k + 1) * side - k * gap
            out.append(rf"\fill[balance-challenge!12!white] ({x0:.3f},{y0:.3f}) -- ({x0:.3f},{y0 + side:.3f}) -- ({x0 + side:.3f},{y0 + side:.3f}) -- cycle;")
            out.append(rf"\draw[black!45, thin] ({x0:.3f},{y0:.3f}) -- ({x0 + side:.3f},{y0 + side:.3f});")
            out.append(rf"\draw ({x0:.3f},{y0:.3f}) rectangle ({x0 + side:.3f},{y0 + side:.3f});")
            for v in (1, 4, 7):
                t = (v - 1) * unit
                out.append(rf"\draw ({x0 + t:.3f},{y0:.3f}) -- ({x0 + t:.3f},{y0 - 0.06:.3f}) ({x0:.3f},{y0 + t:.3f}) -- ({x0 - 0.06:.3f},{y0 + t:.3f});")
                if k == len(parts) - 1:
                    out.append(rf"\node[note, anchor=north] at ({x0 + t:.3f},{y0 - 0.08:.3f}) {{{v}}};")
                if i == 0:
                    out.append(rf"\node[note, anchor=east] at ({x0 - 0.08:.3f},{y0 + t:.3f}) {{{v}}};")
            if i == len(labels) - 1:
                out.append(rf"\node[title, rotate=-90, anchor=south] at ({x0 + side + 0.12:.3f},{y0 + side / 2:.3f}) {{Part {part}}};")
            r = by.get((label, part))
            if r is None:
                continue
            for d in DIMENSIONS:
                c, s = r.get(f"{d}_challenge"), r.get(f"{SKILLS[d]}_skill")
                if c in (None, "") or s in (None, ""):
                    continue
                dx, dy = offset[d]
                out.append(marker(d, x0 + (float(s) - 1) * unit + dx, y0 + (float(c) - 1) * unit + dy))
    width = len(labels) * side + (len(labels) - 1) * gap
    bottom = -len(parts) * side - (len(parts) - 1) * gap
    out.append(rf"\node[title, anchor=north] at ({width / 2:.3f},{bottom - 0.45:.3f}) {{Perceived skill, post-task}};")
    out.append(rf"\node[title, rotate=90, anchor=south] at (-0.45,{bottom / 2:.3f}) {{Perceived challenge, post-task}};")
    ly = bottom - 1.15
    entries = [(d, DIMENSION_TITLES[d]) for d in DIMENSIONS]
    for n, (d, title) in enumerate(entries):
        x = (n // 2) * 0.45 * width + 0.3
        y = ly - (n % 2) * 0.45
        out.append(marker(d, x, y))
        out.append(rf"\node[anchor=west, inner sep=0pt] at ({x + 0.25:.3f},{y:.3f}) {{{title}}};")
    y = ly - 2 * 0.45
    out.append(rf"\fill[balance-challenge!12!white] (0.18,{y - 0.12:.3f}) rectangle (0.42,{y + 0.12:.3f});")
    out.append(rf"\node[anchor=west, inner sep=0pt] at (0.55,{y:.3f}) {{Challenge rated above skill}};")
    return HEADER + rf"""% A bare tikzpicture, to be read with \input inside a figure environment;
% figure, title and note are thesis TikZ styles.
% Caption: Perceived challenge and skill in the four pairs of dimensions in each episode, after the task.
\begin{{tikzpicture}}[
    alt={{Eight small panels, one for each episode, with the participants as columns and Parts A and B as rows. Each panel plots perceived skill on the horizontal axis against perceived challenge on the vertical axis, both from 1 to 7, as rated after the task. A diagonal marks equal ratings, and the shaded area above it marks challenge rated above skill. Each panel holds four markers, one for each pair of dimensions; the markers of output verification and code review and of mental model maintenance and code comprehension are filled.}},
    figure]
{chr(10).join(out)}
\end{{tikzpicture}}
"""
