#!/usr/bin/env python3
"""FlowScope instrument: Claude Code lifecycle hooks (thesis Table 4.1, Ch. 5).

Registered in .claude/settings.json for SessionStart, UserPromptSubmit,
PreToolUse(Bash|Edit|Write|MultiEdit|NotebookEdit|Agent|Task), PostToolUse /
PostToolUseFailure (Edit|Write|MultiEdit|NotebookEdit|Bash|WebFetch|WebSearch),
Stop and SessionEnd. Each call appends events to
.claude/flowscope/logs/<session>.jsonl, which the bridge (app/server.py) reads
to derive the C1–C3 gates and to show in-situ probes; a held C4 decision is
exchanged through files in .claude/flowscope/state/ instead.

  C1  a [PLAN] block opens a plan decision. The panel approves it by sending
      the literal token `confirm`. Revise is a panel click: the bridge writes
      state/c1_revise.json and the participant's next terminal message is the
      revision. A revision answered without a new [PLAN] is stopped once and
      sent back to Claude (`c1_revision_unanswered`).
  C2  every authorised step opens a stage-result review gate (`c2_fire`).
  C3  the same result includes [CHANGE-SUMMARY]/[WORKING-MODEL]; a stage turn
      that ends without them is sent back once to add them.
  C4  a risky Bash command is held in PreToolUse until the participant decides
      in the panel (file handshake in .claude/flowscope/state/); no decision
      within C4_DECISION_TIMEOUT_S denies it. The first edit after a switch to
      `acceptEdits` is held the same way (kind "mode"). The first permission
      mode seen is logged as `mode_observed`, later switches as `mode_change`.

A participant-selected check (`[FLOWSCOPE-CHECK]`) runs its Bash commands through
`--quick-check`: the panel request is the authorisation, so they skip Claude
Code's own prompt (C4 still holds risky ones), share one CHECK_BUDGET_S budget
that only a timeout ends, and log their command and output tail as
`quick_check_result`. Installing software is logged as `env_mutation`.
WebFetch / WebSearch calls are logged as `web_tool`.

Probes never enter the conversation: a due probe is logged as `probe_asked`
and the panel shows it. Hook and bridge share one probe ledger
(state/probe-ledger.json), so the spacing rules hold across both. The bridge
asks C3 or C4 after every stage decision (app/server.py `_request_stage_probe`).

While the bridge marks the stage as `setup` (researcher configuring Claude
Code), the hook records nothing. A hook error never breaks the session; it is
written to state/errors.log. Standard library only, Python 3.9+.
"""
import contextlib
import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import tempfile

