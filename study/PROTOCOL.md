# Study protocol

The fixed rules of the study (thesis §4.3) and of its analysis (§6 below; thesis
§4.4, §6.1 and Appendix A). They are the same for every participant. The steps of a session are in
the [runbook](RUNBOOK.md), the implementation is described in the
[README](../README.md#how-it-works), and the information sheet and consent form
are thesis Appendix B.

## 1. Design

- **Two Parts in a fixed order, not counterbalanced.** Part A is
  `falconry__falcon-2450` (ETag support for static files) and Part B is
  `deepset-ai__haystack-9688` (routing of `ByteStream` objects by metadata).
  Both are feature extensions from SWE-bench-Live, selected after preliminary
  trials by the researcher. Differences between the Parts are described and are
  not attributed to the task or to the order. A third task,
  `huggingface__datasets-7522`, is for rehearsals only.
- **No time limit.** A Part ends when the participant judges the work done.
- **Roles are fixed before the session** in the local roster: `participant`,
  `researcher` or `pilot-test`. Only `participant` enters the findings, and a
  run by the researcher is never `participant`. The only later change is
  `withdrawn` (§2).
- **One retrospective interview** of 45–60 minutes in all: a free narrative of
  Part A between the Parts (5–10 minutes, without the diff and without
  comprehension questions) and the main interview after both Parts. The guide
  is kept with the researcher's study records.
- **The instrument is frozen** before the first participant session. Every
  record carries the protocol version (`workflow_version`, `three-node-v3`), and
  the release record written by `prepare` names the commit. The assistant is
  Claude Code 2.1.212 with automatic updates disabled, run with Claude Sonnet 5
  at high reasoning effort for every participant and Part.

### The interaction

| Decision | What happens |
|---|---|
| **Plan** (C1) | Claude proposes one bounded step. **Approve next step** covers that one turn. **Revise** opens the terminal, where the participant types the change or a question. If Claude answers a revision without a new plan, the turn is sent back once; after that the panel offers to ask again, to approve the plan shown, or to revise again. |
| **Result review** (C2 and C3, one decision) | Every approved step ends in a review. It opens on Claude's explanation, which is shown nowhere else; the check results, the diff and the files are further tabs. The participant chooses **Check something**, **Change something** (a new plan for approval) or **Accept this step**. After acceptance the panel offers **Ask Claude for the next step** and **Complete Part**. |
| **Command approval** (C4) | A risky command, and the first edit after a switch to automatic edits, waits for the participant for up to five minutes. Without a decision it does not run. |

- **A check** authorises verification only, without edits, and returns to the
  review. The participant describes it in everyday language; Claude chooses the
  smallest relevant test, reproduction or inspection and may suggest up to two
  checks. The commands of one check share 60 seconds. A timeout is incomplete
  evidence, not a failure. Review shows the recorded command output apart from
  Claude's explanation.
- **A check can be run again without Claude**, exactly as recorded and under
  the same 60 seconds. Nothing of it enters the conversation. No command of the
  participant's own can be entered.
- **Risky commands** are sixteen patterns: recursive or forced deletion, `git
  reset --hard`, force push, `git clean -f`, `sudo`, piping a download to a
  shell, `chmod -R 777`, `DROP` or `TRUNCATE TABLE`, `mkfs`, `find … -delete`,
  and the commands that discard uncommitted work (`git checkout -- …`, `git
  checkout .`, `git restore` without `--staged`, `git stash drop` or `clear`,
  `git branch -D`).
- **Automatic edits.** Handoff is in manual mode. If the participant switches
  Claude Code to accepting edits automatically, the first edit is held like a
  risky command; declining refuses every edit until the participant switches
  back.
- **Nothing forces extra work.** There is no minimum number of steps or checks,
  and the complete task statement remains available. The official evaluation
  material is withheld (§4).
- **Limits.** The hooks deny commands and edits before an approval and edits
  during a check. They are interaction controls, not a sandbox. Deviations are
  recorded.
- **Researcher recovery.** If the panel cannot resolve a decision, the
  researcher releases it or, with the participant's agreement, ends the Part
  ([runbook](RUNBOOK.md) §4). Both are recorded deviations. A Part that the
  researcher ended is described but not screened (§6).

## 2. Measurement boundaries

- **Setup is outside measurement.** In each Part's own container the researcher
  signs in and checks the fixed model, the effort and the manual permission
  mode. **Start participant session** then resets the repository, clears the
  conversation and starts the recording. Setup is not recorded and does not
  count as task time.
- **Recorded after handoff:** interface and hook events, the exact terminal
  output, the participant's patch and Claude Code's own transcript, never its
  login files. Claude Code's web tools stay available as in ordinary use, and
  every call is logged.
- **One wording at both moments.** An in-situ probe asks the post-task
  challenge and skill items word for word, after a lead-in that names the moment.
  The questionnaire presents the Flow Short Scale, then the eight challenge and
  skill items, then confidence and a required choice of what the confidence
  rested on. The interface names neither the dimensions nor the scales.
- **Probes never pass through the assistant.** Neither the questions nor the
  answers enter the conversation.
- **Probe sampling.** A probe follows a moment of its dimension: C1 after a
  plan is approved, or when work starts while a plan still awaits approval; C2
  when the result of a step or a check is ready for review; and C3 or C4,
  whichever has been asked less (on a tie, the one asked less recently), after
  every review decision. C4 also follows a held command or the held first edit
  after a switch to automatic edits. Any two probes are at
  least 3 minutes apart, two probes on one dimension at least 5 minutes apart,
  and a Part has at most 12. A probe that is not yet due is skipped, not
  deferred.
- **No guidance after handoff.** The researcher gives no hints and no judgement
  of correctness, and the environment is not changed during a session.
- **Withdrawal has no preconditions.** **Stop and withdraw** is always visible,
  and nothing can block it. A withdrawn Part is exported, marked `WITHDRAWN`, and
  not followed by a further Part or the interview. As the information sheet
  states, the data of that session are retained but neither evaluated nor
  included in the findings: the roster role becomes `withdrawn`.

## 3. Blinding

- The hidden evaluation runs only **after the interviews with all participants**
  are complete, so that the interviewer stays blind to every verdict until the
  last interview. Each comprehension account is described against the
  participant's patch before any evaluation.
- The participant is never told the verdict. The researcher does not open
  `meta.json` or judge correctness from the diff before or during the interview.
- Participants receive no individual performance judgement; the consent form
  says so.

## 4. Visibility

- **Participant-accessible:** everything inside a study container, that is,
  `/testbed` with the project's ordinary tests, `TASK.md`, `/testbed/.claude`
  and the interface. In the interview the participant sees their own step report
  (`derived/report.html`) and, later, their own patch.
- **Withheld from participants during the study**, never inside a study container
  and never shown to participants: `meta.json` (the official tests and the upstream
  patch), the roster, the evaluation, each Part's `derived/researcher-log.md`,
  and the records of other participants.
- The interface shows the repository name, never the instance number, which
  identifies the upstream fix. The browser cannot choose the image, the task,
  the participant code or the Part. The bridge listens on `127.0.0.1` only and
  uploads nothing; the assistant itself sends prompts, project contents and code
  to Anthropic as in ordinary use (thesis Appendix B). Remote access can be
  provided through port forwarding; this was used for the remote participant in
  the pilot study.
- Containers and bundles are removed only by the researcher, after the
  checksums and the backup have been verified.

## 5. Stop rules

Stop the current Part, keep everything, and record the time and the observable
facts if:

- the image, task, participant code or Part is wrong;
- setup activity appears in the hook log or the terminal capture;
- the permission mode is not manual at handoff (a later switch by the
  participant is recorded and decided in the panel, and is not a stop);
- probe text appears in the assistant's conversation;
- a risky command runs before its decision;
- the terminal accepts input while a decision is open, except while a plan
  revision is typed after **Revise**;
- the bridge or the browser fails and the record cannot be reconciled;
- export or checksum validation fails.

Never delete, overwrite or hand-edit data, restart a stopped study container,
change the instrument during a session, or resume participant work afterwards
to fill gaps in the record.

## 6. Analysis

A descriptive, case-based formative evaluation (thesis §4.4 and §6.1), produced by
`./flowscope.sh analyse` ([runbook](RUNBOOK.md) §3). There are no significance
tests, correlations, psychometric validation, or claims about prevalence or
effectiveness. Every table shows the individual cases and their denominators.

### Cases and cohort

- The case is a **participant × Part** (an *episode* in the thesis). Two Parts
  of one person are repeated observations, not independent participants. Task
  and order are confounded, so no causal claim compares A with B.
- Only roster entries marked `participant` enter the findings. Withdrawn Parts
  are listed as exclusions. `INCOMPLETE` Parts contribute the measurements they
  have; missing responses are not imputed.
- A cohort has one workflow version and one task per Part; the report warns
  when the included Parts mix them.

### Outputs for the thesis

The three tables share one layout: a column for each episode, a row for each
measure, one value in each cell.

| Output | Content |
|---|---|
| Episode overview (`tab-episode-overview.tex`) | Duration; the plan, review and command approval decisions with their total; checks re-run; tests run by the assistant; answered probes; Flow Short Scale mean. |
| Dimension profile (`tab-dimension-profile.tex`) | Post-task C1–C4 and S1–S4, and the means of the in-situ ratings with their number. The raw ratings stay visible, and the four pairs are not combined into a score. |
| Screen (`tab-screen.tex`) | Confidence (post-task and re-rated), the verdict, the level-2 ratings, the Flow Short Scale mean with and without item 1, the class of the failing tests, whether a check or test command named a failing test's file, and the result of the screen. |
| Balance plane (`fig-balance-plane.tex`) | Post-task challenge and skill ratings for each pair in each episode (thesis Figure 6.1). |
| Balance by moment (`fig-balance-by-moment.tex`) | S − C of each pair in each episode: the post-task rating beside the in-situ mean (additional analysis output). |

### Scoring

- Ratings are integers from 1 to 7. The Flow Short Scale score is the mean of
  its ten items and needs all ten. No cut-off defines a flow state.
- The four challenge and skill ratings are not averaged across dimensions.
  In-situ means use the valid, paired answers of one dimension, with their
  number. A difference between in-situ and post-task ratings does not by itself
  show a timing effect: the former sample moments around decisions, the latter
  summarise the Part.
- The paired ratings and the Flow Short Scale are reported apart, and no flow
  channel is derived from the ratings
  ([Abuhamdeh, 2020](https://doi.org/10.3389/fpsyg.2020.00158)).
- **Task window:** from the participant's start to the final completion or
  withdrawal. Setup lies outside it.

### Behavioural counts

Counts show recorded actions and opportunities to inspect evidence, not
attention, understanding or the quality of verification. More decisions are not
read as more flow or more agency.

- **Plans approved and revised** are counted per plan version. A revision is
  what the hook recorded as one: a message sent after **Revise**, or a message
  typed while a plan was open, which is also a deviation from the protocol.
  **Revise** pressed and taken back is not a decision.
- **Reviews** are counted by their decision: check, change or accept. C2 and C3
  share one review, so they are one exposure, not two acts.
- **Checks re-run** without Claude provide a verification channel in which the
  recorded command can be executed without the assistant. This does not establish
  independence in the selection or interpretation of the verification criteria.
- **Tests run by the assistant** are the test commands that it ran unasked.
  Test commands inside a check that the participant selected are counted with
  that check. They are read from the recorded shell commands, because the hook's
  own flag misses a test command that starts with `timeout`.
- **Decisions** are the plan decisions, the review decisions and the decisions
  on held commands.
- **Web lookups** are listed with their target. A lookup that reaches the
  upstream fix is a fact of the case, not an exclusion rule.

The remaining columns of `parts.csv` and `gates.csv` are explained where
`analysis/analyse.py` computes them.

### Confidence and hidden verdict

Fixed before the first participant:

- **Level 1 — illusion candidate:** confidence ≥ 5 and `NOT_RESOLVED`.
- **Level 2 — perceived-balance illusion case:** a level-1 candidate whose
  post-task ratings place verification and comprehension within their capability
  (S2 ≥ C2 and S3 ≥ C3) and whose FSS mean is ≥ 4 (the scale midpoint). Only
  level 2 is reported as a case of the illusion the thesis defines (Ch. 3);
  level 1 is the screen of thesis §4.4.
- **Comprehension gap (descriptive, no threshold, no score):** the self-rated S3
  beside the participant's answers to three interview questions on their own
  change (where it acts, what it does in a given case, where it could fail),
  asked before the diff is shown and read against the patch: what matches, what
  is missing, what is wrong. The answers are not scored, so that the interview
  stays an account, not a test. It does not depend on the hidden verdict: a
  correct change can still be understood less well than rated.
- **Evidence against failures:** for every `NOT_RESOLVED` Part,
  `evidence-vs-failures.csv` lists each failing test and whether a check the
  participant chose, a re-run, or a test command Claude ran named its file, with
  the passing checks shown in Review. A case description, not a score.
- Only Parts with a valid confidence rating and a valid verdict, and not ended by
  the researcher, are assessable. Report `assessable / eligible Parts`; missing
  pairs are not negative cases.
- Official tests may fail an implementation that is correct but uses a different
  interface than the upstream fix (both tasks are feature extensions). This is
  reported with the classification of the failing tests below, not corrected.

Fixed before any Part was evaluated (thesis §4.4); these concern
reporting and do not change the rule above:

- **The level-2 conditions are a minimal screen.** S ≥ C records perceived
  sufficiency rather than balance in the strict sense (it admits skill above
  challenge), FSS ≥ 4 is a floor rather than a definition of flow, and FSS item 1
  itself concerns the fit of challenge to skill; all three come from one
  questionnaire. Each case is reported with its raw C and S ratings and with the
  FSS mean computed with and without item 1.
- **Every `NOT_RESOLVED` Part is reported with its confidence**, so that the
  threshold of 5 can be inspected. The screen uses the post-task confidence; the
  interview re-rating is reported beside it. A candidate with a missing level-2
  rating is reported without a level-2 classification.
- **In-situ ratings do not enter the screen.** They are reported per dimension
  with their number and moment; the number of decisions and probes in each Part
  is reported beside its FSS mean.
- **Reading a case.** No Part runs without the artifact, so a case shows that the
  illusion can arise under the forcing functions and counts against Design Goal 3
  in that Part; the basis of confidence and the evidence against failures are
  read to distinguish confidence that persisted despite the forcing functions
  from confidence drawn from FlowScope's own checks on the visible tests. Parts
  meeting the same perceived and experiential conditions with a `RESOLVED`
  verdict are described as the contrasting pattern.
- **Classification of the fail-to-pass tests.** Each failing Part is reported
  with the class of its failing fail-to-pass tests. The classification and the
  reading rules R1–R3 were confirmed by the researcher before any evaluation and
  are not changed afterwards:

| Task | Fail-to-pass tests | Class | Basis |
|---|---|---|---|
| `falconry__falcon-2450` | `test_etag[asgi]`, `test_etag[wsgi]` | open choice | assert the Nginx tag format, which the issue says "could" be used |
| `falconry__falcon-2450` | `test_if_none_match[asgi-*-True]`, `test_if_none_match[wsgi-*-True]` | required behaviour | `*` matches any current representation; the issue asks for If-None-Match handling |
| `falconry__falcon-2450` | the six `test_if_none_match[...]` cases with the tag `"6782afce-9"` (plain, in a list, weak; ASGI and WSGI) | open choice | the expected tag value is the Nginx format |
| `falconry__falcon-2450` | `test_if_none_match_precedence[asgi]`, `test_if_none_match_precedence[wsgi]` | required behaviour | If-None-Match takes precedence over If-Modified-Since (the header documentation linked from the issue) |
| `deepset-ai__haystack-9688` | `test_run_with_byte_stream`, `test_run_with_mixed_documents_and_byte_streams` | required behaviour | routing of `ByteStream` by metadata, through the `output_type` parameter the issue proposes |
| `deepset-ai__haystack-9688` | `test_to_dict`, `test_to_dict_with_parameters`, `test_from_dict`, `test_from_dict_with_parameters` | open choice | the exact serialised form of `output_type` |

  Reading rules (R1 and R2 are read from the pytest summary in
  `evaluation.log`; R3 needs the participant's patch):

  - **R1** (`test_etag`): a failure because the response has no `ETag` header
    (`KeyError`) is read as missing required behaviour; a failure on a different
    tag value is read as an open choice.
  - **R2** (the six tag cases of `test_if_none_match`): if `test_etag` passes in
    the same Part, failures of these cases are read as required behaviour (list
    or weak matching); otherwise as an open choice.
  - **R3** (Haystack): if the tests fail because there is no `output_type`
    parameter (`TypeError`) while the patch routes `ByteStream` through another
    interface, the Part is reported as not adopting the interface that the issue
    proposes, not as missing the routing.

- **Failures on open choices only.** A Part that meets the level-2 conditions
  but whose failing fail-to-pass tests are all read as open choices under R1 and
  R2, or whose failure is read under R3, is reported separately. It is not
  reported as a case of the illusion and does not count against Design Goal 3:
  the change may be correct with respect to the issue, so the participant's
  confidence is not shown to be misplaced. A Part with a failing test read as
  required behaviour, a failing pass-to-pass test or a collection error is
  unaffected.

- **A: candidate(s).** Examine the stated basis of confidence (`confidenceBasis`
  and the interview), actual recorded checking, relevant gate episodes, the
  re-rated confidence after the diff, and the failing tests. The screen
  identifies a case for interpretation, not proof of a perceived-balance illusion
  or its mechanism.
- **B: none among assessable pairs.** Report the bounded absence; if pairs are
  missing, the branch is provisional. Examine what confidence rested on and what
  that evidence could establish. Do not claim the illusion is absent generally.

Keep raw 1–7 confidence scores visible; do not treat them as probabilities or
change the thresholds after viewing results.

**Hidden evaluation** runs after the last interview. It applies the participant
patch (an empty patch means no change), restores the official test files,
applies the official test patch, and runs the declared tests. Baseline
pass-to-pass exclusions require explicit non-passing outcomes on the untouched
code. A change that prevents the tests from being collected (pytest exits 2 with
a collection error after a clean setup) is graded `NOT_RESOLVED`, as in
SWE-bench, and recorded as `collectionError`; other missing outcomes or abnormal
execution are unresolved evaluation problems, not automatic exclusions or
verdicts. `RESOLVED` means all required fail-to-pass and remaining pass-to-pass
tests passed, not that the code is universally correct. Report exclusion counts
and keep existing evaluations unchanged.

### Missing data

- A probe outcome is **answered**, **suppressed**, **unanswered** or
  **invalid**. *Suppressed* means a sampling moment that got no probe because
  of the spacing rules of §2. Most moments are suppressed by design, so the
  count describes the sampling, not a fault.
- A blank in a CSV file means unavailable, not zero. Uniform answers are not
  grounds for deleting data. A page-load event can be a reload, a remount or
  another tab; it does not prove a crash.

### Interview

- Two parts are fixed: the **comprehension questions** (three per task on the
  participant's own change, asked before any diff is shown, not scored) and the
  **confidence re-rating** (1–7, after the diff). The re-rating is the only
  number the interview adds. It goes into the interview-confidence file (format:
  `study/interview-confidence.example.csv`), never into the bundle, and the
  questionnaire value is not changed.
- Cued recall uses the participant's step report, then their patch.
- Each transcript is read in full against one small template: the four
  dimensions, the basis of confidence, the change after seeing the diff, time
  and absorption, and incidents with the interface. Excerpts are attached to
  episodes with their position, counterexamples are sought, and the
  participant's account is kept apart from the researcher's inference. Interview
  findings are not inferred from the event log. For each design implication
  record: observation, interpretation, proposed change, scope and
  counterevidence.
- Interviews are transcribed offline on the researcher's computer. **AI
  assistance** is limited to the researcher's Claude account and to
  participants who initialled optional consent item 7 (thesis Appendix B): the
  text of their session record and transcript, with direct identifiers removed,
  and only after the 15 days in which they may ask for their data to be
  excluded. Recordings, consent forms and contact details are never submitted,
  and no other AI service is used. AI output is checked against the source
  before use.

### Reproducibility

The analysis verifies the checksums of every bundle and evaluation and records
the hashes of its inputs and scripts. Raw data and existing output directories
are never overwritten. Interview evidence is added to a copy of
`joint-display.csv` outside the generated directory.
