#!/usr/bin/env bash
# FlowScope — one command per stage of the study (in order):
#
#   ./flowscope.sh prepare [TASK…]         run checks, build/rebuild and verify the selected images
#   ./flowscope.sh baseline [TASK…]        re-measure untouched code and verify the upstream fix
#   ./flowscope.sh run PID A|B [--task TASK] [--port N] [--no-browser]
#   ./flowscope.sh researcher PID A|B release|end REASON
#                                          recover a running Part from a second terminal:
#                                          release the stuck decision, or end the Part
#                                          (the questionnaire still opens); both are recorded
#   ./flowscope.sh export PID A|B          seal the stopped Part into study/data/PID/part-X
#   ./flowscope.sh verify [PATH]           check the checksums of every bundle (default study/data)
#   ./flowscope.sh evaluate PID [A|B]      hidden evaluation (only after the last interview)
#   ./flowscope.sh analyse [--out DIR]     report, CSVs, LaTeX tables and figures → analysis/outputs/
#
#   ./flowscope.sh tasks                   list tasks, Part defaults, images and qualification
#   ./flowscope.sh check                   run every automated test
#   ./flowscope.sh recover-patch PID A|B   rebuild participant.patch if the bridge crashed
#
# TASK is a folder of datasets/instances/. Without TASK, prepare and baseline use
# both Parts' defaults and run uses its Part's default; --task is for pilot tests.
# prepare builds images from the committed code; run never updates an image.
# What to do around each step: study/RUNBOOK.md.
set -euo pipefail
cd "$(dirname "$0")"

CLAUDE_CODE_VERSION=2.1.212
PART_A=falconry__falcon-2450      # each Part's default task; fixed order, not counterbalanced (study/PROTOCOL.md)
PART_B=deepset-ai__haystack-9688

die() { echo "flowscope: $*" >&2; exit 1; }
default_task() { case "$1" in A) echo "$PART_A" ;; B) echo "$PART_B" ;; *) die "PART must be A or B" ;; esac; }
check_task() {
  [[ "$1" =~ ^[A-Za-z0-9_.-]+$ && -f "datasets/instances/$1/meta.json" ]] || die "unknown task '$1' (see ./flowscope.sh tasks)"
}
image_of() { echo "flowscope-study-${1##*__}" | tr '[:upper:]' '[:lower:]'; }
check_pid() { [[ "$1" =~ ^[A-Za-z0-9_-]{1,32}$ ]] || die "PID must be 1-32 letters, digits, '-' or '_'"; }
need() { for c in "$@"; do command -v "$c" >/dev/null || die "missing required command: $c"; done; }

cmd_check() {
  need python3 npm
  echo "== Instrument hooks";   PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s instrument/tests
  echo "== Analysis pipeline";  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s analysis/tests
  echo "== Bridge server";      (cd app && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests)
  echo "== Participant UI"
  (cd app && { [[ -d node_modules ]] || npm ci; } && npm run build && npm run lint && npm run test:frontend)
  echo "== Participant boundary"; python3 docker/check_boundary.py
}

cmd_prepare() {
  need docker git
  [[ $# -gt 0 ]] || set -- "$PART_A" "$PART_B"
  for task in "$@"; do check_task "$task"; done
  docker info >/dev/null 2>&1 || die "Docker is not running"
  [[ -z "$(git status --porcelain)" ]] || die "commit the intended changes locally first (no push needed); do not stash changes you want in the image. See study/RUNBOOK.md"
  cmd_check
  local record="study/data/releases/$(date -u +%Y%m%dT%H%M%SZ).txt"
  mkdir -p "$(dirname "$record")" && chmod 700 study/data
  { echo "git_commit=$(git rev-parse HEAD)"; echo "claude_code_version=$CLAUDE_CODE_VERSION"
    echo "workflow_version=$(sed -n 's/^WORKFLOW_VERSION = "\(.*\)"$/\1/p' instrument/hooks/flowscope.py)"
    echo "part_a=$PART_A"; echo "part_b=$PART_B"
    echo "ui_bundle_sha256=$(cd app/dist && find . -type f | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -d' ' -f1)"
  } > "$record"
  for task in "$@"; do
    local image base
    image=$(image_of "$task")
    base=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["base_image"])' "datasets/instances/$task/meta.json")
    echo "== Building $image from $base"
    docker pull --platform linux/amd64 "$base" || docker image inspect "$base" >/dev/null || die "cannot obtain $base"
    docker build --platform linux/amd64 -f docker/Dockerfile -t "$image" \
      --build-arg BASE_IMAGE="$base" --build-arg INSTANCE_ID="$task" \
      --build-arg CLAUDE_CODE_VERSION="$CLAUDE_CODE_VERSION" --build-arg GIT_COMMIT="$(git rev-parse HEAD)" .
    bash docker/verify_image.sh "$image" "$CLAUDE_CODE_VERSION" "$task"
    echo "image_${task}=$image $(docker image inspect --format '{{.Id}}' "$image")" >> "$record"
  done
  echo "Study images ready for: $*. Release record: $record"
}

cmd_baseline() {
  local args=() tasks=0
  for arg in "$@"; do
    case "$arg" in --*) args+=("$arg") ;; *) check_task "$arg"; args+=(--baseline "$arg"); tasks=1 ;; esac
  done
  [[ $tasks == 1 ]] || args+=(--baseline "$PART_A" --baseline "$PART_B")
  python3 analysis/evaluate.py "${args[@]}"
}

