# Runbook

Every step of the study, in order, and the participant briefing (§6). The rules
behind the steps are in the [protocol](PROTOCOL.md). Commands run from the
repository root.

Use it for every formal session and every `pilot-test` rehearsal. You need the
[requirements of the README](../README.md#running-a-study), the Claude account
that the information sheet names, the roster (`study/session-roster.json`), the
printed information sheet and consent forms, and the interview guide. Formal
sessions run from the committed code that `prepare` built. For problems, see
[§4](#4-if-something-goes-wrong).

## 1. Before the study

1. Docker Desktop → Settings: *Use Virtualization framework* and *Use Rosetta for
   x86_64/amd64 emulation* on, memory ≥ 16 GB (under qemu or with 8 GB the test
   suites can hang silently at 0 % CPU). Haystack's evaluation image needs about
   38 GB of disk.
2. Build and verify both study images from the intended Git commit; `prepare`
   uses committed files only. It runs every automated check first and writes a
   release record to `study/data/releases/`:

   ```bash
   ./flowscope.sh prepare
   ```

   Repeat it after any change to the UI, bridge, hooks, Dockerfile or a task
   sheet: existing images and containers never update themselves, and `check`
   builds no image. `prepare TASK` rebuilds one task only.
3. Qualify the tasks. This records which official tests already fail on the
   untouched code, so they are not counted against anyone, and grades each task's
   upstream fix:

   ```bash
   ./flowscope.sh baseline
   ./flowscope.sh tasks          # both formal tasks must show QUALIFIED yes
   ```

   Rerun it only when `tasks` shows `unchecked`, `stale` or `no`.
4. Create the roster once (never overwrite an existing one) and classify every
   code before its session as `participant`, `researcher` or `pilot-test` (only
   `participant` enters the findings). `run` refuses a code that is not in the
   roster or already has a bundle:

   ```bash
   cp -n study/session-roster.example.json study/session-roster.json
   chmod 600 study/session-roster.json
   ```

5. Rehearse one complete `pilot-test` session (Parts A and B), including export
   and evaluation.

## 2. Each participant

### Before the session

- Consent signed and stored apart from `study/data/`.
- A new code (never reused) in the roster. After the consent form is signed,
  copy the optional choices into that entry (`optionalConsent`: items 5, 6 and 7
  as yes/no) and, at each handoff, the model and effort you checked (`setup`); see
  `study/session-roster.example.json`. Use the pseudonymous code only. There is
  no separate run log: FlowScope records reloads, researcher actions and their
  reasons; what it cannot hear (remarks said aloud, a frozen screen before you
  act) goes into the interview notes, kept with the transcript.
- Nothing of other participants and no `meta.json` on screen.
- [Participant briefing](#6-participant-briefing) delivered.

### Part A — Falcon

```bash
./flowscope.sh run P001 A
```

The default browser opens the researcher setup page; use Chrome for the study:

1. Unlock with the researcher PIN. The default `flowscope` is for local use;
   for remote sessions, set a distinct `FLOWSCOPE_RESEARCHER_PIN` before `run`.
2. Sign in to Claude Code in the terminal (every Part's container needs its own
   sign-in); select the fixed model and effort; keep the permission mode
   **manual** (Claude Code reports it as `default`). Nothing else — no `/init`,
   no files.
3. Press **Start participant session** and confirm. The repository is
   re-baselined (`study-start`), the conversation is cleared and recording
   starts; setup cannot be re-entered.

Hand over. Do not give hints, judge correctness or touch the controls;
questions about the interface are fine. The participant works through the
decisions of [PROTOCOL](PROTOCOL.md) §1; never ask for extra rounds. Keep
automatic page translation off: the interface is used in its original English.
Note incidents with the time in the interview notes, including anything said
aloud and whether the participant turned on the browser's translation.

The Part ends when the participant presses **Complete Part A** and submits the
questionnaire; the page then waits. Press `Ctrl+C` in the terminal — the
container stops and is kept. Then:

```bash
./flowscope.sh export P001 A
```

Export prints the outcome — `COMPLETE`, `WITHDRAWN`, or `INCOMPLETE` with its
reasons (never add answers afterwards). Exit status 3 means the capture could not
be packaged: everything readable is kept in `part-A-recovery-*`; record a
technical incident and keep the container.

If the participant presses **Stop and withdraw**, do not ask them to continue.
Export as usual, skip the interview, set the roster role to `withdrawn` and do
not run `evaluate` for either Part ([PROTOCOL](PROTOCOL.md) §2).

### Between the Parts

Take the 5–10 minute Part A narrative from the interview guide, because memory of
Part A fades during Part B. Narrative only: no comprehension questions, diff or
confidence talk, which could change how the participant works in Part B.

### Part B — Haystack

```bash
./flowscope.sh run P001 B
```

Repeat the Part A setup, including the sign-in: Part B does not inherit Part A's
login, and setup time is not task time. After the questionnaire (or withdrawal),
stop the container with `Ctrl+C`, then:

```bash
./flowscope.sh export P001 B
```

Copy `study/data/P001/` to the storage named in the information sheet (UH
OneDrive) and check the copy with `./flowscope.sh verify /path/to/backup/P001`.

### Interview

Run the retrospective interview (45–60 minutes in all) from the interview
guide, in this order:

1. free narrative;
2. the **comprehension questions** for each Part (three fixed questions, before
   any diff is shown; not scored);
3. cued recall with the participant's `derived/report.html` (their own steps in
   plain words; `report.md` holds the same text) and then their diff
   (`raw/participant.patch`);
4. the **confidence re-rating** (1–7).

Do not evaluate or open `meta.json` first, and never show
`derived/researcher-log.md`, which names the ratings and their dimensions.

Within the hour, write the interview notes: describe each comprehension answer
against the participant's patch (what matches, what is missing, what is wrong),
and enter the re-rated confidence in the interview-confidence file (format:
`study/interview-confidence.example.csv`; keep both with the study records,
outside the repository). Enter the number the participant gives; if they say
that the rating is unchanged, enter the questionnaire value; in any other case
leave the value empty. Record only with consent item 5, transcribe offline on
the researcher's computer, check the transcript, then delete the recording. The
conditions for AI assistance in the analysis are in [PROTOCOL](PROTOCOL.md) §6
(Interview).

## 3. After the last interview

### Hidden evaluation

Run only when the interviews with all participants are complete
([PROTOCOL](PROTOCOL.md) §3). For each participant code:

```bash
./flowscope.sh evaluate P001
```

Grades each Part in a throwaway container and writes the verdict once to
`part-X/evaluation/`. Withdrawn Parts are skipped; skip participants whose role
is `withdrawn`. A change that prevents the tests from being collected is graded
`NOT_RESOLVED`; an infrastructure error writes nothing and can be rerun. Never
tell the participant the verdict.

### Analysis

After every participant's 15-day exclusion period:

```bash
./flowscope.sh analyse --interview /path/to/interview-confidence.csv
```

Writes a new `analysis/outputs/<date>/` (existing ones are never overwritten):

| Output | Content |
|---|---|
| `report.md` | The analysis of [PROTOCOL](PROTOCOL.md) §6 in the order of thesis Chapter 6. Participants are named P1, P2, … in the order of their sessions, or by an optional `label` in the roster. |
| `parts.csv`, `probes.csv`, `gates.csv` | The data behind the report, with the session codes. |
| `joint-display.csv` | Ratings and behaviour per pair of dimensions. Copy it outside the directory before adding interview accounts. |
| `evidence-vs-failures.csv` | For each Part that fails the hidden tests: every failing test, its class under the reading rules, and whether a check or test command named its file. |
| `latex/` | The bodies of Tables 6.1 and 6.2, the dimension-rating table in Appendix A, Figure 6.1 (`fig-balance-plane.tex`), and the additional figure `fig-balance-by-moment.tex`. Each is intended for `\input` inside a table or figure environment. Table captions and labels are in their headers. They use `booktabs`, `tabularx` and the table commands and TikZ styles of the thesis preamble. Figure PDFs are built when `pdflatex` is installed. |

R1 and R2 are read from the evaluation log. A Haystack Part whose routing tests
fail for want of the `output_type` parameter is marked for R3: read its patch
and report the Part accordingly.

For data held elsewhere, pass `--data /path/to/study/data --roster
/path/to/session-roster.json`. Do not edit generated outputs: the directory is
checksummed.

### Cleanup

Remove each Part's container soon after export, backup and verification, because
a stopped container still holds the Claude login made during its setup:

```bash
docker rm study-P001-partA study-P001-partB
```

When the hidden evaluation and the analysis are complete, check the copies on
UH OneDrive with `./flowscope.sh verify` and delete the local `study/data/`,
interview notes and the interview-confidence file, as the information sheet
states (also from any local backup such as Time Machine). Keep the signed consent
forms (the only record linking names and codes) apart from the research records.

## 4. If something goes wrong

Record the time and what is on screen first (interview notes), then act. Never
touch the participant's controls, restart a stopped study container, or edit
recorded data.

| Symptom | Action |
|---|---|
| A decision cannot be resolved in the panel (spinner that does not end, no usable button, terminal stays locked) | [Release or end the decision](#a-decision-cannot-be-resolved) |
| Claude answered a plan revision without a new plan | Nothing to do: the panel offers three ways on |
| Blank or frozen page, render error | Note it, then reload: gates, probes and decisions are rebuilt from the logs; unsent form answers may need re-entering |
| Terminal says it is reconnecting | Wait; it resumes from the last output it received |
| The participant switched Claude Code to accepting edits | Nothing to do: the panel asks them (C4) |
| `run` refuses (code not in the roster, bundle or container exists, image fails verification) | Fix the cause it names; never reuse a code |
| `export` prints `note: no Claude Code transcript` | A session with a participant message has no transcript: record it as a technical note; the Part is still usable |
| `export` exits 3 | Everything readable is kept as `part-X-recovery-*`; record a technical incident and keep the container |
| `participant.patch` is missing | [Rebuild the patch](#the-bridge-crashed) |
| `evaluate` reports an infrastructure error | Nothing was written; fix Docker (disk, memory) and rerun |
| Test suites hang at 0 % CPU | Docker memory or emulation: see §1, step 1 |

### A decision cannot be resolved

Record the time and what is on screen, then recover from a **second terminal**,
never by touching the participant's controls:

```bash
./flowscope.sh researcher P001 A release "spinner after revising plan 7"
./flowscope.sh researcher P001 A end "panel unrecoverable"
```

`release` resolves the active decision (a held command is cancelled, a plan is
marked abandoned) and the participant continues. Use `end` only with the
participant's agreement, because the information sheet leaves the decision to
finish to them: it ends the Part, the questionnaire opens as usual, and export
marks the Part `INCOMPLETE` — ended by the researcher, kept and described but not
screened. Both need the setup PIN (`FLOWSCOPE_RESEARCHER_PIN` if you set one
before `run`) and are recorded with their reason. Reloading the page does not
help: the panel state is rebuilt from the event log.

### The bridge crashed

If `participant.patch` is missing because Claude Code or the bridge died, never
restart the stopped container (that starts a new session). Rebuild the patch from
a copy and record a technical incident:

```bash
./flowscope.sh recover-patch P001 A
```

## 5. Rehearsing one Part or another task

Use an unused `pilot-test` code. `run T003 B` runs the formal Part B alone;
`export T003 B` and, after the interview, `evaluate T003 B` then work on that
Part only. A non-default task needs its own image and an explicit flag, e.g.
`prepare huggingface__datasets-7522` and `run T004 A --task huggingface__datasets-7522`.
The bundle records the actual task. A formal task change updates `PART_A` /
`PART_B` in `flowscope.sh` and [PROTOCOL](PROTOCOL.md) §1 before the first
participant.

## 6. Participant briefing

Read aloud, or hand over, before Part A. This is what the participant is told
about the environment; the information sheet and consent form are a separate
document (thesis Appendix B). Nothing here reveals the hypothesis or the four
dimensions.

### What you will do

You will work on two separate tasks, one after the other, in a prepared browser
environment. Each task is based on a real issue from an open-source Python
project. Both ask you to extend an existing feature. You address it with the AI
assistant Claude Code. The researcher signs in before handing over each task.

Neither task has a time limit. You decide when the work is done and press the
button that ends the task. Not finishing is normal and is a perfectly good
result.

After each task you fill in a short questionnaire. Between the tasks we talk
briefly about the first one; after both tasks we sit down for a longer
conversation about how it went.

### The three panels

**Task** — the issue you are being asked to address. Read it first; you can come
back to it at any time.

**Workspace** — the assistant's terminal in the middle. You type to the
assistant there. On the left are the cards where you decide on each plan and
review each result; on the right, the command approvals and the latest recovery
point (on a smaller screen these sit below the cards on the left).

**Review** — the assistant's explanation of the last step, the recorded check
results, the changes and the project files, each on its own tab. You can inspect
them at any time. After a step you choose what happens next: **Check something**
lets you describe one thing to verify in your own words (you do not need to write
a test command), **Change something** asks for a new plan. Check commands have a
shared one-minute budget; the assistant may take additional time to explain the
result. An unfinished check does not establish whether the solution works.

### The environment will interrupt you

This is by design, not a fault. The workflow is:

- **Before executing a step**, the assistant shows you a plan for that step. You
  approve it or choose **Revise**; after Revise you type what should change — or
  a question about the plan — directly to the assistant in the terminal. Approval
  covers only that step. The plan is shown in two versions — plain language and
  engineering detail — and you may read either or both.
- **After each approved step**, the assistant pauses. Review its evidence and
  explanation of the current state together, even if no files changed.
- **You decide what follows**: **Check something**, **Change something**, or
  **Accept this step**. A check returns another result for you to review. After accepting a step you can ask the assistant for the next one or
  complete the Part; extra rounds are not required. In Review you can also run any
  earlier check again yourself, without the assistant.
- **Before a command that could destroy something**, the command is held and you
  approve or cancel it. A countdown shows the five minutes you have; without a
  decision the command does not run. The same happens the first time the
  assistant would edit files after you switch Claude Code to accept edits
  automatically: you decide in the panel whether to keep that.

While one of these is waiting, the terminal will not accept typing (except
after **Revise**, when you type your change there), and it will tell you why. Use the card. Working from the keyboard? Press F6 (fn F6 on a Mac)
to move from the terminal to the panel.

### Two rating questions, occasionally

Now and then a small panel appears with two questions and a 1–7 scale, asking how
demanding something just felt and how capable you felt of doing it. It takes
about fifteen seconds. It appears only occasionally and may not come back for a
long while; that is expected. There is no right answer, the assistant never sees your
answers, and you may add a short note if you want to.

### Stopping

**Stop and withdraw** is visible at every moment: at the top of the screen on
every page, and inside the questionnaire. You may press it at any point,
for any reason or none, and you do not need to explain. It ends the session; what
you have produced is handled according to your consent and withdrawal choice.

### What we cannot help with

Once the task starts, the researcher will not give hints, will not say whether
something is correct, and will not touch your controls. Ask anything you like
about how the interface works — that is not part of what is being studied.

### Afterwards

The research record uses your pseudonymous participant code. Identity and
consent records are stored separately from the captured session data and
interview recording. The study does not provide an individual performance
judgement. The information sheet explains how to request withdrawal of your
data.