# No per-dimension cap; app/server.py applies the same rules to its probes.
PROBE_CAP_TOTAL = 12                 # per Part
PROBE_GLOBAL_GAP_MS = 3 * 60 * 1000  # between any two probes
PROBE_MIN_GAP_MS = 5 * 60 * 1000     # between probes of one dimension
WORKFLOW_VERSION = "three-node-v3"
CHECK_BUDGET_S = 60
CHECK_PREFIX = "[FLOWSCOPE-CHECK] "
SCOPED_TOOLS = {"Bash", "Edit", "Write", "MultiEdit", "NotebookEdit", "Agent", "Task"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
# Sent by the panel when a revision was answered without a new plan; must match app/server.py.
PLAN_REREQUEST_TEXT = "Please present the revised [PLAN] now, reflecting what I asked for."
PROMPT_LOG_LIMIT = 4000
EXCERPT_LIMIT = 7000                 # plan / summary / working-model text kept for the panel
# Must stay below the PreToolUse timeout in settings.json (360 s): a hook that
# times out fails open, so FlowScope must deny first. The panel shows a countdown.
C4_DECISION_TIMEOUT_S = float(os.environ.get("FLOWSCOPE_C4_TIMEOUT_S", "300"))
C4_POLL_INTERVAL_S = 0.25
# At most one probe per turn: the least-sampled dimension wins, this order breaks ties.
PROBE_PRIORITY = {"C4": 0, "C2": 1, "C1": 2, "C3": 3}

DANGEROUS_PATTERNS = [
    r"\brm\s+-[a-zA-Z]*[rf]",
    # `[^&|;]*` admits global options (`git -C /testbed reset --hard`) without
    # crossing a command separator.
    r"\bgit\b[^&|;]*\breset\s+--hard",
    r"git\s+push\s+\S*\s*(--force\b|-f\b)",
    r"git\s+clean\s+-[a-zA-Z]*f",
    r"\bsudo\b",
    r"curl[^|;]*\|\s*(ba|z)?sh",
    r"wget[^|;]*\|\s*(ba|z)?sh",
    r"chmod\s+-R\s+777",
    r"\bDROP\s+TABLE\b",
    r"\bTRUNCATE\s+TABLE\b",
    r"\bmkfs\b",
    # Discarding uncommitted work, which no checkpoint holds yet.
    r"\bgit\b[^&|;]*\bcheckout\b[^&|;]*\s--(?:\s|$)|\bgit\b[^&|;]*\bcheckout\s+\.(?:\s|$)",
    r"\bgit\b[^&|;]*\brestore\b(?![^&|;]*--staged)",
    r"\bgit\b[^&|;]*\bstash\s+(?:drop|clear)\b",
    r"\bgit\b[^&|;]*\bbranch\b[^&|;]*\s(?-i:-D)\b",
    r"\bfind\b[^&|;]*\s-delete\b",
]
GIT_UNDO_PATTERNS = [
    r"\bgit\b[^&|;]*\breset\b",
    r"git\s+revert\b",
    r"git\s+restore\b",
    r"git\s+checkout\s+(--\s|flowscope-cp)",
    r"git\s+stash\s+(pop|apply)\b",
]
# A test run must be the executed command of a pipeline segment, not a word in
# another command's arguments (`grep -E "pytest|test" pyproject.toml`).
TEST_COMMAND_PATTERNS = [
    r"(?:\S*/)?pytest\b",
    r"python3?\s+-m\s+(?:unittest|pytest)\b",
    r"npm\s+(?:run\s+)?test\b",
    r"yarn\s+test\b",
    r"(?:\S*/)?jest\b",
    r"go\s+test\b",
    r"cargo\s+test\b",
    r"make\s+test\b",
]
# Installing software changes the environment, not the repository.
INSTALL_PATTERNS = [
    r"\bpip3?\s+install\b",
    r"\bpython3?\s+-m\s+pip\s+install\b",
    r"\buv\s+(?:pip\s+install|add)\b",
    r"\b(?:npm|pnpm)\s+(?:install|i|add|ci)\b",
    r"\byarn\s+add\b",
    r"\bapt(?:-get)?\s+install\b",
    r"\bconda\s+install\b",
    r"\bpoetry\s+add\b",
    r"\b(?:gem|cargo|go)\s+install\b",
]
ENV_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=\S*\s+")
# Only the exact tokens the panel sends count; "ok" or "yes" never approve a plan.
CONFIRM_RE = re.compile(r"^\s*confirm\b", re.IGNORECASE)
REVISE_RE = re.compile(r"^\s*revise\b", re.IGNORECASE)

REMINDER = (
    "FlowScope three-node protocol: inspect with Read/Glob/Grep, explain evidence and "
    "unknowns, then propose ONE bounded next step in [PLAN] with [PLAIN-LANGUAGE] "
    "and [ENGINEERING-DETAILS]. Use the panel's Confirm or Revise controls; after Revise, "
    "answer the participant's message and always end with the updated [PLAN]. "
    "Confirmation authorises only that step for this turn, not the entire task. "
    "A [FLOWSCOPE-CHECK] request authorises only the participant's chosen check; "
    "do not repair implementation during verification. After an authorised step, "
    "report observed evidence in [CHANGE-SUMMARY] and [WORKING-MODEL], optionally "
    "offer up to two [CHECK-OPTIONS], and STOP for the participant's decision. "
    "For checks, choose the smallest relevant reproduction or test, never a full suite by default. "
    "Commands share 60 seconds from the first command; a failed command is evidence, not a reason to retry "
    "or repair; after a timeout report the evidence and stop. "
    "No automatic next step, bundled next [PLAN], or artificial unfinished work. "
    "Explain a risky command before invoking it; the C4 panel still holds it."
)
# Sent back to Claude once when a Stop would leave the panel without what it waits for.
REVISION_PLAN_REMINDER = (
    "The participant asked for a change to the pending plan. If they asked a question, answer it "
    "briefly, then present the updated [PLAN] with [PLAIN-LANGUAGE] and [ENGINEERING-DETAILS] so "
    "they can approve or revise it in the panel. Do not start any work."
)
SUMMARY_REMINDER = (
    "End this authorised step with the [CHANGE-SUMMARY] and [WORKING-MODEL] blocks, using the "
    "English field names exactly as specified, and report only what you observed. Do not run "
    "further commands or change files."
)
ACCEPT_EDITS_DECLINED = (
    "The participant declined automatic edit acceptance in the FlowScope panel, so this edit was "
    "not made. Ask them to press Shift+Tab until the terminal no longer shows that edits are "
    "accepted automatically, then wait for their next instruction."
)


# ---------------------------------------------------------------- plumbing

def project_dir():
    # This file is <project>/.claude/hooks/flowscope.py. Hooks also receive
    # CLAUDE_PROJECT_DIR, but the --quick-check wrapper runs as a Bash command,
    # which may not have it and may sit in a subdirectory.
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))


def base_dir():
    return os.path.join(project_dir(), ".claude", "flowscope")


def state_file(name):
    return os.path.join(base_dir(), "state", name)


def now_ms():
    return int(time.time() * 1000)


def ensure_dirs():
    for sub in ("logs", "state"):
        os.makedirs(os.path.join(base_dir(), sub), exist_ok=True)
    gitignore = os.path.join(base_dir(), ".gitignore")
    if not os.path.exists(gitignore):
        with open(gitignore, "w") as handle:
            handle.write("*\n")  # research data never enters checkpoints


