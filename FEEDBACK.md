# Closed beta: measurement plan

Operator-side companion to [`TESTING.md`](TESTING.md). What we are asking, what we
measure, with which instrument, and what we will do with the answers.

Every instrument below is an established one used unmodified. Nothing here was invented
for this beta, because a bespoke questionnaire has no benchmark to compare against and
no evidence that it measures what it claims to.

## 1. Goals, questions, metrics (GQM)

Nothing gets collected unless it answers a question in this table. When a new idea for
"something we should also ask" appears, it goes here first or it does not ship.

| # | Goal | Question | Metric | Source |
|---|------|----------|--------|--------|
| G1 | A researcher can get a defensible number out of GHSCI without us | Can they complete a realistic analysis task unaided? | Task completion rate; SEQ per task | Tasks 1–3, observed + self-report |
| G1 | | Where exactly do they stall? | SEQ score per task; think-aloud stall points | SEQ, sessions |
| G2 | The tool is usable enough to hand to a collaborator | Is overall usability at or above the industry norm? | SUS score, mean + spread, vs the ~68 benchmark | Post-session form |
| G2 | | Is configuration or interpretation the harder half? | SEQ split: tasks 1–3 (read) vs task 4 (configure) | SEQ |
| G3 | The numbers it produces are trustworthy to domain experts | Would an expert publish these outputs? | Count and content of `methodology` reports; intent item | Task 5, `methodology` label |
| G3 | | Does anything look implausible for a city they know? | Free-text implausibility reports with an expected value | Task 5 |

Deliberately **not** measured: aesthetics, feature popularity, NPS. None of them change
what we would build next, so collecting them only costs response rate.

## 2. The instruments

### Per task — SEQ (Single Ease Question)

After each task, one item:

> Overall, how difficult or easy was this task?
> 1 (Very difficult) … 7 (Very easy)

One validated item, three seconds, and it localises a problem to a specific task the way
no whole-application score can. Do not add "why" here — that is what task 5 and the CIT
prompts are for.

### Post-session — SUS (System Usability Scale, Brooke 1996)

The standard ten items, in the standard order, with the standard 1–5 Strongly
disagree … Strongly agree scale. **Do not reword them, do not reorder them, do not drop
one.** A modified SUS loses the published norms that are the only reason to use it.

1. I think that I would like to use this system frequently.
2. I found the system unnecessarily complex.
3. I thought the system was easy to use.
4. I think that I would need the support of a technical person to be able to use this system.
5. I found the various functions in this system were well integrated.
6. I thought there was too much inconsistency in this system.
7. I would imagine that most people would learn to use this system very quickly.
8. I found the system very cumbersome to use.
9. I felt very confident using the system.
10. I needed to learn a lot of things before I could get going with this system.

Scoring: odd items score (response − 1), even items score (5 − response); sum and
multiply by 2.5 for a 0–100 figure. **It is not a percentage.** Reference points: ~68 is
average, below ~50 is a serious usability problem, 80+ is good.

If ten items proves too much for this audience, swap in **UMUX-Lite** (two items) — but
pick one instrument and keep it unchanged for the whole beta, because the point is
comparability across builds.

### Post-session — Critical Incident Technique (Flanagan 1954)

Two free-text prompts, exactly these:

> Describe the moment this tool was most useful to you.
> Describe the moment you were most frustrated or confused.

Asking for a recalled concrete episode produces something actionable. Asking "what did
you think of it?" produces politeness. These two questions will out-earn every other
free-text field in the form.

### Post-session — intent

> If this were available on Monday, would you use it for a real city analysis?
> Yes / No — and in one line, why?

Stated behaviour is weak evidence on its own. The one-line why is the part that matters.

### Domain validity — separate from usability

Task 5 in `TESTING.md`, plus a follow-up with 3–5 colleagues on a city they know well:
is each number plausible, and if not, what did you expect? A usable application that
reports a wrong walkability score is worse than no application, and no test tier we have
catches an implausible-but-well-formed result. These file under `methodology`, never
`bug` — they have a different owner and a different fix.

### Depth — think-aloud with five testers, RITE

Five moderated sessions. Nielsen and Landauer's result is that roughly 85% of usability
problems surface in the first five participants and the return collapses after; a sixth
session buys less than fixing what the first five found. Watch, do not rescue — a tester
you help is a finding you destroyed.

Use **RITE** (Rapid Iterative Testing and Evaluation): fix the blocking defect *between*
sessions, so sessions 3–5 test the fix rather than re-discovering the same wall.

Pre-warm every project these sessions will touch. A 15-minute wait inside a 45-minute
session is a third of your data gone.

## 3. Reading the results without fooling ourselves

- **Same wording, every release.** Changing the instrument destroys the trend, which is
  the only thing worth having.
- **Always report n and spread, never a bare mean.** Below n=12, treat SUS as
  directional only. With 5–20 testers we are in that regime for most of this beta —
  say so in any summary that leaves this repo.
- **Severity and frequency are separate axes.** A rare catastrophe and a constant
  annoyance need opposite responses, and any single "priority" number conflates them.
  The issue form asks testers for severity only; frequency comes from our own counts.
- **When stated preference and observed behaviour disagree, believe the behaviour.**
  `make beta-report` and the think-aloud sessions outrank the survey.
