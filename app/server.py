#!/usr/bin/env python3
"""FlowScope in-container bridge: one process per participant session.

This server runs INSIDE the study container (the image's CMD). It owns
the Claude Code pseudo-terminal, serves the built participant UI, and records
UI measurement events. Because it lives next to the repository, every
operation — diff, tests, file browsing, checkpoints, C4 decisions — is a plain
local call in /testbed; there is no docker dependency in this file.

Session configuration comes exclusively from the environment set by the host
launcher (`docker run -e …`), never from the browser:

    FLOWSCOPE_PID              pseudonymous participant code (docker run -e)
    FLOWSCOPE_PHASE            A | B (docker run -e)
    FLOWSCOPE_INSTANCE         packaged instance id (baked into the image)
    FLOWSCOPE_APP_DATA         UI event directory (/flowscope/data in the image)

The instrument (instrument hooks) writes its own JSONL under
/testbed/.claude/flowscope/; this server only ever reads that stream. UI
events are stored separately under FLOWSCOPE_APP_DATA. At shutdown the server
writes the participant patch and a git status snapshot into the same data
directory, so a study export needs only `docker cp` on the stopped container.

Standard library only. Binds 0.0.0.0 inside the container; the host launcher
publishes the port to 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import mimetypes
import os
import pty
import re
import shlex
import signal
import struct
import subprocess
import tempfile
import termios
import threading
import time
import uuid
from collections import deque
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse


APP_DIR = Path(__file__).resolve().parent
DIST_DIR = Path(os.environ.get("FLOWSCOPE_APP_DIST", APP_DIR / "dist"))
DATA_DIR = Path(os.environ.get("FLOWSCOPE_APP_DATA", APP_DIR / ".data"))
TESTBED = Path(os.environ.get("FLOWSCOPE_TESTBED", "/testbed"))
# Read by the hook: "setup" while the researcher configures Claude Code (nothing
# is recorded), "participant" after handoff.
STAGE_PATH = TESTBED / ".claude" / "flowscope" / "state" / "stage"
MAX_BODY = 1_000_000
MAX_COMMAND_OUTPUT = 240_000
PID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
EVENT_RE = re.compile(r"^ui_[a-z0-9_]{1,60}$")
CONTROLLED_EVENTS = {
    "ui_plan_confirm",
    "ui_plan_revise",
    "ui_plan_revise_cancel",
    "ui_plan_rerequest",
    "ui_plan_revision_detail",  # retired: the revision is typed in the terminal (v3)
    "ui_researcher_release",
    "ui_part_end_researcher",
    "ui_test_run",  # retired: preserve old logs, reject fabricated new measurements
    "ui_test_result",
    "ui_step_choice",
    "ui_next_step_request",
    "ui_check_rerun",
    "ui_diff_accept",
    "ui_diff_revise",
    "ui_summary_ack",
    "ui_summary_skip",
    "ui_summary_superseded",
    # Retired controls stay listed: this set is a BLOCKLIST for
    # /api/measurement, so no client can fabricate these events.
    "ui_emergency_interrupt",
    "ui_end_session",
    "ui_participant_withdraw",
}
CHECKPOINT_RE = re.compile(r"^flowscope-cp-[1-9][0-9]*$")
# The tag written at researcher-to-participant handoff: the repository exactly
# as the participant received it, and the only rollback target that exists
# before Claude's first change produces flowscope-cp-1.
STUDY_BASELINE_REF = "study-start"
DECISION_ID_RE = re.compile(r"^c4-[0-9]{1,20}$")
REPO_PATH_RE = re.compile(r"^[^\0]{1,300}$")
# The hook's C4 limit (instrument/hooks/flowscope.py); the panel counts down to it.
C4_DECISION_TIMEOUT_S = float(os.environ.get("FLOWSCOPE_C4_TIMEOUT_S", "300"))
CHECK_RERUN_BUDGET_S = 60          # the same budget as a check Claude runs
CHECK_OUTPUT_TAIL = 12_000         # the same output tail the hook keeps
NOTE_SOURCES = {"own", "suggestion", "edited_suggestion"}
NEXT_STEP_TEXT = "Please propose the next bounded step."
# Must match PLAN_REREQUEST_TEXT in instrument/hooks/flowscope.py.
PLAN_REREQUEST_TEXT = "Please present the revised [PLAN] now, reflecting what I asked for."
WORKFLOW_VERSION = "three-node-v3"
MAX_FILE_BYTES = 200_000
TERMINAL_OUTPUT_NAME = "terminal-output.jsonl"
TERMINAL_METADATA_NAME = "terminal-capture.json"
# Fixed in production; unit tests substitute a no-op so no real CLI is spawned.
CLAUDE_COMMAND = "claude --permission-mode manual"
# The probe rules of instrument/hooks/flowscope.py; both sides share one ledger.
PROBE_CAP_TOTAL = 12
PROBE_GLOBAL_GAP_MS = 3 * 60 * 1000
PROBE_MIN_GAP_MS = 5 * 60 * 1000
RESEARCHER_ACTIONS = {"release", "end"}

# What the participant patch diffs against, and what it never contains.
DIFF_BASE_SCRIPT = r"""
set -euo pipefail
ref=study-start
if ! git rev-parse -q --verify "$ref" >/dev/null; then
  ref=$(git rev-list --max-parents=0 HEAD | tail -n 1)