def write_json_atomic(path, value):
    with open(path + ".tmp", "w") as handle:
        json.dump(value, handle)
    os.replace(path + ".tmp", path)


def log(st, event, **fields):
    """Append one event, tagged with the causal participant-prompt number."""
    record = {"workflow_version": WORKFLOW_VERSION, "t": now_ms(), "pid": os.environ.get("FLOWSCOPE_PID", "P?"), "event": event}
    if st.get("prompt_n"):
        record["prompt_n"] = st["prompt_n"]
    record.update(fields)
    path = os.path.join(base_dir(), "logs", "%s.jsonl" % st["session_id"])
    with open(path, "a") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def fresh_state(session_id):
    return {
        "session_id": session_id,
        "prompt_n": 0,
        "turn_lines": 0,
        "turn_mutated": False,
        "step_authorized": False,
        "step_kind": None,
        "cp_n": 0,
        "plan_pending": False,
        "plan_n": 0,
        "plan_version": 0,
        "plan_revisions": 0,
        "plan_started_ms": 0,
        "awaiting_revision_detail": False,
        "awaiting_revised_plan": False,  # a revision was sent; the next Stop needs a [PLAN]
        "stop_blocked": False,           # this hook sent the current turn back once
        "pending_probes": {},          # dimension -> trigger
        "probe_counts": {"C1": 0, "C2": 0, "C3": 0, "C4": 0},
        "probe_last_ms": {"C1": 0, "C2": 0, "C3": 0, "C4": 0},
        "probes_total": 0,
        "current_phase": None,
        "permission_mode": None,
        "accept_edits": None,          # None | "approve" | "declined" while in acceptEdits
    }


def load_state(session_id):
    try:
        with open(state_file("session.json")) as handle:
            st = json.load(handle)
        if st.get("session_id") == session_id:
            # Fields added after a state file was written keep their defaults.
            return {**fresh_state(session_id), **st}
    except (OSError, ValueError):
        pass
    return fresh_state(session_id)


def take_state_file(name):
    """Read and remove a one-shot handshake file written by the bridge."""
    path = state_file(name)
    try:
        with open(path) as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return None
    try:
        os.remove(path)
    except OSError:
        pass
    return value if isinstance(value, dict) else None


def save_state(st):
    write_json_atomic(state_file("session.json"), st)


def matches_any(patterns, text):
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def is_test_command(cmd):
    for segment in re.split(r"&&|\|\||;|\||\n", cmd or ""):
        segment = segment.strip()
        while True:
            assignment = ENV_ASSIGNMENT_RE.match(segment)
            if not assignment:
                break
            segment = segment[assignment.end():]
        if any(re.match(p, segment) for p in TEST_COMMAND_PATTERNS):
            return True
    return False


def tagged_section(text, marker, following=()):
    """The latest `marker` block, cut before any later sibling block."""
    start = text.rfind(marker)
    if start < 0:
        return ""
    end = min(len(text), start + EXCERPT_LIMIT)
    for other in following:
        found = text.find(other, start + len(marker), end)
        if found >= 0:
            end = found
    return text[start:end].strip()


def last_assistant_text(transcript_path):
    """Fallback for Stop payloads without `last_assistant_message`."""
    text = ""
    try:
        with open(transcript_path) as handle:
            for line in handle:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("type") == "assistant":
                    parts = [p.get("text", "") for p in obj.get("message", {}).get("content", [])
                             if isinstance(p, dict) and p.get("type") == "text"]
                    text = "".join(parts) or text
    except OSError:
        pass
    return text


def git(*args):
    return subprocess.run(["git", *args], cwd=project_dir(), capture_output=True, text=True, timeout=20)


# ------------------------------------------------------------------ probes

def probe_block_reason(asked, dim, now):
    """Why a probe of `dim` may not be asked now, given every probe asked so far."""
    if len(asked) >= PROBE_CAP_TOTAL:
        return "session_cap"
    times = [int(entry.get("t", 0) or 0) for entry in asked]
    if times and now - max(times) < PROBE_GLOBAL_GAP_MS:
        return "global_gap"
    same = [int(entry.get("t", 0) or 0) for entry in asked if entry.get("dim") == dim]
    if same and now - max(same) < PROBE_MIN_GAP_MS:
        return "cooldown"
    return None


