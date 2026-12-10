"""Host-side unit tests for the in-container FlowScope bridge (app/server.py).

The bridge normally runs inside the task container with /testbed mounted; the
tests point server.TESTBED at a temporary directory instead, so everything
runs on the host with no Docker dependency.
"""

import base64
import hashlib
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server


def make_repo(root: Path) -> None:
    """A minimal /testbed lookalike: git repo, study-start tag, task sheet."""
    (root / "TASK.md").write_text("# Task\nintro\n---\n\nThe visible issue title\n")
    (root / "app.py").write_text("print('baseline')\n")
    for command in (
        ["git", "init", "-q"],
        ["git", "config", "user.email", "test@example.invalid"],
        ["git", "config", "user.name", "FlowScope Test"],
        ["git", "add", "-A"],
        ["git", "commit", "-qm", "baseline"],
        ["git", "tag", "study-start"],
    ):
        subprocess.run(command, cwd=root, check=True, capture_output=True)


class FlowScopeServerTests(unittest.TestCase):
    def setUp(self):
        self._testbed = tempfile.TemporaryDirectory()
        self._data = tempfile.TemporaryDirectory()
        self.testbed = Path(self._testbed.name)
        self.addCleanup(self._testbed.cleanup)
        self.addCleanup(self._data.cleanup)
        self._old_testbed = server.TESTBED
        self._old_data = server.DATA_DIR
        server.TESTBED = self.testbed
        server.DATA_DIR = Path(self._data.name)
        self.addCleanup(self._restore)

    def _restore(self):
        server.TESTBED = self._old_testbed
        server.DATA_DIR = self._old_data

    def configured_bridge(self):
        bridge = server.SessionBridge()
        bridge.context = {
            "sessionId": "T1-A-test",
            "pid": "T1",
            "phase": "A",
            "instance": "falconry__falcon-2450",
            "startedAt": 0,
        }
        return bridge

    def write_hook_events(self, *events):
        log_dir = self.testbed / ".claude" / "flowscope" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        records = []
        for event in events:
            records.append({"pid": "T1", **event})
        (log_dir / "hook-session.jsonl").write_text(
            "".join(json.dumps(event) + "\n" for event in records)
        )

    def stage_result(self):
        self.write_hook_events(
            {"t": 100, "event": "c3_summary", "prompt_n": 2, "stage_result": True,
             "present": True, "model_present": True},
            {"t": 101, "event": "c2_fire", "prompt_n": 2, "stage_result": True,
             "step_kind": "verify", "lines": 0},
            {"t": 102, "event": "turn_end", "prompt_n": 2},
        )
        return self.configured_bridge()

    def test_stage_review_acknowledges_both_dimensions_with_one_decision(self):
        bridge = self.stage_result()
        self.assertEqual([g["kind"] for g in bridge.gate_state()["pending"]], ["c2"])
        with self.assertRaises(server.ApiError):
            bridge.control("c2_accept", {})
        bridge.record("ui_diff_open", {})
        with mock.patch.object(bridge, "_request_stage_probe") as probe:
            bridge.control("c2_accept", {})
        probe.assert_called_once()
        self.assertFalse(bridge.gate_state()["locked"])
        self.assertTrue(any(e.get("event") == "ui_summary_ack" and e.get("combinedReview") for e in bridge.events()))
        self.assertTrue(any(e.get("choice") == "enough" for e in bridge.events()))
        self.assertFalse(bridge.part_complete)
        with self.assertRaises(server.ApiError):
            bridge.control("step_check", {"note": "repeat"})

    def test_stage_check_and_new_plan_send_different_scopes(self):
        for action, expected, choice in (
            ("step_check", "[FLOWSCOPE-CHECK] Check empty input", "check"),
            ("review_revise", "Please propose one bounded next step to address: Check empty input", "new_plan"),
        ):
            with self.subTest(action=action):
                # Each scenario gets its own UI event file.
                bridge = self.stage_result()
                bridge.context["sessionId"] = action
                with self.assertRaises(server.ApiError):
                    bridge.control(action, {"note": "Check empty input"})
                bridge.record("ui_diff_open", {})
                with mock.patch.object(bridge, "submit_text") as submit:
                    bridge.control(action, {"note": "Check empty input"})
                submit.assert_called_once_with(expected)
                self.assertFalse(bridge.gate_state()["locked"])
                self.assertTrue(any(e.get("event") == "ui_step_choice" and e.get("choice") == choice for e in bridge.events()))

    def test_open_probes_are_answered_oldest_first(self):
        bridge = self.configured_bridge()
        self.write_hook_events({"event": "probe_asked", "t": 100, "dim": "C2", "channel": "ui"},
                               {"event": "probe_asked", "t": 200, "dim": "C1", "channel": "ui"})
        self.assertEqual(bridge._pending_probe(bridge.events())["dim"], "C2")
        bridge.record("ui_probe_submit", {"dim": "C2", "c_score": 4, "s_score": 4})
        self.assertEqual(bridge._pending_probe(bridge.events())["dim"], "C1")
        bridge.record("ui_probe_submit", {"dim": "C1", "c_score": 4, "s_score": 4})
        self.assertIsNone(bridge._pending_probe(bridge.events()))

    def test_every_stage_choice_considers_c3_and_records_where_the_request_came_from(self):
        for action, fields, choice, source in (
            ("step_check", {"note": "Check empty input", "source": "suggestion"}, "check", "suggestion"),
            ("review_revise", {"note": "Handle W/ tags", "source": "invented"}, "new_plan", "own"),
        ):
            with self.subTest(action=action):
                bridge = self.stage_result()
                bridge.context["sessionId"] = action
                bridge.record("ui_diff_open", {})
                with mock.patch.object(bridge, "submit_text"), mock.patch.object(bridge, "_request_stage_probe") as probe:
                    bridge.control(action, fields)
                self.assertEqual(probe.call_args.kwargs["trigger"], f"stage_{choice}")
                step = [e for e in bridge.events() if e.get("event") == "ui_step_choice"][-1]
                self.assertEqual((step["choice"], step["noteSource"]), (choice, source))

    def test_approval_carries_no_condition_in_v3(self):
        bridge = self.configured_bridge()
        self.write_hook_events({"t": 100, "event": "plan_produced", "plan_id": 3, "version": 1})
        with mock.patch.object(bridge, "submit_text") as submit:
            bridge.control("c1_confirm", {"condition": "Keep the public API unchanged"})
        submit.assert_called_once_with("confirm")  # a change to the plan is a revision
        stored = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        self.assertNotIn("condition", stored[-1])

    def ledger(self):
        path = self.testbed / ".claude" / "flowscope" / "state" / "probe-ledger.json"
        return json.loads(path.read_text())["asked"] if path.exists() else []

    def write_ledger(self, *entries):
        path = self.testbed / ".claude" / "flowscope" / "state" / "probe-ledger.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"asked": list(entries)}))

    def test_a_stage_decision_samples_the_less_asked_of_c3_and_c4(self):
        long_ago = server.now_ms() - 30 * 60_000
        for earlier, expected in ((("C3", "C3", "C4"), "C4"), (("C4",), "C3"), ((), "C3")):
            with self.subTest(earlier=earlier):
                bridge = self.stage_result()
                bridge.context["sessionId"] = "stage-" + "".join(earlier)
                self.write_ledger(*({"dim": d, "t": long_ago, "by": "hook"} for d in earlier))
                bridge.record("ui_diff_open", {})
                bridge.control("c2_accept", {})
                asked = [e for e in bridge.ui_events() if e["event"] == "ui_probe_asked"]
                self.assertEqual([(e["dim"], e["trigger"]) for e in asked], [(expected, "stage_enough")])
                self.assertEqual((self.ledger()[-1]["dim"], self.ledger()[-1]["by"]), (expected, "bridge"))

    def test_stage_probes_keep_the_shared_spacing_rules(self):
        now = server.now_ms()
        for entries, reasons in (
            ([{"dim": "C2", "t": now - 60_000, "by": "hook"}], {"C3": "global_gap", "C4": "global_gap"}),
            ([{"dim": "C3", "t": now - 4 * 60_000, "by": "bridge"}], None),            # C4 is asked instead
            ([{"dim": "C3", "t": now - 4 * 60_000}, {"dim": "C4", "t": now - 3.5 * 60_000}],
             {"C3": "cooldown", "C4": "cooldown"}),
            ([{"dim": "C1", "t": 0}] * 12, {"C3": "session_cap", "C4": "session_cap"}),
        ):
            with self.subTest(entries=len(entries)):
                bridge = self.stage_result()
                bridge.context["sessionId"] = f"spacing-{len(entries)}-{entries[0]['dim']}"
                self.write_ledger(*entries)
                bridge.record("ui_diff_open", {})
                bridge.control("c2_accept", {})
                events = bridge.ui_events()
                suppressed = [e for e in events if e["event"] == "ui_probe_suppressed"]
                if reasons is None:
                    self.assertEqual([e["dim"] for e in events if e["event"] == "ui_probe_asked"], ["C4"])
                    self.assertEqual(suppressed, [])          # the dimension not chosen is not a suppression
                else:
                    self.assertFalse([e for e in events if e["event"] == "ui_probe_asked"])
                    self.assertEqual(len(suppressed), 1)      # one moment, one record
                    self.assertEqual(suppressed[0]["reason"], reasons[suppressed[0]["dim"]])

    def test_the_next_step_is_requested_from_the_panel_only_between_turns(self):
        bridge = self.configured_bridge()
        bridge.stage = "participant"
        self.write_hook_events({"t": 100, "event": "user_prompt", "prompt_n": 1})
        with self.assertRaises(server.ApiError):
            bridge.control("next_step", {})
        self.write_hook_events({"t": 100, "event": "user_prompt", "prompt_n": 1}, {"t": 101, "event": "turn_end"})
        with mock.patch.object(bridge, "submit_text") as submit:
            bridge.control("next_step", {})
        submit.assert_called_once_with(server.NEXT_STEP_TEXT)
        self.assertIn("ui_next_step_request", server.CONTROLLED_EVENTS)

    def test_a_recorded_check_can_be_rerun_without_claude(self):
        bridge = self.configured_bridge()
        bridge.stage = "participant"
        (self.testbed / "pkg").mkdir()
        self.write_hook_events(
            {"t": 100, "event": "quick_check_result", "prompt_n": 3, "command": "pwd; echo rerun-ok",
             "status": "completed", "cwd": "pkg", "rerunnable": True},
            {"t": 101, "event": "quick_check_result", "prompt_n": 3, "command": "rm -rf build",
             "status": "completed", "cwd": ".", "rerunnable": False},
            {"t": 102, "event": "quick_check_result", "prompt_n": 3, "command": "pwd",
             "status": "completed", "cwd": "../..", "rerunnable": True},
            {"t": 103, "event": "turn_end"},
        )
        result = bridge.rerun_check(100)
        self.assertEqual((result["event"], result["status"], result["exitCode"]), ("ui_check_rerun", "completed", 0))
        self.assertTrue(result["output"].strip().endswith("rerun-ok"))
        self.assertIn(str(self.testbed.resolve() / "pkg"), result["output"])
        outside = bridge.rerun_check(102)  # a directory outside the repository is never used
        self.assertEqual(outside["output"].strip(), str(self.testbed.resolve()))
        for source_at in (101, 999):  # risky, or never recorded
            with self.assertRaises(server.ApiError):
                bridge.rerun_check(source_at)
        bridge.part_complete = True
        with self.assertRaises(server.ApiError):
            bridge.rerun_check(100)
        self.assertIn("ui_check_rerun", server.CONTROLLED_EVENTS)

    def post_researcher_unlock(self, bridge, pin):
        """Exercise the HTTP boundary without opening a real listening socket."""
        handler = object.__new__(server.FlowScopeHandler)
        handler.path = "/api/researcher/unlock"
        handler._payload = mock.Mock(return_value={"pin": pin})
        handler._json = mock.Mock()
        with mock.patch.object(server, "BRIDGE", bridge):
            handler.do_POST()
        return handler._json

    def test_unconfigured_bridge_reports_not_configured(self):
        bridge = server.SessionBridge()
        state = bridge.state()
        self.assertFalse(state["configured"])
        self.assertFalse(state["running"])

    def test_researcher_unlock_uses_flowscope_as_the_default_pin(self):
        bridge = self.configured_bridge()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FLOWSCOPE_RESEARCHER_PIN", None)
            response = self.post_researcher_unlock(bridge, "flowscope")
        response.assert_called_once_with({"ok": True})

    def test_researcher_unlock_honours_environment_pin_override(self):
        bridge = self.configured_bridge()
        with mock.patch.dict(
            os.environ,
            {"FLOWSCOPE_RESEARCHER_PIN": "deployment-specific-pin"},
        ):
            response = self.post_researcher_unlock(
                bridge,
                "deployment-specific-pin",
            )
        response.assert_called_once_with({"ok": True})

    def test_researcher_unlock_rejects_an_incorrect_pin(self):
        bridge = self.configured_bridge()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FLOWSCOPE_RESEARCHER_PIN", None)
            response = self.post_researcher_unlock(bridge, "not-flowscope")
        response.assert_called_once_with(
            {"ok": False},
            server.HTTPStatus.FORBIDDEN,
        )

    def test_researcher_unlock_cannot_reopen_setup_after_handoff(self):
        bridge = self.configured_bridge()
        bridge.stage = "participant"
        response = self.post_researcher_unlock(bridge, "flowscope")
        response.assert_called_once_with(
            {"error": "Researcher setup is closed after participant handoff."},
            server.HTTPStatus.CONFLICT,
        )

    def test_session_start_validates_before_spawning(self):
        make_repo(self.testbed)
        bridge = server.SessionBridge()
        with self.assertRaises(server.ApiError):
            bridge.start(pid="T1", phase="C")
        with self.assertRaises(server.ApiError):
            bridge.start(pid="P1; rm -rf /", phase="A")

    def test_session_start_requires_task_sheet(self):
        bridge = server.SessionBridge()
        with self.assertRaises(server.ApiError):
            bridge.start(pid="T1", phase="A")

    def test_task_endpoint_reads_only_the_participant_task_sheet(self):
        make_repo(self.testbed)
        bridge = self.configured_bridge()
        task = bridge.task()
        self.assertEqual(set(task), {"title", "text"})
        self.assertEqual(task["title"], "The visible issue title")
        self.assertNotIn("fail_to_pass", task["text"].lower())

    def test_task_title_extracts_first_line_after_rule(self):
        text = "# Header\nintro\n---\n\nThe visible issue title\nmore"
        self.assertEqual(server.task_title(text), "The visible issue title")
        self.assertEqual(server.task_title("no rule here"), "Task")

    def test_jsonl_reader_ignores_malformed_records(self):
        events = server.json_lines('{"event":"one"}\nnot-json\n[1,2]\n{"event":"two"}\n')
        self.assertEqual([event["event"] for event in events], ["one", "two"])

    def test_withdrawal_is_unconditional_and_cannot_be_reopened(self):
        make_repo(self.testbed)
        bridge = self.configured_bridge()
        bridge.stage = "participant"
        # The worst case the consent form has to cover: an unresolved gate, an
        # unanswered probe, and a turn still in flight. Complete Part refuses
        # all three; withdrawal must refuse none of them.
        self.write_hook_events(
            {"event": "phase_mark", "t": 1},
            {"event": "user_prompt", "t": 2, "prompt_n": 1},
            {"event": "plan_produced", "t": 3, "plan_id": 1, "version": 1},
            {"event": "probe_asked", "t": 4, "dim": "C1", "channel": "ui"},
        )
        with self.assertRaises(server.ApiError):
            bridge.control("complete_part", {})

        result = bridge.control("participant_withdraw", {})
        self.assertTrue(result["ok"])
        self.assertTrue(bridge.withdrawn)
        self.assertTrue(bridge.state()["withdrawn"])
        # Withdrawal also locks participant input, exactly as Complete Part does.
        self.assertTrue(bridge.part_complete)

        with self.assertRaises(server.ApiError):
            bridge.control("reopen_part", {})
        self.assertTrue(bridge.withdrawn)
        with self.assertRaises(server.ApiError):
            bridge.control("participant_withdraw", {})

        names = [event["event"] for event in bridge.ui_events()]
        self.assertEqual(names.count("ui_participant_withdraw"), 1)

    def test_withdrawal_works_when_the_claude_process_is_already_dead(self):
        # Withdrawal must not require a live process: a participant may want to
        # leave precisely because Claude Code has crashed.
        make_repo(self.testbed)
        bridge = self.configured_bridge()
        bridge.stage = "participant"
        self.assertIsNone(bridge.process)
        self.assertTrue(bridge.control("participant_withdraw", {})["ok"])
        with self.assertRaises(server.ApiError):
            bridge.control("end_session", {})  # retired control

    def test_rollback_reaches_the_study_baseline_and_can_clear_new_files(self):
        make_repo(self.testbed)
        bridge = self.configured_bridge()
        testbed = self.testbed
        # A tracked edit plus an untracked file: `git reset --hard` alone
        # restores only the first, so the worktree is not really the state the
        # participant selected.
        (testbed / "app.py").write_text("print('claude changed this')\n")
        (testbed / "scratch-note.md").write_text("added by claude\n")

        bridge.rollback(server.STUDY_BASELINE_REF)
        self.assertEqual(
            (testbed / "app.py").read_text(), "print('baseline')\n"
        )
        self.assertTrue(
            (testbed / "scratch-note.md").exists(),
            "a plain rollback must not silently delete created files",
        )

        bridge.rollback(server.STUDY_BASELINE_REF, clean=True)
        self.assertFalse((testbed / "scratch-note.md").exists())

        events = [event["event"] for event in bridge.ui_events()]
        self.assertEqual(events.count("ui_rollback_result"), 2)

    def test_rollback_still_rejects_arbitrary_git_refs(self):
        make_repo(self.testbed)
        bridge = self.configured_bridge()
        for ref in ("HEAD", "main", "study-start; rm -rf /", "flowscope-cp-0"):
            with self.assertRaises(server.ApiError):
                bridge.rollback(ref)

    def test_identifier_validation_rejects_shell_syntax(self):
        self.assertEqual(server.safe_identifier("P_07-A", "PID"), "P_07-A")
        with self.assertRaises(server.ApiError):
            server.safe_identifier("P1; rm -rf /", "PID")

    def test_ui_measurement_is_pseudonymous_jsonl(self):
        bridge = self.configured_bridge()
        record = bridge.record("ui_diff_open", {"files": 2, "additions": 11})
        stored = server.json_lines(
            (server.DATA_DIR / "T1-A-test.jsonl").read_text()
        )
        self.assertEqual(record["pid"], "T1")
        self.assertEqual(stored[0]["event"], "ui_diff_open")
        self.assertNotIn("name", stored[0])

    def test_invalid_ui_event_name_is_rejected(self):
        bridge = self.configured_bridge()
        with self.assertRaises(server.ApiError):
            bridge.record("hidden-test-result", {})

    def test_gate_state_prioritises_c2_before_c3_and_persists_resolution(self):
        bridge = self.configured_bridge()
        self.write_hook_events(
            {"t": 100, "event": "c3_summary", "prompt_n": 2, "model_present": True},
            {"t": 101, "event": "c2_fire", "prompt_n": 2, "lines": 42},
        )
        gate = bridge.gate_state()
        self.assertTrue(gate["locked"])
        self.assertEqual([item["kind"] for item in gate["pending"]], ["c2", "c3"])

        with self.assertRaises(server.ApiError):
            bridge.control("c2_accept", {"files": 2, "additions": 40})
        bridge.record("ui_diff_open", {"files": 2})
        accepted = bridge.control("c2_accept", {"files": 2, "additions": 40})
        self.assertEqual(accepted["gate"]["active"]["kind"], "c3")
        acknowledged = bridge.control("c3_ack", {"view": "model"})
        self.assertFalse(acknowledged["gate"]["locked"])

        stored = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        self.assertEqual(
            [event["event"] for event in stored],
            # The C3 probe is delivered on acknowledgement rather than at the
            # turn boundary, where it lost the same-turn draw against C2 in
            # every session ever recorded.
            ["ui_diff_open", "ui_diff_accept", "ui_summary_ack", "ui_probe_asked"],
        )
        self.assertEqual(stored[1]["c2At"], 101)
        self.assertEqual(stored[2]["summaryAt"], 100)
        self.assertEqual(stored[3]["dim"], "C3")
        self.assertEqual(stored[3]["trigger"], "summary_ack")
        self.assertEqual(stored[3]["channel"], "ui")

    def test_c3_probe_survives_a_same_turn_collision_with_c2(self):
        """C3 has never once been asked in a real session.

        The TASK contract makes Claude emit its change summary in the same turn
        as the substantial edit that trips C2, so both probes queue together and
        the instrument's priority order drops C3 every time. Delivering it on
        acknowledgement takes it out of that draw entirely.
        """
        bridge = self.configured_bridge()
        self.write_hook_events(
            {"event": "c3_summary", "t": 100, "prompt_n": 1, "present": True,
             "model_present": True},
            {"event": "c2_fire", "t": 101, "prompt_n": 1, "lines": 40},
            # The C2 probe won the draw at the turn boundary, exactly as before.
            {"event": "probe_asked", "t": 102, "dim": "C2", "channel": "ui"},
            {"event": "probe_suppressed", "t": 102, "dim": "C3",
             "reason": "same_turn_collision", "selected": "C2"},
        )
        bridge.record("ui_probe_submit", {"dim": "C2", "c_score": 5, "s_score": 5})
        bridge.record("ui_diff_open", {"files": 2})
        bridge.control("c2_accept", {"files": 2, "additions": 40})
        bridge.control("c3_ack", {"view": "model"})

        stored = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        c3_probes = [
            event for event in stored
            if event["event"] == "ui_probe_asked" and event["dim"] == "C3"
        ]
        self.assertEqual(len(c3_probes), 1)
        # And it is genuinely open, so the Part cannot complete around it.
        self.assertIsNotNone(bridge._pending_probe(bridge.events()))

    def test_c3_probe_is_not_stacked_on_an_open_probe(self):
        bridge = self.configured_bridge()
        self.write_hook_events(
            {"event": "c3_summary", "t": 100, "prompt_n": 1, "present": True,
             "model_present": True},
            {"event": "probe_asked", "t": 101, "dim": "C1", "channel": "ui"},
        )
        bridge.control("c3_ack", {"view": "model"})
        stored = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        suppressed = [e for e in stored if e["event"] == "ui_probe_suppressed"]
        self.assertEqual(len(suppressed), 1)
        self.assertEqual(suppressed[0]["reason"], "probe_already_open")

    def test_c3_probe_respects_the_five_minute_cooldown(self):
        bridge = self.configured_bridge()
        recent = server.now_ms() - 4 * 60_000
        self.write_hook_events(
            {"event": "c3_summary", "t": recent + 1, "prompt_n": 2, "present": True},
        )
        self.write_ledger({"dim": "C3", "t": recent, "by": "bridge"})
        bridge.control("c3_ack", {"view": "model"})
        stored = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        self.assertEqual(stored[-1]["event"], "ui_probe_suppressed")
        self.assertEqual(stored[-1]["reason"], "cooldown")

    def test_raw_terminal_input_is_rejected_while_gate_is_pending(self):
        bridge = self.configured_bridge()
        self.write_hook_events({"t": 100, "event": "plan_produced", "plan_id": 1, "version": 1})
        with self.assertRaises(server.ApiError) as raised:
            bridge.participant_write("typed around the panel")
        self.assertEqual(raised.exception.status, server.HTTPStatus.LOCKED)

    def test_complete_part_requires_clear_controls_probe_and_finished_turn(self):
        bridge = self.configured_bridge()
        bridge.stage = "participant"
        bridge.record("ui_part_start", {"phase": "A"})
        base = server.now_ms() + 100

        self.write_hook_events(
            {"t": base, "event": "plan_produced", "plan_id": 1, "version": 1},
        )
        with self.assertRaises(server.ApiError) as raised:
            bridge.control("complete_part", {})
        self.assertIn("before completing", str(raised.exception))

        self.write_hook_events(
            {"t": base + 1, "event": "probe_asked", "dim": "C2", "channel": "ui"},
        )
        with self.assertRaises(server.ApiError) as raised:
            bridge.control("complete_part", {})
        self.assertIn("in-situ pulse", str(raised.exception))

        self.write_hook_events(
            {"t": base + 2, "event": "user_prompt", "prompt_n": 1},
        )
        with self.assertRaises(server.ApiError) as raised:
            bridge.control("complete_part", {})
        self.assertIn("current turn", str(raised.exception))

        self.write_hook_events(
            {"t": base + 2, "event": "user_prompt", "prompt_n": 1},
            {"t": base + 3, "event": "turn_end", "prompt_n": 1},
        )
        completed = bridge.control("complete_part", {})
        self.assertEqual(completed["event"]["event"], "ui_part_complete")
        self.assertTrue(bridge.part_complete)

    def test_questionnaire_requires_end_and_rejects_a_late_gate_while_running(self):
        bridge = self.configured_bridge()
        bridge.stage = "participant"
        bridge.record("ui_part_start", {"phase": "A"})
        with self.assertRaises(server.ApiError):
            bridge.validate_questionnaire_submission()

        bridge.control("complete_part", {})
        bridge.validate_questionnaire_submission()

        base = server.now_ms() + 100
        self.write_hook_events(
            {"t": base, "event": "plan_produced", "plan_id": 1, "version": 1},
        )
        bridge.process = mock.Mock()
        bridge.process.poll.return_value = None
        with self.assertRaises(server.ApiError) as raised:
            bridge.validate_questionnaire_submission()
        self.assertIn("before submitting", str(raised.exception))

        # If the terminal has already failed, the questionnaire remains useful
        # salvage data; canonical packaging will still flag the unresolved gate.
        bridge.process.poll.return_value = 1
        bridge.validate_questionnaire_submission()

    def test_questionnaire_is_single_submit_and_reopen_is_one_way(self):
        bridge = self.configured_bridge()
        bridge.stage = "participant"
        bridge.record("ui_part_start", {"phase": "A"})
        bridge.control("complete_part", {})
        bridge.validate_questionnaire_submission()
        bridge.record("ui_questionnaire_submit", {"confidence": 5})

        with self.assertRaises(server.ApiError) as raised:
            bridge.validate_questionnaire_submission()
        self.assertIn("already been submitted", str(raised.exception))
        with self.assertRaises(server.ApiError) as raised:
            bridge.control("reopen_part", {})
        self.assertIn("cannot be reopened", str(raised.exception))

    def test_terminal_capture_starts_at_handoff_and_excludes_setup_output(self):
        make_repo(self.testbed)
        bridge = self.configured_bridge()
        bridge._accept_terminal_chunk(b"researcher auth secret\r\n", timestamp=10)
        self.assertFalse((server.DATA_DIR / server.TERMINAL_OUTPUT_NAME).exists())

        with mock.patch.object(bridge, "write") as write:
            result = bridge.control("begin_participant_session", {})
        write.assert_called_once_with("/clear\r")
        self.assertEqual(result["event"]["event"], "ui_participant_handoff")
        self.assertEqual(bridge.stage, "participant")
        self.assertTrue(bridge.terminal_capture_active)

        bridge._accept_terminal_chunk(b"participant-visible output\r\n", timestamp=20)
        capture_path = server.DATA_DIR / server.TERMINAL_OUTPUT_NAME
        records = server.json_lines(capture_path.read_text())
        self.assertEqual(len(records), 1)
        self.assertEqual(
            base64.b64decode(records[0]["data_b64"]),
            b"participant-visible output\r\n",
        )
        self.assertNotIn("auth secret", capture_path.read_text())
        self.assertEqual(stat.S_IMODE(capture_path.stat().st_mode), 0o600)
        # The record is written through an unbuffered OS descriptor and is
        # therefore recoverable even before normal finalization.
        self.assertGreater(capture_path.stat().st_size, 0)
        bridge.finalize_terminal_capture()

        events = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        self.assertEqual(
            [event["event"] for event in events[:2]],
            ["ui_participant_handoff", "ui_terminal_capture_start"],
        )

    def test_terminal_capture_preserves_exact_pty_bytes_and_metadata(self):
        bridge = self.configured_bridge()
        chunks = [
            b"\x00\xff\x1b[31mred\x1b[0m\r\n",
            "λ participant text".encode("utf-8"),
        ]
        bridge.begin_terminal_capture()
        for offset, chunk in enumerate(chunks):
            bridge._accept_terminal_chunk(chunk, timestamp=100 + offset)

        records = server.json_lines(
            (server.DATA_DIR / server.TERMINAL_OUTPUT_NAME).read_text()
        )
        self.assertEqual([record["seq"] for record in records], [1, 2])
        self.assertEqual([record["t"] for record in records], [100, 101])
        self.assertEqual(
            [base64.b64decode(record["data_b64"]) for record in records],
            chunks,
        )

        metadata = bridge.finalize_terminal_capture()
        self.assertIsNotNone(metadata)
        assert metadata is not None
        exact_stream = b"".join(chunks)
        self.assertEqual(metadata["chunks"], 2)
        self.assertEqual(metadata["bytes"], len(exact_stream))
        self.assertEqual(metadata["sha256"], hashlib.sha256(exact_stream).hexdigest())
        self.assertEqual(metadata["firstSeq"], 1)
        self.assertEqual(metadata["lastSeq"], 2)
        stored_metadata = json.loads(
            (server.DATA_DIR / server.TERMINAL_METADATA_NAME).read_text()
        )
        self.assertEqual(stored_metadata, metadata)
        self.assertEqual(
            stat.S_IMODE(
                (server.DATA_DIR / server.TERMINAL_METADATA_NAME).stat().st_mode
            ),
            0o600,
        )
        events = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        finalized = events[-1]
        self.assertEqual(finalized["event"], "ui_terminal_capture_finalized")
        self.assertEqual(finalized["bytes"], len(exact_stream))
        self.assertEqual(finalized["chunks"], 2)
        self.assertEqual(finalized["sha256"], metadata["sha256"])

    def test_terminal_capture_is_independent_of_6000_chunk_replay_window(self):
        bridge = self.configured_bridge()
        bridge.begin_terminal_capture()
        expected_chunks = 6005
        for index in range(expected_chunks):
            bridge._accept_terminal_chunk(
                bytes([index % 251]),
                timestamp=1000 + index,
            )
        self.assertEqual(len(bridge.chunks), 6000)
        self.assertEqual(bridge.chunks[0][0], 6)

        records = server.json_lines(
            (server.DATA_DIR / server.TERMINAL_OUTPUT_NAME).read_text()
        )
        self.assertEqual(len(records), expected_chunks)
        self.assertEqual(records[0]["seq"], 1)
        self.assertEqual(records[-1]["seq"], expected_chunks)
        metadata = bridge.finalize_terminal_capture()
        self.assertIsNotNone(metadata)
        assert metadata is not None
        self.assertEqual(metadata["chunks"], expected_chunks)
        self.assertEqual(metadata["bytes"], expected_chunks)

    def test_terminal_capture_finalization_is_idempotent(self):
        bridge = self.configured_bridge()
        bridge.begin_terminal_capture()
        bridge._accept_terminal_chunk(b"captured once", timestamp=500)
        first = bridge.finalize_terminal_capture()
        capture_path = server.DATA_DIR / server.TERMINAL_OUTPUT_NAME
        metadata_path = server.DATA_DIR / server.TERMINAL_METADATA_NAME
        first_capture = capture_path.read_bytes()
        first_metadata = metadata_path.read_bytes()
        first_events = server.json_lines(
            (server.DATA_DIR / "T1-A-test.jsonl").read_text()
        )

        second = bridge.finalize_terminal_capture()
        bridge._accept_terminal_chunk(b"UI replay only", timestamp=501)
        third = bridge.finalize_terminal_capture()
        second_events = server.json_lines(
            (server.DATA_DIR / "T1-A-test.jsonl").read_text()
        )
        self.assertEqual(first, second)
        self.assertEqual(second, third)
        self.assertEqual(capture_path.read_bytes(), first_capture)
        self.assertEqual(metadata_path.read_bytes(), first_metadata)
        self.assertEqual(len(second_events), len(first_events))
        self.assertEqual(
            sum(
                event["event"] == "ui_terminal_capture_finalized"
                for event in second_events
            ),
            1,
        )

    def test_c1_control_records_and_injects_only_the_protocol_token(self):
        bridge = self.configured_bridge()
        self.write_hook_events({"t": 100, "event": "plan_produced", "plan_id": 3, "version": 2})
        with mock.patch.object(bridge, "submit_text") as submit:
            result = bridge.control("c1_confirm", {"view": "plain"})
        submit.assert_called_once_with("confirm")
        self.assertTrue(result["gate"]["locked"])  # hook confirmation closes it, not the click alone
        stored = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        self.assertEqual(stored[-1]["event"], "ui_plan_confirm")
        self.assertEqual(stored[-1]["view"], "plain")

    def test_revise_opens_the_terminal_for_the_change_and_recovers_an_unanswered_revision(self):
        bridge = self.configured_bridge()
        state_dir = self.testbed / ".claude" / "flowscope" / "state"
        self.write_hook_events({"t": 100, "event": "plan_produced", "plan_id": 4, "version": 1})
        self.assertTrue(bridge.gate_state()["inputLocked"])
        with mock.patch.object(bridge, "write") as typed, mock.patch.object(bridge, "submit_text") as submit:
            with self.assertRaises(server.ApiError):
                bridge.participant_write("x")          # the plan decision holds the terminal
            revised = bridge.control("c1_revise", {"view": "engineering"})
            gate = revised["gate"]
            self.assertEqual(gate["active"]["state"], "revision_detail")
            self.assertTrue(gate["locked"])
            self.assertFalse(gate["inputLocked"])      # the change is typed in Claude's input
            self.assertEqual(json.loads((state_dir / "c1_revise.json").read_text())["planId"], 4)
            bridge.participant_write("explain the task plainly\r")
            typed.assert_called_once()
            with self.assertRaises(server.ApiError):
                bridge.control("c1_confirm", {})          # finish (or cancel) the revision first
            submit.assert_not_called()                    # nothing was sent on Claude's behalf
            # The participant pressed Enter: Claude is working on it.
            revise_t = [e for e in bridge.ui_events() if e["event"] == "ui_plan_revise"][-1]["t"]
            events = [{"t": 100, "event": "plan_produced", "plan_id": 4, "version": 1},
                      {"t": revise_t + 1, "event": "user_prompt", "prompt_n": 5}]
            self.write_hook_events(*events)
            self.assertEqual(bridge.gate_state()["active"]["state"], "awaiting_plan")
            self.assertTrue(bridge.gate_state()["inputLocked"])
            # The turn ended without a plan: recovery, not a frozen panel.
            self.write_hook_events(*events, {"t": revise_t + 2, "event": "turn_end", "prompt_n": 5})
            self.assertEqual(bridge.gate_state()["active"]["state"], "revision_unanswered")
            bridge.control("c1_rerequest", {})
            submit.assert_called_once_with(server.PLAN_REREQUEST_TEXT)
            bridge.control("c1_confirm", {})              # approving the current version is also possible
            self.assertEqual(submit.call_args.args[0], "confirm")

    def test_a_revise_click_can_be_withdrawn_before_typing(self):
        bridge = self.configured_bridge()
        self.write_hook_events({"t": 100, "event": "plan_produced", "plan_id": 2, "version": 1})
        bridge.control("c1_revise", {})
        result = bridge.control("c1_revise_cancel", {})
        self.assertEqual(result["gate"]["active"]["state"], "decision")
        self.assertFalse((self.testbed / ".claude" / "flowscope" / "state" / "c1_revise.json").exists())
        with self.assertRaises(server.ApiError):
            bridge.control("c1_rerequest", {})            # only after an unanswered revision

    def test_the_researcher_can_release_a_decision_or_end_the_part(self):
        bridge = self.configured_bridge()
        bridge.stage = "participant"
        bridge.record("ui_part_start", {"phase": "A"})
        state_dir = self.testbed / ".claude" / "flowscope" / "state"
        self.write_hook_events({"t": 100, "event": "plan_produced", "plan_id": 7, "version": 1})
        with self.assertRaises(server.ApiError):
            bridge.researcher_action("release", "  ")    # a reason is required
        released = bridge.researcher_action("release", "Panel frozen after a revision")
        self.assertFalse(released["gate"]["locked"])
        self.assertEqual(json.loads((state_dir / "plan_release.json").read_text())["planId"], 7)
        self.assertEqual(released["event"]["gateKind"], "c1")
        # A held command is cancelled when the researcher ends the Part.
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "c4_pending.json").write_text(json.dumps({"id": "c4-9", "cmd": "rm -rf x", "t": server.now_ms()}))
        self.write_hook_events({"t": 100, "event": "plan_produced", "plan_id": 7, "version": 1},
                               {"t": server.now_ms() + 50, "event": "probe_asked", "dim": "C2", "channel": "ui"})
        ended = bridge.researcher_action("end", "Panel frozen; questionnaire collected")
        self.assertTrue(bridge.part_complete)
        self.assertEqual((ended["event"]["activeGate"], ended["event"]["openProbe"]), ("c4", "C2"))
        self.assertEqual(json.loads((state_dir / "c4_decision_c4-9.json").read_text())["decision"], "cancel")
        risk = [e for e in bridge.ui_events() if e["event"] == "ui_risk_cancel"][-1]
        self.assertEqual(risk["actor"], "researcher")
        bridge.validate_questionnaire_submission()       # despite the open probe and gate
        with self.assertRaises(server.ApiError):
            bridge.researcher_action("end", "again")

    def test_the_researcher_endpoint_needs_the_pin(self):
        bridge = self.configured_bridge()
        bridge.stage = "participant"
        handler = object.__new__(server.FlowScopeHandler)
        handler.path = "/api/researcher/action"
        handler._payload = mock.Mock(return_value={"pin": "wrong", "action": "end", "reason": "x"})
        handler._json = mock.Mock()
        with mock.patch.object(server, "BRIDGE", bridge), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FLOWSCOPE_RESEARCHER_PIN", None)
            handler.do_POST()
        handler._json.assert_called_once_with({"error": "Incorrect researcher PIN."}, server.HTTPStatus.FORBIDDEN)
        self.assertFalse(bridge.part_complete)

    def test_rollback_waits_for_the_turn_and_is_announced_to_claude(self):
        make_repo(self.testbed)
        bridge = self.configured_bridge()
        self.write_hook_events({"t": server.now_ms(), "event": "user_prompt", "prompt_n": 3})
        with self.assertRaises(server.ApiError):
            bridge.rollback(server.STUDY_BASELINE_REF)
        self.write_hook_events({"t": 1, "event": "user_prompt", "prompt_n": 3}, {"t": 2, "event": "turn_end"})
        bridge.rollback(server.STUDY_BASELINE_REF, clean=True)
        notice = json.loads((self.testbed / ".claude" / "flowscope" / "state" / "rollback_notice.json").read_text())
        self.assertEqual((notice["checkpoint"], notice["clean"]), (server.STUDY_BASELINE_REF, True))
        result = [e for e in bridge.ui_events() if e["event"] == "ui_rollback_result"][-1]
        self.assertIn("activeGate", result)

    def test_revision_request_supersedes_same_turn_working_model(self):
        bridge = self.configured_bridge()
        self.write_hook_events(
            {"t": 100, "event": "c3_summary", "prompt_n": 4, "model_present": True},
            {"t": 101, "event": "c2_fire", "prompt_n": 4, "lines": 30},
        )
        bridge.record("ui_diff_open", {"files": 2})
        with mock.patch.object(bridge, "submit_text") as submit:
            result = bridge.control("review_revise", {"note": "Cover the error path."})
        submit.assert_called_once_with("Please revise the change: Cover the error path.")
        self.assertFalse(result["gate"]["locked"])
        stored = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        self.assertEqual(
            [event["event"] for event in stored],
            ["ui_diff_open", "ui_diff_revise", "ui_summary_superseded"],
        )

    def test_c4_decision_validation(self):
        bridge = self.configured_bridge()
        with self.assertRaises(server.ApiError):
            bridge.decide("bad id; rm -rf /", "approve")
        with self.assertRaises(server.ApiError):
            bridge.decide("c4-123", "maybe")
        # A well-formed decision without a pending command is a conflict, not a write.
        with self.assertRaises(server.ApiError):
            bridge.decide("c4-123", "approve")

    def test_c4_decision_writes_local_state_file(self):
        bridge = self.configured_bridge()
        state_dir = self.testbed / ".claude" / "flowscope" / "state"
        state_dir.mkdir(parents=True)
        pending = {"id": "c4-123", "cmd": "rm -rf scratch", "t": 1}
        (state_dir / "c4_pending.json").write_text(json.dumps(pending))
        # The panel counts down to the hook's own limit (5 minutes).
        self.assertEqual(bridge.pending_decision(), {**pending, "expiresAt": 1 + 300_000})
        result = bridge.decide("c4-123", "approve")
        self.assertEqual(result["decision"], "approve")
        decision = json.loads((state_dir / "c4_decision_c4-123.json").read_text())
        self.assertEqual(decision["id"], "c4-123")
        self.assertEqual(decision["decision"], "approve")
        stored = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        self.assertEqual(stored[-1]["event"], "ui_risk_approve")
        self.assertEqual((stored[-1]["kind"], stored[-1]["actor"]), ("command", "participant"))

    def test_stale_pending_decision_is_ignored(self):
        bridge = self.configured_bridge()
        bridge.context["startedAt"] = server.now_ms()
        state_dir = self.testbed / ".claude" / "flowscope" / "state"
        state_dir.mkdir(parents=True)
        (state_dir / "c4_pending.json").write_text(
            json.dumps({"id": "c4-1", "cmd": "rm -rf x", "t": 5})
        )
        self.assertIsNone(bridge.pending_decision())

    def test_repo_file_path_validation(self):
        make_repo(self.testbed)
        bridge = self.configured_bridge()
        for bad in ("/etc/passwd", "../secrets", ".claude/settings.json", "a/../../x", ""):
            with self.assertRaises(server.ApiError):
                bridge.read_file(bad)
        read = bridge.read_file("app.py")
        self.assertIn("baseline", read["content"])
        self.assertFalse(read["truncated"])

    def test_repo_path_allows_normal_dotfiles(self):
        self.assertEqual(server.safe_repo_path(".gitignore"), ".gitignore")
        self.assertEqual(
            server.safe_repo_path(".github/workflows/tests.yml"),
            ".github/workflows/tests.yml",
        )
        for bad in ("a//b", "a/./b", "folder\\file.py", ".claude/settings.json"):
            with self.assertRaises(server.ApiError):
                server.safe_repo_path(bad)

    def test_retired_manual_test_endpoint_cannot_execute_commands(self):
        bridge = self.configured_bridge()
        handler = object.__new__(server.FlowScopeHandler)
        handler.path = "/api/tests/run"
        handler._payload = mock.Mock(return_value={"command": "pytest -q"})
        handler._error = mock.Mock()
        with mock.patch.object(server, "BRIDGE", bridge), mock.patch.object(bridge, "run_repo") as run:
            handler.do_POST()
        run.assert_not_called()
        self.assertIsInstance(handler._error.call_args.args[0], server.ApiError)
        self.assertIn("Unknown API endpoint", str(handler._error.call_args.args[0]))
        self.assertIn("ui_test_run", server.CONTROLLED_EVENTS)
        self.assertIn("ui_test_result", server.CONTROLLED_EVENTS)

    def test_diff_reports_changes_and_excludes_the_instrument(self):
        make_repo(self.testbed)
        (self.testbed / "app.py").write_text("print('changed')\n")
        claude_dir = self.testbed / ".claude"
        claude_dir.mkdir()
        (claude_dir / "settings.json").write_text("{}")
        bridge = self.configured_bridge()
        diff = bridge.diff()["diff"]
        self.assertIn("app.py", diff)
        self.assertIn("changed", diff)
        self.assertNotIn(".claude", diff)

    def test_finalize_writes_patch_and_status_into_data_dir(self):
        make_repo(self.testbed)
        (self.testbed / "app.py").write_text("print('participant work')\n")
        bridge = self.configured_bridge()
        bridge.finalize_artifacts()
        patch = (server.DATA_DIR / "participant.patch").read_text()
        self.assertIn("participant work", patch)
        self.assertTrue((server.DATA_DIR / "git-status.txt").exists())
        events = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        self.assertEqual(events[-1]["event"], "ui_final_artifacts")
        # Idempotent: a second call must not rewrite or re-record.
        bridge.finalize_artifacts()
        events_after = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        self.assertEqual(len(events), len(events_after))

    def test_shutdown_boundary_is_recorded_once_after_terminal_already_exited(self):
        make_repo(self.testbed)
        bridge = self.configured_bridge()
        process = mock.Mock()
        process.poll.return_value = 0
        bridge.process = process
        bridge.shutdown()
        bridge.shutdown()
        events = server.json_lines((server.DATA_DIR / "T1-A-test.jsonl").read_text())
        self.assertEqual(
            [event["event"] for event in events].count("ui_bridge_shutdown"),
            1,
        )

    def test_env_config_reads_session_from_environment(self):
        env = {
            "FLOWSCOPE_PID": "P001",
            "FLOWSCOPE_PHASE": "B",
            "FLOWSCOPE_INSTANCE": "deepset-ai__haystack-9688",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            config = server.env_config()
        self.assertEqual(config["pid"], "P001")
        self.assertEqual(config["phase"], "B")


if __name__ == "__main__":
    unittest.main()
