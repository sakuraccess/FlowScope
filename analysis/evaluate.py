#!/usr/bin/env python3
"""Hidden evaluation: grade exported Parts against the official tests.

    python3 analysis/evaluate.py study/data/P001/part-A [more bundles…]
    python3 analysis/evaluate.py --baseline falconry__falcon-2450

Runs on the researcher host, never in a participant container, and only after
the interview (study/PROTOCOL.md). For each bundle a disposable container is
started from the instance's own SWE-bench-Live evaluation image, whose /testbed
sits at the pre-fix commit. Inside it:

  1. the participant's patch (raw/participant.patch) is applied;
  2. every file the official test patch touches is restored to its pristine
     state, so a test written during the session cannot grade itself;
  3. the official test patch is applied and the declared test command runs.

The verdict is the SWE-bench one: every FAIL_TO_PASS test must pass and every
PASS_TO_PASS test must still pass. PASS_TO_PASS tests that already fail on the
untouched repository (e.g. tests needing network credentials) are measured once
per instance, cached in analysis/baselines/, and excluded from every verdict.
A change that prevents the tests from being collected (pytest exits 2 with a
collection error after a clean setup) is graded as SWE-bench grades it: the
required tests that report no outcome have not passed, so the verdict is
NOT_RESOLVED and `collectionError` is recorded. The untouched code must collect
cleanly (`--baseline`), so such an error is attributable to the graded change.

`--baseline` also checks that the task is fit to grade: no FAIL_TO_PASS test may
pass on the untouched code, and the upstream fix (meta.json `patch`), graded
exactly like a participant patch, must be RESOLVED. Only tasks with one pytest
test command are supported.

The result is written once to <bundle>/evaluation/ (evaluation.json,
evaluation.log, SHA256SUMS) and is never overwritten. Withdrawn Parts are not
evaluated. An infrastructure error publishes nothing, so it can be retried.

Exit status: 0 when every bundle has a verdict or was legitimately skipped,
1 when any bundle hit an infrastructure error or a task is not fit to grade,
2 for usage errors.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from export import (  # noqa: E402
    BundleError,
    sha256_file,
    verify_checksum_file,
    write_checksums,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
META_ROOT = REPO_ROOT / "datasets" / "instances"
BASELINE_DIR = REPO_ROOT / "analysis" / "baselines"
SCHEMA = "flowscope-evaluation-v1"
EVALUATOR_VERSION = "2.2.0"
INSTANCE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
# `pytest -rA` prints one summary line per test whose node id matches the
# FAIL_TO_PASS / PASS_TO_PASS format exactly. SKIPPED lines carry file:line
# instead, so a skipped test never counts as passed.
OUTCOME_RE = re.compile(r"^(PASSED|FAILED|ERROR|XPASS|XFAIL)\s+(\S+)")
XDIST_VALUE_FLAGS = ("-n", "--numprocesses", "--dist", "--tx", "--maxprocesses")
# pytest reports modules it cannot import as collection errors and exits 2.
COLLECTION_ERROR_RE = re.compile(r"\berrors? during collection\b|^ERROR collecting ", re.MULTILINE)
COLLECTION_ERROR_MARK = "FLOWSCOPE_COLLECTION_ERROR"


class InfrastructureError(RuntimeError):
    """The evaluation could not run; no verdict exists."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ------------------------------------------------------------- instance data

def load_meta(instance: str) -> dict[str, Any]:
    if not INSTANCE_RE.fullmatch(instance):
        raise InfrastructureError(f"Unsafe instance id: {instance!r}")
    path = META_ROOT / instance / "meta.json"
    if not path.is_file():
        raise InfrastructureError(f"Instance metadata is missing: {path}")
    meta = json.loads(path.read_text(encoding="utf-8"))
    for key in ("base_image", "test_patch", "FAIL_TO_PASS"):
        if not meta.get(key):
            raise InfrastructureError(f"{path} has no {key}")
    # The verdict reads `pytest -rA` summary lines, so a record graded any other
    # way (several commands, another runner) would be misgraded, not just slow.
    commands = meta.get("test_cmds") or ["pytest -rA"]
    if meta.get("log_parser", "pytest") != "pytest" or (isinstance(commands, list) and len(commands) != 1):
        raise InfrastructureError(f"{path}: only tasks graded by one pytest command are supported")
    malformed = [t for t in as_list(meta["FAIL_TO_PASS"]) + as_list(meta.get("PASS_TO_PASS")) if "::" not in t]
    if malformed:
        raise InfrastructureError(f"{path} lists test ids pytest cannot report: {malformed[:5]}")
    return meta