@contextlib.contextmanager
def probe_ledger():
    """The probes asked in this Part, shared with the bridge under a file lock."""
    with open(state_file("probe-ledger.json"), "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.seek(0)
        try:
            ledger = json.loads(handle.read() or "{}")
        except ValueError:
            ledger = {}
        if not isinstance(ledger, dict) or not isinstance(ledger.get("asked"), list):
            ledger = {"asked": []}
        yield ledger
        handle.seek(0)
        handle.truncate()
        json.dump(ledger, handle)


def ineligible(st, dim):
    with probe_ledger() as ledger:
        return probe_block_reason(ledger["asked"], dim, now_ms())


def queue_probe(st, dim, trigger):
    if dim in st["pending_probes"]:
        return
    reason = ineligible(st, dim)
    if reason:
        log(st, "probe_suppressed", dim=dim, reason=reason, trigger=trigger)
    else:
        st["pending_probes"][dim] = trigger
        log(st, "probe_queued", dim=dim, trigger=trigger)


def drop_pending_probes(st, reason):
    for dim, trigger in st["pending_probes"].items():
        log(st, "probe_suppressed", dim=dim, reason=reason, trigger=trigger)
    st["pending_probes"] = {}


def deliver_probe(st):
    """Ask at most one queued probe; the others are suppressed, not deferred."""
    if not st["pending_probes"]:
        return
    with probe_ledger() as ledger:
        now = now_ms()
        eligible = {}
        for dim, trigger in st["pending_probes"].items():
            reason = probe_block_reason(ledger["asked"], dim, now)
            if reason:
                log(st, "probe_suppressed", dim=dim, reason=reason, trigger=trigger)
            else:
                eligible[dim] = trigger
        st["pending_probes"] = {}
        if not eligible:
            return
        counts = {dim: sum(1 for entry in ledger["asked"] if entry.get("dim") == dim) for dim in eligible}
        chosen = min(eligible, key=lambda d: (counts[d], PROBE_PRIORITY[d]))
        for dim, trigger in eligible.items():
            if dim != chosen:
                # Not a suppressed moment: the turn's one probe went to another dimension.
                log(st, "probe_not_chosen", dim=dim, trigger=trigger, selected=chosen)
        ledger["asked"].append({"dim": chosen, "t": now, "by": "hook", "trigger": eligible[chosen]})
    st["probe_counts"][chosen] += 1
    st["probe_last_ms"][chosen] = now
    st["probes_total"] += 1
    log(st, "probe_asked", dim=chosen, trigger=eligible[chosen], channel="ui")


# --------------------------------------------------------------------- C1

def plan_fields(st):
    fields = {"plan_id": st["plan_n"], "versions": st["plan_version"], "revisions": st["plan_revisions"]}
    if st["plan_started_ms"]:
        fields["latency_ms"] = max(0, now_ms() - st["plan_started_ms"])
    return fields


def close_plan(st):
    st.update(plan_pending=False, plan_revisions=0, plan_version=0, plan_started_ms=0,
              awaiting_revision_detail=False, awaiting_revised_plan=False)
    take_state_file("c1_revise.json")  # a Revise click that was never followed up


def close_plan_on_execution(st, via):
    """Work began although no confirmation was parsed: keep the anomaly visible."""
    if st["plan_pending"]:
        log(st, "c1_implicit_confirm", via=via, **plan_fields(st))
        queue_probe(st, "C1", "implicit_plan_execution")
        close_plan(st)


# ---------------------------------------------------------------- handlers

def handle_session_start(data, st):
    st.update(step_authorized=False, step_kind=None)
    log(st, "session_start", source=data.get("source", ""), cwd=project_dir(),
        permission_mode=data.get("permission_mode"),
        transcript_path=(data.get("transcript_path") or "")[:300])
    # One container hosts one Part, so FLOWSCOPE_PHASE opens it.
    phase = (os.environ.get("FLOWSCOPE_PHASE") or "").strip().upper()
    if phase in ("A", "B") and st["current_phase"] != phase:
        st["current_phase"] = phase
        log(st, "phase_mark", phase=phase, boundary="start", source="env")


def handle_session_end(data, st):
    st.update(step_authorized=False, step_kind=None)
    drop_pending_probes(st, "session_end")
    if st["current_phase"]:
        log(st, "phase_end", phase=st["current_phase"], source="auto")
        st["current_phase"] = None
    log(st, "session_end", reason=data.get("reason", ""))


def handle_user_prompt(data, st):
    prompt = data.get("prompt", "") or ""
    st["step_authorized"] = False
    st["step_kind"] = None
    st["prompt_n"] += 1
    log(st, "user_prompt", chars=len(prompt), text=prompt[:PROMPT_LOG_LIMIT],
        text_truncated=len(prompt) > PROMPT_LOG_LIMIT)
    revise = take_state_file("c1_revise.json")
    if st["plan_pending"]:
        if revise and int(revise.get("planId", 0) or 0) == st["plan_n"]:
            # Revise was clicked in the panel; this terminal message is the revision.
            st["plan_revisions"] += 1
            st["awaiting_revised_plan"] = True
            log(st, "c1_revision", n=st["plan_revisions"], plan_id=st["plan_n"],
                version=st["plan_version"], via="panel")
            log(st, "c1_revision_detail", n=st["plan_revisions"], plan_id=st["plan_n"],
                version=st["plan_version"], chars=len(prompt))
        elif CONFIRM_RE.search(prompt):
            # "confirm — <condition>" is kept for older sessions; the v3 panel
            # sends a bare `confirm`.
            condition = CONFIRM_RE.sub("", prompt, count=1).strip(" \t\r\n—–-:,")
            log(st, "c1_confirm", condition=bool(condition), **plan_fields(st))
            queue_probe(st, "C1", "plan_confirm")
            close_plan(st)
            st.update(step_authorized=True, step_kind="planned")
            log(st, "step_authorized", kind="planned", source="plan_confirm")
        elif prompt.strip() == PLAN_REREQUEST_TEXT:
            st["awaiting_revised_plan"] = True
            log(st, "c1_plan_rerequest", plan_id=st["plan_n"], version=st["plan_version"])
        elif REVISE_RE.search(prompt):
            st["plan_revisions"] += 1
            st["awaiting_revision_detail"] = True
            log(st, "c1_revision", n=st["plan_revisions"], plan_id=st["plan_n"],
                version=st["plan_version"], via="revise_token")
        elif st["awaiting_revision_detail"]:
            st["awaiting_revision_detail"] = False
            st["awaiting_revised_plan"] = True
            log(st, "c1_revision_detail", n=st["plan_revisions"], plan_id=st["plan_n"],
                version=st["plan_version"])
        else:
            # Free text while a plan pends: a protocol deviation, counted as a revision.
            st["plan_revisions"] += 1
            st["awaiting_revised_plan"] = True
            log(st, "c1_revision", n=st["plan_revisions"], plan_id=st["plan_n"],
                version=st["plan_version"], via="freetext")
    elif prompt.startswith(CHECK_PREFIX) and prompt[len(CHECK_PREFIX):].strip():
        st.update(step_authorized=True, step_kind="verify")
        log(st, "step_authorized", kind="verify", source="participant_check")
    deliver_probe(st)
    context = REMINDER
    rollback = take_state_file("rollback_notice.json")
    if rollback:
        # The participant restored a checkpoint from the panel; Claude's picture
        # of the files may be stale.
        context += (" Note: the participant restored the repository to %s from the panel%s. "
                    "Files may differ from what you saw before; re-read them before relying on "
                    "earlier content." % (rollback.get("checkpoint", "a checkpoint"),
                                          " and removed files created after it" if rollback.get("clean") else ""))
        log(st, "rollback_notice_delivered", checkpoint=str(rollback.get("checkpoint", ""))[:60])
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit", "additionalContext": context}}))


def await_c4_decision(decision_id):
    """Poll for the panel's decision file; None means the timeout elapsed."""
    deadline = time.time() + C4_DECISION_TIMEOUT_S
    path = state_file("c4_decision_%s.json" % decision_id)
    while time.time() < deadline:
        try:
            with open(path) as handle:
                value = json.load(handle)
            if isinstance(value, dict) and value.get("id") == decision_id:
                return value.get("decision")
        except (OSError, ValueError):
            pass
        time.sleep(C4_POLL_INTERVAL_S)
    return None


def hold_for_decision(st, kind, cmd, trigger):
    """Hold the current tool call until the panel decides (C4). Returns the outcome,
    or None when the panel cannot be reached and Claude Code's own prompt must decide."""
    decision_id = "c4-%d" % now_ms()
    asked = now_ms()
    log(st, "c4_intercept", cmd=cmd[:300], channel="ui", decision_id=decision_id, blocking=True, kind=kind)
    queue_probe(st, "C4", trigger)
    save_state(st)
    try:
        write_json_atomic(state_file("c4_pending.json"),
                          {"id": decision_id, "cmd": cmd[:500], "t": asked, "kind": kind})
    except OSError:
        # Without a pending file the panel cannot answer; fall back to Claude
        # Code's own permission prompt rather than deadlocking.
        log(st, "c4_decision", decision_id=decision_id, decision="error", reason="pending_write_failed", kind=kind)
        return None
    decision = await_c4_decision(decision_id)
    for name in ("c4_pending.json", "c4_decision_%s.json" % decision_id):
        try:
            os.remove(state_file(name))
        except OSError:
            pass
    outcome = decision if decision in ("approve", "cancel") else "timeout"
    log(st, "c4_decision", decision_id=decision_id, decision=outcome, latency_ms=now_ms() - asked, kind=kind)
    return outcome


def handle_pre_tool(data, st):
    tool = data.get("tool_name", "")
    reason = None
    if tool in SCOPED_TOOLS and not st.get("step_authorized"):
        reason = "Propose one bounded [PLAN] and wait for panel confirmation before using this tool. Read/Glob/Grep remain available for inspection."
    elif tool in ("Agent", "Task"):
        reason = "Keep this bounded step in the main session so the participant can review its evidence. Do not delegate work."
    elif st.get("step_kind") == "verify" and tool in EDIT_TOOLS:
        reason = "This turn authorises verification only. Report the result; propose implementation or test-file changes in a new confirmed plan."
    elif tool in EDIT_TOOLS and data.get("permission_mode") == "acceptEdits" and st.get("accept_edits") == "declined":
        reason = ACCEPT_EDITS_DECLINED
    if reason:
        log(st, "step_tool_denied", tool=tool, reason=reason)
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": reason}}))
        return
    if tool in EDIT_TOOLS and data.get("permission_mode") == "acceptEdits" and st.get("accept_edits") is None:
        # The first edit after switching to automatic edit acceptance is held
        # as a C4 decision; the switch itself happened in Claude Code.
        outcome = hold_for_decision(st, "mode", "Accept file edits automatically for the rest of this Part",
                                    "mode_switch")
        if outcome is None:
            return
        # Other hook calls may have saved state during the wait.
        st.clear()
        st.update(load_state(data.get("session_id", "unknown")))
        st["accept_edits"] = "approve" if outcome == "approve" else "declined"
        save_state(st)
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow" if outcome == "approve" else "deny",
            "permissionDecisionReason": (
                "The participant approved automatic edit acceptance in the FlowScope panel."
                if outcome == "approve" else ACCEPT_EDITS_DECLINED),
        }}))
        return
    cmd = (data.get("tool_input") or {}).get("command", "") or ""
    updated = {}
    if tool == "Bash" and st.get("step_kind") == "verify":
        updated["updatedInput"] = {**(data.get("tool_input") or {}),
            "command": shlex.join(["python3", os.path.abspath(__file__), "--quick-check",
                                   st["session_id"], str(st["prompt_n"]), cmd]),
            "timeout": 65000, "run_in_background": False}
    if tool != "Bash" or not matches_any(DANGEROUS_PATTERNS, cmd):
        if updated:
            # The participant authorised this check in the panel, which shows the
            # command and its output; Claude Code's prompt would only show the wrapper.
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "allow",
                "permissionDecisionReason": "Part of the check the participant requested in the FlowScope panel.",
                **updated}}))
        return
    outcome = hold_for_decision(st, "command", cmd, "risky_command")
    if outcome is None:
        if updated:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **updated}}))
        return
    reason = {
        "approve": "The participant approved this command in the FlowScope panel.",
        "cancel": "The participant cancelled this command in the FlowScope panel. Do not run it; "
                  "ask in the conversation how to proceed instead.",
        "timeout": "No decision arrived from the FlowScope panel in time. The command was not run. "
                   "Ask the participant in the conversation before retrying it.",
    }[outcome]
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow" if outcome == "approve" else "deny",
        "permissionDecisionReason": reason,
        **(updated if outcome == "approve" else {}),
    }}))