- **Say out loud that criticism is the deliverable.** Colleagues systematically
  under-report problems in a colleague's tool. At n=5–20 that bias is larger than any
  effect we are trying to measure, so it is named explicitly in the invitation.
- **No silent truncation.** If a summary covers only part of what came in, it says which
  part. `scripts/beta_report.py` states its own scope for the same reason.

Delivery: build the form in your own survey tool from the wording above. Keep the item
text identical; the only thing that should change between rounds is the build number.

## 4. Layer 0 — what the app already tells us for free

```bash
make beta-report
```

No analytics SDK, no telemetry, no phone-home. `scripts/beta_report.py` reads the SQLite
control plane the API writes anyway, through the same repository ports the API uses, and
prints Markdown: projects created, phase outcomes, phase wall time (median/p90), task
success rate, and incidents grouped by error code and by build. WAL is on, so it is safe
to run against the live instance.

Two known blind spots, stated rather than papered over: it reports the *latest* workflow
per project, and 503s from the admission gate are not persisted anywhere queryable — read
those from the API access log.

## 5. Triage

Labels, from `.github/ISSUE_TEMPLATE/beta-report.yml`:

| Label | Means | Owner |
|-------|-------|-------|
| `bug` | It did the wrong thing | Engineering |
| `confusion` | It worked; the tester could not tell what to do | Design/copy |
| `missing` | Expected something that is not there | Scope decision |
| `methodology` | A number or formula looks wrong | Domain owner |
| `idea` | Suggestion, no problem attached | Backlog |

All five exist on the repository. Note that `ghsci` is **private**, so the GitHub path
404s for anyone who is not an org member or outside collaborator — which is most of the
cohort. The in-app **Report a problem** therefore routes to `mailto:`
(`svelte/src/lib/beta/report.ts`), and **Report on GitHub** is the secondary item for
people who do have access. A dead end at the moment someone finally decided to report
loses both the report and the reporter.

The mail body carries the issue-form headings, so a reply is as triageable as an issue and
the two channels can be counted together. A hosted form was considered and dropped: it
buys dedupe and a response sheet at the cost of a survey tool to stand up, a domain-login
default that silently locks out non-unito testers, and no attachment path without a Google
sign-in. At this cohort size, re-filing by hand is cheaper than either.

`bug` and `confusion` must never share a bucket: "the button didn't work" and "I didn't
know there was a button" have completely different fixes.

Response times by severity × frequency:

| | Hit once | Hit repeatedly |
|---|---|---|
| **Blocked the tester** | Fix before the next session (RITE) | Stop the beta and fix |
| **Slowed them down** | Next build | Fix before the next session |
| **Annoyed them** | Backlog | Next build |

**Weekly digest to testers:** what was reported, what shipped, what we decided not to fix
and why. This is the whole retention mechanism — a tester who never sees their report
land stops reporting after week one. Keep `CHANGELOG.md` keyed to the `code_version`
string testers see in their reports so they can match one to the other.

**Stop condition:** when two consecutive sessions surface no new problems, the beta has
told us what it can. End it rather than letting it decay into silence.

## 6. Rules for the beta window

- **Migrations are additive-only.** Editing an applied migration in place invalidates
  every project database on the deployed instance and 500s the entire Analysis workspace
  (`MigrationChecksumMismatch`). A mid-beta 500 costs the whole cohort.
- **Server order before invitations go out:** cut over to the SQLite control plane →
  seed the built-in example → run the Las Palmas analysis to completion → confirm the
  layers manifest is ready → send the invitations. Pre-warming before the cutover throws
  the warm data away.
- **Every deployed build gets a `CHANGELOG.md` line** on the day it ships.

## 7. What this beta can and cannot tell us

With 5–20 self-selected colleagues, one session each, on one prepared city: this beta can
tell us where the interface blocks a competent domain expert, whether the outputs look
plausible to people who know the methodology, and which failures actually occur in
practice. It cannot tell us whether GHSCI works for people unlike us, whether it holds up
over repeated real use, or whether the SUS figure would survive a larger sample — at this
n the confidence interval is wide enough that only a large effect is readable, and our
testers are collegially biased toward kindness. Treat the qualitative findings as the
result and the numbers as a tripwire for the next round.

## Appendix — the invitation

> Subject: 45 minutes on GHSCI, and permission to be harsh
>
> Hello,
>
> We have a working version of GHSCI — the tool for measuring healthy and sustainable
> city indicators — and before it goes any further we would like you to try to use it for
> something real.
>
> It is a link, not an install: <https://ghsci.hpc4ai.unito.it>. Everything is set up
> already, including a prepared city so you are not waiting on anything.
>
> There are six short tasks here: [`TESTING.md`](TESTING.md). About 45 minutes. Task 5
> asks which number in the app you would refuse to put in a paper — that is the one we
> most want answered, and the one your expertise is uniquely able to answer.
>
> Two things to be aware of: there is no login and everyone shares one workspace, so
> please do not upload anything sensitive or unpublished, and expect other people's
> projects to be visible. Everything gets wiped at the end.
>
> What we actually want is criticism. We know you will be inclined to be kind about a
> colleague's software; please do not be. "I could not work out what this screen wanted"
> is the most valuable sentence you can send us, and there is a **Help → Report a
> problem** button in the app that fills in the technical details so you only have to
> write that sentence.
>
> We will send round a weekly note on what was reported and what we did about it.
>
> Thank you,
> Rossano
