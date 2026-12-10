"""The instrument hook, driven exactly as Claude Code drives it (JSON on stdin)."""

from __future__ import annotations

import json
import contextlib
import importlib.util
import io
import shlex
from unittest import mock
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

INSTRUMENT = Path(__file__).resolve().parents[1]
SESSION = "synthetic"
PLAN = ("[PLAN]\n[PLAIN-LANGUAGE]\nPurpose: fix it\n[ENGINEERING-DETAILS]\nGoal: fix\n"
        "Steps:\n1. edit\nAcceptance: tests pass\n")
SUMMARY = "Done.\n[CHANGE-SUMMARY]\nWhat changed: app.py\n[WORKING-MODEL]\nRepository: demo\n"


class HookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="flowscope-hook-"))
        self.addCleanup(shutil.rmtree, self.work)
        shutil.copytree(INSTRUMENT, self.work / ".claude", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        (self.work / "app.py").write_text("print('baseline')\n")
        for command in (["git", "init", "-q"], ["git", "config", "user.email", "t@example.invalid"],
                        ["git", "config", "user.name", "T"], ["git", "add", "-A"], ["git", "commit", "-qm", "base"]):
            subprocess.run(command, cwd=self.work, check=True, capture_output=True)
        # A home of its own: the check wrapper runs `bash -lc`, and a researcher's
        # login profile (e.g. conda init, ~0.9 s) would eat the 1 s test budgets.
        home = Path(tempfile.mkdtemp(prefix="flowscope-home-"))
        self.addCleanup(shutil.rmtree, home)
        self.env = dict(os.environ, HOME=str(home), CLAUDE_PROJECT_DIR=str(self.work), FLOWSCOPE_PID="T01",
                        FLOWSCOPE_PHASE="A", FLOWSCOPE_C4_TIMEOUT_S="2")
        self.fire("SessionStart", source="startup")

    def fire(self, event: str, **fields) -> subprocess.CompletedProcess[str]:
        payload = {"session_id": SESSION, "transcript_path": "", "hook_event_name": event, **fields}
        return subprocess.run([sys.executable, str(self.work / ".claude" / "hooks" / "flowscope.py")],
                              input=json.dumps(payload), capture_output=True, text=True, env=self.env, timeout=30)

    def events(self) -> list[dict]:
        path = self.work / ".claude" / "flowscope" / "logs" / f"{SESSION}.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def named(self, name: str, **fields) -> list[dict]:
        return [e for e in self.events() if e["event"] == name and all(e.get(k) == v for k, v in fields.items())]

    def state(self) -> dict:
        return json.loads((self.work / ".claude" / "flowscope" / "state" / "session.json").read_text())

    def edit(self, lines: int) -> None:
        (self.work / "app.py").write_text("x = 1\n" * lines)
        self.fire("PostToolUse", tool_name="Write", tool_input={"file_path": "app.py", "content": "x = 1\n" * lines})

    def state_path(self, name: str) -> Path:
        return self.work / ".claude" / "flowscope" / "state" / name

    def age_probes(self, minutes: float) -> None:
        """Move every probe asked so far `minutes` into the past (hook and bridge share the ledger)."""
        path = self.state_path("probe-ledger.json")
        ledger = json.loads(path.read_text()) if path.exists() else {"asked": []}
        for entry in ledger["asked"]:
            entry["t"] -= int(minutes * 60_000)
        path.write_text(json.dumps(ledger))

    def stage(self, check: str = "look") -> None:
        """One participant check, ending with a complete stage result."""
        self.fire("UserPromptSubmit", prompt=f"[FLOWSCOPE-CHECK] {check}")
        self.fire("Stop", last_assistant_message=SUMMARY)


class SessionTests(HookTest):
    def test_session_start_opens_the_phase_from_the_environment(self) -> None:
        self.assertEqual(self.events()[0]["pid"], "T01")
        self.assertTrue(self.named("phase_mark", phase="A", boundary="start", source="env"))

    def test_session_end_drops_queued_probes_and_closes_the_phase(self) -> None:
        self.fire("UserPromptSubmit", prompt="fix it")
        self.fire("Stop", last_assistant_message=PLAN)
        self.fire("UserPromptSubmit", prompt="confirm")  # C1 probe asked
        self.fire("PreToolUse", tool_name="Bash", tool_input={"command": "ls"})
        self.edit(25)
        self.fire("SessionEnd", reason="other")  # C2 never queued (no Stop) – nothing pending
        self.assertTrue(self.named("phase_end", phase="A"))
        self.assertTrue(self.named("session_end"))

    def test_web_lookups_and_the_transcript_path_are_recorded(self) -> None:
        self.fire("SessionStart", source="clear", transcript_path="/home/dev/.claude/projects/-testbed/s.jsonl")
        self.assertEqual(self.named("session_start")[-1]["transcript_path"], "/home/dev/.claude/projects/-testbed/s.jsonl")
        self.fire("PostToolUse", tool_name="WebSearch", tool_input={"query": "haystack MetadataRouter ByteStream"})
        self.fire("PostToolUse", tool_name="WebFetch", tool_input={"url": "https://example.org/pr", "prompt": "x"})
        self.assertEqual([(e["tool"], e["target"]) for e in self.named("web_tool")],
                         [("WebSearch", "haystack MetadataRouter ByteStream"), ("WebFetch", "https://example.org/pr")])

    def test_permission_mode_switches_are_logged(self) -> None:
        self.fire("UserPromptSubmit", prompt="a", permission_mode="manual")
        self.fire("UserPromptSubmit", prompt="b", permission_mode="manual")
        self.fire("UserPromptSubmit", prompt="c", permission_mode="acceptEdits")
        self.assertEqual([(e["previous"], e["mode"]) for e in self.named("mode_change")],
                         [("manual", "acceptEdits")])
        self.assertEqual([e["mode"] for e in self.named("mode_observed")], ["manual"])  # the mode at the start

    def test_setup_stage_records_nothing(self) -> None:
        stage = self.work / ".claude" / "flowscope" / "state" / "stage"
        stage.write_text("setup")
        before = len(self.events())
        out = self.fire("PreToolUse", tool_name="Bash", tool_input={"command": "rm -rf build"})
        self.fire("UserPromptSubmit", prompt="hello")
        self.assertEqual((len(self.events()), out.stdout), (before, ""))
        stage.unlink()
        self.fire("UserPromptSubmit", prompt="hello")
        self.assertTrue(self.named("user_prompt"))

    def test_malformed_input_fails_open(self) -> None:
        result = subprocess.run([sys.executable, str(self.work / ".claude" / "hooks" / "flowscope.py")],
                                input="not json", capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0)

    def test_settings_register_every_hook_and_manual_permissions(self) -> None:
        settings = json.loads((INSTRUMENT / "settings.json").read_text())
        self.assertEqual(set(settings["hooks"]), {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                                                   "PostToolUseFailure", "Stop", "SessionEnd"})
        self.assertEqual(settings["permissions"]["defaultMode"], "manual")
        self.assertGreater(settings["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"], 300)  # above the C4 limit

    def test_output_style_carries_the_block_contracts(self) -> None:
        style = (INSTRUMENT / "output-styles" / "flowscope.md").read_text()
        for marker in ("[PLAIN-LANGUAGE]", "[ENGINEERING-DETAILS]", "Acceptance:", "[CHANGE-SUMMARY]",
                       "[WORKING-MODEL]", "git ls-tree -r <tag>"):
            self.assertIn(marker, style)


class C1Tests(HookTest):
    def test_plan_confirm_with_revision(self) -> None:
        self.fire("UserPromptSubmit", prompt="fix the bug")
        self.fire("Stop", last_assistant_message=PLAN)
        plan = self.named("plan_produced")[0]
        self.assertTrue(plan["acceptance_present"])
        self.assertIn("Purpose: fix it", plan["plan_plain_text"])
        self.assertNotIn("[ENGINEERING-DETAILS]", plan["plan_plain_text"])
        self.fire("UserPromptSubmit", prompt="revise")
        self.fire("UserPromptSubmit", prompt="use a dataclass")       # the detail, not a 2nd revision
        self.fire("Stop", last_assistant_message=PLAN)
        self.assertEqual(self.named("plan_produced")[-1]["version"], 2)
        self.fire("UserPromptSubmit", prompt="Confirm.")
        self.assertEqual(len(self.named("c1_revision")), 1)
        self.assertTrue(self.named("c1_revision_detail"))
        self.assertTrue(self.named("c1_confirm", revisions=1, versions=2))
        self.assertTrue(self.named("probe_asked", dim="C1", trigger="plan_confirm", channel="ui"))

    def test_panel_revise_makes_the_next_terminal_message_the_revision(self) -> None:
        self.fire("Stop", last_assistant_message=PLAN)
        self.state_path("c1_revise.json").write_text(json.dumps({"planId": 1, "version": 1}))
        self.fire("UserPromptSubmit", prompt="explain in plain words what the task is")
        self.assertEqual([e["via"] for e in self.named("c1_revision")], ["panel"])
        self.assertTrue(self.named("c1_revision_detail", n=1))
        self.assertFalse(self.state_path("c1_revise.json").exists())
        # Answered without a new plan: sent back once, then left to the panel.
        out = json.loads(self.fire("Stop", last_assistant_message="The task is about routing.").stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("[PLAN]", out["reason"])
        self.assertEqual(self.fire("Stop", stop_hook_active=True, last_assistant_message="Still prose.").stdout, "")
        self.assertEqual([e["sent_back"] for e in self.named("c1_revision_unanswered")], [True, False])
        self.assertTrue(self.named("turn_end"))
        # The panel asks again; the revised plan then arrives as version 2.
        self.fire("UserPromptSubmit", prompt="Please present the revised [PLAN] now, reflecting what I asked for.")
        self.assertTrue(self.named("c1_plan_rerequest", plan_id=1))
        self.assertEqual(len(self.named("c1_revision")), 1)  # asking again is not another revision
        self.fire("Stop", last_assistant_message=PLAN)
        self.assertEqual(self.named("plan_produced")[-1]["version"], 2)
        self.fire("UserPromptSubmit", prompt="confirm")
        self.assertTrue(self.named("c1_confirm", revisions=1, versions=2))
        self.assertFalse(self.state()["awaiting_revised_plan"])

    def test_a_revised_plan_after_being_sent_back_is_recorded(self) -> None:
        self.fire("Stop", last_assistant_message=PLAN)
        self.state_path("c1_revise.json").write_text(json.dumps({"planId": 1, "version": 1}))
        self.fire("UserPromptSubmit", prompt="smaller step please")
        self.fire("Stop", last_assistant_message="Sure.")
        self.fire("Stop", stop_hook_active=True, last_assistant_message=PLAN)
        self.assertEqual(self.named("plan_produced")[-1]["version"], 2)
        self.assertEqual([e["sent_back"] for e in self.named("c1_revision_unanswered")], [True])

    def test_the_researcher_can_release_a_plan_decision(self) -> None:
        self.fire("Stop", last_assistant_message=PLAN)
        self.state_path("plan_release.json").write_text(json.dumps({"planId": 1}))
        self.fire("UserPromptSubmit", prompt="hello again")
        self.assertTrue(self.named("c1_plan_abandoned", via="researcher", plan_id=1))
        self.assertFalse(self.named("c1_revision"))
        self.assertFalse(self.state()["plan_pending"])

    def test_a_panel_rollback_is_announced_to_claude_once(self) -> None:
        self.state_path("rollback_notice.json").write_text(json.dumps({"checkpoint": "flowscope-cp-2", "clean": True}))
        context = json.loads(self.fire("UserPromptSubmit", prompt="go on").stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("restored the repository to flowscope-cp-2", context)
        self.assertTrue(self.named("rollback_notice_delivered", checkpoint="flowscope-cp-2"))
        again = json.loads(self.fire("UserPromptSubmit", prompt="and on").stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("restored", again)

    def test_a_confirmation_can_carry_an_added_condition(self) -> None:
        self.fire("Stop", last_assistant_message=PLAN)
        self.fire("UserPromptSubmit", prompt="confirm — keep the public API unchanged")
        self.assertEqual([e["condition"] for e in self.named("c1_confirm")], [True])
        self.assertTrue(self.state()["step_authorized"])
        self.fire("Stop", last_assistant_message=SUMMARY)
        self.fire("UserPromptSubmit", prompt="next")
        self.fire("Stop", last_assistant_message=PLAN)
        self.fire("UserPromptSubmit", prompt="confirm")
        self.assertEqual([e["condition"] for e in self.named("c1_confirm")], [True, False])

    def test_only_the_exact_tokens_decide(self) -> None:
        self.fire("Stop", last_assistant_message=PLAN)
        for text in ("please proceed", "yes go ahead", "looks good to me"):
            self.fire("UserPromptSubmit", prompt=text)
        self.assertFalse(self.named("c1_confirm"))
        self.assertEqual([e["via"] for e in self.named("c1_revision")], ["freetext"] * 3)

    def test_execution_without_confirmation_is_an_implicit_confirm(self) -> None:
        self.fire("Stop", last_assistant_message=PLAN)
        self.edit(3)
        self.assertTrue(self.named("c1_implicit_confirm", via="Write"))

    def test_reminder_is_injected_and_probes_never_reach_the_conversation(self) -> None:
        self.fire("Stop", last_assistant_message=PLAN)
        out = json.loads(self.fire("UserPromptSubmit", prompt="confirm").stdout)
        context = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Confirm or Revise", context)
        self.assertNotIn("PROBE", context)
        self.assertNotIn("How demanding", context)


class C2C3Tests(HookTest):
    def test_large_change_opens_review_summary_and_checkpoint(self) -> None:
        self.fire("UserPromptSubmit", prompt="go")
        self.edit(25)
        out = self.fire("Stop", last_assistant_message=SUMMARY)
        self.assertEqual(out.stdout, "")   # nothing injected or blocked at Stop
        self.assertTrue(self.named("c2_fire", lines=25))
        self.assertTrue(self.named("c3_summary", present=True, model_present=True))
        self.assertTrue(self.named("probe_asked", dim="C2", trigger="stage_result"))
        self.assertTrue(self.named("checkpoint", n=1))
        tags = subprocess.run(["git", "tag"], cwd=self.work, capture_output=True, text=True).stdout
        self.assertIn("flowscope-cp-1", tags)

    def test_small_change_opens_combined_review(self) -> None:
        self.edit(3)
        sent_back = json.loads(self.fire("Stop", last_assistant_message="done").stdout)
        self.assertEqual(sent_back["decision"], "block")
        self.assertIn("[CHANGE-SUMMARY]", sent_back["reason"])
        self.assertTrue(self.named("c3_summary_missing", sent_back=True))
        self.assertFalse(self.named("c2_fire"))
        # Sent back once only: a second Stop without the blocks still opens the review.
        self.assertEqual(self.fire("Stop", stop_hook_active=True, last_assistant_message="still done").stdout, "")
        self.assertTrue(self.named("c2_fire", stage_result=True, lines=3))
        self.assertTrue(self.named("c3_summary", present=False))
        self.assertTrue(self.named("checkpoint", n=1))

    def test_installing_software_is_logged_as_an_environment_change(self) -> None:
        self.fire("PostToolUse", tool_name="Bash", tool_input={"command": "pip install -q ruff mypy"})
        self.fire("PostToolUse", tool_name="Bash", tool_input={"command": "python -m pytest -q"})
        self.assertEqual([e["cmd"] for e in self.named("env_mutation")], ["pip install -q ruff mypy"])

    def test_bash_mutation_and_rollback_count_as_changes(self) -> None:
        (self.work / "new.txt").write_text("x")
        self.fire("PostToolUse", tool_name="Bash", tool_input={"command": "echo x > new.txt"})
        self.assertTrue(self.named("bash_mutation_detected"))
        self.fire("Stop", last_assistant_message=SUMMARY)
        subprocess.run(["git", "reset", "-q", "--hard", "HEAD~1"], cwd=self.work, check=True)
        self.fire("PostToolUse", tool_name="Bash", tool_input={"command": "git reset --hard flowscope-cp-0"})
        self.fire("Stop", last_assistant_message=SUMMARY)
        self.assertTrue(self.named("c4_rollback_cmd"))
        self.assertEqual(self.named("turn_end")[-1]["changed"], True)

    def test_test_command_detection(self) -> None:
        for cmd, expected in (("pytest -q", True), ("cd x && PYTHONPATH=. python -m pytest", True),
                              ('grep -E "pytest|test" pyproject.toml', False)):
            self.fire("PostToolUse", tool_name="Bash", tool_input={"command": cmd})
            self.assertEqual(self.named("bash", cmd=cmd)[0]["test"], expected, cmd)

    def test_failed_write_changes_nothing(self) -> None:
        self.fire("PostToolUseFailure", tool_name="Write", tool_input={"file_path": "a.py", "content": "x\n" * 50})
        self.assertTrue(self.named("tool_failed", tool="Write"))
        self.assertEqual((self.state()["turn_lines"], self.state()["turn_mutated"]), (0, False))


class StepTests(HookTest):
    def decision(self, tool):
        out = self.fire("PreToolUse", tool_name=tool, tool_input={"command": "pytest -q"})
        return json.loads(out.stdout)["hookSpecificOutput"].get("permissionDecision") if out.stdout else None

    def test_one_turn_authority_expires_and_read_only_inspection_remains_available(self):
        self.fire("UserPromptSubmit", prompt="fix everything")
        self.assertIsNone(self.decision("Read"))
        self.assertEqual(self.decision("Bash"), "deny")
        self.assertEqual(self.decision("Edit"), "deny")
        self.fire("Stop", last_assistant_message=PLAN)
        self.fire("UserPromptSubmit", prompt="confirm")
        self.assertIsNone(self.decision("Edit"))
        self.assertIsNone(self.decision("Bash"))
        self.assertEqual(self.decision("Agent"), "deny")
        self.fire("Stop", last_assistant_message=SUMMARY + PLAN)
        self.assertFalse(self.state()["step_authorized"])
        self.assertEqual(self.decision("Edit"), "deny")
        self.assertEqual(len(self.named("plan_produced")), 1)
        self.assertTrue(self.named("c2_fire", stage_result=True, changed=False))
        self.fire("Stop", stop_hook_active=True, last_assistant_message=SUMMARY)
        self.assertEqual(len(self.named("c2_fire")), 1)

    def test_participant_check_is_scoped_and_recorded_even_without_changes(self):
        self.fire("UserPromptSubmit", prompt="[FLOWSCOPE-CHECK] Check an empty input")
        self.assertEqual(self.decision("Bash"), "allow")
        self.assertEqual(self.decision("Write"), "deny")
        self.fire("Stop", last_assistant_message=SUMMARY + "[CHECK-OPTIONS]\n- Check a missing value\n")
        self.assertTrue(self.named("step_authorized", source="participant_check"))
        self.assertTrue(self.named("c2_fire", changed=False, step_kind="verify"))
        summary = self.named("c3_summary")[-1]
        self.assertEqual(summary["check_options"], ["Check a missing value"])
        self.assertNotIn("CHECK-OPTIONS", summary["model_text"])
        self.assertEqual(self.decision("Bash"), "deny")

    def test_unplanned_confirm_and_ordinary_followup_do_not_authorise_execution(self):
        self.fire("UserPromptSubmit", prompt="confirm")
        self.assertEqual(self.decision("Edit"), "deny")
        self.fire("UserPromptSubmit", prompt="[FLOWSCOPE-CHECK] Run tests")
        self.fire("UserPromptSubmit", prompt="also repair it")
        self.assertEqual(self.decision("Edit"), "deny")


class QuickCheckTests(HookTest):
    def quick(self, command, prompt=1, budget=1):
        spec = importlib.util.spec_from_file_location("quick_hook", self.work / ".claude/hooks/flowscope.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        previous = os.getcwd()
        os.chdir(self.work)  # the wrapper runs where the Bash tool is
        try:
            with mock.patch.dict(os.environ, self.env), contextlib.redirect_stdout(io.StringIO()):
                return module.run_quick_check(SESSION, prompt, command, budget)
        finally:
            os.chdir(previous)

    def test_wrapper_preserves_command_and_records_actual_output(self):
        self.fire("UserPromptSubmit", prompt="[FLOWSCOPE-CHECK] Check a value")
        command = "printf 'observed value\n'"
        payload = json.loads(self.fire("PreToolUse", tool_name="Bash",
            tool_input={"command": command, "run_in_background": True}).stdout)["hookSpecificOutput"]
        self.assertEqual(payload["permissionDecision"], "allow")  # the panel request is the authorisation
        updated = payload["updatedInput"]
        self.assertFalse(updated["run_in_background"])
        self.assertEqual(updated["timeout"], 65000)
        result = subprocess.run(shlex.split(updated["command"]), env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        evidence = self.named("quick_check_result")[-1]
        self.assertEqual((evidence["command"], evidence["output"], evidence["status"]),
                         (command, "observed value\n", "completed"))
        self.assertTrue(evidence["rerunnable"])
        self.fire("PostToolUse", tool_name="Bash", tool_input=updated)
        self.assertEqual(self.named("bash")[-1]["cmd"], command)

    def test_a_failure_is_evidence_and_the_check_continues_within_its_budget(self):
        self.assertEqual(self.quick("printf 'assertion failed'; exit 1", budget=20), 1)
        self.assertEqual(self.quick("touch ran-after-failure", budget=20), 0)
        self.assertTrue((self.work / "ran-after-failure").exists())
        self.assertEqual(self.quick("printf ok", prompt=2), 0)
        self.assertEqual([e["status"] for e in self.named("quick_check_result")], ["failed", "completed", "completed"])

    def test_wrapper_logs_to_the_project_from_a_subdirectory_without_claude_project_dir(self):
        self.fire("UserPromptSubmit", prompt="[FLOWSCOPE-CHECK] Where am I?")
        updated = json.loads(self.fire("PreToolUse", tool_name="Bash", tool_input={"command": "pwd"}).stdout)[
            "hookSpecificOutput"]["updatedInput"]
        (self.work / "pkg").mkdir()
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_PROJECT_DIR"}
        subprocess.run(shlex.split(updated["command"]), cwd=self.work / "pkg", env=env, capture_output=True, check=True)
        self.assertFalse((self.work / "pkg" / ".claude").exists())
        self.assertTrue(self.named("quick_check_result")[-1]["output"].strip().endswith("/pkg"))
        self.assertEqual(self.named("quick_check_result")[-1]["cwd"], "pkg")  # where a re-run happens
        self.quick("find . -name nothing-here -delete", prompt=9, budget=20)
        self.assertFalse(self.named("quick_check_result")[-1]["rerunnable"])  # risky: never re-run outside C4

    def test_timeout_kills_child_process_and_preserves_output(self):
        child = "import time; from pathlib import Path; time.sleep(2); Path('late').touch()"
        command = "printf 'before timeout\n'; " + shlex.join([sys.executable, "-c", child]) + " & wait"
        self.assertEqual(self.quick(command, budget=1), 124)
        event = self.named("quick_check_result")[-1]
        self.assertEqual(event["status"], "timed_out")
        self.assertIsNone(event["exitCode"])
        self.assertIn("before timeout", event["output"])
        self.assertEqual(self.quick("touch after-timeout", budget=1), 125)  # a timeout ends the check
        time.sleep(2.1)
        self.assertFalse((self.work / "late").exists())
        self.assertFalse((self.work / "after-timeout").exists())

    def test_an_install_in_a_check_is_flagged_and_not_rerunnable(self):
        self.quick("echo pip install demo-package", budget=20)
        evidence = self.named("quick_check_result")[-1]
        self.assertTrue(evidence["envMutation"])
        self.assertFalse(evidence["rerunnable"])

    def test_budget_is_shared_and_output_is_bounded(self):
        self.quick(shlex.join([sys.executable, "-c", "print('x'*15000)"]))
        self.assertTrue(self.named("quick_check_result")[-1]["output_truncated"])
        self.assertEqual(len(self.named("quick_check_result")[-1]["output"]), 12000)
        path = self.work / ".claude/flowscope/state/quick-check.json"
        budget = json.loads(path.read_text()); budget["deadline"] = 0
        path.write_text(json.dumps(budget))
        self.assertEqual(self.quick("touch should-not-run"), 125)
        self.assertFalse((self.work / "should-not-run").exists())

class ProbeTests(HookTest):
    def test_spacing_rules_without_a_per_dimension_cap(self) -> None:
        self.fire("Stop", last_assistant_message=PLAN)
        self.fire("UserPromptSubmit", prompt="confirm")             # C1 asked
        self.fire("Stop", last_assistant_message=SUMMARY)           # C2 within 3 min of C1
        self.assertTrue(self.named("probe_suppressed", dim="C2", reason="global_gap"))
        self.age_probes(3.5)
        self.stage()                                                # C2 asked
        self.age_probes(3.5)
        self.stage()                                                # C2 again after 3.5 min only
        self.assertTrue(self.named("probe_suppressed", dim="C2", reason="cooldown"))
        self.age_probes(2)
        self.stage()                                                # 5.5 min: C2 a second time
        self.age_probes(5)
        self.stage()                                                # and a third: no dimension cap
        self.assertEqual(len(self.named("probe_asked", dim="C2")), 3)
        ledger = json.loads(self.state_path("probe-ledger.json").read_text())["asked"]
        self.assertEqual([(e["dim"], e["by"]) for e in ledger], [("C1", "hook")] + [("C2", "hook")] * 3)

    def test_twelve_probes_per_part(self) -> None:
        self.state_path("probe-ledger.json").write_text(json.dumps(
            {"asked": [{"dim": "C2", "t": 0, "by": "hook"}] * 12}))
        self.stage()
        self.assertTrue(self.named("probe_suppressed", dim="C2", reason="session_cap"))

    def test_bridge_probes_count_towards_the_gap(self) -> None:
        self.state_path("probe-ledger.json").write_text(json.dumps(
            {"asked": [{"dim": "C3", "t": int(time.time() * 1000), "by": "bridge"}]}))
        self.fire("Stop", last_assistant_message=PLAN)
        self.fire("UserPromptSubmit", prompt="confirm")
        self.assertTrue(self.named("probe_suppressed", dim="C1", reason="global_gap"))

    def test_one_probe_per_turn_and_least_sampled_wins(self) -> None:
        self.fire("Stop", last_assistant_message=PLAN)
        self.edit(25)                                              # implicit confirm queues C1
        self.fire("Stop", last_assistant_message=SUMMARY)          # C2 queued in the same turn
        self.assertEqual([e["dim"] for e in self.named("probe_asked")], ["C2"])  # tie: C2 before C1
        self.assertTrue(self.named("probe_not_chosen", dim="C1", selected="C2"))
        self.assertFalse(self.named("probe_suppressed", dim="C1"))


class C4Tests(HookTest):
    def setUp(self) -> None:
        super().setUp()
        self.fire("Stop", last_assistant_message=PLAN)
        self.fire("UserPromptSubmit", prompt="confirm")

    def decide_in_background(self, decision: str | None) -> threading.Thread:
        state = self.work / ".claude" / "flowscope" / "state"

        def answer() -> None:
            for _ in range(80):
                pending = state / "c4_pending.json"
                if pending.exists():
                    value = json.loads(pending.read_text())
                    if decision:
                        (state / f"c4_decision_{value['id']}.json").write_text(
                            json.dumps({"id": value["id"], "decision": decision}))
                    return
                time.sleep(0.05)
        thread = threading.Thread(target=answer)
        thread.start()
        return thread

    def test_risky_command_is_held_until_approved(self) -> None:
        thread = self.decide_in_background("approve")
        out = json.loads(self.fire("PreToolUse", tool_name="Bash",
                                   tool_input={"command": "git -C /testbed reset --hard HEAD"}).stdout)
        thread.join()
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "allow")
        self.assertTrue(self.named("c4_intercept", blocking=True, kind="command"))
        self.assertTrue(self.named("c4_decision", decision="approve"))
        self.assertEqual(list((self.work / ".claude" / "flowscope" / "state").glob("c4_*")), [])

    def test_no_decision_denies(self) -> None:
        thread = self.decide_in_background(None)
        out = json.loads(self.fire("PreToolUse", tool_name="Bash", tool_input={"command": "rm -rf src"}).stdout)
        thread.join()
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertTrue(self.named("c4_decision", decision="timeout"))

    def test_discarding_uncommitted_work_is_risky(self) -> None:
        spec = importlib.util.spec_from_file_location("risk_hook", self.work / ".claude/hooks/flowscope.py")
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        for command, risky in (("git checkout -- src/a.py", True), ("git checkout .", True),
                               ("git restore src/a.py", True), ("git stash drop", True), ("git branch -D old", True),
                               ("find . -name '*.pyc' -delete", True), ("git checkout -b topic", False),
                               ("git restore --staged a.py", False), ("git stash pop", False),
                               ("git branch -d merged", False), ("find . -name '*.py'", False)):
            self.assertEqual(hook.matches_any(hook.DANGEROUS_PATTERNS, command), risky, command)

    def edit_in(self, mode: str) -> subprocess.CompletedProcess[str]:
        return self.fire("PreToolUse", tool_name="Edit", permission_mode=mode,
                         tool_input={"file_path": "app.py", "old_string": "a", "new_string": "b"})

    def test_switching_to_accept_edits_is_held_and_an_approval_holds(self) -> None:
        self.assertEqual(self.edit_in("default").stdout, "")
        self.age_probes(10)  # the C1 probe at confirmation is no longer within the gap
        thread = self.decide_in_background("approve")
        out = json.loads(self.edit_in("acceptEdits").stdout)["hookSpecificOutput"]
        thread.join()
        self.assertEqual(out["permissionDecision"], "allow")
        self.assertTrue(self.named("mode_change", previous="default", mode="acceptEdits"))
        self.assertTrue(self.named("c4_intercept", kind="mode"))
        self.assertTrue(self.named("c4_decision", kind="mode", decision="approve"))
        self.assertEqual(self.state()["pending_probes"], {"C4": "mode_switch"})
        self.assertEqual(self.edit_in("acceptEdits").stdout, "")   # approved: no second hold
        self.assertEqual(len(self.named("c4_intercept")), 1)

    def test_a_declined_switch_denies_edits_until_manual_again(self) -> None:
        self.edit_in("default")
        thread = self.decide_in_background("cancel")
        out = json.loads(self.edit_in("acceptEdits").stdout)["hookSpecificOutput"]
        thread.join()
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("Shift+Tab", out["permissionDecisionReason"])
        again = json.loads(self.edit_in("acceptEdits").stdout)["hookSpecificOutput"]
        self.assertEqual(again["permissionDecision"], "deny")
        self.assertEqual(len(self.named("c4_intercept")), 1)       # denied without asking again
        self.assertEqual(self.edit_in("default").stdout, "")        # back to manual: Claude Code asks
        thread = self.decide_in_background("approve")
        self.edit_in("acceptEdits")                                 # a later switch is decided afresh
        thread.join()
        self.assertEqual(len(self.named("c4_intercept", kind="mode")), 2)

    def test_safe_commands_pass_and_failed_risky_calls_are_logged(self) -> None:
        self.assertEqual(self.fire("PreToolUse", tool_name="Bash", tool_input={"command": "ls -la"}).stdout, "")
        self.fire("PostToolUseFailure", tool_name="Bash", tool_input={"command": "rm -rf build"})
        self.assertTrue(self.named("c4_exec", failed=True))


if __name__ == "__main__":
    unittest.main()