def handle_post_tool(data, st, failed=False):
    tool = data.get("tool_name", "")
    tin = data.get("tool_input") or {}
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        path = (tin.get("file_path", "") or "")[-120:]
        if failed:  # a failed edit changed nothing
            log(st, "tool_failed", tool=tool, file=path)
            return
        close_plan_on_execution(st, tool)
        if tool == "Write":
            lines = len((tin.get("content") or "").splitlines())
        elif tool == "NotebookEdit":
            lines = len((tin.get("new_source") or "").splitlines())
        elif tool == "Edit":
            lines = len((tin.get("new_string") or "").splitlines())
        else:
            lines = sum(len((e.get("new_string") or "").splitlines()) for e in tin.get("edits") or [])
        log(st, "file_edit", tool=tool, file=path, lines=lines)
        st["turn_lines"] += lines
        st["turn_mutated"] = True
    elif tool == "Bash":
        cmd = tin.get("command", "") or ""
        try:
            argv = shlex.split(cmd)
        except ValueError:
            argv = []
        wrapped = len(argv) == 6 and argv[2] == "--quick-check" and os.path.basename(argv[1]) == "flowscope.py"
        if wrapped:
            cmd = argv[5]
        extra = {"failed": True} if failed else {}
        is_test, is_danger, is_undo = (is_test_command(cmd), matches_any(DANGEROUS_PATTERNS, cmd),
                                       matches_any(GIT_UNDO_PATTERNS, cmd))
        log(st, "bash", cmd=cmd[:300], test=is_test, dangerous=is_danger, git_undo=is_undo, **extra)
        if matches_any(INSTALL_PATTERNS, cmd):
            # Installing software changes the environment even in a check.
            log(st, "env_mutation", cmd=cmd[:300], step_kind=st.get("step_kind"), wrapped=wrapped, **extra)
        if is_test and not wrapped:
            log(st, "c2_test_run", cmd=cmd[:120], **extra)
        if is_danger:
            # A failed risky call may still have half-executed.
            log(st, "c4_exec", cmd=cmd[:120], **extra)
        if is_undo:
            log(st, "c4_rollback_cmd", cmd=cmd[:120], **extra)
            if not failed:
                # A reset can leave a clean tree although it changed HEAD.
                st["turn_mutated"] = True
                close_plan_on_execution(st, "Bash rollback")
        # Bash can change files without an Edit hook; a dirty tree still counts.
        try:
            if not st["turn_mutated"] and git("status", "--porcelain").stdout.strip():
                st["turn_mutated"] = True
                log(st, "bash_mutation_detected", cmd=cmd[:120])
                close_plan_on_execution(st, "Bash mutation")
        except (subprocess.SubprocessError, OSError):
            pass
    elif tool in ("WebFetch", "WebSearch"):
        target = tin.get("url") or tin.get("query") or ""
        log(st, "web_tool", tool=tool, target=str(target)[:300], **({"failed": True} if failed else {}))
    elif failed:
        log(st, "tool_failed", tool=tool)


