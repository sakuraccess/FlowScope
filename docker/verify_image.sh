#!/usr/bin/env bash
# Smoke-check a built study image:   bash docker/verify_image.sh IMAGE [CLAUDE_CODE_VERSION [TASK]]
#
# Confirms the participant runtime is complete and that no researcher-only
# evaluation material (meta.json fields, official test files) is inside.
set -euo pipefail
cd "$(dirname "$0")/.."

image=${1:?usage: bash docker/verify_image.sh IMAGE [CLAUDE_CODE_VERSION [TASK]]}
expected_version=${2:-2.1.212}
expected_task=${3:-}
label() { docker image inspect --format "{{ index .Config.Labels \"$1\" }}" "$image"; }

instance=$(label flowscope.instance-id)
version=$(label flowscope.claude-code-version)
meta="datasets/instances/$instance/meta.json"
[[ -n "$instance" && -f "$meta" ]] || { echo "$image has no known flowscope.instance-id label." >&2; exit 1; }
[[ -z "$expected_task" || "$instance" == "$expected_task" ]] || { echo "$image holds $instance, expected $expected_task." >&2; exit 1; }
[[ "$version" == "$expected_version" ]] || { echo "$image has Claude Code $version, expected $expected_version." >&2; exit 1; }

# Only the names of the official test files leave the host, so the check can
# assert that nothing participant-visible mentions them.
forbidden=$(python3 -c 'import json,sys; print("\n".join(json.load(open(sys.argv[1]))["targeted_test_files"]))' "$meta")

docker run --rm --platform linux/amd64 -e EXPECTED="$expected_version" -e FORBIDDEN="$forbidden" \
  --entrypoint bash "$image" -lc '
set -euo pipefail
test "$(id -u)" -ne 0
test "$(pwd)" = /testbed
for f in TASK.md .claude/hooks/flowscope.py .claude/settings.json .claude/output-styles/flowscope.md \
         /flowscope/app/server.py /flowscope/app/dist/index.html; do test -f "$f"; done
test -w /flowscope/data && test -z "$(ls -A /flowscope/data)"
test "$(git rev-parse study-start)" = "$(git rev-parse HEAD)"
test -z "$(git status --porcelain)" && test -z "$(git remote)"
case "$(claude --version)" in "$EXPECTED"*) ;; *) echo "wrong Claude Code version" >&2; exit 1 ;; esac
node_major=$(node --version | sed "s/^v//; s/\..*//"); test "$node_major" -ge 22
for f in .claude/flowscope .claude/tests .claude/settings.local.json /testbed/meta.json /flowscope/app/meta.json; do
  test ! -e "$f"
done
python3 - <<"PY"
import json, os
from pathlib import Path
settings = json.load(open(".claude/settings.json"))
assert settings["outputStyle"] == "FlowScope" and settings["permissions"]["defaultMode"] == "manual"
assert "env" not in settings
tokens = ["FAIL_TO_PASS", "PASS_TO_PASS", "gold_patch", "test_patch"]
tokens += [t for t in os.environ["FORBIDDEN"].splitlines() if t]
files = [Path("TASK.md"), *[p for p in Path("/flowscope/app/dist").rglob("*") if p.is_file()]]
for path in files:
    text = path.read_text(encoding="utf-8", errors="replace")
    leaked = [t for t in tokens if t in text]
    assert not leaked, f"{path} exposes researcher-only metadata: {leaked}"
PY
'
echo "Verified $image ($instance, Claude Code $version)."