fi
tmpdir=$(mktemp -d)
trap 'rm -rf "$tmpdir"' EXIT
export GIT_INDEX_FILE="$tmpdir/index"
git read-tree "$ref"
git add -A -- . ':(exclude).claude/**' ':(exclude)TASK.md'
"""


class ApiError(Exception):
    def __init__(self, message: str, status: int = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


def now_ms() -> int:
    return int(time.time() * 1000)


def safe_identifier(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not PID_RE.fullmatch(text):
        raise ApiError(f"{label} must use 1–32 letters, numbers, '-' or '_'.")
    return text


def safe_repo_path(value: Any) -> str:
    path = str(value or "").strip()
    segments = path.split("/")
    if (
        not REPO_PATH_RE.fullmatch(path)
        or path.startswith("/")
        or "\\" in path
        or any(segment in {"", ".", ".."} for segment in segments)
        or segments[0] == ".claude"
    ):
        raise ApiError("Invalid repository path.")
    return path


def task_title(text: str) -> str:
    """Return the participant-visible issue title from TASK.md content."""
    after_rule = False
    for raw in text.splitlines():
        line = raw.strip()
        if line == "---":
            after_rule = True
            continue
        if after_rule and line:
            return line[:160]
    return "Task"


def json_lines(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        try:
            value = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(value, dict):
            events.append(value)
    return events


class SessionBridge:
    """Own one Claude Code pseudo-terminal and its measurement side channel."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self._rerun_lock = threading.Lock()  # one participant re-run at a time
        self.process: subprocess.Popen[bytes] | None = None
        self.master_fd: int | None = None
        self.reader: threading.Thread | None = None
        self.sequence = 0
        self.chunks: deque[tuple[int, str]] = deque(maxlen=6000)
        self.context: dict[str, Any] = {}
        self.exit_code: int | None = None
        self.task_cache: dict[str, str] | None = None
        self.finalized = False
        self.bridge_shutdown_recorded = False
        # Set when the participant completes the Part from the panel: the PTY
        # stays alive (transcript preserved) but refuses further input.
        self.part_complete = False
        self.withdrawn = False
        # "setup" until the researcher hands the session over to the participant.
        self.stage = "setup"
        # The browser replay deque above is deliberately bounded. The canonical
        # participant transcript is a separate append-only byte stream which
        # starts at handoff, so setup/authentication output is never research
        # data and long sessions are not truncated to the UI replay window.
        self.terminal_capture_active = False
        self.terminal_capture_finalized = False
        self.terminal_capture_fd: int | None = None
        self.terminal_capture_started_at: int | None = None
        self.terminal_capture_first_seq: int | None = None
        self.terminal_capture_last_seq: int | None = None
        self.terminal_capture_chunks = 0
        self.terminal_capture_bytes = 0
        self.terminal_capture_sha256 = hashlib.sha256()
        self.terminal_capture_metadata: dict[str, Any] | None = None

    def write_stage(self) -> None:
        """Publish the stage for the hook. Best-effort: the hook defaults to
        'participant' when the marker is missing."""
        try:
            STAGE_PATH.parent.mkdir(parents=True, exist_ok=True)
            STAGE_PATH.write_text(self.stage, encoding="utf-8")
        except OSError:
            pass

    def state(self) -> dict[str, Any]:
        with self.lock:
            running = self.process is not None and self.process.poll() is None
            return {
                "configured": bool(self.context),
                "running": running,
                "exitCode": self.exit_code,
                "cursor": self.sequence,
                "partComplete": self.part_complete,
                "withdrawn": self.withdrawn,
                "stage": self.stage,
                **self.context,
            }

    def start(
        self,
        pid: str,
        phase: str,
        instance: str = "",
    ) -> dict[str, Any]:
        pid = safe_identifier(pid, "Participant code")
        phase = str(phase or "").upper()
        if phase not in {"A", "B"}:
            raise ApiError("FLOWSCOPE_PHASE must be A or B.")
        if not (TESTBED / "TASK.md").is_file():
            raise ApiError(
                f"No task sheet at {TESTBED}/TASK.md. "
                "The container was not assembled as a verified FlowScope study image."
            )

        with self.lock:
            if self.process is not None and self.process.poll() is None:
                raise ApiError("A session is already running.", HTTPStatus.CONFLICT)

            session_id = f"{pid}-{phase}-{now_ms()}-{uuid.uuid4().hex[:6]}"
            command = [
                "bash",
                "-lc",
                'echo "FlowScope environment ready — starting Claude Code."; '
                f"{CLAUDE_COMMAND}; status=$?; echo; "
                'echo "Claude Code exited with status $status. '
                'Finish the review and questionnaire in the panel."',
            ]

            master_fd, slave_fd = pty.openpty()
            env = os.environ.copy()
            env.update(
                {
                    "TERM": "xterm-256color",
                    "COLORTERM": "truecolor",
                    "FLOWSCOPE_PID": pid,
                    "FLOWSCOPE_PHASE": phase,
                }
            )
            process = subprocess.Popen(
                command,
                cwd=TESTBED,
                env=env,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                start_new_session=True,
                close_fds=True,
            )
            os.close(slave_fd)
            self.process = process
            self.master_fd = master_fd
            self.sequence = 0
            self.chunks.clear()
            self.exit_code = None
            self.task_cache = None
            self.finalized = False
            self.bridge_shutdown_recorded = False
            self.part_complete = False
            self.withdrawn = False
            self.stage = "setup"
            self._reset_terminal_capture_locked()
            self.context = {
                "sessionId": session_id,
                "pid": pid,
                "phase": phase,
                "instance": instance,
                "startedAt": now_ms(),
            }
            self.resize(120, 36)
            self.reader = threading.Thread(target=self._read_loop, daemon=True)
            self.reader.start()

        self.write_stage()
        self.record("ui_session_start", {"instance": instance})
        return self.state()

    def _read_loop(self) -> None:
        process = self.process
        master_fd = self.master_fd
        if process is None or master_fd is None:
            return
        try:
            while True:
                try:
                    chunk = os.read(master_fd, 8192)
                except OSError:
                    break
                if not chunk:
                    break
                self._accept_terminal_chunk(chunk)
        finally:
            code = process.wait()
            with self.condition:
                self.exit_code = code
                self.condition.notify_all()
            self.record("ui_terminal_exit", {"exitCode": code})
            self.finalize_terminal_capture()
            try:
                os.close(master_fd)
            except OSError:
                pass

    def _reset_terminal_capture_locked(self) -> None:
        """Reset capture bookkeeping before a new session.

        The caller owns ``self.lock``. A still-open descriptor is closed
        defensively; normal sessions finalize it before another session starts.
        """
        if self.terminal_capture_fd is not None:
            try:
                os.close(self.terminal_capture_fd)
            except OSError:
                pass
        self.terminal_capture_active = False
        self.terminal_capture_finalized = False
        self.terminal_capture_fd = None
        self.terminal_capture_started_at = None
        self.terminal_capture_first_seq = None
        self.terminal_capture_last_seq = None
        self.terminal_capture_chunks = 0
        self.terminal_capture_bytes = 0
        self.terminal_capture_sha256 = hashlib.sha256()
        self.terminal_capture_metadata = None

    @staticmethod
    def _write_all(fd: int, payload: bytes) -> None:
        """Write one JSONL record completely, including after short writes."""
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("terminal capture write returned no progress")
            view = view[written:]

    def _accept_terminal_chunk(self, chunk: bytes, timestamp: int | None = None) -> int:
        """Publish one exact PTY chunk to the UI and, after handoff, to disk."""
        encoded = base64.b64encode(chunk).decode("ascii")
        captured_at = now_ms() if timestamp is None else int(timestamp)
        capture_error: OSError | None = None
        with self.condition:
            self.sequence += 1
            sequence = self.sequence
            self.chunks.append((sequence, encoded))
            if self.terminal_capture_active and self.terminal_capture_fd is not None:
                record = {
                    "seq": sequence,
                    "t": captured_at,
                    "data_b64": encoded,
                }
                payload = (
                    json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n"
                ).encode("ascii")
                try:
                    self._write_all(self.terminal_capture_fd, payload)
                except OSError as exc:
                    # Keep the terminal usable if storage fails. The already
                    # appended prefix remains recoverable and the UI event makes
                    # the capture failure explicit for data-quality checks.
                    capture_error = exc
                    self.terminal_capture_active = False
                    try:
                        os.close(self.terminal_capture_fd)
                    except OSError:
                        pass
                    self.terminal_capture_fd = None
                else:
                    if self.terminal_capture_first_seq is None:
                        self.terminal_capture_first_seq = sequence
                    self.terminal_capture_last_seq = sequence
                    self.terminal_capture_chunks += 1
                    self.terminal_capture_bytes += len(chunk)
                    self.terminal_capture_sha256.update(chunk)
            self.condition.notify_all()
        if capture_error is not None:
            try:
                self.record(
                    "ui_terminal_capture_error",
                    {"error": str(capture_error)[:240]},
                )
            except (ApiError, OSError):
                pass
        return sequence

    def begin_terminal_capture(self) -> dict[str, Any]:
        """Start the canonical PTY transcript at participant handoff.

        Writes use an unbuffered OS descriptor, so every completed JSONL record
        is already outside Python's user-space buffers if the bridge crashes.
        """
        with self.lock:
            if self.terminal_capture_active:
                raise ApiError(
                    "Participant terminal capture has already started.",
                    HTTPStatus.CONFLICT,
                )
            if self.terminal_capture_finalized:
                raise ApiError(
                    "Participant terminal capture is already finalized.",
                    HTTPStatus.CONFLICT,
                )
            DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                DATA_DIR.chmod(0o700)
            except OSError:
                pass
            path = DATA_DIR / TERMINAL_OUTPUT_NAME
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_APPEND
            if hasattr(os, "O_CLOEXEC"):
                flags |= os.O_CLOEXEC
            try:
                capture_fd = os.open(path, flags, 0o600)
                os.chmod(path, 0o600)
            except OSError as exc:
                raise ApiError(
                    f"Could not start participant terminal capture: {exc}",
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                ) from exc
            self.terminal_capture_fd = capture_fd
            self.terminal_capture_active = True
            self.terminal_capture_started_at = now_ms()
            started_at = self.terminal_capture_started_at
        return self.record(
            "ui_terminal_capture_start",
            {
                "file": TERMINAL_OUTPUT_NAME,
                "startedAt": started_at,
            },
        )

    def finalize_terminal_capture(self) -> dict[str, Any] | None:
        """Flush, close and describe the canonical participant transcript.

        Idempotent: the first caller writes metadata and one UI event; later
        callers receive the same metadata without touching either file.
        """
        with self.lock:
            if self.terminal_capture_finalized:
                return self.terminal_capture_metadata
            if self.terminal_capture_started_at is None:
                return None
            self.terminal_capture_active = False
            capture_fd = self.terminal_capture_fd
            self.terminal_capture_fd = None
            if capture_fd is not None:
                try:
                    os.fsync(capture_fd)
                except OSError:
                    pass
                try:
                    os.close(capture_fd)
                except OSError:
                    pass
            finalized_at = now_ms()
            output_path = DATA_DIR / TERMINAL_OUTPUT_NAME
            metadata = {
                "schema": "flowscope-terminal-capture-v1",
                "file": TERMINAL_OUTPUT_NAME,
                "encoding": "base64",
                "startedAt": self.terminal_capture_started_at,
                "finalizedAt": finalized_at,
                "firstSeq": self.terminal_capture_first_seq,
                "lastSeq": self.terminal_capture_last_seq,
                "chunks": self.terminal_capture_chunks,
                "bytes": self.terminal_capture_bytes,
                "sha256": self.terminal_capture_sha256.hexdigest(),
                "jsonlBytes": output_path.stat().st_size if output_path.exists() else 0,
            }
            self.terminal_capture_metadata = metadata
            self.terminal_capture_finalized = True

        metadata_path = DATA_DIR / TERMINAL_METADATA_NAME
        temporary_path = metadata_path.with_suffix(".json.tmp")
        try:
            temporary_path.write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temporary_path.chmod(0o600)
            temporary_path.replace(metadata_path)
            metadata_path.chmod(0o600)
        except OSError:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            self.record(
                "ui_terminal_capture_finalized",
                {
                    "file": TERMINAL_OUTPUT_NAME,
                    "firstSeq": metadata["firstSeq"],
                    "lastSeq": metadata["lastSeq"],
                    "chunks": metadata["chunks"],
                    "bytes": metadata["bytes"],
                    "sha256": metadata["sha256"],
                    "jsonlBytes": metadata["jsonlBytes"],
                },
            )
        except (ApiError, OSError):
            pass
        return metadata

    def write(self, text: str) -> None:
        raw = text.encode("utf-8", errors="replace")
        if len(raw) > 32_000:
            raise ApiError("Terminal input is too large.")
        with self.lock:
            if self.master_fd is None or self.process is None or self.process.poll() is not None:
                raise ApiError("No running terminal session.", HTTPStatus.CONFLICT)
            os.write(self.master_fd, raw)

    def submit_text(self, text: str) -> None:
        """Submit text as real terminal input without turning Enter into paste."""
        self.write(text)
        time.sleep(0.14)
        self.write("\r")

    def participant_write(self, text: str) -> None:
        """Accept raw keyboard input only when no human-control gate is open."""
        if self.part_complete:
            raise ApiError(
                "This task part is complete — the terminal is read-only now.",
                HTTPStatus.LOCKED,
            )
        gate = self.gate_state()
        if gate["inputLocked"]:
            active = gate.get("active") or {}
            label = active.get("label", "control decision")
            raise ApiError(
                f"Terminal input is locked while {label} is pending. Use the control panel.",
                HTTPStatus.LOCKED,
            )
        self.write(text)

    def resize(self, cols: int, rows: int) -> None:
        cols = max(40, min(260, int(cols)))
        rows = max(12, min(100, int(rows)))
        with self.lock:
            if self.master_fd is None:
                return
            packed = struct.pack("HHHH", rows, cols, 0, 0)
            fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, packed)

    def shutdown(self) -> None:
        """Write final artifacts, then stop Claude Code. Idempotent."""
        self.finalize_artifacts()
        with self.lock:
            process = self.process
            reader = self.reader
            record_shutdown = bool(self.context) and not self.bridge_shutdown_recorded
            if record_shutdown:
                self.bridge_shutdown_recorded = True
        # The session boundary is a bridge fact, not a Claude-process fact. It
        # must be recorded even when Claude Code exited before the host stopped
        # the bridge, otherwise a complete retained session looks truncated.
        if record_shutdown:
            try:
                self.record("ui_bridge_shutdown", {})
            except (ApiError, OSError):
                pass
        if process is None or process.poll() is not None:
            self.finalize_terminal_capture()
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (OSError, ProcessLookupError):
            pass
        # The reader owns the final PTY drain and capture finalization. Give it
        # a bounded opportunity to consume output produced during SIGTERM
        # before the bridge process exits; if it is already done, this returns
        # immediately. A still-live reader keeps the capture open rather than
        # prematurely declaring a truncated stream complete.
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=5)
        if reader is None or not reader.is_alive():
            self.finalize_terminal_capture()

    def finalize_artifacts(self) -> None:
        """Snapshot the participant patch and git status into the data dir.

        Runs at bridge shutdown so a study export never needs a running
        container: `docker cp` of /flowscope/data and /testbed/.claude/flowscope
        is sufficient. Best-effort by design — a failure here must not block
        shutdown, and `./flowscope.sh recover-patch` stays available for a
        crashed session.
        """
        with self.lock:
            if self.finalized or not self.context:
                return
            self.finalized = True
        try:
            # Bytes, not text: the repository may contain non-UTF-8 sources and
            # `--binary` hunks, and the patch must reproduce them exactly.
            patch = subprocess.run(
                ["bash", "-lc", DIFF_BASE_SCRIPT
                 + "git -c core.fileMode=false diff --cached --binary \"$ref\" -- . "
                 "':(exclude).claude/**' ':(exclude)TASK.md'"],
                cwd=TESTBED,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=60,
                check=False,
            )
            status = self.run_repo("git status --porcelain", timeout=20)
            DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
            (DATA_DIR / "participant.patch").write_bytes(patch.stdout)
            (DATA_DIR / "git-status.txt").write_text(status.stdout, encoding="utf-8")
            self.record(
                "ui_final_artifacts",
                {"patchBytes": len(patch.stdout), "exitCode": patch.returncode},
            )
        except (ApiError, OSError, subprocess.SubprocessError):
            pass

    def data_path(self) -> Path:
        session_id = self.context.get("sessionId")
        if not session_id:
            raise ApiError("No session is configured. Start one from the command line.", HTTPStatus.CONFLICT)
        DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        return DATA_DIR / f"{session_id}.jsonl"

    def record(self, event: str, fields: dict[str, Any]) -> dict[str, Any]:
        if not EVENT_RE.fullmatch(event):
            raise ApiError("Invalid UI measurement event.")
        record = {
            "t": now_ms(),
            "pid": self.context.get("pid", "P?"),
            "phase": self.context.get("phase"),
            "session_id": self.context.get("sessionId"),
            "event": event,
            "source": "ui",
        }
        for key, value in fields.items():
            if key not in record and len(key) <= 64:
                record[key] = value
        path = self.data_path()
        with self.lock, path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record

    # ------------------------------------------------ human-control gates

    @staticmethod
    def _latest_event(events: list[dict[str, Any]], names: set[str]) -> dict[str, Any] | None:
        return next(
            (event for event in reversed(events) if event.get("event") in names),
            None,
        )

    @staticmethod
    def _resolution_for(
        events: list[dict[str, Any]],
        names: set[str],
        target_t: int,
        target_field: str,
    ) -> dict[str, Any] | None:
        for event in reversed(events):
            if event.get("event") not in names or int(event.get("t", 0) or 0) < target_t:
                continue
            explicit = event.get(target_field)
            if explicit is None or int(explicit or 0) == target_t:
                return event
        return None

    def gate_state(self) -> dict[str, Any]:
        """Derive durable pending gates from hook + UI events after every refresh."""
        events = self.events()
        pending: list[dict[str, Any]] = []

        risk = self.pending_decision()
        if risk:
            pending.append({
                "kind": "c4",
                "id": str(risk.get("id")),
                "t": int(risk.get("t", 0) or 0),
                "label": "a command approval",
            })

        plan = self._latest_event(events, {"plan_produced"})
        if plan:
            plan_t = int(plan.get("t", 0) or 0)
            resolved = self._resolution_for(
                events,
                {"c1_confirm", "c1_implicit_confirm", "c1_plan_abandoned"},
                plan_t,
                "planAt",
            )
            if not resolved:
                pending.append({
                    "kind": "c1",
                    "id": f"c1-{plan.get('plan_id', 0)}-{plan.get('version', 0)}-{plan_t}",
                    "t": plan_t,
                    "promptN": int(plan.get("prompt_n", 0) or 0),
                    "planId": int(plan.get("plan_id", 0) or 0),
                    "version": int(plan.get("version", 0) or 0),
                    "state": self._plan_state(events, plan_t),
                    "label": "the plan decision",
                })

        c2 = self._latest_event(events, {"c2_fire"})
        if c2:
            c2_t = int(c2.get("t", 0) or 0)
            resolved = self._resolution_for(
                events,
                {"ui_diff_accept", "ui_diff_revise"},
                c2_t,
                "c2At",
            )
            if not resolved:
                pending.append({
                    "kind": "c2",
                    "id": f"c2-{c2.get('prompt_n', 0)}-{c2_t}",
                    "t": c2_t,
                    "promptN": int(c2.get("prompt_n", 0) or 0),
                    "lines": int(c2.get("lines", 0) or 0),
                    "label": "the result review" if c2.get("stage_result") else "the change review",
                    "stageResult": bool(c2.get("stage_result")),
                    "stepKind": c2.get("step_kind"),
                })

        summary = self._latest_event(events, {"c3_summary"})
        if summary and not summary.get("stage_result"):
            summary_t = int(summary.get("t", 0) or 0)
            resolved = self._resolution_for(
                events,
                {"ui_summary_ack", "ui_summary_skip", "ui_summary_superseded"},
                summary_t,
                "summaryAt",
            )
            if not resolved:
                pending.append({
                    "kind": "c3",
                    "id": f"c3-{summary.get('prompt_n', 0)}-{summary_t}",
                    "t": summary_t,
                    "promptN": int(summary.get("prompt_n", 0) or 0),
                    "modelPresent": bool(summary.get("model_present")),
                    "label": "the review of Claude's account",
                })

        # A decision the researcher released (it could not be resolved in the panel).
        released = {
            str(event.get("gateId")) for event in events
            if event.get("event") == "ui_researcher_release"
        }
        pending = [item for item in pending if str(item.get("id")) not in released]
        priority = {"c4": 0, "c1": 1, "c2": 2, "c3": 3}
        pending.sort(key=lambda item: (priority.get(str(item.get("kind")), 99), int(item.get("t", 0))))
        active = pending[0] if pending else None
        return {
            "locked": bool(pending),
            # After Revise the participant types the change in the terminal.
            "inputLocked": bool(pending) and not (
                active and active.get("kind") == "c1" and active.get("state") == "revision_detail"
            ),
            "active": active,
            "pending": pending,
            "capturedAt": now_ms(),
        }

    @staticmethod
    def _plan_state(events: list[dict[str, Any]], plan_t: int) -> str:
        """Where a pending plan decision stands.

        decision             Approve or Revise in the panel; the terminal is held.
        revision_detail      Revise was clicked; the next terminal message is the change.
        awaiting_plan        Claude is answering the revision.
        revision_unanswered  Claude's turn ended without a new [PLAN] (it was sent
                             back once already): the panel offers recovery choices.
        """
        def t(event: dict[str, Any]) -> int:
            return int(event.get("t", 0) or 0)

        revision = next((e for e in reversed(events) if e.get("event") == "ui_plan_revise"
                         and int(e.get("planAt", 0) or 0) == plan_t), None)
        if not revision:
            return "decision"
        if any(e.get("event") == "ui_plan_revise_cancel" and t(e) >= t(revision)
               and int(e.get("planAt", 0) or 0) == plan_t for e in events):
            return "decision"
        prompts = [t(e) for e in events if e.get("event") == "user_prompt" and t(e) >= t(revision)]
        if not prompts:
            return "revision_detail"
        answered = any(e.get("event") in {"turn_end", "session_end"} and t(e) >= max(prompts) for e in events)
        return "revision_unanswered" if answered else "awaiting_plan"

    @staticmethod
    def _pending_probe(events: list[dict[str, Any]]) -> dict[str, Any] | None:
        """The oldest delivered probe without its own answer.

        Hook and bridge can each deliver a probe, so two may be open at once;
        they are answered in order, each answer closing one probe of its
        dimension (the pairing export.py validates).
        """
        def t(event: dict[str, Any]) -> int:
            return int(event.get("t", 0) or 0)

        answers = sorted((e for e in events if e.get("event") == "ui_probe_submit"), key=t)
        for asked in sorted((e for e in events if e.get("event") in {"probe_asked", "ui_probe_asked"}), key=t):
            answer = next((a for a in answers if a.get("dim") == asked.get("dim") and t(a) >= t(asked)), None)
            if answer is None:
                return asked
            answers.remove(answer)
        return None

    @staticmethod
    def _probe_block_reason(asked: list[dict[str, Any]], dim: str, now: int) -> str | None:
        """The hook's rule (instrument/hooks/flowscope.py `probe_block_reason`)."""
        if len(asked) >= PROBE_CAP_TOTAL:
            return "session_cap"
        times = [int(entry.get("t", 0) or 0) for entry in asked]
        if times and now - max(times) < PROBE_GLOBAL_GAP_MS:
            return "global_gap"
        same = [int(entry.get("t", 0) or 0) for entry in asked if entry.get("dim") == dim]
        if same and now - max(same) < PROBE_MIN_GAP_MS:
            return "cooldown"
        return None

    def _request_stage_probe(self, target: dict[str, Any], trigger: str,
                             dims: tuple[str, ...] = ("C3", "C4")) -> None:
        """After a stage decision, ask C3 or C4, whichever has been asked less.

        Every stage decision is both a judgement of Claude's account (C3) and a
        decision whether to intervene or let Claude continue (C4), so either may
        be sampled there; C4 would otherwise depend on risky commands alone. The
        ledger the hook also writes keeps the spacing rules across both sides.
        """
        events = self.events()
        if self._pending_probe(events):
            # Never stack two open probes on the participant. One moment, one record.
            self.record("ui_probe_suppressed", {"dim": dims[0], "reason": "probe_already_open", "trigger": trigger})
            return
        path = self._state_dir() / "probe-ledger.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.seek(0)
            try:
                ledger = json.loads(handle.read() or "{}")
            except ValueError:
                ledger = {}
            if not isinstance(ledger, dict) or not isinstance(ledger.get("asked"), list):
                ledger = {"asked": []}
            now = now_ms()
            reasons = {dim: self._probe_block_reason(ledger["asked"], dim, now) for dim in dims}
            eligible = [dim for dim in dims if not reasons[dim]]
            chosen = None
            if eligible:
                def last(dim: str) -> int:
                    return max([int(e.get("t", 0) or 0) for e in ledger["asked"] if e.get("dim") == dim] or [0])
                chosen = min(eligible, key=lambda dim: (
                    sum(1 for e in ledger["asked"] if e.get("dim") == dim), last(dim), dims.index(dim)))
                ledger["asked"].append({"dim": chosen, "t": now, "by": "bridge", "trigger": trigger})
                handle.seek(0)
                handle.truncate()
                json.dump(ledger, handle)
        if not chosen:
            # One stage decision is one sampling moment: it is recorded once, under the
            # dimension that would have been asked, never as two suppressions. The
            # dimension not chosen when a probe is asked is not a suppression at all.
            first = min(dims, key=lambda dim: (sum(1 for e in ledger["asked"] if e.get("dim") == dim), dims.index(dim)))
            self.record("ui_probe_suppressed", {"dim": first, "reason": reasons[first], "trigger": trigger})
        if chosen:
            self.record("ui_probe_asked", {
                "dim": chosen,
                "trigger": trigger,
                "channel": "ui",
                "summaryAt": target.get("t"),
                "promptN": target.get("promptN"),
            })

    @staticmethod
    def _turn_in_progress(events: list[dict[str, Any]]) -> bool:
        """A prompt without a later Stop/SessionEnd may still produce new gates."""
        prompt = SessionBridge._latest_event(events, {"user_prompt"})
        if not prompt:
            return False
        boundary = SessionBridge._latest_event(events, {"turn_end", "session_end"})
        return not boundary or int(boundary.get("t", 0) or 0) < int(prompt.get("t", 0) or 0)

    def validate_questionnaire_submission(self) -> None:
        """Accept the final questionnaire only after a real Part end signal."""
        events = self.events()
        part_start = self._latest_event(events, {"ui_part_start"})
        researcher_end = self._latest_event(events, {"ui_part_end_researcher"})
        if researcher_end:
            # The researcher ended the Part (e.g. a frozen panel); the questionnaire
            # is still collected, whatever was left open.
            if self._latest_event(events, {"ui_questionnaire_submit"}):
                raise ApiError("The questionnaire for this Part has already been submitted.", HTTPStatus.CONFLICT)
            return
        completed = self._latest_event(events, {"ui_part_complete"})
        reopened = self._latest_event(events, {"ui_part_reopened"})
        phase_end = self._latest_event(events, {"phase_end"})
        completed_is_current = bool(
            completed
            and (not reopened or int(reopened.get("t", 0) or 0) < int(completed.get("t", 0) or 0))
        )
        ended_after_start = bool(
            part_start
            and phase_end
            and int(phase_end.get("t", 0) or 0) >= int(part_start.get("t", 0) or 0)
        )
        if not (completed_is_current or ended_after_start):
            raise ApiError(
                "Complete the Part before submitting its questionnaire.",
                HTTPStatus.CONFLICT,
            )
        questionnaire = self._latest_event(events, {"ui_questionnaire_submit"})
        end_t = max(
            int(completed.get("t", 0) or 0) if completed_is_current and completed else 0,
            int(phase_end.get("t", 0) or 0) if ended_after_start and phase_end else 0,
        )
        if questionnaire and int(questionnaire.get("t", 0) or 0) >= end_t:
            raise ApiError(
                "The questionnaire for this Part has already been submitted.",
                HTTPStatus.CONFLICT,
            )

        # A late hook event can appear in the small interval between the
        # completion click and questionnaire submission. While the terminal is
        # still alive, keep the participant in the recoverable UI so they can
        # reopen the Part and resolve it. After an unexpected terminal exit,
        # retain the questionnaire as salvage data; package validation will
        # still mark unresolved controls as incomplete.
        running = self.process is not None and self.process.poll() is None
        if running:
            gate = self.gate_state()
            if gate["locked"]:
                active = gate.get("active") or {}
                raise ApiError(
                    f"Resolve {active.get('label', 'the active control gate')} before submitting.",
                    HTTPStatus.CONFLICT,
                )
            if self._pending_probe(events):
                raise ApiError(
                    "Answer the open in-situ pulse before submitting.",
                    HTTPStatus.CONFLICT,
                )
            if self._turn_in_progress(events):
                raise ApiError(
                    "Wait for Claude to finish the current turn before submitting.",
                    HTTPStatus.CONFLICT,
                )

    @staticmethod
    def _safe_note(value: Any, *, limit: int = 4000) -> str:
        text = str(value or "").strip()
        if not text or len(text) > limit or "\x00" in text:
            raise ApiError(f"Enter a message between 1 and {limit} characters.")
        return text

    @staticmethod
    def _note_source(value: Any) -> str:
        """Whether a note is the participant's own words or an AI-suggested check."""
        source = str(value or "own")
        return source if source in NOTE_SOURCES else "own"

    def _record_step_choice(self, target: dict[str, Any], choice: str, note: str = "",
                            source: str = "") -> None:
        """One decision acknowledges both the stage evidence and its working model."""
        self.record("ui_step_choice", {
            "workflowVersion": WORKFLOW_VERSION, "c2At": target["t"],
            "promptN": target["promptN"], "choice": choice,
            "actor": "participant", "note": note, **({"noteSource": source} if source else {}),
        })
        summary = next((e for e in reversed(self.events()) if e.get("event") == "c3_summary"
                        and e.get("stage_result") and e.get("prompt_n", 0) == target["promptN"]), None)
        if summary:
            self.record("ui_summary_ack", {
                "summaryAt": summary["t"], "promptN": target["promptN"],
                "modelPresent": bool(summary.get("model_present")),
                "combinedReview": True, "choice": choice,
                "totalDecisionMs": max(0, now_ms() - int(summary["t"])),
            })
        self._request_stage_probe({"t": summary["t"] if summary else target["t"], "promptN": target["promptN"]},
                                  trigger=f"stage_{choice}")

    def control(self, action: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Validate a panel action, record it, and inject only approved text."""
        gate = self.gate_state()
        by_kind = {item["kind"]: item for item in gate["pending"]}
        event: dict[str, Any]
        stage_target = by_kind.get("c2")
        if stage_target and stage_target.get("stageResult") and action in {"c2_accept", "step_check", "review_revise"}:
            if gate.get("active") != stage_target:
                raise ApiError("Resolve the active gate first.", HTTPStatus.CONFLICT)

        if action == "c1_confirm":
            target = by_kind.get("c1")
            if not target:
                raise ApiError("No plan is awaiting approval.", HTTPStatus.CONFLICT)
            # After an unanswered revision the current version may still be approved.
            if target.get("state") not in {"decision", "revision_unanswered"}:
                raise ApiError("Finish the revision first.", HTTPStatus.CONFLICT)
            reaction_ms = max(0, now_ms() - target["t"])
            # v3 has no approval with an added condition: a change is a revision.
            self.submit_text("confirm")
            event = self.record("ui_plan_confirm", {
                "planAt": target["t"],
                "planId": target["planId"],
                "version": target["version"],
                "reactionMs": reaction_ms,
                "view": str(fields.get("view", ""))[:24],
                "planState": target.get("state"),
            })
        elif action == "c1_revise":
            target = by_kind.get("c1")
            if not target:
                raise ApiError("No plan is awaiting revision.", HTTPStatus.CONFLICT)
            if target.get("state") not in {"decision", "revision_unanswered"}:
                raise ApiError("Finish the revision first.", HTTPStatus.CONFLICT)
            reaction_ms = max(0, now_ms() - target["t"])
            # Nothing is sent to Claude: the participant now types the change in
            # the terminal, and the hook reads this file to count it as the revision.
            self._write_state_file("c1_revise.json", {
                "planId": target["planId"], "version": target["version"], "t": now_ms(),
            })
            event = self.record("ui_plan_revise", {
                "planAt": target["t"],
                "planId": target["planId"],
                "version": target["version"],
                "reactionMs": reaction_ms,
                "view": str(fields.get("view", ""))[:24],
                "planState": target.get("state"),
            })
        elif action == "c1_revise_cancel":
            target = by_kind.get("c1")
            if not target or target.get("state") != "revision_detail":
                raise ApiError("No revision is waiting to be typed.", HTTPStatus.CONFLICT)
            self._remove_state_file("c1_revise.json")
            event = self.record("ui_plan_revise_cancel", {
                "planAt": target["t"], "planId": target["planId"], "version": target["version"],
            })
        elif action == "c1_rerequest":
            target = by_kind.get("c1")
            if not target or target.get("state") != "revision_unanswered":
                raise ApiError("No revision is waiting for a new plan.", HTTPStatus.CONFLICT)
            self.submit_text(PLAN_REREQUEST_TEXT)
            event = self.record("ui_plan_rerequest", {
                "planAt": target["t"], "planId": target["planId"], "version": target["version"],
            })
        elif action == "c2_accept":
            target = by_kind.get("c2")
            if not target:
                raise ApiError("No C2 review is awaiting acceptance.", HTTPStatus.CONFLICT)
            if not any(
                event.get("event") == "ui_diff_open"
                and int(event.get("t", 0) or 0) >= int(target["t"])
                for event in self.events()
            ):
                raise ApiError("Open the linked review before accepting C2.", HTTPStatus.CONFLICT)
            event = self.record("ui_diff_accept", {
                "c2At": target["t"],
                "promptN": target["promptN"],
                "files": int(fields.get("files", 0) or 0),
                "additions": int(fields.get("additions", 0) or 0),
                "deletions": int(fields.get("deletions", 0) or 0),
                "dwellMs": max(0, int(fields.get("dwellMs", 0) or 0)),
            })
            if target.get("stageResult"):
                self._record_step_choice(target, "enough")
        elif action == "step_check":
            target = by_kind.get("c2")
            if not target or not target.get("stageResult"):
                raise ApiError("No stage result is awaiting a verification choice.", HTTPStatus.CONFLICT)
            note = self._safe_note(fields.get("note"))
            if not any(e.get("event") == "ui_diff_open" and int(e.get("t", 0) or 0) >= target["t"]
                       for e in self.events()):
                raise ApiError("Open the linked review before choosing a check.", HTTPStatus.CONFLICT)
            self.submit_text("[FLOWSCOPE-CHECK] " + " ".join(note.splitlines()))
            event = self.record("ui_diff_accept", {
                "c2At": target["t"], "promptN": target["promptN"], "decision": "check",
                "dwellMs": max(0, int(fields.get("dwellMs", 0) or 0)),
            })
            self._record_step_choice(target, "check", note, self._note_source(fields.get("source")))
        elif action == "c3_ack":
            target = by_kind.get("c3")
            if not target:
                raise ApiError("No C3 working model is awaiting review.", HTTPStatus.CONFLICT)
            event = self.record("ui_summary_ack", {
                "summaryAt": target["t"],
                "promptN": target["promptN"],
                "modelPresent": target["modelPresent"],
                "totalDecisionMs": max(0, now_ms() - target["t"]),
                "view": str(fields.get("view", ""))[:24],
            })
            self._request_stage_probe(target, "summary_ack", dims=("C3",))
        elif action == "review_revise":
            c2_target = by_kind.get("c2")
            c3_target = by_kind.get("c3")
            if not c2_target and not c3_target:
                raise ApiError("No reviewed change is awaiting a decision.", HTTPStatus.CONFLICT)
            note = self._safe_note(fields.get("note"))
            review_target_t = int((c2_target or c3_target)["t"])
            if not any(
                review_event.get("event") == "ui_diff_open"
                and int(review_event.get("t", 0) or 0) >= review_target_t
                for review_event in self.events()
            ):
                raise ApiError("Open the linked review before requesting revision.", HTTPStatus.CONFLICT)
            if c2_target and c2_target.get("stageResult"):
                self.submit_text(f"Please propose one bounded next step to address: {note}")
            else:
                self.submit_text(f"Please revise the change: {note}")
            event = self.record("ui_diff_revise", {
                "c2At": c2_target["t"] if c2_target else None,
                "promptN": (c2_target or c3_target).get("promptN", 0),
                "files": int(fields.get("files", 0) or 0),
                "additions": int(fields.get("additions", 0) or 0),
                "deletions": int(fields.get("deletions", 0) or 0),
                "dwellMs": max(0, int(fields.get("dwellMs", 0) or 0)),
                "note": note,
            })
            if c2_target and c2_target.get("stageResult"):
                self._record_step_choice(c2_target, "new_plan", note, self._note_source(fields.get("source")))
            if c3_target:
                self.record("ui_summary_superseded", {
                    "summaryAt": c3_target["t"],
                    "promptN": c3_target["promptN"],
                    "reason": "revision_requested",
                })
        elif action == "next_step":
            events = self.events()
            if self.stage != "participant" or self.part_complete:
                raise ApiError("The Part is not open.", HTTPStatus.CONFLICT)
            if gate["locked"]:
                raise ApiError("Resolve the active gate first.", HTTPStatus.CONFLICT)
            if self._turn_in_progress(events):
                raise ApiError("Wait for Claude to finish the current turn.", HTTPStatus.CONFLICT)
            self.submit_text(NEXT_STEP_TEXT)
            event = self.record("ui_next_step_request", {"text": NEXT_STEP_TEXT})
        elif action == "complete_part":
            # The participant finished the Part from the panel. Lock the terminal
            # to read-only (the PTY stays alive so the transcript is preserved)
            # and emit ui_part_complete — the panel-side phase boundary that the
            # questionnaire, frozen timer, and report treat like phase_end. The
            # hook cannot fire a real phase_end here because we deliberately send
            # nothing to Claude. `record()` only accepts ui_* names.
            events = self.events()
            if self.stage != "participant":
                raise ApiError(
                    "Hand the configured environment to the participant first.",
                    HTTPStatus.CONFLICT,
                )
            if self.part_complete:
                raise ApiError("This Part is already complete.", HTTPStatus.CONFLICT)
            if not self._latest_event(events, {"ui_part_start"}):
                raise ApiError(
                    "Begin the Part from the Task page before completing it.",
                    HTTPStatus.CONFLICT,
                )
            if gate["locked"]:
                active = gate.get("active") or {}
                raise ApiError(
                    f"Resolve {active.get('label', 'the active control gate')} before completing the Part.",
                    HTTPStatus.CONFLICT,
                )
            if self._pending_probe(events):
                raise ApiError(
                    "Answer the open in-situ pulse before completing the Part.",
                    HTTPStatus.CONFLICT,
                )
            if self._turn_in_progress(events):
                raise ApiError(
                    "Wait for Claude to finish the current turn before completing the Part.",
                    HTTPStatus.CONFLICT,
                )
            phase = str(self.context.get("phase") or "").upper() or None
            self.part_complete = True
            event = self.record("ui_part_complete", {"phase": phase})
        elif action == "begin_participant_session":
            if self.stage == "participant":
                raise ApiError("The participant session has already started.", HTTPStatus.CONFLICT)
            # Re-baseline: commit whatever the researcher configured and move
            # study-start onto it, so the participant patch and the Review diff
            # contain participant work only.
            rebase = self.run_repo(
                "git add -A -- . ':(exclude).claude/**' ':(exclude)TASK.md' && "
                "git commit -qm flowscope-handoff --allow-empty --no-verify && "
                "git tag -f study-start HEAD",
                timeout=60,
            )
            if rebase.returncode != 0:
                raise ApiError(
                    f"Could not re-baseline the repository:\n{rebase.stdout}",
                    HTTPStatus.CONFLICT,
                )
            self.stage = "participant"
            self.write_stage()
            # Establish the participant boundary before `/clear` produces the
            # first participant-facing terminal output. Setup/authentication
            # chunks already delivered to the replay deque are never copied.
            event = self.record("ui_participant_handoff", {
                "workflowVersion": WORKFLOW_VERSION,
                "phase": str(self.context.get("phase") or "").upper() or None,
            })
            self.begin_terminal_capture()
            # A clean conversation for the participant. `/clear` also re-fires
            # Claude Code's SessionStart hook, which — now that the stage is
            # "participant" — is what delivers the protocol context and opens
            # the phase (the hook stayed silent throughout setup).
            self.write("/clear\r")
        elif action == "reopen_part":
            # Undo a Complete Part that was clicked by mistake, as long as the
            # questionnaire has not been submitted. Unlocks the terminal again;
            # `ui_part_reopened` supersedes the preceding `ui_part_complete` for
            # every consumer (questionnaire, frozen timer, report).
            if not self.part_complete:
                raise ApiError("This Part is not complete.", HTTPStatus.CONFLICT)
            # Withdrawal also sets part_complete, so without this guard reopen
            # would silently un-withdraw a participant who chose to stop.
            if self.withdrawn:
                raise ApiError(
                    "A withdrawn session cannot be reopened.",
                    HTTPStatus.CONFLICT,
                )
            if self._latest_event(self.events(), {"ui_questionnaire_submit"}):
                raise ApiError(
                    "The Part cannot be reopened after questionnaire submission.",
                    HTTPStatus.CONFLICT,
                )
            phase = str(self.context.get("phase") or "").upper() or None
            self.part_complete = False
            event = self.record("ui_part_reopened", {"phase": phase})
        elif action == "participant_withdraw":
            # Consent guarantees a participant may stop at any time, without
            # giving a reason. This action therefore has NO preconditions: no
            # resolved-gate check, no answered-probe check, no finished-turn
            # check and no running-process check — a participant who wants to
            # stop because Claude has crashed must still be able to. Withdrawal
            # locks participant input (as Complete Part does) and tears the
            # session down.
            if self.withdrawn:
                raise ApiError("The session has already been withdrawn.", HTTPStatus.CONFLICT)
            self.withdrawn = True
            self.part_complete = True
            event = self.record("ui_participant_withdraw", {
                "phase": str(self.context.get("phase") or "").upper() or None,
                "activeGate": (gate.get("active") or {}).get("kind"),
            })
            self.shutdown()
        else:
            raise ApiError("Unknown control action.", HTTPStatus.NOT_FOUND)

        return {"ok": True, "event": event, "gate": self.gate_state()}

    def researcher_action(self, action: str, reason: str) -> dict[str, Any]:
        """Recovery the researcher runs from the host (`./flowscope.sh researcher`).

        release  resolve the active decision without the participant: a held
                 command is cancelled, a plan is marked abandoned for the hook.
        end      end the Part now; the questionnaire still opens, and the Part is
                 exported as ended by the researcher.
        Both are recorded with the researcher's reason.
        """
        if action not in RESEARCHER_ACTIONS:
            raise ApiError("Unknown researcher action.", HTTPStatus.NOT_FOUND)
        if self.stage != "participant":
            raise ApiError("No participant session is running.", HTTPStatus.CONFLICT)
        reason = " ".join(str(reason or "").split())[:500]
        if not reason:
            raise ApiError("Give a reason; it is recorded with the action.")
        if self.withdrawn or self.part_complete:
            raise ApiError("This Part has already ended.", HTTPStatus.CONFLICT)
        gate = self.gate_state()
        active = gate.get("active")
        risk = self.pending_decision()
        if action == "release":
            if not active:
                raise ApiError("No decision is pending.", HTTPStatus.CONFLICT)
            if active.get("kind") == "c4" and risk:
                self.decide(str(risk["id"]), "cancel", actor="researcher")
            if active.get("kind") == "c1":
                self._remove_state_file("c1_revise.json")
                self._write_state_file("plan_release.json", {"planId": active.get("planId"), "t": now_ms()})
            event = self.record("ui_researcher_release", {
                "gateKind": active.get("kind"), "gateId": active.get("id"),
                "gateState": active.get("state"), "reason": reason,
            })
        else:
            if risk:
                self.decide(str(risk["id"]), "cancel", actor="researcher")
            open_probe = self._pending_probe(self.events())
            self.part_complete = True
            event = self.record("ui_part_end_researcher", {
                "phase": str(self.context.get("phase") or "").upper() or None,
                "reason": reason,
                "activeGate": (active or {}).get("kind"),
                "activeGateState": (active or {}).get("state"),
                "openProbe": (open_probe or {}).get("dim"),
            })
        return {"ok": True, "event": event, "gate": self.gate_state()}

    def _write_state_file(self, name: str, value: dict[str, Any]) -> None:
        """A one-shot handshake file the hook reads on its next call."""
        state_dir = self._state_dir()
        state_dir.mkdir(parents=True, exist_ok=True)
        target = state_dir / name
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(value), encoding="utf-8")
        tmp.replace(target)

    def _remove_state_file(self, name: str) -> None:
        try:
            (self._state_dir() / name).unlink()
        except OSError:
            pass

    def run_repo(
        self,
        command: str,
        *,
        timeout: int = 30,
        limit: int = MAX_COMMAND_OUTPUT,
    ) -> subprocess.CompletedProcess[str]:
        """Run one shell command in the repository. Local call — no docker."""
        if not TESTBED.is_dir():
            raise ApiError(f"Repository directory not found: {TESTBED}", HTTPStatus.CONFLICT)
        try:
            result = subprocess.run(
                ["bash", "-lc", command],
                cwd=TESTBED,
                text=True,
                errors="replace",
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            output = exc.stdout or ""
            if isinstance(output, bytes):
                output = output.decode("utf-8", errors="replace")
            raise ApiError(f"Command timed out.\n{output[-limit:]}", HTTPStatus.REQUEST_TIMEOUT) from exc
        result.stdout = result.stdout[-limit:]
        return result

    def task(self) -> dict[str, str]:
        """Participant task sheet. Reads TASK.md only — never meta.json."""
        if not self.context:
            raise ApiError("No session is configured.", HTTPStatus.CONFLICT)
        if self.task_cache:
            return self.task_cache
        try:
            text = (TESTBED / "TASK.md").read_text(encoding="utf-8")
        except OSError as exc:
            raise ApiError("The task sheet is missing from this container.", HTTPStatus.CONFLICT) from exc
        self.task_cache = {"title": task_title(text), "text": text}
        return self.task_cache

    def diff(self) -> dict[str, Any]:
        script = (
            DIFF_BASE_SCRIPT
            + "git -c core.fileMode=false diff --cached --no-ext-diff --no-color \"$ref\" -- . "
            "':(exclude).claude/**' ':(exclude)TASK.md'"
        )
        result = self.run_repo(script, timeout=25, limit=800_000)
        if result.returncode != 0:
            raise ApiError(f"Could not read the participant diff:\n{result.stdout}", HTTPStatus.CONFLICT)
        return {"diff": result.stdout, "capturedAt": now_ms()}

    def require_open_part(self) -> None:
        """Repository actions belong to the Part; none are recorded after it ends."""
        if self.part_complete or self.withdrawn:
            raise ApiError("This Part has ended; the repository is read-only now.", HTTPStatus.LOCKED)

    def rerun_check(self, source_at: int) -> dict[str, Any]:
        """Run a check Claude ran before, exactly as recorded, without Claude.

        The participant's own verification channel: only a recorded, non-risky
        check command can be re-run, in its recorded directory, under the same
        budget and output tail as the hook's wrapper. Nothing enters the
        conversation.
        """
        self.require_open_part()
        if self.stage != "participant":
            raise ApiError("Checks can be re-run after the handoff only.", HTTPStatus.CONFLICT)
        events = self.events()
        source = next((e for e in events if e.get("event") == "quick_check_result"
                       and int(e.get("t", 0) or 0) == source_at), None)
        if not source or source.get("rerunnable") is not True:
            raise ApiError("Only a recorded, non-risky check can be run again.", HTTPStatus.NOT_FOUND)
        if self._turn_in_progress(events):
            raise ApiError("Wait for Claude to finish the current turn before re-running a check.",
                           HTTPStatus.CONFLICT)
        cwd = (TESTBED / str(source.get("cwd") or ".")).resolve()
        if cwd != TESTBED.resolve() and TESTBED.resolve() not in cwd.parents or not cwd.is_dir():
            cwd = TESTBED
        if not self._rerun_lock.acquire(blocking=False):
            raise ApiError("A check is already running.", HTTPStatus.CONFLICT)
        try:
            command = str(source["command"])
            started = now_ms()
            status, code = "failed", None
            with tempfile.TemporaryFile() as captured:
                process = subprocess.Popen(["bash", "-lc", command], cwd=cwd, stdout=captured,
                                           stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    code = process.wait(timeout=CHECK_RERUN_BUDGET_S)
                    status = "completed" if code == 0 else "failed"
                except subprocess.TimeoutExpired:
                    status = "timed_out"
                finally:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                size = captured.tell()
                captured.seek(max(0, size - CHECK_OUTPUT_TAIL))
                output = captured.read().decode("utf-8", errors="replace")
            return self.record("ui_check_rerun", {
                "sourceAt": source_at, "promptN": source.get("prompt_n"), "command": command,
                "cwd": str(source.get("cwd") or "."), "status": status, "exitCode": code,
                "durationMs": now_ms() - started, "output": output,
                "output_truncated": size > CHECK_OUTPUT_TAIL,
            })
        finally:
            self._rerun_lock.release()

    def rollback(self, checkpoint: str, clean: bool = False) -> dict[str, Any]:
        self.require_open_part()
        # STUDY_BASELINE_REF is the handoff tag, so "back to how it started" is
        # reachable even before the first checkpoint exists.
        if not (CHECKPOINT_RE.fullmatch(checkpoint) or checkpoint == STUDY_BASELINE_REF):
            raise ApiError("Choose a valid FlowScope checkpoint.")
        # Resetting files under a running turn would race with Claude's own edits.
        if self._turn_in_progress(self.events()):
            raise ApiError("Wait for Claude to finish the current turn before restoring a checkpoint.",
                           HTTPStatus.CONFLICT)
        active = self.gate_state().get("active") or {}
        # `git reset --hard` restores tracked files only, so files created after
        # the target still sit in the worktree and it is not really the state
        # the participant asked for. Removing them is destructive, so it stays
        # opt-in rather than becoming a silent side effect of every rollback.
        script = f"git reset --hard {checkpoint}"
        if clean:
            script += " && git clean -fd -- . ':(exclude).claude/**'"
        result = self.run_repo(script, timeout=30)
        self.record(
            "ui_rollback_result",
            {"checkpoint": checkpoint, "clean": bool(clean), "exitCode": result.returncode,
             "activeGate": active.get("kind"), "activeGateState": active.get("state")},
        )
        if result.returncode == 0:
            # Claude learns of it with the participant's next message (hook context).
            self._write_state_file("rollback_notice.json", {"checkpoint": checkpoint, "clean": bool(clean), "t": now_ms()})
        return {
            "checkpoint": checkpoint,
            "clean": bool(clean),
            "exitCode": result.returncode,
            "output": result.stdout,
        }

    # ------------------------------------------------ instrument stream

    def _flowscope_dir(self) -> Path:
        return TESTBED / ".claude" / "flowscope"

    def hook_events(self) -> list[dict[str, Any]]:
        if not self.context:
            return []
        parts: list[str] = []
        log_dir = self._flowscope_dir() / "logs"
        if log_dir.exists():
            for path in sorted(log_dir.glob("*.jsonl")):
                try:
                    parts.append(path.read_text(encoding="utf-8"))
                except OSError:
                    continue
        cutoff = int(self.context.get("startedAt", 0)) - 10_000
        pid = self.context.get("pid")
        return [
            event
            for event in json_lines("\n".join(parts))
            if int(event.get("t", 0) or 0) >= cutoff and event.get("pid") == pid
        ]

    # ------------------------------------------------ C4 decision channel

    def _state_dir(self) -> Path:
        return self._flowscope_dir() / "state"

    def pending_decision(self) -> dict[str, Any] | None:
        """The blocked dangerous command currently awaiting the participant."""
        if not self.context:
            return None
        try:
            text = (self._state_dir() / "c4_pending.json").read_text(encoding="utf-8")
            value = json.loads(text)
        except (OSError, ValueError):
            return None
        if not isinstance(value, dict):
            return None
        cutoff = int(self.context.get("startedAt", 0)) - 10_000
        if int(value.get("t", 0) or 0) < cutoff:
            return None  # stale file from an earlier session
        if not DECISION_ID_RE.fullmatch(str(value.get("id", ""))):
            return None
        return {**value, "expiresAt": int(value.get("t", 0) or 0) + int(C4_DECISION_TIMEOUT_S * 1000)}

    def decide(self, decision_id: str, decision: str, actor: str = "participant") -> dict[str, Any]:
        if not DECISION_ID_RE.fullmatch(decision_id or ""):
            raise ApiError("Invalid decision id.")
        if decision not in {"approve", "cancel"}:
            raise ApiError("Decision must be 'approve' or 'cancel'.")
        pending = self.pending_decision()
        if not pending or pending.get("id") != decision_id:
            raise ApiError("This command is no longer awaiting a decision.", HTTPStatus.CONFLICT)
        state_dir = self._state_dir()
        state_dir.mkdir(parents=True, exist_ok=True)
        target = state_dir / f"c4_decision_{decision_id}.json"
        tmp = target.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"id": decision_id, "decision": decision, "t": now_ms()}),
            encoding="utf-8",
        )
        tmp.replace(target)
        self.record(
            f"ui_risk_{decision}",
            {
                "decision_id": decision_id,
                "command": str(pending.get("cmd", ""))[:300],
                # "command": a risky Bash command; "mode": the switch to accepting edits automatically.
                "kind": str(pending.get("kind") or "command"),
                "actor": actor,
                "reactionMs": max(0, now_ms() - int(pending.get("t", 0) or 0)),
            },
        )
        return {"ok": True, "id": decision_id, "decision": decision}

    # ------------------------------------------------ repository browsing

    def list_files(self) -> dict[str, Any]:
        script = (
            "git ls-files --cached --others --exclude-standard "
            "| grep -v '^\\.claude/' | head -n 5000"
        )
        result = self.run_repo(script, timeout=20)
        if result.returncode != 0:
            raise ApiError(f"Could not list repository files:\n{result.stdout}", HTTPStatus.CONFLICT)
        files = [line for line in result.stdout.splitlines() if line.strip()]
        return {"files": files, "capturedAt": now_ms()}

    def read_file(self, path: str) -> dict[str, Any]:
        path = safe_repo_path(path)
        target = TESTBED / path
        try:
            with target.open("rb") as handle:
                raw = handle.read(MAX_FILE_BYTES + 1)
        except OSError as exc:
            raise ApiError(f"Could not read '{path}': {exc.strerror}", HTTPStatus.CONFLICT) from exc
        truncated = len(raw) > MAX_FILE_BYTES
        content = raw[:MAX_FILE_BYTES].decode("utf-8", errors="replace")
        return {"path": path, "content": content, "truncated": truncated}

    def checkpoints(self) -> dict[str, Any]:
        script = (
            "for t in $(git tag -l 'flowscope-cp-*' | sort -t- -k3 -n); do "
            "echo \"$t $(git log -1 --format=%ct \"$t\" 2>/dev/null || echo 0)\"; done"
        )
        result = self.run_repo(script, timeout=15)
        if result.returncode != 0:
            raise ApiError(f"Could not list checkpoints:\n{result.stdout}", HTTPStatus.CONFLICT)
        entries = []
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) == 2 and CHECKPOINT_RE.fullmatch(parts[0]):
                entries.append({
                    "tag": parts[0],
                    "n": int(parts[0].rsplit("-", 1)[1]),
                    "at": int(parts[1]) * 1000,
                })
        baseline = self.run_repo(
            f"git log -1 --format=%ct {STUDY_BASELINE_REF} 2>/dev/null || true",
            timeout=15,
        )
        baseline_at = baseline.stdout.strip()
        return {
            "checkpoints": entries,
            # Reported separately from the numbered checkpoints: it is not one
            # of Claude's changes, it is the state before any of them.
            "baseline": (
                {"tag": STUDY_BASELINE_REF, "at": int(baseline_at) * 1000}
                if baseline_at.isdigit()
                else None
            ),
            "capturedAt": now_ms(),
        }

    def checkpoint_diff(self, checkpoint: str) -> dict[str, Any]:
        if not CHECKPOINT_RE.fullmatch(checkpoint or ""):
            raise ApiError("Choose a valid FlowScope checkpoint.")
        n = int(checkpoint.rsplit("-", 1)[1])
        prev = f"flowscope-cp-{n - 1}" if n > 1 else ""
        script = f"""
set -euo pipefail
prev={shlex.quote(prev)}
if [ -z "$prev" ] || ! git rev-parse -q --verify "$prev" >/dev/null; then
  prev=study-start
  if ! git rev-parse -q --verify "$prev" >/dev/null; then
    prev=$(git rev-list --max-parents=0 HEAD | tail -n 1)
  fi
fi
git -c core.fileMode=false diff --no-ext-diff --no-color "$prev" {shlex.quote(checkpoint)} -- . \\
  ':(exclude).claude/**' ':(exclude)TASK.md'
"""
        result = self.run_repo(script, timeout=25, limit=800_000)
        if result.returncode != 0:
            raise ApiError(f"Could not read the checkpoint diff:\n{result.stdout}", HTTPStatus.CONFLICT)
        return {"checkpoint": checkpoint, "diff": result.stdout, "capturedAt": now_ms()}

    def ui_events(self) -> list[dict[str, Any]]:
        try:
            return json_lines(self.data_path().read_text(encoding="utf-8"))
        except (ApiError, OSError):
            return []

    def events(self) -> list[dict[str, Any]]:
        combined = self.hook_events() + self.ui_events()
        combined.sort(key=lambda event: (int(event.get("t", 0) or 0), str(event.get("event", ""))))
        return combined


BRIDGE = SessionBridge()


class FlowScopeHandler(SimpleHTTPRequestHandler):
    server_version = "FlowScopeLocal/2.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        quiet = (
            "/api/terminal/stream",
            "/api/decision/pending",
            "/api/events",
            "/api/session",
            "/api/gate",
        )
        if not self.path.startswith(quiet):
            super().log_message(fmt, *args)

    def _json(self, value: Any, status: int = HTTPStatus.OK) -> None:
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _error(self, error: Exception) -> None:
        if isinstance(error, ApiError):
            self._json({"error": str(error)}, error.status)
        else:
            self._json({"error": "Unexpected bridge error."}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _payload(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ApiError("Invalid request length.") from exc
        if length < 0 or length > MAX_BODY:
            raise ApiError("Request body is too large.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        try:
            value = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError as exc:
            raise ApiError("Request body must be JSON.") from exc
        if not isinstance(value, dict):
            raise ApiError("Request body must be an object.")
        return value

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/health":
                self._json({"ok": True, "artifact": "FlowScope", "session": BRIDGE.state()})
                return
            if parsed.path == "/api/session":
                self._json(BRIDGE.state())
                return
            if parsed.path == "/api/task":
                self._json(BRIDGE.task())
                return
            if parsed.path == "/api/terminal/stream":
                query = parse_qs(parsed.query)
                after = int(query.get("after", ["0"])[0])
                self._stream_terminal(after)
                return
            if parsed.path == "/api/events":
                self._json({"events": BRIDGE.events(), "capturedAt": now_ms()})
                return
            if parsed.path == "/api/gate":
                self._json(BRIDGE.gate_state())
                return
            if parsed.path == "/api/diff":
                self._json(BRIDGE.diff())
                return
            if parsed.path == "/api/decision/pending":
                self._json({"pending": BRIDGE.pending_decision(), "capturedAt": now_ms()})
                return
            if parsed.path == "/api/files":
                self._json(BRIDGE.list_files())
                return
            if parsed.path == "/api/file":
                query = parse_qs(parsed.query)
                self._json(BRIDGE.read_file(query.get("path", [""])[0]))
                return
            if parsed.path == "/api/checkpoints":
                self._json(BRIDGE.checkpoints())
                return
            if parsed.path == "/api/checkpoints/diff":
                query = parse_qs(parsed.query)
                self._json(BRIDGE.checkpoint_diff(query.get("checkpoint", [""])[0]))
                return
            self._serve_app(parsed.path)
        except Exception as error:  # HTTP boundary: return a structured local error.
            self._error(error)

    def _stream_terminal(self, after: int) -> None:
        """Server-Sent Events: push PTY output as it arrives (no polling delay)."""
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        cursor = max(0, after)
        try:
            with BRIDGE.condition:
                oldest = BRIDGE.chunks[0][0] if BRIDGE.chunks else BRIDGE.sequence
            if cursor and cursor < oldest - 1:
                self.wfile.write(b"event: reset\ndata: {}\n\n")
                self.wfile.flush()
                cursor = 0
            while True:
                with BRIDGE.condition:
                    pending = [(seq, data) for seq, data in BRIDGE.chunks if seq > cursor]
                    running = BRIDGE.process is not None and BRIDGE.process.poll() is None
                    if not pending and running:
                        BRIDGE.condition.wait(timeout=10.0)
                        pending = [(seq, data) for seq, data in BRIDGE.chunks if seq > cursor]
                        running = BRIDGE.process is not None and BRIDGE.process.poll() is None
                    exit_code = BRIDGE.exit_code
                for seq, data in pending:
                    self.wfile.write(f"id: {seq}\ndata: {data}\n\n".encode("ascii"))
                    cursor = seq
                if pending:
                    self.wfile.flush()
                    continue
                if not running:
                    payload = json.dumps({"exitCode": exit_code})
                    self.wfile.write(f"event: exit\ndata: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    return
                # Idle keepalive so proxies and the browser keep the stream open.
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            payload = self._payload()
            if parsed.path == "/api/terminal/input":
                BRIDGE.participant_write(str(payload.get("data", "")))
                self._json({"ok": True})
                return
            if parsed.path == "/api/terminal/resize":
                BRIDGE.resize(int(payload.get("cols", 120)), int(payload.get("rows", 36)))
                self._json({"ok": True})
                return
            if parsed.path == "/api/researcher/unlock":
                # This PIN opens setup only. Handoff is one-way: the endpoint
                # cannot reopen any researcher surface during or after a Part.
                if BRIDGE.state().get("stage") != "setup":
                    raise ApiError(
                        "Researcher setup is closed after participant handoff.",
                        HTTPStatus.CONFLICT,
                    )
                expected = os.environ.get("FLOWSCOPE_RESEARCHER_PIN") or "flowscope"
                if str(payload.get("pin", "")) == expected:
                    self._json({"ok": True})
                else:
                    self._json({"ok": False}, HTTPStatus.FORBIDDEN)
                return
            if parsed.path == "/api/researcher/action":
                # Called by `./flowscope.sh researcher` from the host, never by the
                # participant UI; the same PIN as setup guards it.
                expected = os.environ.get("FLOWSCOPE_RESEARCHER_PIN") or "flowscope"
                if str(payload.get("pin", "")) != expected:
                    self._json({"error": "Incorrect researcher PIN."}, HTTPStatus.FORBIDDEN)
                    return
                self._json(BRIDGE.researcher_action(str(payload.get("action", "")), str(payload.get("reason", ""))))
                return
            if parsed.path == "/api/measurement":
                event = str(payload.pop("event", ""))
                if event in CONTROLLED_EVENTS:
                    raise ApiError(
                        "This decision must use the validated control endpoint.",
                        HTTPStatus.CONFLICT,
                    )
                if event == "ui_questionnaire_submit":
                    BRIDGE.validate_questionnaire_submission()
                # Once the participant has withdrawn, the only thing they can
                # still send is the optional exit questionnaire. Anything else
                # would be behaviour recorded after the session they left.
                if BRIDGE.withdrawn and event != "ui_withdraw_questionnaire":
                    raise ApiError(
                        "The session has been withdrawn.",
                        HTTPStatus.CONFLICT,
                    )
                if event == "ui_withdraw_questionnaire":
                    if not BRIDGE.withdrawn:
                        raise ApiError(
                            "There is no withdrawal to record.",
                            HTTPStatus.CONFLICT,
                        )
                    if BRIDGE._latest_event(BRIDGE.events(), {"ui_withdraw_questionnaire"}):
                        raise ApiError(
                            "The withdrawal questionnaire is already recorded.",
                            HTTPStatus.CONFLICT,
                        )
                self._json(BRIDGE.record(event, payload), HTTPStatus.CREATED)
                return
            if parsed.path == "/api/control":
                action = str(payload.pop("action", ""))
                self._json(BRIDGE.control(action, payload))
                return
            if parsed.path == "/api/checks/rerun":
                self._json(BRIDGE.rerun_check(int(payload.get("sourceAt", 0) or 0)))
                return
            if parsed.path == "/api/rollback":
                self._json(BRIDGE.rollback(
                    str(payload.get("checkpoint", "")),
                    clean=bool(payload.get("clean", False)),
                ))
                return
            if parsed.path == "/api/decision":
                self._json(BRIDGE.decide(str(payload.get("id", "")), str(payload.get("decision", ""))))
                return
            raise ApiError("Unknown API endpoint.", HTTPStatus.NOT_FOUND)
        except Exception as error:  # HTTP boundary: return a structured local error.
            self._error(error)

    def _serve_app(self, path: str) -> None:
        if not DIST_DIR.exists():
            raise ApiError(
                "Frontend build not found. Run 'npm run build' in app/.",
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
        requested = (DIST_DIR / path.lstrip("/")).resolve()
        if path == "/" or not requested.is_file() or DIST_DIR.resolve() not in requested.parents:
            requested = DIST_DIR / "index.html"
        data = requested.read_bytes()
        content_type = mimetypes.guess_type(requested.name)[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store" if requested.name == "index.html" else "public, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)


def env_config() -> dict[str, Any]:
    """Session configuration from the environment set by the host launcher."""
    return {
        "pid": os.environ.get("FLOWSCOPE_PID", "").strip(),
        "phase": os.environ.get("FLOWSCOPE_PHASE", "").strip(),
        "instance": os.environ.get("FLOWSCOPE_INSTANCE", "").strip(),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="FlowScope in-container bridge. Session config comes from FLOWSCOPE_* env vars.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (entry.sh passes 0.0.0.0).")
    parser.add_argument("--port", type=int, default=8765)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config = env_config()

    if config["pid"] and config["phase"]:
        try:
            BRIDGE.start(
                pid=config["pid"],
                phase=config["phase"],
                instance=config["instance"],
            )
        except ApiError as error:
            print(f"Could not start the session: {error}")
            return 2
        state = BRIDGE.state()
        print(f"FlowScope bridge on {args.host}:{args.port} — participant session")
        print(f"Session: {state['pid']} · Part {state['phase']} · {state.get('instance') or 'baked instance'}")
        print(f"UI events: {DATA_DIR}")
    else:
        # No session env: serve the launch screen only (frontend development).
        print(f"FlowScope bridge on {args.host}:{args.port} — no session configured.")

    server = ThreadingHTTPServer((args.host, args.port), FlowScopeHandler)

    def terminate(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        BRIDGE.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