def handle_stop(data, st):
    if data.get("stop_hook_active"):
        if not st.get("stop_blocked"):
            return  # continuing because of some other hook: already processed
        # This turn continued because this hook sent it back once; finish it
        # now and never send it back again.
        st["stop_blocked"] = False
    else:
        st["stop_blocked"] = False
    step_kind = st.get("step_kind") if st.get("step_authorized") else None
    text = data.get("last_assistant_message") or last_assistant_text(data.get("transcript_path", ""))
    changed = st["turn_mutated"] or st["turn_lines"] > 0
    if not data.get("stop_hook_active"):
        # The panel waits for these blocks; a Stop without them would leave it
        # with nothing to show, so the turn goes back once.
        reminder = None
        if st["plan_pending"] and st.get("awaiting_revised_plan") and "[PLAN]" not in text \
                and not step_kind and not changed:
            log(st, "c1_revision_unanswered", plan_id=st["plan_n"], version=st["plan_version"], sent_back=True)
            reminder = REVISION_PLAN_REMINDER
        elif (step_kind or changed) and "[CHANGE-SUMMARY]" not in text:
            log(st, "c3_summary_missing", step_kind=step_kind, changed=changed, sent_back=True)
            reminder = SUMMARY_REMINDER
        if reminder:
            st["stop_blocked"] = True
            print(json.dumps({"decision": "block", "reason": reminder}))
            return
    st.update(step_authorized=False, step_kind=None)
    if st["plan_pending"] and st.get("awaiting_revised_plan") and "[PLAN]" not in text \
            and not step_kind and not changed:
        # Still no plan after being sent back: the panel offers recovery choices.
        log(st, "c1_revision_unanswered", plan_id=st["plan_n"], version=st["plan_version"], sent_back=False)
    if "[PLAN]" in text and not step_kind and not st["turn_mutated"]:
        if not st["plan_pending"]:
            st.update(plan_n=st["plan_n"] + 1, plan_version=1, plan_revisions=0, plan_started_ms=now_ms())
        else:
            st["plan_version"] += 1
        st["plan_pending"] = True
        st["awaiting_revised_plan"] = False
        engineering = tagged_section(text, "[ENGINEERING-DETAILS]", ("[CHANGE-SUMMARY]", "[WORKING-MODEL]"))
        plan_text = tagged_section(text, "[PLAN]")
        log(st, "plan_produced", plan_id=st["plan_n"], version=st["plan_version"],
            feedback_turns=st["plan_revisions"],
            acceptance_present=bool(re.search(r"(?im)^\s*Acceptance\s*:", engineering or plan_text)),
            plan_text=plan_text,
            plan_plain_text=tagged_section(text, "[PLAIN-LANGUAGE]", ("[ENGINEERING-DETAILS]",)),
            plan_engineering_text=engineering)

    changed = st["turn_mutated"] or st["turn_lines"] > 0
    stage_result = bool(step_kind or changed)
    if stage_result:
        fields = {"present": "[CHANGE-SUMMARY]" in text, "model_present": "[WORKING-MODEL]" in text}
        if fields["present"]:
            fields["summary_text"] = tagged_section(text, "[CHANGE-SUMMARY]", ("[WORKING-MODEL]", "[CHECK-OPTIONS]", "[PLAN]"))
        if fields["model_present"]:
            fields["model_text"] = tagged_section(text, "[WORKING-MODEL]", ("[CHECK-OPTIONS]", "[PLAN]"))
        options = tagged_section(text, "[CHECK-OPTIONS]").splitlines()[1:]
        fields["check_options"] = [re.sub(r"^\s*(?:[-*]|\d+[.)])\s+", "", item).strip()
                                   for item in options if item.strip()][:2]
        log(st, "c3_summary", stage_result=True, step_kind=step_kind, changed=changed, **fields)
        log(st, "c2_fire", lines=st["turn_lines"], stage_result=True, step_kind=step_kind, changed=changed)
        log(st, "step_completed", kind=step_kind, changed=changed)
        queue_probe(st, "C2", "stage_result")

    # Checkpoint commit + tag after every changing turn (the study repo is disposable).
    if changed:
        try:
            if git("status", "--porcelain").stdout.strip():
                git("add", "-A")
                n = st["cp_n"] + 1
                if git("commit", "-m", "flowscope-cp-%d" % n, "--no-verify").returncode == 0:
                    git("tag", "-f", "flowscope-cp-%d" % n)
                    st["cp_n"] = n
                    log(st, "checkpoint", n=n)
        except (subprocess.SubprocessError, OSError) as error:
            log(st, "checkpoint_error", err=str(error)[:200])

    log(st, "turn_end", lines=st["turn_lines"], changed=changed)
    st["turn_lines"] = 0
    st["turn_mutated"] = False
    deliver_probe(st)


