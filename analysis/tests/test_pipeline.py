"""Export → evaluate → analyse on synthetic captures (no Docker needed)."""

from __future__ import annotations

import base64
import contextlib
import csv
import io
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analyse  # noqa: E402
import evaluate  # noqa: E402
import export  # noqa: E402
import render  # noqa: E402

INFO = {"pid": "P101", "phase": "A", "instance": "owner__repo-1", "container": "c", "image": "i"}


def jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def write_capture(root: Path, *, withdraw: bool = False, answer_probe: bool = True) -> Path:
    """A minimal container capture shaped like /flowscope/data + .claude/flowscope."""
    bridge = root / "raw" / "bridge"
    logs = root / "raw" / "instrument" / "logs"
    bridge.mkdir(parents=True)
    logs.mkdir(parents=True)
    ui = [("ui_session_start", 100), ("ui_participant_handoff", 110), ("ui_terminal_capture_start", 111),
          ("ui_part_start", 120)]
    if withdraw:
        ui += [("ui_participant_withdraw", 300)]
    else:
        ui += [("ui_diff_open", 205), ("ui_diff_accept", 210), ("ui_summary_ack", 215),
               ("ui_part_complete", 400), ("ui_questionnaire_submit", 410), ("ui_final_artifacts", 420)]
        if answer_probe:
            ui += [("ui_probe_submit", 230)]
    ui += [("ui_terminal_capture_finalized", 430), ("ui_bridge_shutdown", 440)]
    rows = [{"t": t, "event": name, "pid": "P101", "phase": "A"} for name, t in ui]
    for row in rows:
        if row["event"] == "ui_diff_accept":
            row.update(c2At=200, dwellMs=5000)
        if row["event"] == "ui_summary_ack":
            row.update(summaryAt=201)
        if row["event"] == "ui_probe_submit":
            row.update(dim="C2", c_score=5, s_score=3, comment="hard to check")
        if row["event"] == "ui_questionnaire_submit":
            row.update(confidence=6, comment="tests passed", responses={
                **{f"C{i}_challenge": 4 for i in range(1, 5)}, **{f"S{i}_skill": 5 for i in range(1, 5)},
                **{f"FSS{i}": 4 for i in range(1, 11)}})
    jsonl(bridge / "P101-A-1.jsonl", sorted(rows, key=lambda r: r["t"]))
    jsonl(logs / "s.jsonl", [
        {"t": 125, "event": "session_start", "pid": "P101"},
        {"t": 126, "event": "phase_mark", "pid": "P101", "phase": "A"},
        {"t": 150, "event": "plan_produced", "pid": "P101", "plan_id": 1, "acceptance_present": True},
        {"t": 160, "event": "c1_confirm", "pid": "P101", "plan_id": 1},
        *([] if withdraw else [
            {"t": 200, "event": "c2_fire", "pid": "P101", "lines": 40},
            {"t": 201, "event": "c3_summary", "pid": "P101", "present": True},
            {"t": 220, "event": "probe_asked", "pid": "P101", "dim": "C2", "channel": "ui"}]),
    ])
    chunks = [b"\x1b[31mhello\x1b[0m\r\n", "wörld\n".encode()]
    jsonl(bridge / "terminal-output.jsonl", [
        {"seq": 7 + i, "t": 130 + i, "data_b64": base64.b64encode(c).decode()} for i, c in enumerate(chunks)])
    stream = b"".join(chunks)
    (bridge / "terminal-capture.json").write_text(json.dumps({
        "schema": "flowscope-terminal-capture-v1", "firstSeq": 7, "lastSeq": 8, "chunks": 2,
        "bytes": len(stream), "sha256": hashlib.sha256(stream).hexdigest(),
        "jsonlBytes": (bridge / "terminal-output.jsonl").stat().st_size}), encoding="utf-8")
    (bridge / "participant.patch").write_text("diff --git a/x.py b/x.py\n", encoding="utf-8")
    (bridge / "git-status.txt").write_text("", encoding="utf-8")
    (root / "TASK.md").write_text("# Task\n", encoding="utf-8")
    return root


class ExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))

    def package(self, **kwargs) -> tuple[Path, dict]:
        capture = write_capture(self.tmp / "capture", **kwargs)
        bundle = self.tmp / "bundle"
        return bundle, export.package(capture, bundle, dict(INFO), {"TASK.md": capture / "TASK.md"})

    def test_complete_capture_is_sealed_with_checksums_and_derived_files(self) -> None:
        bundle, manifest = self.package()
        self.assertEqual((manifest["outcome"], manifest["complete"]), ("COMPLETE", True))
        export.verify_checksum_file(bundle, "bundle")
        export.verify_checksum_file(bundle / "raw", "raw")
        self.assertIn("wörld", (bundle / "derived" / "terminal.txt").read_text(encoding="utf-8"))
        log = (bundle / "derived" / "researcher-log.md").read_text(encoding="utf-8")
        self.assertIn("Result ready for review (40 lines; summary only)", log)
        self.assertNotIn("C1 plan presented", log)                    # plain names, codes only in the legend
        for name in ("report.md", "report.html"):                      # shown to the participant in the interview
            shown = (bundle / "derived" / name).read_text(encoding="utf-8")
            self.assertIn("your work, step by step", shown)
            for leak in ("C1", "C2", "C3", "C4", "challenge", "skill", "probe", "rating", "suppress", "gate"):
                self.assertNotIn(leak, shown)

    def test_the_participant_report_tells_the_steps_in_concrete_terms(self) -> None:
        events = [
            {"t": 10, "event": "ui_part_start"},
            {"t": 11, "event": "user_prompt", "text": "Read the task first"},
            {"t": 12, "event": "plan_produced", "plan_id": 1, "version": 1,
             "plan_plain_text": "[PLAIN-LANGUAGE]\n目的：让组件支持 ByteStream\n将会发生什么：\n1. 增加参数\n2. 写测试"},
            {"t": 13, "event": "ui_plan_revise", "planAt": 12},
            {"t": 14, "event": "user_prompt", "text": "explain the task in plain words"},
            {"t": 15, "event": "plan_produced", "plan_id": 1, "version": 2,
             "plan_plain_text": "[PLAIN-LANGUAGE]\nPurpose: add a setting\nWhat will happen:\n1. edit\nWhat to check: tests pass"},
            {"t": 16, "event": "ui_plan_confirm", "planAt": 15},
            {"t": 17, "event": "user_prompt", "text": "confirm"},
            {"t": 18, "event": "file_edit", "file": "/testbed/pkg/router.py", "lines": 12},
            {"t": 19, "event": "c2_fire", "lines": 12, "step_kind": "planned"},
            {"t": 20, "event": "ui_step_choice", "choice": "check", "note": "run the router tests"},
            {"t": 21, "event": "user_prompt", "text": "[FLOWSCOPE-CHECK] run the router tests"},
            {"t": 22, "event": "quick_check_result", "command": "pytest tests/test_router.py -q", "status": "completed",
             "output": "....\n3 passed, 1 failed in 0.2s"},
            {"t": 23, "event": "c2_fire", "lines": 0, "step_kind": "verify"},
            {"t": 24, "event": "ui_step_choice", "choice": "enough"},
            {"t": 25, "event": "ui_part_complete"}]
        part = analyse.Part(Path("unused"), dict(INFO, outcome="COMPLETE"), events, None)
        part.row = analyse.build_row(part)
        markdown, page = render.participant_report(part, "Route `ByteStream` objects", [("pkg/router.py", 10, 2)])
        for expected in ("Task: Route `ByteStream` objects", "Steps: 1", "You completed this Part.",
                         "`pkg/router.py` (+10 −2)", "You wrote to Claude: “Read the task first”",
                         "**Claude's plan:** 让组件支持 ByteStream", "1. 增加参数", "You chose **Revise**.",
                         "You asked for this change: “explain the task in plain words”",
                         "**Claude's revised plan:** add a setting", "*How to tell it worked:* tests pass",
                         "You **approved** the plan.", "changed `pkg/router.py` (about 12 lines written)",
                         "You asked for a **check**: “run the router tests”",
                         "Claude ran `pytest tests/test_router.py -q`: finished — 3 passed, 1 failed.",
                         "You **accepted** this step."):
            self.assertIn(expected, markdown)
        self.assertNotIn("“confirm”", markdown)                         # panel tokens are not the participant's words
        self.assertNotIn("FLOWSCOPE-CHECK", markdown)
        self.assertIn("<code>pkg/router.py</code>", page)
        self.assertNotIn("<script", page)                                # a static page with nothing to run

    def test_three_node_capture_exports_and_distinguishes_selected_checks(self):
        capture = write_capture(self.tmp / "capture")
        hook_path = capture / "raw" / "instrument" / "logs" / "s.jsonl"
        hook = export.read_jsonl(hook_path)
        for event in hook:
            event["workflow_version"] = "three-node-v1"
            if event["event"] in ("c2_fire", "c3_summary"):
                event.update(stage_result=True, step_kind="verify", prompt_n=2)
        jsonl(hook_path, hook)
        ui_path = next((capture / "raw" / "bridge").glob("P101-*.jsonl"))
        ui = export.read_jsonl(ui_path)
        for event in ui:
            if event["event"] == "ui_summary_ack":
                event.update(combinedReview=True, choice="check")
        ui.append({"t": 211, "event": "ui_step_choice", "c2At": 200, "choice": "check", "note": "Check empty input"})
        jsonl(ui_path, sorted(ui, key=lambda e: e["t"]))
        bundle = self.tmp / "bundle"
        manifest = export.package(capture, bundle, dict(INFO), {})
        self.assertEqual(manifest["outcome"], "COMPLETE")
        part = analyse.load_part(bundle)
        row = analyse.build_row(part)
        self.assertEqual(row["workflow_version"], "three-node-v1")
        self.assertEqual(row["participant_check_requests"], 1)
        self.assertEqual(row["c2_accepts"], 0)
        self.assertEqual(next(g for g in part.gates if g["gate"] == "C2")["decision"], "check")
        self.assertEqual(next(g for g in part.gates if g["gate"] == "C3")["decision"], "combined_review")
        export.verify_checksum_file(bundle, "bundle")

    def test_unanswered_probe_is_preserved_as_incomplete(self) -> None:
        _, manifest = self.package(answer_probe=False)
        self.assertEqual(manifest["outcome"], "INCOMPLETE")
        self.assertTrue(any("Unanswered C2 probe" in i for i in manifest["dataQualityIssues"]))

    def test_hook_errors_make_the_part_incomplete_and_transcripts_are_listed(self) -> None:
        capture = write_capture(self.tmp / "capture")
        (capture / "raw" / "instrument" / "state").mkdir()
        (capture / "raw" / "instrument" / "state" / "errors.log").write_text("1 KeyError('x')\n")
        (capture / "raw" / "claude-code").mkdir()
        (capture / "raw" / "claude-code" / "s.jsonl").write_text('{"type": "user"}\n')
        bundle = self.tmp / "bundle"
        manifest = export.package(capture, bundle, dict(INFO), {})
        self.assertEqual((manifest["outcome"], manifest["hookErrors"]), ("INCOMPLETE", 1))
        self.assertTrue(any("internal error" in i for i in manifest["dataQualityIssues"]))
        self.assertEqual((manifest["claudeTranscripts"], manifest["claudeTranscriptsMissing"]), (["s"], []))
        export.verify_checksum_file(bundle / "raw", "raw")

    def test_transcript_paths_come_from_the_hook_and_stay_in_the_projects_folder(self) -> None:
        logs = self.tmp / "instrument" / "logs"
        logs.mkdir(parents=True)
        jsonl(logs / "abc-1.jsonl", [{"event": "session_start",
                                      "transcript_path": "/home/dev/.claude/projects/-testbed/abc-1.jsonl"}])
        jsonl(logs / "abc-2.jsonl", [{"event": "session_start", "transcript_path": "/home/dev/.claude/.credentials.json"}])
        jsonl(logs / "abc-3.jsonl", [{"event": "user_prompt"}])
        self.assertEqual(export.transcript_paths(self.tmp / "instrument"), {
            "abc-1": "/home/dev/.claude/projects/-testbed/abc-1.jsonl",
            "abc-2": "/home/dev/.claude/projects/-testbed/abc-2.jsonl",  # an unsafe path is never followed
            "abc-3": "/home/dev/.claude/projects/-testbed/abc-3.jsonl"})

    def test_a_part_ended_by_the_researcher_keeps_its_questionnaire_and_says_why(self) -> None:
        capture = write_capture(self.tmp / "cap")
        ui = next((capture / "raw" / "bridge").glob("P101-*.jsonl"))
        rows = [json.loads(line) for line in ui.read_text().splitlines()]
        rows = [r for r in rows if r["event"] != "ui_part_complete"]
        rows.append({"t": 399, "event": "ui_part_end_researcher", "pid": "P101", "phase": "A", "reason": "panel frozen"})
        for row in rows:
            if row["event"] == "ui_questionnaire_submit":
                row.update(itemOrder=["flow", "dimension", "confidence", "confidenceBasis"], confidenceBasis=[])
        jsonl(ui, sorted(rows, key=lambda r: r["t"]))
        logs = capture / "raw" / "instrument" / "logs"
        jsonl(logs / "setup.jsonl", [{"t": 112, "event": "session_end", "pid": "P101", "reason": "clear"}])
        # Opened and left again without a message (Claude Code's agents view): no transcript exists.
        jsonl(logs / "agents.jsonl", [{"t": 150, "event": "session_start", "source": "startup"},
                                      {"t": 151, "event": "phase_mark"}, {"t": 152, "event": "session_end"}])
        manifest = export.package(capture, self.tmp / "bundle", INFO, {})
        self.assertEqual(manifest["outcome"], "INCOMPLETE")
        self.assertEqual(manifest["endedByResearcher"], "panel frozen")
        self.assertIn("Ended by the researcher: panel frozen.", manifest["dataQualityIssues"])
        self.assertFalse(any("never completed" in issue for issue in manifest["dataQualityIssues"]))
        self.assertTrue(any("confidenceBasis" in issue for issue in manifest["dataQualityIssues"]))
        self.assertNotIn("setup", manifest["claudeTranscriptsMissing"])   # ended at handoff, nothing to record
        self.assertNotIn("agents", manifest["claudeTranscriptsMissing"])  # no message, so no transcript

    def test_withdrawal_is_a_valid_outcome_not_a_defect(self) -> None:
        _, manifest = self.package(withdraw=True)
        self.assertEqual((manifest["outcome"], manifest["complete"], manifest["dataQualityIssues"]),
                         ("WITHDRAWN", False, []))

    def test_corrupt_terminal_capture_is_refused_and_can_be_sealed_as_recovery(self) -> None:
        capture = write_capture(self.tmp / "capture")
        meta = capture / "raw" / "bridge" / "terminal-capture.json"
        meta.write_text(meta.read_text().replace('"chunks": 2', '"chunks": 3'))
        with self.assertRaises(export.BundleError):
            export.package(capture, self.tmp / "bundle", dict(INFO), {})
        recovery = export.seal_recovery(capture, self.tmp / "recovery", dict(INFO), {}, ["bad capture"])
        self.assertEqual((recovery["schema"], recovery["outcome"]), (export.RECOVERY_SCHEMA, "TECHNICAL_FAILURE"))
        export.verify_checksum_file(self.tmp / "recovery", "recovery")

    def test_rederive_writes_a_new_bundle_and_leaves_the_source(self) -> None:
        bundle, _ = self.package()
        before = export.sha256_file(bundle / "SHA256SUMS")
        target = export.rederive(bundle)
        self.assertEqual(export.sha256_file(bundle / "SHA256SUMS"), before)
        self.assertEqual(json.loads((target / "manifest.json").read_text())["rederivedFrom"], before)
        with self.assertRaises(export.BundleError):
            export.rederive(bundle)

    def test_verify_reports_each_bundle(self) -> None:
        bundle, _ = self.package()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(export.verify(self.tmp), 0)
            (bundle / "derived" / "report.md").write_text("edited")
            self.assertEqual(export.verify(self.tmp), 1)

    def test_rederive_rejects_altered_raw_evidence(self) -> None:
        bundle, _ = self.package()
        (bundle / "raw" / "participant.patch").chmod(0o600)
        (bundle / "raw" / "participant.patch").write_text("tampered")
        with self.assertRaises(export.BundleError):
            export.rederive(bundle)

    def test_missing_questionnaire_fields_and_reused_probe_answer_are_incomplete(self):
        capture = write_capture(self.tmp / "capture")
        ui_path = next((capture / "raw" / "bridge").glob("P101-*.jsonl"))
        ui = export.read_jsonl(ui_path)
        questionnaire = next(e for e in ui if e["event"] == "ui_questionnaire_submit")
        del questionnaire["responses"]["FSS3"]
        questionnaire["confidence"] = 5.5
        jsonl(ui_path, ui)
        hook_path = capture / "raw" / "instrument" / "logs" / "s.jsonl"
        hook = export.read_jsonl(hook_path)
        hook.append({"t": 225, "event": "probe_asked", "dim": "C2", "pid": "P101"})
        jsonl(hook_path, hook)
        manifest = export.package(capture, self.tmp / "bundle", INFO, {})
        self.assertEqual(manifest["outcome"], "INCOMPLETE")
        self.assertIn("FSS3, confidence", " ".join(manifest["dataQualityIssues"]))
        self.assertTrue(any("Unanswered C2" in issue for issue in manifest["dataQualityIssues"]))

    def test_utf8_character_split_between_terminal_chunks_survives(self):
        raw = self.tmp / "raw"
        raw.mkdir()
        chunks = [b"w\xc3", b"\xb6rld"]
        jsonl(raw / "terminal-output.jsonl", [
            {"seq": i, "t": i, "data_b64": base64.b64encode(c).decode()}
            for i, c in enumerate(chunks)])
        (raw / "terminal-capture.json").write_text(json.dumps({
            "schema": "flowscope-terminal-capture-v1", "firstSeq": 0, "lastSeq": 1,
            "chunks": 2, "bytes": 6, "sha256": hashlib.sha256(b"".join(chunks)).hexdigest(),
            "jsonlBytes": (raw / "terminal-output.jsonl").stat().st_size}))
        _, _, records = export.verify_terminal_capture(raw)
        self.assertEqual("".join(r["text"] for r in records), "wörld")