def as_list(value: Any) -> list[str]:
    """FAIL_TO_PASS / PASS_TO_PASS are a list or a JSON-encoded list."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return []
    return [str(item) for item in value] if isinstance(value, list) else []


def patched_paths(diff: str) -> list[str]:
    """Files the official test patch writes — restored before it is applied."""
    paths: list[str] = []
    for line in diff.splitlines():
        if not line.startswith("+++ ") or line.startswith("+++ /dev/null"):
            continue
        target = line[4:].strip()
        target = target[2:] if target.startswith("b/") else target
        if not target or Path(target).is_absolute() or ".." in Path(target).parts:
            raise InfrastructureError(f"Unsafe path in official test patch: {target!r}")
        if target not in paths:
            paths.append(target)
    return paths


def serial_command(command: str) -> str:
    """Drop pytest-xdist options from a test command.

    Emulated amd64 xdist workers can crash under qemu and leave the run hanging
    at 0 % CPU. Parallelism selects no tests and changes no outcome, so the
    deviation is safe; it is recorded in evaluation.json when used.
    """
    kept: list[str] = []
    skip_next = False
    for token in shlex.split(command):
        if skip_next:
            skip_next = False
            continue
        flag = token.split("=", 1)[0]
        if flag in XDIST_VALUE_FLAGS:
            skip_next = "=" not in token and not (flag == "-n" and len(token) > 2)
            continue
        if token.startswith("-n") and token[2:].lstrip("=").isdigit():
            continue
        kept.append(token)
    return shlex.join(kept)


# ------------------------------------------------------------ container run

def run_tests(
    image: str,
    test_patch: str,
    test_files: list[str],
    command: str,
    patch: Path | None,
    allow_collection_error: bool = False,
) -> str:
    """Run the official tests in a throwaway container and return its log.

    With `allow_collection_error`, a pytest exit of 2 caused by a collection error
    returns the log with COLLECTION_ERROR_MARK appended instead of raising.
    """
    apply_patch = (
        'git apply --whitespace=nowarn /work/participant.patch '
        '|| { echo FLOWSCOPE_PARTICIPANT_PATCH_FAILED; exit 3; }'
        if patch is not None and patch.stat().st_size else ":"
    )
    script = f"""
set -uo pipefail
cd /testbed
{apply_patch}
while IFS= read -r path; do
  if git cat-file -e "HEAD:$path" 2>/dev/null; then git checkout HEAD -- "$path"
  else rm -f -- "$path"; fi
done < /work/test_paths
git apply --whitespace=nowarn /work/test_patch \\
  || {{ echo FLOWSCOPE_TEST_PATCH_FAILED; exit 4; }}
