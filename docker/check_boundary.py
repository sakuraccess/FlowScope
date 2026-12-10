#!/usr/bin/env python3
"""Fail if researcher-only instance metadata reaches participant artifacts."""

from __future__ import annotations

import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APP_SOURCE = ROOT / "app" / "src"
APP_DIST = ROOT / "app" / "dist"
INSTANCE_ROOT = ROOT / "datasets" / "instances"

RESEARCHER_METADATA_KEYS = {
    "FAIL_TO_PASS",
    "PASS_TO_PASS",
    "gold_patch",
    "targeted_test_files",
    "test_patch",
}
TEXT_SUFFIXES = {".css", ".html", ".js", ".json", ".md", ".ts", ".tsx"}


def text_files(root: Path):
    if not root.exists():
        raise SystemExit(f"Required participant artifact is missing: {root}")
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES:
            yield path


def packaged_metadata() -> tuple[list[Path], set[str]]:
    metadata = sorted(INSTANCE_ROOT.glob("*/meta.json"))
    if not metadata:
        raise SystemExit(
            "Formal image preparation requires local researcher-controlled "
            "metadata at datasets/instances/*/meta.json. Configure these files "
            "before running this gate; do not create them from TASK.md."
        )
    targeted_paths: set[str] = set()
    for path in metadata:
        value = json.loads(path.read_text(encoding="utf-8"))
        targets = value.get("targeted_test_files") or []
        if isinstance(targets, str):
            targets = [targets]
        targeted_paths.update(str(item) for item in targets if str(item).strip())
    return metadata, targeted_paths


def check_ui(targeted_paths: set[str]) -> None:
    forbidden = RESEARCHER_METADATA_KEYS | targeted_paths
    leaks: list[str] = []
    for root in (APP_SOURCE, APP_DIST):
        for path in text_files(root):
            text = path.read_text(encoding="utf-8", errors="replace")
            for token in forbidden:
                if token and token in text:
                    leaks.append(f"{path.relative_to(ROOT)} contains {token!r}")
    if leaks:
        raise SystemExit(
            "Participant UI contains researcher-only instance metadata:\n  "
            + "\n  ".join(leaks)
        )


def check_task_sheets() -> None:
    leaks: list[str] = []
    for path in sorted(INSTANCE_ROOT.glob("*/TASK.md")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for token in RESEARCHER_METADATA_KEYS:
            if token in text:
                leaks.append(f"{path.relative_to(ROOT)} contains {token!r}")
    if leaks:
        raise SystemExit(
            "Participant task sheet contains researcher-only instance metadata:\n  "
            + "\n  ".join(leaks)
        )


def check_image_inputs() -> None:
    dockerignore = ROOT / ".dockerignore"
    patterns = [
        line.strip()
        for line in dockerignore.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if "**" not in patterns or "!datasets/instances/*/TASK.md" not in patterns:
        raise SystemExit(".dockerignore must use a deny-by-default TASK.md-only instance whitelist.")
    forbidden_patterns = [
        pattern
        for pattern in patterns
        if pattern.startswith("!") and ("meta.json" in pattern or "catalogs" in pattern)
    ]
    if forbidden_patterns:
        raise SystemExit(f".dockerignore exposes researcher metadata: {forbidden_patterns}")

    dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    copy_lines = "\n".join(
        line.strip()
        for line in dockerfile.splitlines()
        if re.match(r"^\s*COPY(?:\s|$)", line)
    )
    # Any locally retained archive may contain researcher-only instance data, and
    # study/ holds the release gates; neither may ever be copied into a
    # participant image.
    for token in (
        "meta.json", "datasets/catalogs", "analysis/", "testing/",
        "study-data/", "study/", "_archive",
    ):
        if token in copy_lines:
            raise SystemExit(f"Study image COPY includes researcher-only path: {token}")
    exposed = [
        pattern for pattern in patterns
        if pattern.startswith("!") and ("_archive" in pattern or "study/" in pattern)
    ]
    if exposed:
        raise SystemExit(f".dockerignore exposes researcher-only paths: {exposed}")


def main() -> int:
    metadata, targeted_paths = packaged_metadata()
    check_ui(targeted_paths)
    check_task_sheets()
    check_image_inputs()
    print(
        "Participant visibility boundary passed: "
        f"{len(metadata)} instance metadata files remain host-only, and "
        f"{len(targeted_paths)} researcher-only test paths are not hard-coded "
        "into the participant UI."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