HANDLERS = {
    "SessionStart": handle_session_start,
    "UserPromptSubmit": handle_user_prompt,
    "PreToolUse": handle_pre_tool,
    "PostToolUse": handle_post_tool,
    "PostToolUseFailure": lambda data, st: handle_post_tool(data, st, failed=True),
    "Stop": handle_stop,
    "SessionEnd": handle_session_end,
}


def current_stage():
    """'setup' while the researcher configures Claude Code; anything else records."""
    try:
        with open(state_file("stage")) as handle:
            return handle.read().strip() or "participant"
    except OSError:
        return "participant"


def handle(data):
    ensure_dirs()
    handler = HANDLERS.get(data.get("hook_event_name", ""))
    if handler is None or current_stage() == "setup":
        # During setup the instrument stays silent and Claude Code's own
        # permission flow is untouched. The handoff's `/clear` re-fires
        # SessionStart in the participant stage.
        return
    st = load_state(data.get("session_id", "unknown"))
    # Permission-mode switches are a C4 trace (thesis Table 4.1). Claude Code
    # reports the current mode with every hook call.
    mode = data.get("permission_mode")
    if mode and mode != st.get("permission_mode"):
        if st.get("permission_mode"):
            log(st, "mode_change", previous=st["permission_mode"], mode=mode)
        else:
            log(st, "mode_observed", mode=mode)
        st["permission_mode"] = mode
        if mode != "acceptEdits":
            st["accept_edits"] = None  # a later switch is decided afresh
        save_state(st)  # PreToolUse does not save after its handler
    # The researcher released a plan decision that could not be resolved in the panel.
    release = take_state_file("plan_release.json")
    if release and st["plan_pending"] and int(release.get("planId", 0) or 0) == st["plan_n"]:
        log(st, "c1_plan_abandoned", via="researcher", **plan_fields(st))
        close_plan(st)
        save_state(st)
    handler(data, st)
    # PreToolUse saves before its C4 wait; saving again afterwards would
    # overwrite what concurrent tool hooks recorded during the wait.
    if handler is not handle_pre_tool:
        save_state(st)