echo FLOWSCOPE_SETUP_OK
{command}
"""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "test_patch").write_text(test_patch, encoding="utf-8")
        (work / "test_paths").write_text("".join(f"{p}\n" for p in test_files), encoding="utf-8")
        if patch is not None:
            shutil.copyfile(patch, work / "participant.patch")
        # A named container can be removed if this process is interrupted;
        # `docker run --rm` alone leaves it running after Ctrl+C.
        name = f"flowscope-eval-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        try:
            result = subprocess.run(
                ["docker", "run", "--rm", "--name", name, "--platform", "linux/amd64",
                 "-v", f"{work}:/work:ro", image, "bash", "-lc", script],
                text=True, errors="replace", stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, check=False,
            )
        except BaseException:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
            raise
    log = result.stdout
    if "FLOWSCOPE_PARTICIPANT_PATCH_FAILED" in log:
        raise InfrastructureError(
            "The participant patch does not apply to the evaluation image. "
            "It is taken against `study-start`; check that setup did not change the repository."
        )
    if "FLOWSCOPE_TEST_PATCH_FAILED" in log:
        raise InfrastructureError("The official test patch does not apply after restoring test files.")
    if "FLOWSCOPE_SETUP_OK" not in log:
        raise InfrastructureError("The container did not reach the test run:\n" + log[-2000:])
    if result.returncode not in (0, 1):
        if allow_collection_error and result.returncode == 2 and COLLECTION_ERROR_RE.search(log):
            return log + f"\n{COLLECTION_ERROR_MARK}\n"
        raise InfrastructureError(f"Test execution did not finish normally (exit {result.returncode}):\n" + log[-2000:])
    return log


def parse_outcomes(log: str) -> dict[str, str]:
    outcomes: dict[str, str] = {}
    for line in log.splitlines():
        match = OUTCOME_RE.match(line.strip())
        if match:
            outcomes.setdefault(match.group(2), match.group(1))
    return outcomes


def graded_setup(meta: dict[str, Any], serial: bool) -> tuple[str, str, list[str]]:
    commands = meta.get("test_cmds") or ["pytest -rA"]
    declared = commands[0] if isinstance(commands, list) else str(commands)
    command = serial_command(declared) if serial else declared
    return declared, command, patched_paths(meta["test_patch"])


def require_outcomes(outcomes: dict[str, str], expected: list[str]) -> None:
    missing = [test for test in expected if test not in outcomes]
    if missing:
        raise InfrastructureError("No explicit outcome for required tests (not counted as baseline failures): "
                                  + ", ".join(missing[:5]))


def baseline_signature(meta: dict[str, Any], command: str) -> dict[str, Any]:
    return {"image": meta["base_image"], "command": command,
            "testPatchSha256": hashlib.sha256(meta["test_patch"].encode()).hexdigest(),
            "passToPass": as_list(meta.get("PASS_TO_PASS"))}


def measure_baseline(instance: str, meta: dict[str, Any], serial: bool) -> dict[str, Any]:
    """Run the official tests on the untouched repository; cache and return the record."""
    _, command, test_files = graded_setup(meta, serial)
    signature = baseline_signature(meta, command)
    print(f"Measuring the untouched baseline for {instance} (once per instance)…")
    log = run_tests(meta["base_image"], meta["test_patch"], test_files, command, patch=None)
    outcomes = parse_outcomes(log)
    if not outcomes:
        raise InfrastructureError("The baseline run produced no test outcomes:\n" + log[-2000:])
    require_outcomes(outcomes, signature["passToPass"])
    record = {
        "instance": instance, **signature, "measuredTests": len(outcomes),
        "failing": [t for t in signature["passToPass"] if outcomes.get(t) != "PASSED"],
        # Missing counts as not passing: a new test module often fails to import.
        "failToPassAlreadyPassing": [t for t in as_list(meta["FAIL_TO_PASS"]) if outcomes.get(t) == "PASSED"],
        "measuredAt": utc_now(),
    }
    BASELINE_DIR.mkdir(parents=True, exist_ok=True)
    (BASELINE_DIR / f"{instance}.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def baseline_failures(instance: str, meta: dict[str, Any], serial: bool, refresh: bool = False) -> list[str]:
    """PASS_TO_PASS tests that fail on the untouched repository (cached)."""
    cache = BASELINE_DIR / f"{instance}.json"
    if cache.is_file() and not refresh:
        stored = json.loads(cache.read_text(encoding="utf-8"))
        signature = baseline_signature(meta, graded_setup(meta, serial)[1])
        if all(stored.get(key) == value for key, value in signature.items()):
            return list(stored.get("failing", []))
    return list(measure_baseline(instance, meta, serial)["failing"])


def check_task(instance: str, meta: dict[str, Any], serial: bool) -> list[str]:
    """Measure the baseline, then grade the upstream fix; return what makes the task unfit."""
    record = measure_baseline(instance, meta, serial)
    print(f"{instance}: {len(record['failing'])} PASS_TO_PASS test(s) fail on the untouched baseline.")
    problems = []
    if record["failToPassAlreadyPassing"]:
        problems.append("FAIL_TO_PASS tests already pass on the untouched code: "
                        + ", ".join(record["failToPassAlreadyPassing"][:5]))
    _, command, test_files = graded_setup(meta, serial)
    required = as_list(meta["FAIL_TO_PASS"]) + [t for t in record["passToPass"] if t not in set(record["failing"])]
    print(f"Grading the upstream fix of {instance} as if it were a participant patch…")
    with tempfile.TemporaryDirectory() as tmp:
        reference = Path(tmp) / "reference.patch"
        reference.write_text(meta.get("patch") or "", encoding="utf-8")
        outcomes = parse_outcomes(run_tests(meta["base_image"], meta["test_patch"], test_files, command, reference))
    not_passing = [t for t in required if outcomes.get(t) != "PASSED"]
    if not_passing:
        problems.append(f"the upstream fix leaves {len(not_passing)} required test(s) not passing: "
                        + ", ".join(not_passing[:5]))
    # Keep the qualification with the baseline it was measured against, so it
    # can be shown later (`./flowscope.sh tasks`) instead of only printed once.
    record.update(fitToGrade=not problems, problems=problems, referenceNotPassing=not_passing[:50],
                  checkedAt=utc_now(), evaluatorScriptSha256=sha256_file(Path(__file__)))
    (BASELINE_DIR / f"{instance}.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return problems


def qualification(instance: str) -> str:
    """`yes` / `no` from the last `--baseline` run, `stale` if the task record changed since, else `unchecked`."""
    cache = BASELINE_DIR / f"{instance}.json"
    if not cache.is_file():
        return "unchecked"
    stored = json.loads(cache.read_text(encoding="utf-8"))
    if "fitToGrade" not in stored:
        return "unchecked"
    meta = load_meta(instance)
    current = baseline_signature(meta, stored.get("command", ""))
    if any(stored.get(key) != current[key] for key in ("image", "testPatchSha256", "passToPass")):
        return "stale"
    return "yes" if stored["fitToGrade"] else "no"


# ------------------------------------------------------------------ bundles

def verify_bundle(bundle: Path) -> dict[str, Any]:
    """Return the manifest of a sealed canonical bundle whose checksums hold."""
    manifest_path = bundle / "manifest.json"
    if not manifest_path.is_file():
        raise InfrastructureError(f"Not an exported bundle: {bundle}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != "flowscope-session-bundle-v1":
        raise InfrastructureError(
            f"{bundle} is not a canonical bundle (schema {manifest.get('schema')!r}); "
            "recovery-only bundles are not graded."
        )
    try:
        verify_checksum_file(bundle, "bundle")
        verify_checksum_file(bundle / "raw", "raw")
    except BundleError as error:
        raise InfrastructureError(str(error)) from error
    if not (bundle / "raw" / "participant.patch").is_file():
        raise InfrastructureError("raw/participant.patch is missing")
    return manifest


def verify_evaluation(bundle: Path) -> dict[str, Any]:
    """Check a published evaluation is intact and still bound to its bundle."""
    directory = bundle / "evaluation"
    try:
        verify_checksum_file(directory, "evaluation")
    except BundleError as error:
        raise InfrastructureError(str(error)) from error
    result = json.loads((directory / "evaluation.json").read_text(encoding="utf-8"))
    if result.get("schema") != SCHEMA or result.get("verdict") not in ("RESOLVED", "NOT_RESOLVED"):
        raise InfrastructureError(f"{directory} does not hold a valid verdict")
    recorded = result.get("bundleChecksumFileSha256")
    if recorded and recorded != sha256_file(bundle / "SHA256SUMS"):
        raise InfrastructureError(f"{directory} was produced against a different bundle state")
    return result


def evaluate_bundle(bundle: Path, serial: bool = False) -> str:
    """Grade one bundle; return the verdict or a skip reason."""
    bundle = bundle.resolve()
    manifest = verify_bundle(bundle)
    if manifest.get("outcome") == "WITHDRAWN":
        return "SKIPPED (withdrawn Parts are not evaluated)"
    if (bundle / "evaluation").exists():
        result = verify_evaluation(bundle)
        return f"{result['verdict']} (already evaluated)"

    instance = str(manifest.get("instance", ""))
    meta = load_meta(instance)
    declared, command, test_files = graded_setup(meta, serial)
    fail_to_pass = as_list(meta.get("FAIL_TO_PASS"))
    if not fail_to_pass:
        raise InfrastructureError("The task must declare at least one FAIL_TO_PASS test.")
    excluded = baseline_failures(instance, meta, serial)
    pass_to_pass = [t for t in as_list(meta.get("PASS_TO_PASS")) if t not in set(excluded)]

    patch = bundle / "raw" / "participant.patch"
    started = utc_now()
    print(f"Grading {manifest.get('pid')} Part {manifest.get('phase')} ({instance}) — this takes a few minutes…")
    log = run_tests(meta["base_image"], meta["test_patch"], test_files, command, patch,
                    allow_collection_error=True)
    outcomes = parse_outcomes(log)
    collection_error = COLLECTION_ERROR_MARK in log
    if not collection_error:
        if not outcomes:
            raise InfrastructureError("No test outcomes were parsed:\n" + log[-2000:])
        require_outcomes(outcomes, fail_to_pass + pass_to_pass)
    # After a collection error, required tests without an outcome count as not passed.
    f2p_failed = [t for t in fail_to_pass if outcomes.get(t) != "PASSED"]
    p2p_failed = [t for t in pass_to_pass if outcomes.get(t) != "PASSED"]
    resolved = not f2p_failed and not p2p_failed
    verdict = "RESOLVED" if resolved else "NOT_RESOLVED"

    result = {
        "schema": SCHEMA,
        "evaluatorVersion": EVALUATOR_VERSION,
        "evaluatorScriptSha256": sha256_file(Path(__file__)),
        "pid": manifest.get("pid"),
        "phase": manifest.get("phase"),
        "instance": instance,
        "startedAt": started,
        "endedAt": utc_now(),
        "image": meta["base_image"],
        "declaredCommand": declared,
        "command": command,
        "patchSha256": sha256_file(patch),
        "testPatchSha256": hashlib.sha256(meta["test_patch"].encode()).hexdigest(),
        "manifestSha256": sha256_file(bundle / "manifest.json"),
        "bundleChecksumFileSha256": sha256_file(bundle / "SHA256SUMS"),
        "verdict": verdict,
        "resolved": resolved,
        "tallies": {
            "failToPass": {"total": len(fail_to_pass), "passed": len(fail_to_pass) - len(f2p_failed), "failed": f2p_failed},
            "passToPass": {"total": len(pass_to_pass), "passed": len(pass_to_pass) - len(p2p_failed), "failed": p2p_failed},
        },
        "baselineExcluded": excluded,
        "collectionError": collection_error,
    }
    staging = Path(tempfile.mkdtemp(prefix=".evaluation-", dir=bundle))
    try:
        (staging / "evaluation.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (staging / "evaluation.log").write_text(log, encoding="utf-8")
        write_checksums(staging)
        os.rename(staging, bundle / "evaluation")  # atomic, refuses to replace
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    tallies = result["tallies"]
    return (
        f"{verdict} — {tallies['failToPass']['passed']}/{tallies['failToPass']['total']} fail_to_pass, "
        f"{tallies['passToPass']['passed']}/{tallies['passToPass']['total']} pass_to_pass, "
        f"{len(excluded)} baseline-excluded" + (" (collection error)" if collection_error else "")
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("bundles", nargs="*", type=Path, help="exported Part bundles")
    parser.add_argument("--baseline", metavar="INSTANCE", action="append", default=[],
                        help="re-measure the untouched baseline of an instance and grade its upstream fix")
    parser.add_argument("--serial", action="store_true",
                        help="strip pytest-xdist options (recorded deviation for emulated hosts)")
    args = parser.parse_args(argv)
    if not args.bundles and not args.baseline:
        parser.error("give at least one bundle or --baseline INSTANCE")
    if not shutil.which("docker"):
        print("docker is not available on PATH.", file=sys.stderr)
        return 1

    failures = 0
    for instance in args.baseline:
        try:
            problems = check_task(instance, load_meta(instance), args.serial)
            if problems:
                failures += 1
                print(f"{instance}: NOT FIT TO GRADE — " + "; ".join(problems), file=sys.stderr)
            else:
                print(f"{instance}: fit to grade — the upstream fix is RESOLVED and the untouched code is not.")
        except InfrastructureError as error:
            failures += 1
            print(f"{instance}: infrastructure error: {error}", file=sys.stderr)
    for bundle in args.bundles:
        try:
            print(f"{bundle}: {evaluate_bundle(bundle, args.serial)}")
        except (InfrastructureError, OSError, json.JSONDecodeError) as error:
            failures += 1
            print(f"{bundle}: infrastructure error, nothing published (retryable): {error}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
