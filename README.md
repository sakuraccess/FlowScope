# FlowScope

FlowScope is the instantiation developed in the master's thesis *Flow Experience
in Vibe Coding through Challenge-Skill Balance* (Yinuo Zhao, University of
Helsinki). A participant extends a feature of a real open-source project with an
unmodified Claude Code. FlowScope structures the work around three types of
decision (plan approval, result review and command approval) that cover four
pairs of challenge and skill dimensions. It records what the participant
*perceives* (in-situ ratings and a questionnaire) separately from their
*actions* (event logs and terminal output). A separate hidden evaluation tests
the participant's change against the official tests.

| Challenge / skill (thesis Table 3.1; operationalisation in Table 4.1) | Decision |
|---|---|
| C1 Intent specification / S1 Articulation | **Plan.** Claude proposes one bounded next step; the participant approves it for one turn or revises it. |
| C2 Output verification / S2 Code review | **Result review.** Every approved step ends in a review: check something, change something, or accept the step. A check is asked for in everyday language and can be run again without Claude. |
| C3 Mental model maintenance / S3 Code comprehension | **Result review (shared with C2).** The review opens on Claude's account of the current code, which is shown nowhere else. |
| C4 Process control / S4 Orchestration | **Command approval.** Risky shell commands, and the first edit after a switch to automatic edits, wait for the participant's decision; checkpoints allow rollback. |

## Documents

| Document | Content |
|---|---|
| this README | what FlowScope is, how to run it, how it works, what it records |
| [study/PROTOCOL.md](study/PROTOCOL.md) | the fixed rules of the study and of the analysis |
| [study/RUNBOOK.md](study/RUNBOOK.md) | every step of a session, in order, and the participant briefing |

The information sheet and consent form are thesis Appendix B. The thesis calls
the formal study the pilot study and one Part an episode; `pilot-test` in this
repository denotes a rehearsal.