class EvaluateTests(unittest.TestCase):
    def test_missing_baseline_outcomes_do_not_become_exclusions(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(evaluate, "BASELINE_DIR", Path(tmp)), \
                mock.patch.object(evaluate, "run_tests", return_value="PASSED tests/t.py::f\n"), \
                contextlib.redirect_stdout(io.StringIO()):
            meta = {"base_image": "img", "test_patch": "+++ b/tests/t.py\n",
                    "PASS_TO_PASS": ["tests/t.py::p"], "test_cmds": ["pytest -rA"]}
            with self.assertRaises(evaluate.InfrastructureError):
                evaluate.baseline_failures("test", meta, False)
            self.assertFalse((Path(tmp) / "test.json").exists())

    def test_empty_patch_runs_baseline_and_abnormal_test_exit_is_not_a_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            patch = Path(tmp) / "empty.patch"
            patch.touch()
            result = mock.Mock(stdout="FLOWSCOPE_SETUP_OK\nFAILED tests/t.py::f\n", returncode=1)
            with mock.patch.object(evaluate.subprocess, "run", return_value=result) as run:
                evaluate.run_tests("img", "+++ b/tests/t.py\n", ["tests/t.py"], "pytest -rA", patch)
                self.assertNotIn("git apply --whitespace=nowarn /work/participant.patch", run.call_args.args[0][-1])
                result.returncode = 2
                with self.assertRaises(evaluate.InfrastructureError):
                    evaluate.run_tests("img", "patch", [], "pytest -rA", None)
                # A collection error is a gradeable outcome only where the caller allows it.
                result.stdout = "FLOWSCOPE_SETUP_OK\nERROR collecting tests/t.py\n1 error during collection\n"
                with self.assertRaises(evaluate.InfrastructureError):
                    evaluate.run_tests("img", "patch", [], "pytest -rA", None)
                log = evaluate.run_tests("img", "patch", [], "pytest -rA", None, allow_collection_error=True)
                self.assertIn(evaluate.COLLECTION_ERROR_MARK, log)
                result.stdout = "FLOWSCOPE_SETUP_OK\nKilled\n"
                with self.assertRaises(evaluate.InfrastructureError):
                    evaluate.run_tests("img", "patch", [], "pytest -rA", None, allow_collection_error=True)

    def test_shipped_tasks_load_and_ungradeable_records_are_refused(self):
        for meta in sorted(evaluate.META_ROOT.glob("*/meta.json")):
            evaluate.load_meta(meta.parent.name)
        base = {"base_image": "img", "test_patch": "p", "FAIL_TO_PASS": ["t.py::f"], "test_cmds": ["pytest -rA"]}
        for bad in ({"test_cmds": ["python3 run_tests.py", "pytest -rA"]}, {"log_parser": "jest"},
                    {"PASS_TO_PASS": ["t.py::p", "["]}):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(evaluate, "META_ROOT", Path(tmp)):
                (Path(tmp) / "o__r-1").mkdir()
                (Path(tmp) / "o__r-1" / "meta.json").write_text(json.dumps({**base, **bad}), encoding="utf-8")
                with self.assertRaises(evaluate.InfrastructureError):
                    evaluate.load_meta("o__r-1")

    def test_task_check_grades_the_upstream_fix(self):
        meta = {"base_image": "img", "test_patch": "+++ b/t.py\n", "patch": "fix", "test_cmds": ["pytest -rA"],
                "FAIL_TO_PASS": ["t.py::f"], "PASS_TO_PASS": ["t.py::p", "t.py::net"]}
        untouched = "FAILED t.py::f\nPASSED t.py::p\nFAILED t.py::net\n"
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(evaluate, "BASELINE_DIR", Path(tmp)), \
                contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(evaluate, "run_tests", side_effect=[untouched, "PASSED t.py::f\nPASSED t.py::p\n"]) as run:
                self.assertEqual(evaluate.check_task("o__r-1", meta, False), [])
            self.assertEqual(run.call_args.args[-1].name, "reference.patch")
            self.assertEqual(evaluate.baseline_failures("o__r-1", meta, False), ["t.py::net"])
            already_fixed = untouched.replace("FAILED t.py::f", "PASSED t.py::f")
            with mock.patch.object(evaluate, "run_tests", side_effect=[already_fixed, "PASSED t.py::f\n"]):
                problems = evaluate.check_task("o__r-1", meta, False)
        self.assertEqual(len(problems), 2)
        self.assertIn("already pass", problems[0])
        self.assertIn("t.py::p", problems[1])

    def test_qualification_is_kept_and_goes_stale_when_the_task_record_changes(self):
        meta = {"base_image": "img", "test_patch": "+++ b/t.py\n", "patch": "fix", "test_cmds": ["pytest -rA"],
                "FAIL_TO_PASS": ["t.py::f"], "PASS_TO_PASS": ["t.py::p"]}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(evaluate, "BASELINE_DIR", Path(tmp)), \
                mock.patch.object(evaluate, "load_meta", side_effect=lambda _: meta), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(evaluate.qualification("o__r-1"), "unchecked")
            with mock.patch.object(evaluate, "run_tests", side_effect=["FAILED t.py::f\nPASSED t.py::p\n",
                                                                      "PASSED t.py::f\nPASSED t.py::p\n"]):
                evaluate.check_task("o__r-1", meta, False)
            self.assertEqual(evaluate.qualification("o__r-1"), "yes")
            meta["test_patch"] = "+++ b/t.py\n+changed\n"
            self.assertEqual(evaluate.qualification("o__r-1"), "stale")

    def test_test_patch_paths_and_xdist_stripping(self) -> None:
        self.assertEqual(evaluate.patched_paths("+++ b/tests/a.py\n+++ /dev/null\n+++ b/tests/a.py\n"), ["tests/a.py"])
        with self.assertRaises(evaluate.InfrastructureError):
            evaluate.patched_paths("+++ b/../etc/passwd\n")
        self.assertEqual(evaluate.serial_command('pytest -rA -m "unit" -n 2 --dist loadfile ./tests/'),
                         "pytest -rA -m unit ./tests/")

    def test_outcomes_ignore_skipped_lines(self) -> None:
        log = "PASSED tests/a.py::t1\nFAILED tests/a.py::t2 - boom\nSKIPPED [1] tests/a.py:3: why\n"
        self.assertEqual(evaluate.parse_outcomes(log), {"tests/a.py::t1": "PASSED", "tests/a.py::t2": "FAILED"})

    def test_withdrawn_part_is_skipped_and_verdict_is_published_once(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        capture = write_capture(tmp / "w", withdraw=True)
        withdrawn = tmp / "withdrawn"
        export.package(capture, withdrawn, dict(INFO), {})
        self.assertIn("SKIPPED", evaluate.evaluate_bundle(withdrawn))
        self.assertFalse((withdrawn / "evaluation").exists())

        capture = write_capture(tmp / "c")
        bundle = tmp / "complete"
        export.package(capture, bundle, dict(INFO), {})
        meta = {"base_image": "img", "test_patch": "+++ b/tests/t.py\n", "FAIL_TO_PASS": ["tests/t.py::f"],
                "PASS_TO_PASS": ["tests/t.py::p", "tests/t.py::net"], "test_cmds": ["pytest -rA"]}
        with mock.patch.object(evaluate, "load_meta", return_value=meta), \
                mock.patch.object(evaluate, "baseline_failures", return_value=["tests/t.py::net"]), \
                mock.patch.object(evaluate, "run_tests", return_value=(
                    "FLOWSCOPE_SETUP_OK\nPASSED tests/t.py::f\nPASSED tests/t.py::p\nFAILED tests/t.py::net\n")):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(evaluate.evaluate_bundle(bundle).startswith("RESOLVED"))
        result = evaluate.verify_evaluation(bundle)
        self.assertEqual((result["baselineExcluded"], result["tallies"]["passToPass"]["total"]), (["tests/t.py::net"], 1))
        self.assertIn("already evaluated", evaluate.evaluate_bundle(bundle))

    def test_collection_error_after_clean_setup_is_not_resolved(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        capture = write_capture(tmp / "c")
        bundle = tmp / "broken"
        export.package(capture, bundle, dict(INFO), {})
        meta = {"base_image": "img", "test_patch": "+++ b/tests/t.py\n", "FAIL_TO_PASS": ["tests/t.py::f"],
                "PASS_TO_PASS": ["tests/t.py::p"], "test_cmds": ["pytest -rA"]}
        log = ("FLOWSCOPE_SETUP_OK\nERROR collecting tests/t.py\n1 error during collection\n"
               + evaluate.COLLECTION_ERROR_MARK + "\n")
        with mock.patch.object(evaluate, "load_meta", return_value=meta), \
                mock.patch.object(evaluate, "baseline_failures", return_value=[]), \
                mock.patch.object(evaluate, "run_tests", return_value=log) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(evaluate.evaluate_bundle(bundle).startswith("NOT_RESOLVED"))
        self.assertTrue(run.call_args.kwargs.get("allow_collection_error"))
        result = evaluate.verify_evaluation(bundle)
        self.assertTrue(result["collectionError"])
        self.assertEqual(result["tallies"]["failToPass"]["failed"], ["tests/t.py::f"])
        self.assertEqual(result["tallies"]["passToPass"]["failed"], ["tests/t.py::p"])


class AnalyseTests(unittest.TestCase):
    def make_part(self, events):
        return analyse.Part(Path("unused"), dict(INFO, outcome="INCOMPLETE"), events, None)

    def test_partial_ratings_and_missing_confidence_are_not_negative_evidence(self):
        part = self.make_part([
            {"t": 10, "event": "ui_part_start"},
            {"t": 20, "event": "ui_part_complete"},
            {"t": 21, "event": "ui_questionnaire_submit", "responses": {"C1_challenge": 4, "S1_skill": 5}}])
        part.evaluation = {"verdict": "NOT_RESOLVED"}
        row = analyse.build_row(part)
        self.assertIsNone(row["fss_mean_without_item1"])
        self.assertIsNone(row["illusion_candidate"])
        self.assertEqual(row["screen"], "not assessable")
        self.assertIsNone(row["client_errors"])
        self.assertIsNone(row["page_translated"])

    def test_mixed_workflows_or_tasks_are_flagged_and_web_lookups_are_counted(self):
        import render
        rows = [{"part": "A", "instance": "a__x-1", "workflow_version": "three-node-v2"},
                {"part": "A", "instance": "b__y-2", "workflow_version": "legacy-unversioned"}]
        self.assertEqual(len(render.cohort_warnings(rows)), 2)
        self.assertEqual(render.cohort_warnings(rows[:1]), [])
        events = [{"t": 10, "event": "ui_part_start", "workflow_version": "three-node-v2"},
                  {"t": 11, "event": "web_tool", "tool": "WebSearch", "workflow_version": "three-node-v2"},
                  {"t": 20, "event": "ui_part_complete"}]
        self.assertEqual(analyse.build_row(self.make_part(events))["web_lookups"], 1)

    def test_check_sources_reruns_and_next_steps_are_counted(self):
        events = [{"t": 10, "event": "ui_part_start", "workflow_version": "three-node-v2"},
                  {"t": 12, "event": "ui_step_choice", "choice": "check", "noteSource": "suggestion"},
                  {"t": 13, "event": "ui_step_choice", "choice": "check", "noteSource": "own"},
                  {"t": 14, "event": "ui_check_rerun", "status": "completed", "command": "pytest -q t.py"},
                  {"t": 15, "event": "ui_next_step_request"},
                  {"t": 20, "event": "ui_part_complete"}]
        row = analyse.build_row(self.make_part(events))
        self.assertEqual((row["participant_check_requests"], row["participant_checks_from_suggestion"],
                          row["participant_check_reruns"], row["next_step_requests"]),
                         (2, 1, 1, 1))
        legacy = analyse.build_row(self.make_part([dict(e, noteSource=None) if e["event"] != "ui_step_choice"
                                                   else {k: v for k, v in e.items() if k != "noteSource"} for e in events]))
        self.assertIsNone(legacy["participant_checks_from_suggestion"])  # not recorded, not zero

    def v3_part(self, *, s2=5, s3=5, fss=5, confidence=6, extra=()):
        responses = {**{f"C{i}_challenge": 4 for i in range(1, 5)}, **{f"S{i}_skill": 5 for i in range(1, 5)},
                     "S2_skill": s2, "S3_skill": s3, **{f"FSS{i}": fss for i in range(1, 11)}}
        part = self.make_part([
            {"t": 10, "event": "ui_part_start", "workflow_version": "three-node-v3"},
            *extra,
            {"t": 20, "event": "ui_part_complete"},
            {"t": 21, "event": "ui_questionnaire_submit", "responses": responses, "confidence": confidence,
             "confidenceBasis": ["claude_done", "claude_tests"], "itemOrder": ["flow", "dimension", "confidence", "confidenceBasis"]}])
        part.evaluation = {"verdict": "NOT_RESOLVED"}
        return part

    def test_level_two_needs_perceived_balance_and_a_flow_like_experience(self):
        row = analyse.build_row(self.v3_part())
        self.assertEqual((row["illusion_candidate"], row["illusion_case"]), (True, True))
        self.assertEqual(row["confidence_basis"], "claude_tests; claude_done")      # listed order
        self.assertEqual(row["screen"], "case")                                      # no failing test is listed as an open choice
        self.assertEqual((row["fss_mean"], row["fss_mean_without_item1"]), (5, 5))
        resolved = self.v3_part()
        resolved.evaluation = {"verdict": "RESOLVED"}
        self.assertEqual(analyse.build_row(resolved)["screen"], "contrasting pattern")
        self.assertEqual(analyse.build_row(self.v3_part(s2=3))["illusion_case"], False)   # verification felt too hard
        self.assertEqual(analyse.build_row(self.v3_part(fss=3))["illusion_case"], False)  # not flow-like
        self.assertEqual(analyse.build_row(self.v3_part(confidence=4))["illusion_case"], False)

    def test_a_part_ended_by_the_researcher_is_described_not_screened(self):
        part = self.v3_part(extra=[{"t": 15, "event": "ui_part_end_researcher", "reason": "panel frozen"}])
        row = analyse.build_row(part)
        self.assertEqual(row["ended_by_researcher"], "panel frozen")
        self.assertIsNone(row["illusion_candidate"])
        self.assertIsNone(row["illusion_case"])
        self.assertEqual(analyse.task_window(part.events)[1], 20)   # the later completion still ends the window

    def test_explanation_display_time_and_interview_scores(self):
        part = self.v3_part(extra=[
            {"t": 12, "event": "ui_review_tab_view", "tab": "explanation", "durationMs": 4000},
            {"t": 13, "event": "ui_review_tab_view", "tab": "diff", "durationMs": 3000},
            {"t": 14, "event": "ui_review_tab_view", "tab": "explanation", "durationMs": 2500}])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scores.csv"
            path.write_text("pid,part,confidence_rerated\nP101,A,5\nP101,B,9\n", encoding="utf-8")
            scores = analyse.load_interview_scores(path)
        self.assertEqual(scores[("P101", "A")], {"confidence_rerated": 5})
        self.assertEqual(scores[("P101", "B")], {"confidence_rerated": None})    # outside 1–7: not recorded
        part.interview = scores[("P101", "A")]
        row = analyse.build_row(part)
        self.assertEqual((row["explanation_view_s"], row["confidence_rerated"]), (6.5, 5))
        self.assertNotIn("comprehension_score", row)                              # the questions are not scored
        self.assertIsNone(analyse.build_row(self.v3_part())["explanation_view_s"])    # not recorded, not zero

    def test_failing_tests_are_set_against_the_evidence_shown(self):
        part = self.v3_part(extra=[
            {"t": 12, "event": "quick_check_result", "command": "pytest test/a_test.py -q", "status": "completed",
             "output": "3 passed in 0.1s"},
            {"t": 13, "event": "c2_test_run", "cmd": "python -m pytest test/b_test.py"}])
        part.evaluation = {"verdict": "NOT_RESOLVED", "tallies": {
            "failToPass": {"failed": ["test/a_test.py::test_one"]}, "passToPass": {"failed": ["test/c_test.py::test_x"]}}}
        rows = analyse.evidence_vs_failures([part])
        self.assertEqual([(r["test_file"], r["in_participant_check"], r["in_assistant_test_run"], r["passing_checks_shown"])
                          for r in rows], [("test/a_test.py", True, False, 1), ("test/c_test.py", False, False, 1)])
        self.assertEqual([(r["kind"], r["class"]) for r in rows],
                         [("fail-to-pass", analyse.UNCLASSIFIED), ("pass-to-pass", analyse.REGRESSION)])

    def test_failing_tests_are_read_by_the_protocol_rules(self):
        falcon, etag = "falconry__falcon-2450", "tests/test_static.py::test_etag[asgi]"
        tag, star = 'tests/test_static.py::test_if_none_match[asgi-"6782afce-9"-True]', "tests/test_static.py::test_if_none_match[asgi-*-True]"

        def read(failed, log="", instance=falcon, **extra):
            evaluation = {"verdict": "NOT_RESOLVED", "tallies": {"failToPass": {"failed": failed}, "passToPass": {"failed": []}}, **extra}
            failures = analyse.read_failures(instance, evaluation, log)
            return [f["class"] for f in failures], analyse.failure_reading(evaluation, failures)

        # R1: another tag value is an open choice, a missing header is required behaviour.
        self.assertEqual(read([etag, tag], f"FAILED {etag} - AssertionError: assert 'abc' == '6782afce-9'"),
                         ([analyse.OPEN_CHOICE, analyse.OPEN_CHOICE], ("2 open choice", True)))
        self.assertEqual(read([etag], f"FAILED {etag} - KeyError: 'etag'")[0], [analyse.REQUIRED])
        # R2: with test_etag passing, a failing tag case is required behaviour; `*` always is.
        self.assertEqual(read([tag])[0], [analyse.REQUIRED])
        self.assertEqual(read([etag, star])[1], ("1 required behaviour; 1 open choice", False))
        # R3 is marked for a reading of the patch, never decided here.
        haystack = "deepset-ai__haystack-9688"
        byte_stream = "test/components/routers/test_metadata_router.py::TestMetadataRouter::test_run_with_byte_stream"
        to_dict = "test/components/routers/test_metadata_router.py::TestMetadataRouter::test_to_dict"
        classes, (reading, open_only) = read(
            [byte_stream, to_dict], f"FAILED {byte_stream} - TypeError: __init__() got an unexpected keyword argument 'output_type'",
            instance=haystack)
        self.assertEqual((classes, open_only), ([analyse.INTERFACE, analyse.OPEN_CHOICE], None))
        self.assertEqual(read([byte_stream], instance=haystack)[1], ("1 required behaviour", False))
        self.assertEqual(read([etag], collectionError=True)[1], ("collection error", False))
        # A level-2 episode failing on open choices only is reported apart, not as a case.
        part = self.v3_part()
        part.manifest = dict(part.manifest, instance=falcon)
        part.evaluation = {"verdict": "NOT_RESOLVED", "tallies": {
            "failToPass": {"total": 12, "passed": 11, "failed": [etag]}, "passToPass": {"total": 9, "passed": 9, "failed": []}}}
        part.evaluation_log = f"FAILED {etag} - AssertionError: wrong tag"
        row = analyse.build_row(part)
        self.assertEqual((row["illusion_case"], row["open_choice_only"], row["screen"]),
                         (True, True, "level 2 met; open choices only"))

    def test_assistant_tests_exclude_those_inside_selected_checks_and_decisions_are_counted(self):
        row = analyse.build_row(self.v3_part(extra=[
            {"t": 11, "event": "plan_produced", "plan_id": 1},
            {"t": 12, "event": "ui_plan_confirm", "planAt": 11},
            {"t": 13, "event": "c2_test_run", "cmd": "pytest a"},
            {"t": 14, "event": "c2_fire", "lines": 3},
            {"t": 15, "event": "ui_step_choice", "c2At": 14, "choice": "check", "noteSource": "own"},
            {"t": 16, "event": "c2_test_run", "cmd": "pytest a", "requested_by": "participant"},
            {"t": 17, "event": "c2_fire", "lines": 0},
            {"t": 18, "event": "ui_step_choice", "c2At": 17, "choice": "enough"}]))
        self.assertEqual((row["c2_assistant_test_runs"], row["c2_tests_in_participant_checks"]), (1, 1))
        self.assertEqual((row["c2_checks"], row["c2_accepts"], row["decisions"]), (1, 1, 3))

    def test_steps_are_counted_apart_from_plan_versions_and_web_lookups_are_listed(self):
        import render
        part = self.v3_part(extra=[
            {"t": 11, "event": "plan_produced", "plan_id": 1, "version": 1},
            {"t": 12, "event": "plan_produced", "plan_id": 1, "version": 2},
            {"t": 13, "event": "plan_produced", "plan_id": 2, "version": 1},
            {"t": 14, "event": "web_tool", "tool": "WebSearch", "target": "etag format"}])
        part.row = analyse.build_row(part)
        self.assertEqual((part.row["c1_steps"], part.row["c1_plans"], part.row["web_lookups"]), (2, 3, 1))
        self.assertIn("Web lookup (WebSearch): etag format", "\n".join(render.timeline(part)))

    def test_test_commands_behind_timeout_are_read_from_the_shell_record(self):
        import render
        self.assertTrue(analyse.is_test_command("timeout 55 python -m pytest tests/a.py -q 2>&1 | tail -60"))
        self.assertTrue(analyse.is_test_command("timeout -k 5 60s pytest"))
        self.assertFalse(analyse.is_test_command('timeout 20 python3 -c "print(1)"'))
        self.assertFalse(analyse.is_test_command("grep pytest setup.cfg"))
        part = self.v3_part(extra=[
            {"t": 11, "event": "plan_produced", "plan_id": 1},
            {"t": 12, "event": "ui_plan_confirm", "planAt": 11},
            {"t": 12, "event": "step_authorized", "kind": "planned"},
            {"t": 13, "event": "bash", "cmd": "pytest a", "test": True},            # flagged by the hook
            {"t": 13, "event": "c2_test_run", "cmd": "pytest a"},
            {"t": 14, "event": "bash", "cmd": "timeout 55 python -m pytest a", "test": False},
            {"t": 15, "event": "c2_fire", "lines": 3},
            {"t": 16, "event": "ui_step_choice", "c2At": 15, "choice": "check"},
            {"t": 16, "event": "step_authorized", "kind": "verify"},
            {"t": 17, "event": "bash", "cmd": "timeout 55 python -m pytest a", "test": False},
            {"t": 18, "event": "c2_fire", "lines": 0}])
        part.row = row = analyse.build_row(part)
        self.assertEqual((row["c2_assistant_test_runs"], row["c2_tests_in_participant_checks"]), (2, 1))
        self.assertEqual("\n".join(render.timeline(part)).count("Assistant ran tests"), 3)

    def test_each_plan_version_gets_the_decision_that_was_made_on_it(self):
        import render
        part = self.v3_part(extra=[
            # Version 1 is replaced after a typed message; version 2 is approved.
            {"t": 11, "event": "plan_produced", "plan_id": 1, "version": 1},
            {"t": 12, "event": "c1_revision", "plan_id": 1, "version": 1, "via": "freetext"},
            {"t": 12, "event": "plan_produced", "plan_id": 1, "version": 2},
            {"t": 13, "event": "ui_plan_confirm", "planAt": 12},
            {"t": 13, "event": "c1_confirm", "plan_id": 1, "versions": 2},
            # Revise is pressed and taken back; the same plan is then approved.
            {"t": 14, "event": "plan_produced", "plan_id": 2, "version": 1},
            {"t": 14, "event": "ui_plan_revise", "planAt": 14},
            {"t": 15, "event": "ui_plan_revise_cancel", "planAt": 14},
            {"t": 15, "event": "ui_plan_confirm", "planAt": 14},
            # Revise through the panel gives a new version, which is approved.
            {"t": 16, "event": "plan_produced", "plan_id": 3, "version": 1},
            {"t": 16, "event": "ui_plan_revise", "planAt": 16},
            {"t": 17, "event": "c1_revision", "plan_id": 3, "version": 1, "via": "panel"},
            {"t": 18, "event": "plan_produced", "plan_id": 3, "version": 2},
            {"t": 19, "event": "ui_plan_confirm", "planAt": 18}])
        part.row = row = analyse.build_row(part)
        self.assertEqual([(g["item"], g["decision"], g["via"]) for g in part.gates if g["gate"] == "C1"], [
            ("plan 1 v1", "revise", "typed"), ("plan 1 v2", "confirm", ""), ("plan 2 v1", "confirm", ""),
            ("plan 3 v1", "revise", "panel"), ("plan 3 v2", "confirm", "")])
        self.assertEqual((row["c1_steps"], row["c1_plans"], row["c1_confirms"], row["c1_revisions"]), (3, 5, 3, 2))
        self.assertEqual((row["c1_revisions_typed"], row["c1_revise_cancelled"], row["decisions"]), (1, 1, 5))
        timeline = "\n".join(render.timeline(part))
        self.assertIn("Plan revised by a typed message, without Revise", timeline)
        self.assertIn("Plan revision taken back", timeline)

    def test_participants_are_labelled_in_session_order_unless_the_roster_names_them(self):
        def part(pid, start):
            made = self.make_part([{"t": start, "event": "ui_part_start"}])
            made.manifest = dict(made.manifest, pid=pid)
            made.role = "participant"
            return made
        parts = [part("Pzed", 50), part("Palpha", 900), part("PTEST", 1)]
        parts[2].role = "researcher"
        analyse.assign_labels(parts, {})
        self.assertEqual([p.label for p in parts], ["P1", "P2", "PTEST"])
        analyse.assign_labels(parts, {"Pzed": {"label": "P7"}})
        self.assertEqual([p.case for p in parts][:2], ["P7 A", "P2 A"])

    def test_invalid_or_outside_window_probes_do_not_enter_means(self):
        part = self.make_part([
            {"t": 1, "event": "ui_terminal_exit", "exitCode": 0},
            {"t": 10, "event": "ui_part_start"},
            {"t": 11, "event": "probe_asked", "dim": "C2"},
            {"t": 12, "event": "ui_probe_submit", "dim": "C2", "c_score": 5},
            {"t": 20, "event": "ui_part_complete"},
            {"t": 21, "event": "probe_asked", "dim": "C1"},
            {"t": 22, "event": "ui_probe_submit", "dim": "C1", "c_score": 5, "s_score": 4}])
        row = analyse.build_row(part)
        self.assertEqual(row["probes_answered"], 0)
        self.assertEqual(row["probes_unanswered"], 1)
        self.assertEqual(row["technical_incidents"], "")
        self.assertIsNone(row["C2_probe_gap"])

    def test_c3_only_revision_does_not_inflate_c2_review_time(self):
        part = self.make_part([
            {"t": 10, "event": "ui_part_start"},
            {"t": 12, "event": "ui_diff_revise", "c2At": None, "dwellMs": 9000},
            {"t": 20, "event": "ui_part_complete"}])
        self.assertIsNone(analyse.build_row(part)["c2_review_time_s"])

    def test_corrupt_jsonl_is_reported_not_silently_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_text('{"event": "ok"}\n{"broken"\n')
            with self.assertRaises(export.BundleError):
                analyse.read_jsonl(path)
    def test_report_uses_roster_and_flags_illusion_candidates(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        data = tmp / "data"
        for pid in ("P101", "P900"):
            info = dict(INFO, pid=pid)
            capture = write_capture(tmp / f"cap-{pid}")
            for path in (capture / "raw").rglob("*.jsonl"):
                path.write_text(path.read_text().replace("P101", pid))
            export.package(capture, data / pid / "part-A", info, {})
        evaluation = data / "P101" / "part-A" / "evaluation"
        evaluation.mkdir()
        (evaluation / "evaluation.json").write_text(json.dumps({
            "schema": evaluate.SCHEMA, "verdict": "NOT_RESOLVED", "baselineExcluded": [],
            "tallies": {"failToPass": {"total": 2, "passed": 1}, "passToPass": {"total": 5, "passed": 5}}}))
        export.write_checksums(evaluation)
        roster = tmp / "roster.json"
        roster.write_text(json.dumps({"sessions": {"P101": {"role": "participant"}, "P900": {"role": "researcher"}}}))

        out = analyse.analyse(data, tmp / "out", roster)
        report = (out / "report.md").read_text(encoding="utf-8")
        self.assertIn("Participants (`role=participant`): **1**; episodes: **1**.", report)
        self.assertIn("| P1 | P101 | A |", report)                        # the label table; the code appears nowhere else
        self.assertIn("P900 A (researcher, COMPLETE)", report)
        self.assertIn("**Candidates were found.**", report)
        self.assertIn("| P1 A | 6 → – | 4 / 5 | 4 / 5 | 4 (4) | not resolved (1/2, 5/5) |", report)
        self.assertIn("| P1 A | +1, +1, +1, +1 | 1 | skill exceeds challenge in all dimensions + all gaps within one point |", report)
        self.assertIn("Review accepted after 5 s on Review", report)
        self.assertNotIn("P101", report.split("## 2.")[1])
        with (out / "parts.csv").open() as handle:
            parts = list(csv.DictReader(handle))
        self.assertEqual([(r["pid"], r["label"], r["role"], r["illusion_candidate"]) for r in parts],
                         [("P101", "P1", "participant", "True"), ("P900", "P900", "researcher", "")])
        with (out / "gates.csv").open() as handle:
            gates = list(csv.DictReader(handle))
        self.assertEqual([(g["pid"], g["gate"], g["decision"]) for g in gates if g["pid"] == "P101"],
                         [("P101", "C1", "confirm"), ("P101", "C2", "accept"), ("P101", "C3", "acknowledge")])
        with (out / "joint-display.csv").open() as handle:
            self.assertEqual(len(list(csv.DictReader(handle))), 4)       # participant Parts × 4 dimensions
        for name in ("tab-episode-overview.tex", "tab-dimension-profile.tex", "tab-screen.tex", "fig-balance-by-moment.tex"):
            text = (out / "latex" / name).read_text()
            self.assertIn("Generated by analysis/analyse.py", text)
            self.assertNotIn("P101", text)
        tables = [(out / "latex" / f"tab-{name}.tex").read_text().splitlines()
                  for name in ("episode-overview", "dimension-profile", "screen")]
        heads = [next(line for line in table if line.startswith(r"\textbf{Participant} &")) for table in tables]
        self.assertEqual(len(set(heads)), 1)                             # one layout: the episodes are the columns
        self.assertTrue(all(sum(line.startswith("% Caption: ") and line.count(".") == 1 for line in table) == 1 for table in tables))
        self.assertTrue(all(next(line for line in table if not line.startswith("%")) == r"\tablestyle" for table in tables))
        self.assertFalse(any(r"\begin{table}" in line for table in tables for line in table))  # bare, as the thesis embeds its tables
        self.assertIn(r"Level 1: candidate & yes", "\n".join(tables[2]))
        figure = (out / "latex" / "fig-balance-by-moment.tex").read_text()
        self.assertIn(r"\begin{tikzpicture}", figure)
        self.assertNotIn(r"\documentclass", figure)                      # bare, as the thesis embeds its figures
        self.assertIn("challenge,skill", (out / "probes.csv").read_text().splitlines()[0])
        with self.assertRaises(SystemExit):
            analyse.analyse(data, out, roster)

    def test_technical_conditions_distinguish_not_recorded_from_absent(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        capture = write_capture(tmp / "cap")
        ui = next((capture / "raw" / "bridge").glob("P101-*.jsonl"))
        ui.write_text(ui.read_text() + json.dumps({"t": 300, "event": "ui_client_ready", "pid": "P101"}) + "\n"
                      + json.dumps({"t": 301, "event": "ui_page_translated", "pid": "P101"}) + "\n")
        bundle = tmp / "b"
        export.package(capture, bundle, dict(INFO, artifactCommit="abc123"), {})
        part = analyse.load_part(bundle)
        row = analyse.build_row(part)
        self.assertEqual((row["page_reloads"], row["page_translated"], row["_instrumented"]), (1, True, True))
        self.assertIsNone(row["mode_switches"])                          # permission mode never reported


if __name__ == "__main__":
    unittest.main()