cmd_tasks() {
  local docker_up=0
  if docker info >/dev/null 2>&1; then docker_up=1; fi
  printf '%-30s %-8s %-8s %-10s %s\n' TASK DEFAULT IMAGE QUALIFIED "REPOSITORY (KIND)"
  for meta in datasets/instances/*/meta.json; do
    local task default=- image="?"
    task=$(basename "$(dirname "$meta")")
    case "$task" in "$PART_A") default="Part A" ;; "$PART_B") default="Part B" ;; esac
    if [[ $docker_up == 1 ]]; then
      if docker image inspect "$(image_of "$task")" >/dev/null 2>&1; then image=built; else image=missing; fi
    fi
    printf '%-30s %-8s %-8s %-10s %s\n' "$task" "$default" "$image" \
      "$(python3 -c 'import sys; sys.path.insert(0, "analysis"); import evaluate; print(evaluate.qualification(sys.argv[1]))' "$task")" \
      "$(python3 -c 'import json,sys; m=json.load(open(sys.argv[1])); print(m["repo"], "(" + m.get("task_category", "?") + ")")' "$meta")"
  done
  if [[ $docker_up == 0 ]]; then echo "(Docker is not running: image status unknown.)"; fi
  echo "IMAGE built = the image exists, not that it holds the current code. QUALIFIED comes from ./flowscope.sh baseline."
}

cmd_run() {
  local pid=${1:-} part=${2:-}; shift 2 || die "usage: ./flowscope.sh run PID A|B [--task TASK] [--port N] [--no-browser]"
  check_pid "$pid"
  local task image port=8765 browser=1 status=0 name="study-${pid}-part${part}"
  task=$(default_task "$part")
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --task|--port) [[ $# -ge 2 ]] || die "$1 needs a value"
                     if [[ $1 == --task ]]; then task=$2; else port=$2; fi; shift 2 ;;
      --no-browser) browser=0; shift ;;
      *) die "unknown option $1" ;;
    esac
  done
  check_task "$task"; image=$(image_of "$task")
  # Refuse before the session, not at export after it.
  [[ ! -e "study/data/$pid/part-$part" ]] || die "study/data/$pid/part-$part already exists; codes are never reused"
  local role
  role=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("sessions", {}).get(sys.argv[2], {}).get("role", ""))' \
    study/session-roster.json "$pid" 2>/dev/null) || die "study/session-roster.json is missing or unreadable (study/RUNBOOK.md §1)"
  [[ -n "$role" ]] || die "$pid is not in study/session-roster.json; classify it before the session (study/PROTOCOL.md §1)"
  bash docker/verify_image.sh "$image" "$CLAUDE_CODE_VERSION" "$task" >/dev/null
  if [[ $task != "$(default_task "$part")" ]]; then
    echo "NOTE: Part $part runs $task, not its default $(default_task "$part"). Use this for pilot-test codes only;" >&2
    echo "      the bundle manifest and parts.csv record which task ran." >&2
  fi
  if docker ps -a --format '{{.Names}}' | grep -Fqx "$name"; then
    die "container $name already exists; export it, or remove it yourself if it holds no study data"
  fi
  local url="http://127.0.0.1:$port"
  echo "Part $part for $pid ($role) → $url   (task $task, container $name)"
  echo "Sign in to Claude Code during setup for this Part; login is not shared between containers."
  echo "When the participant has submitted the questionnaire (or withdrawn), press Ctrl+C here."
  if [[ $browser == 1 ]]; then
    ( for _ in $(seq 90); do sleep 1; curl -fsS "$url/api/health" >/dev/null 2>&1 && { open "$url" 2>/dev/null || xdg-open "$url" 2>/dev/null || true; exit 0; }; done ) &
  fi
  trap 'true' INT TERM
  docker run --init --platform linux/amd64 --name "$name" \
    --label flowscope.pid="$pid" --label flowscope.phase="$part" --label flowscope.instance="$task" \
    -p "127.0.0.1:$port:8765" -e FLOWSCOPE_PID="$pid" -e FLOWSCOPE_PHASE="$part" \
    ${FLOWSCOPE_RESEARCHER_PIN:+-e FLOWSCOPE_RESEARCHER_PIN} \
    "$image" || status=$?
  trap - INT TERM
  [[ $status == 0 || $status == 130 || $status == 143 ]] || echo "WARNING: docker run exited with status $status." >&2
  echo "Container $name stopped and retained. Next: ./flowscope.sh export $pid $part"
}

cmd_researcher() {
  # For a frozen or unresolvable panel only; see study/RUNBOOK.md ("If the panel is stuck").
  [[ $# -ge 4 ]] || die "usage: ./flowscope.sh researcher PID A|B release|end REASON"
  local pid=$1 part=$2 action=$3; shift 3
  check_pid "$pid"; default_task "$part" >/dev/null
  [[ $action == release || $action == end ]] || die "action must be 'release' or 'end'"
  local name="study-${pid}-part${part}" port
  port=$(docker port "$name" 8765/tcp 2>/dev/null | head -n 1 | sed 's/.*://')
  [[ -n "$port" ]] || die "container $name is not running"
  python3 - "$port" "$action" "$*" <<'PY'
import json, os, sys, urllib.error, urllib.request
port, action, reason = sys.argv[1:4]
body = json.dumps({"action": action, "reason": reason,
                   "pin": os.environ.get("FLOWSCOPE_RESEARCHER_PIN") or "flowscope"}).encode()
request = urllib.request.Request(f"http://127.0.0.1:{port}/api/researcher/action", data=body,
                                 headers={"Content-Type": "application/json"})
try:
    with urllib.request.urlopen(request, timeout=30) as response:
        event = json.load(response)["event"]
except urllib.error.HTTPError as error:
    sys.exit("flowscope: " + json.load(error).get("error", str(error)))
print(f"Recorded {event['event']}: {reason}")
PY
}

cmd_export() {
  [[ $# -eq 2 ]] || die "usage: ./flowscope.sh export PID A|B"
  check_pid "$1"; default_task "$2" >/dev/null
  python3 analysis/export.py "$1" "$2"
}

cmd_evaluate() {
  local pid=${1:-}; check_pid "$pid"
  local parts=(A B)
  if [[ -n "${2:-}" ]]; then default_task "$2" >/dev/null; parts=("$2"); fi
  local bundles=()
  for part in "${parts[@]}"; do bundles+=("study/data/$pid/part-$part"); done
  python3 analysis/evaluate.py "${bundles[@]}"
}

cmd_verify() { python3 analysis/export.py --verify "${1:-study/data}"; }

cmd_analyse() { python3 analysis/analyse.py "$@"; }

cmd_recover_patch() {
  # Only when the bridge died before writing participant.patch. Never restart
  # the retained container itself (that would start a new session); clone it.
  local pid=${1:-} part=${2:-}; check_pid "$pid"; default_task "$part" >/dev/null
  local out="study/data/$pid/participant-part$part.recovered.patch" clone="flowscope-recovery-$pid-$part"
  [[ ! -e "$out" ]] || die "$out already exists"
  docker commit "study-${pid}-part${part}" "$clone" >/dev/null
  docker run --rm --entrypoint bash "$clone" -lc '
    set -euo pipefail; export GIT_INDEX_FILE=$(mktemp); cd /testbed
    git read-tree study-start
    git add -A -- . ":(exclude).claude/**" ":(exclude)TASK.md"
    git -c core.fileMode=false diff --cached --binary study-start -- . ":(exclude).claude/**" ":(exclude)TASK.md"' > "$out"
  docker rmi "$clone" >/dev/null
  echo "Recovered patch: $out — record a technical incident; this Part has no canonical bundle to grade."
}

command=${1:-help}; shift || true
case "$command" in
  check|prepare|baseline|run|researcher|export|verify|evaluate|analyse|tasks) "cmd_$command" "$@" ;;
  analyze) cmd_analyse "$@" ;;
  recover-patch) cmd_recover_patch "$@" ;;
  *) awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"; [[ "$command" == help || "$command" == -h ]] ;;
esac