| Thesis | Where the details are |
|---|---|
| §5.1 Architecture and Isolation | [How it works](#how-it-works), `docker/` |
| §5.2 Interaction Design | [PROTOCOL](study/PROTOCOL.md) §1, §4 and §5 |
| §5.3 Measurement and Hidden Evaluation | [PROTOCOL](study/PROTOCOL.md) §2 and §6, [Exported data](#exported-data), `analysis/evaluate.py` |
| §5.4 Development and Verification | [Development](#development) |
| Chapter 6, Tables 6.1–6.2 and Figure 6.1; dimension ratings in Appendix A | `./flowscope.sh analyse` ([RUNBOOK](study/RUNBOOK.md) §3) |

## Running a study

Every step is one command of [`flowscope.sh`](flowscope.sh); the
[runbook](study/RUNBOOK.md) says what to do around each.

```text
./flowscope.sh prepare              build and verify both study images from the committed code
./flowscope.sh baseline             qualify both tasks (untouched code fails, upstream fix passes)
./flowscope.sh run P001 A           Part A → questionnaire → stop the container
./flowscope.sh export P001 A        seal Part A as study/data/P001/part-A
./flowscope.sh run P001 B           Part B → questionnaire → stop the container
./flowscope.sh export P001 B        seal Part B as study/data/P001/part-B
                                    retrospective interview
./flowscope.sh evaluate P001        grade both Parts with the hidden tests, after the last interview
./flowscope.sh analyse              report, CSV files and thesis tables → analysis/outputs/<date>/
```

Other commands: `check` (all automated tests), `verify` (checksums of exported
data), `tasks` (tasks, images and qualification), `researcher` (release a
decision the panel cannot resolve, or end a Part) and `recover-patch` (rebuild
the patch after a crash).

Requirements: Docker Desktop (on Apple silicon with Rosetta, at least 16 GB of
memory), Python 3.9+, Node 22+, Git, Chrome at 100 % zoom on a screen at least
1440 px wide, and a Claude account for the sessions.

## Tasks

Two tasks in a fixed order ([PROTOCOL](study/PROTOCOL.md) §1). Both extend an
existing feature; the order is not a difficulty ranking.

| Part | Instance | Feature | Upstream fix |
|---|---|---|---|
| A | `falconry__falcon-2450` | ETag and conditional responses for static files (issue 2243) | falconry/falcon PR 2450 |
| B | `deepset-ai__haystack-9688` | Routing of `ByteStream` objects by metadata (issue 9612) | deepset-ai/haystack PR 9688 |

A third task, `huggingface__datasets-7522`, is for rehearsals only
(`run … --task`). Each `datasets/instances/<id>/` holds two files:

- `TASK.md` — what the participant sees: the upstream issue text under a short
  instruction. It is the only file of the folder that enters a study image.
- `meta.json` — the SWE-bench-Live record, withheld from participants during a
  study (base commit, evaluation image, test command, `FAIL_TO_PASS` /
  `PASS_TO_PASS`, the upstream patch and the official test patch).

The task metadata is included here for reproducibility, not as participant
material. It must remain outside the study images and must not be shown to
participants during a session.

The tasks come from SWE-bench-Live
([dataset](https://huggingface.co/datasets/SWE-bench-Live/SWE-bench-Live),
[project](https://github.com/microsoft/SWE-bench-Live); Zhang et al., 2025):
Falcon and the rehearsal task from the *Verified* split, Haystack from the full
split at revision `b51a86422e10cfd403beb4773e5a2947953e36ec`, with one
malformed `PASS_TO_PASS` entry removed. The pairing was selected after
preliminary trials by the researcher and was not specified in advance. Both
tasks are feature extensions, so their official tests also fix choices that the
issue leaves open; [PROTOCOL](study/PROTOCOL.md) §6 classifies every
fail-to-pass test.

To add a task, put its record in `datasets/instances/<id>/meta.json`, write
`TASK.md` from the issue text only, and run `./flowscope.sh baseline <id>`. Only
tasks graded by one pytest command are supported, and a task is usable only when
`./flowscope.sh tasks` shows it as qualified.

## How it works

```text
Chrome ── 127.0.0.1:8765 ──► study container: app/server.py ── terminal ── Claude Code (manual permissions)
                                              hooks in /testbed/.claude, records in /flowscope/data
host:  export.py ──► study/data/P001/part-A/ ──► evaluate.py (disposable grading container)
                                             ──► analyse.py ──► analysis/outputs/<date>/
```

Each Part runs in its own container, built from the task's SWE-bench-Live image
with the repository at its pre-fix commit. The container mounts nothing and
listens on localhost only. `meta.json`, and with it the official tests, never
enters it; `.dockerignore`, `docker/check_boundary.py` and
`docker/verify_image.sh` enforce this.

Inside the container three parts work together:

- **Hooks** (`instrument/hooks/flowscope.py`) run at Claude Code's lifecycle
  events. They deny shell commands and edits until a plan is approved, deny
  edits during a check, hold risky commands, create checkpoints, and write every
  event to a log. An approval expires at the end of the turn.
- **The bridge** (`app/server.py`, standard library only) owns the Claude Code
  terminal, serves the interface, and derives the open decisions from the hook
  log on every request, so reloading the page cannot clear one. It records the
  interface events and the exact terminal output, and writes the participant's
  patch when the container stops.
- **The interface** (`app/src/`, React) has three pages: Task, Workspace and
  Review. While a decision is open the terminal accepts no input, except while
  the participant types a plan revision. Probes are shown by the interface and
  never enter the conversation with the assistant.

What the participant can and cannot do is fixed in [PROTOCOL](study/PROTOCOL.md)
§1 and §4. The hooks are interaction controls, not a sandbox: what a shell
command may touch rests on the instruction given to the assistant.

Records inside a container, which `analysis/export.py` copies out after it stops:

```text
/flowscope/data/<session>.jsonl         interface events
/flowscope/data/terminal-output.jsonl   exact terminal output after handoff
/flowscope/data/participant.patch       diff from the start of the Part, written at shutdown
/testbed/.claude/flowscope/logs/        hook events, one file per Claude Code session
/home/dev/.claude/projects/-testbed/    Claude Code's own transcripts
```

## Exported data

```text
study/data/P001/part-A/
  manifest.json   outcome (COMPLETE, INCOMPLETE or WITHDRAWN), data-quality issues, counts
  raw/            the record: event logs, exact terminal output, participant.patch,
                  Claude Code's transcript of each session that had a message
  derived/        readable copies: terminal.txt; report.html and report.md (the participant's own
                  steps, shown in the interview); researcher-log.md (researcher-only)
  context/        TASK.md and the container and image records
  evaluation/     added by `evaluate`: the verdict and the grading log
  SHA256SUMS      in the bundle and in each folder; check with ./flowscope.sh verify
```

Export never blocks on missing answers: the Part is then INCOMPLETE, with the
reasons listed. Nothing is overwritten or deleted automatically. Session data
and analysis outputs stay on the researcher's computer and are ignored by Git.

## Repository

```text
flowscope.sh          the one entry point (see its header)
instrument/           Claude Code hooks, settings and output style (with tests)
app/                  participant interface (React) and the bridge server.py (with tests)
docker/               Dockerfile, image verifier, checks for hidden evaluation material in study images
datasets/instances/   per task: TASK.md (participant) and meta.json (withheld during sessions)
analysis/             export.py, evaluate.py, analyse.py with render.py, vt_replay.py (with tests)
study/                protocol, runbook, example roster and example interview-confidence file
```

## Terms

- **Part** — one task in one container: Part A (Falcon) or Part B (Haystack).
  Each participant does both, in that order.
- **Gate** — a pending plan, result-review or command-approval decision; while it is open the terminal input is locked, except when revising
  a plan.
- **Probe** — two ratings from 1 to 7 (challenge and skill) for one dimension,
  asked just after that dimension was live.
- **Handoff** — the moment the researcher presses *Start participant session*;
  nothing before it is recorded.
- **Bundle** — one exported Part: raw records, readable copies and checksums.
- **Hidden tests** — the official SWE-bench-Live tests of the task, never inside
  the participant's container; they decide `RESOLVED` or `NOT_RESOLVED`.

## Development

```bash
./flowscope.sh check                                          # all tests, interface build and lint, boundary check
cd app && python3 tests/browser_fixture.py --state review     # the built interface with fixed data at http://127.0.0.1:8876
```

After any change to the interface, bridge, hooks, Dockerfile or a task sheet,
commit and run `./flowscope.sh prepare`: `prepare` builds only from the committed
code, and existing images and containers never update themselves. The browser
fixture is a manual check with fixed data, not a live session; its states are
`setup`, `participant`, `plan`, `revising`, `stuck`, `review`, `accepted`,
`probe`, `risk`, `mode`, `questionnaire` and `complete`.

## Licence and third-party material

FlowScope's own code and documents are released under the
[MIT licence](LICENSE). Third-party material keeps its own terms; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for attribution and licence texts.

| Material | Location | Terms |
|---|---|---|
| SWE-bench-Live task records (issue text, commits, patches, tests) | `datasets/instances/` | [SWE-bench-Live](https://github.com/microsoft/SWE-bench-Live): MIT; the code and text of huggingface/datasets, falconry/falcon and deepset-ai/haystack: Apache-2.0 |
| Source Sans 3, Source Serif 4, Source Code Pro (© Adobe) | `app/public/fonts/` | SIL Open Font License 1.1 (`app/public/fonts/OFL.txt`) |
| Interface packages: React, react-markdown, xterm.js, Phosphor icons and their dependencies | `app/package.json` | MIT for the direct dependencies; others as each package declares |
| Claude Code (downloaded when an image is built) | study images | Anthropic's terms; each user needs their own account |
| Base images, Node.js, Python and system packages | study images | their upstream terms |

Nothing here implies endorsement by Adobe, Anthropic, GitHub, Hugging Face,
Microsoft or any upstream project.
