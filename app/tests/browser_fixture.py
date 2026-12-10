#!/usr/bin/env python3
"""Serve the built UI with deterministic read-only API fixtures.

This is for browser regression only; it never starts Claude Code or records a
participant session.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import time
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


APP_DIR = Path(__file__).resolve().parents[1]
DIST_DIR = APP_DIR / "dist"
FIXTURE_START = int(time.time() * 1000) - 30_000
# A held command whose 5-minute limit has about 35 s left when the fixture starts.
RISK_ASKED = int(time.time() * 1000) - 265_000


def session(state: str) -> dict[str, object]:
    return {
        "configured": True,
        "running": True,
        "exitCode": None,
        "cursor": 0,
        "sessionId": f"FIXTURE-A-{state}",
        "pid": "FIXTURE",
        "phase": "A",
        "instance": "example__repository-1",
        "startedAt": FIXTURE_START,
        "partComplete": state in ("complete", "questionnaire"),
        "stage": "setup" if state == "setup" else "participant",
    }


def events(state: str) -> list[dict[str, object]]:
    base = [
        {
            "t": FIXTURE_START + 1_000,
            "event": "ui_participant_handoff",
            "pid": "FIXTURE",
            "phase": "A",
            "source": "ui",
        },
        {
            "t": FIXTURE_START + 2_000,
            "event": "ui_part_start",
            "pid": "FIXTURE",
            "phase": "A",
            "source": "ui",
        },
    ]
    if state == "probe":
        # C4 asked after a stage decision: its lead-in names that moment.
        base.append({"t": FIXTURE_START + 3000, "event": "ui_probe_asked", "dim": "C4", "trigger": "stage_enough",
                     "channel": "ui", "source": "ui"})
    if state == "questionnaire":
        base.append({"t": FIXTURE_START + 3000, "event": "ui_part_complete", "pid": "FIXTURE", "phase": "A",
                     "source": "ui"})
    if state in ("plan", "revising", "stuck"):
        base.append({"t": FIXTURE_START + 3000, "event": "plan_produced", "plan_id": 1, "version": 1,
                     "acceptance_present": True,
                     "plan_text": "[PLAN]\n[PLAIN-LANGUAGE]\nPurpose: add the ETag header\n",
                     "plan_plain_text": "[PLAIN-LANGUAGE]\nPurpose: add the ETag header\nWhat will happen:\n1. Compute an ETag from the file's size and time.\nWhat to check: the header appears.",
                     "plan_engineering_text": "[ENGINEERING-DETAILS]\nGoal: render ETag\nSteps:\n1. Edit falcon/routing/static.py.\nAcceptance: the header is present.",
                     "workflow_version": "three-node-v3"})
    if state == "accepted":
        base.extend([
            {"t": FIXTURE_START + 3000, "event": "user_prompt", "prompt_n": 2, "workflow_version": "three-node-v2"},
            {"t": FIXTURE_START + 4000, "event": "turn_end", "prompt_n": 2, "workflow_version": "three-node-v2"},
            {"t": FIXTURE_START + 5000, "event": "ui_step_choice", "choice": "enough", "promptN": 2, "source": "ui"},
        ])
    if state == "review":
        base.extend([
            {"t": FIXTURE_START + 2500, "event": "quick_check_result", "prompt_n": 1,
             "command": "python -m pytest tests/test_static.py -q", "status": "completed", "exitCode": 0,
             "durationMs": 600, "output": "....\n265 passed in 0.23s\n", "cwd": ".", "rerunnable": True,
             "workflow_version": "three-node-v2"},
            {"t": FIXTURE_START + 2700, "event": "ui_check_rerun", "command": "python -m pytest tests/test_static.py -q",
             "status": "failed", "exitCode": 1, "durationMs": 700, "output": "1 failed, 264 passed in 0.25s\n",
             "sourceAt": FIXTURE_START + 2500, "source": "ui"},
            {"t": FIXTURE_START + 3000, "event": "quick_check_result", "prompt_n": 2,
             "command": "python -m pytest tests/test_example.py -q", "status": "timed_out",
             "exitCode": None, "durationMs": 60000, "output": "collected 2 items\n1 passed; remaining check did not finish",
             "cwd": ".", "rerunnable": True, "workflow_version": "three-node-v2"},
            # Chinese field names and full-width colons, which an English-only
            # parser would reject.
            {"t": FIXTURE_START + 4000, "event": "c3_summary", "prompt_n": 2, "stage_result": True,
             "summary_text": "[CHANGE-SUMMARY]\nWhat changed: no files; one focused check ran.\nEvidence: the check reached its time budget, so coverage remains incomplete.\nWhy: to test the changed value.\nAffects: nothing else yet.",
             "model_text": "[WORKING-MODEL]\n仓库：一个示例仓库，`src/example.py` 定义 VALUE。\n当前状态：VALUE 已改为 2，完整行为尚未验证。\n风险与未知点：\n1. 剩余的测试没有跑完。",
             "check_options": ["Inspect the remaining case without running it."]},
        ])
    if state == "complete":
        base.extend(
            [
                {
                    "t": FIXTURE_START + 10_000,
                    "event": "ui_part_complete",
                    "pid": "FIXTURE",
                    "phase": "A",
                    "source": "ui",
                },
                {
                    "t": FIXTURE_START + 11_000,
                    "event": "ui_questionnaire_submit",
                    "pid": "FIXTURE",
                    "phase": "A",
                    "source": "ui",
                    "responses": {},
                },
            ]
        )
    return base


class FixtureHandler(SimpleHTTPRequestHandler):
    fixture_state = "participant"

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def json_response(self, value: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        payload = json.dumps(value).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        current = session(self.fixture_state)
        routes: dict[str, object] = {
            "/api/health": {"ok": True, "session": current},
            "/api/session": current,
            "/api/events": {"events": events(self.fixture_state)},
            "/api/task": {
                "title": "Deterministic browser fixture",
                "text": "# Task\n\nInspect and improve the example repository.",
            },
            "/api/gate": {
                "locked": False,
                "active": None,
                "pending": [],
                "capturedAt": int(time.time() * 1000),
            },
            "/api/decision/pending": {"pending": None},
            "/api/files": {
                "files": [
                    "src/example.py",
                    "src/nested/helper.py",
                    "tests/test_example.py",
                ]
            },
            "/api/diff": {
                "diff": (
                    "diff --git a/src/example.py b/src/example.py\n"
                    "--- a/src/example.py\n"
                    "+++ b/src/example.py\n"
                    "@@ -1 +1 @@\n"
                    "-VALUE = 1\n"
                    "+VALUE = 2\n"
                )
            },
            "/api/checkpoints": {"checkpoints": []},
            "/api/file": {
                "path": "src/example.py",
                "content": "VALUE = 2\n",
                "truncated": False,
            },
        }
        if self.fixture_state == "risk":
            routes["/api/decision/pending"] = {"pending": {"id": "c4-1", "cmd": "git restore src/example.py",
                                                          "t": RISK_ASKED, "expiresAt": RISK_ASKED + 300_000}}
            risk_gate = {"kind": "c4", "id": "c4-1", "t": RISK_ASKED, "label": "a command approval"}
            routes["/api/gate"] = {"locked": True, "active": risk_gate,
                                   "pending": [risk_gate], "capturedAt": int(time.time() * 1000)}
        if self.fixture_state in ("plan", "revising", "stuck"):
            # revising: Revise was clicked and the change is typed in the terminal;
            # stuck: Claude replied without a revised plan.
            plan_state = {"plan": "decision", "revising": "revision_detail", "stuck": "revision_unanswered"}[self.fixture_state]
            plan_gate = {"kind": "c1", "id": "fixture-c1", "t": FIXTURE_START + 3000, "label": "the plan decision",
                         "planId": 1, "version": 1, "state": plan_state}
            routes["/api/gate"] = {"locked": True, "inputLocked": plan_state != "revision_detail", "active": plan_gate,
                                   "pending": [plan_gate], "capturedAt": int(time.time() * 1000)}
        if self.fixture_state == "mode":
            routes["/api/decision/pending"] = {"pending": {
                "id": "c4-2", "cmd": "Accept file edits automatically for the rest of this Part", "kind": "mode",
                "t": RISK_ASKED, "expiresAt": RISK_ASKED + 300_000}}
            mode_gate = {"kind": "c4", "id": "c4-2", "t": RISK_ASKED, "label": "a command approval"}
            routes["/api/gate"] = {"locked": True, "active": mode_gate,
                                   "pending": [mode_gate], "capturedAt": int(time.time() * 1000)}
        if self.fixture_state == "review":
            result_gate = {"kind": "c2", "id": "fixture-c2", "t": FIXTURE_START + 4000,
                           "label": "Review result", "promptN": 2, "stageResult": True, "stepKind": "verify"}
            routes["/api/gate"] = {"locked": True, "active": result_gate,
                                   "pending": [result_gate], "capturedAt": int(time.time() * 1000)}
        if path in routes:
            self.json_response(routes[path])
            return
        if path.startswith("/api/"):
            self.json_response({"error": "Fixture endpoint not implemented."}, HTTPStatus.NOT_FOUND)
            return
        requested = (DIST_DIR / path.lstrip("/")).resolve()
        if path == "/" or not requested.is_file() or DIST_DIR.resolve() not in requested.parents:
            requested = DIST_DIR / "index.html"
        payload = requested.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mimetypes.guess_type(requested.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length:
            self.rfile.read(length)
        path = urlparse(self.path).path
        if path == "/api/researcher/unlock" and self.fixture_state != "setup":
            self.json_response(
                {"error": "Researcher setup is closed after participant handoff."},
                HTTPStatus.CONFLICT,
            )
            return
        if path == "/api/researcher/unlock":
            self.json_response({"ok": True})
            return
        self.json_response(
            {
                "t": int(time.time() * 1000),
                "event": "ui_fixture_event",
                "pid": "FIXTURE",
                "phase": "A",
                "source": "ui",
            },
            HTTPStatus.CREATED,
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", choices=("setup", "participant", "plan", "revising", "stuck", "review",
                                             "accepted", "probe", "risk", "mode", "questionnaire", "complete"),
                        default="participant")
    parser.add_argument("--port", type=int, default=8876)
    args = parser.parse_args()
    if not (DIST_DIR / "index.html").is_file():
        parser.error("Build app/dist first with npm run build.")
    FixtureHandler.fixture_state = args.state
    server = ThreadingHTTPServer(("127.0.0.1", args.port), FixtureHandler)
    print(f"FlowScope browser fixture: http://127.0.0.1:{args.port} ({args.state})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