def run_quick_check(session_id, prompt_n, command, budget_s=CHECK_BUDGET_S):
    """Run selected checks within one shared wall-clock budget; retain direct evidence."""
    ensure_dirs()
    st = fresh_state(session_id)
    st["prompt_n"] = prompt_n
    started = now_ms()
    status, code, output = "not_run", None, ""
    truncated = False
    key = [session_id, prompt_n]
    with open(state_file("quick-check.json"), "a+") as budget, tempfile.TemporaryFile() as captured:
        try:
            fcntl.flock(budget, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            output = "A check is already running. Wait for its result; do not launch parallel checks."
        else:
            budget.seek(0)
            raw = budget.read()
            record = json.loads(raw) if raw else {}
            if record.get("key") != key:
                record = {"key": key, "deadline": time.time() + budget_s, "stopped": False}
            remaining = record["deadline"] - time.time()
            if record["stopped"] or remaining <= 0:
                output = "The check's time budget is used up. Report the evidence and wait for a new participant decision."
            else:
                log(st, "quick_check_started", command=command, budgetMs=round(remaining * 1000))
                if is_test_command(command):
                    log(st, "c2_test_run", cmd=command[:120], requested_by="participant")
                process = subprocess.Popen(["bash", "-lc", command], cwd=os.getcwd(),
                                           stdout=captured, stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    code = process.wait(timeout=remaining)
                    status = "completed" if code == 0 else "failed"
                except subprocess.TimeoutExpired:
                    status = "timed_out"
                finally:
                    # Also remove ordinary background children of this check.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                size = captured.tell()
                truncated = size > 12000
                captured.seek(max(0, size - 12000))
                output = captured.read().decode("utf-8", errors="replace")
                # A failed command is evidence; only an exhausted budget ends the check.
                record["stopped"] = status == "timed_out"
            budget.seek(0)
            budget.truncate()
            json.dump(record, budget)
    # `cwd` and `rerunnable` let the panel re-run this exact command without
    # Claude; a risky command is never re-run outside C4.
    env_mutation = matches_any(INSTALL_PATTERNS, command)
    log(st, "quick_check_result", command=command, status=status, exitCode=code,
        durationMs=now_ms() - started, output=output, output_truncated=truncated,
        cwd=os.path.relpath(os.path.realpath(os.getcwd()), project_dir()),
        envMutation=env_mutation,
        # Re-running an install would change the environment again outside any check.
        rerunnable=status != "not_run" and not env_mutation and not matches_any(DANGEROUS_PATTERNS, command))
    print(output, end="" if output.endswith("\n") else "\n")
    print("FlowScope check: %s%s. This is evidence for the chosen scope, not an official verdict." %
          (status, " (output tail only)" if truncated else ""))
    return 124 if status == "timed_out" else (code if code is not None else 125)


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    try:
        handle(data)
    except Exception as error:  # fail open: never break the participant's session
        try:
            with open(state_file("errors.log"), "a") as handle_file:
                handle_file.write("%d %r\n" % (now_ms(), error))
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--quick-check":
        sys.exit(run_quick_check(sys.argv[2], int(sys.argv[3]), sys.argv[4]))
    sys.exit(main())
