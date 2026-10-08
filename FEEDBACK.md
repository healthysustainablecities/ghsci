# Closed beta: measurement plan

Operator-side companion to [`TESTING.md`](TESTING.md).

This is deliberately in two halves. **Round 1 is running now** and is small: no script,
no questionnaire, free-text reports only. **Round 2** — the instrumented evaluation with
fixed usability instruments — is designed below but is *not* running, and should not be
started until round 1 has told us what is badly broken. Measuring the ease of a workflow
that is about to change is wasted effort, and instruments are only worth anything if the
wording stays frozen across the builds you compare.

---

# Round 1 — running now

## 1. What this round is for

One question: **what stops a competent domain researcher from using GHSCI at all?**

Not how usable it is, not how it scores, not which task is hardest. Blocking defects,
dead ends, and outputs a domain expert does not believe. Those swamp everything else at
this stage, and they are cheap to collect — a free-text report is enough to find them.

Success for round 1 is a triaged list of major problems and enough understanding to
design round 2 around the workflows people actually attempted.

## 2. What we collect

- **Free-text reports**, one per problem, through the app's **Help → Report a problem**
  and **Report this failure** affordances. Every report carries `code_version`, page,
  project and incident ids automatically.
- **Whatever the app already records**, via `make beta-report` (§4).

That is the whole instrument list. No questionnaire, no per-task rating, no score. Round
1 is not powered to produce a number and should not pretend otherwise.

## 3. Two channels, both real

`ghsci` is a **private** repository, so the GitHub issue path 404s for anyone who is not
an org member or outside collaborator — which is most of the cohort. So:

- **Email** (`svelte/src/lib/beta/report.ts` → `mailto:`) is the default. No account, no
  form to stand up, survives the app being down, and takes a screenshot as an attachment.
- **GitHub issues** (`.github/ISSUE_TEMPLATE/beta-report.yml`) for the people who do have
  access — easier for us to track, identical content.

Both ask for the same things, in the same order, so the two channels are comparable and
can be counted together. A hosted form was considered and dropped: it buys dedupe and a
response sheet at the cost of a survey tool to stand up, a domain-login default that
silently locks out non-unito testers, and no attachment path without a Google sign-in. At
this cohort size, re-filing an email by hand is cheaper than either.

What every report must contain, because without it a report can only be filed and not
fixed: the goal (not the clicks), **expected vs. actual**, the error quoted exactly,
whether it reproduces, and the impact on the tester.

## 4. Layer 0 — what the app already tells us for free

```bash
make beta-report
```

No analytics SDK, no telemetry, no phone-home. `scripts/beta_report.py` reads the SQLite
control plane the API writes anyway, through the same repository ports the API uses, and
prints Markdown: projects created, phase outcomes, phase wall time (median/p90), the
success rate of the orchestrator's internal tasks — units of work inside a run, nothing
to do with anything a tester was asked to do — and incidents grouped by error code and
by build. WAL is on, so it is safe to run against the live instance.

Two known blind spots, stated rather than papered over: it reports the *latest* workflow
per project, and 503s from the admission gate are not persisted anywhere queryable — read
those from the API access log.

## 5. Triage

The report asks the tester which kind it is; the form applies only `beta`, and we apply
the kind label at triage. Both channels ask the question, so an emailed report classifies
the same way an issue does.

| Label | Means | Owner |
|-------|-------|-------|
| `bug` | It did the wrong thing | Engineering |
| `confusion` | It worked; the tester could not tell what to do | Design/copy |
| `missing` | Expected something that is not there | Scope decision |
| `methodology` | A number or formula looks wrong | Domain owner |
| `idea` | Suggestion, no problem attached | Backlog |

All five exist on the repository. `bug` and `confusion` must never share a bucket: "the
button didn't work" and "I didn't know there was a button" have completely different
fixes. `methodology` never lands with `bug` — a usable application that reports a wrong
walkability score is worse than no application, and that finding has a different owner
and a different fix from anything in the interface.

Response times, severity × frequency — separate axes, because a rare catastrophe and a
constant annoyance need opposite responses and any single "priority" number conflates
them. The report asks the tester for severity only; frequency comes from our own counts.

| | Hit once | Hit repeatedly |
|---|---|---|
| **Blocked the tester** | Fix before the next tester | Stop the beta and fix |
| **Slowed them down** | Next build | Fix before the next tester |
| **Annoyed them** | Backlog | Next build |

**Weekly digest to testers:** what was reported, what shipped, what we decided not to fix
and why. This is the whole retention mechanism — a tester who never sees their report
land stops reporting after week one. Keep `CHANGELOG.md` keyed to the `code_version`
string testers see in their reports so they can match one to the other.

**Stop condition for round 1:** when two consecutive testers surface no new major
problem. That is the signal to fix what came in and design round 2, not to keep
collecting.

## 6. Rules for the beta window

- **Migrations are additive-only.** Editing an applied migration in place invalidates
  every project database on the deployed instance and 500s the entire Analysis workspace
  (`MigrationChecksumMismatch`). A mid-beta 500 costs the whole cohort.
- **Server order before invitations go out:** cut over to the SQLite control plane →
  seed the built-in example → run the Las Palmas analysis to completion → confirm the
  layers manifest is ready → send the invitations. Pre-warming before the cutover throws
  the warm data away.
- **Re-check the example before every tester, not once at setup.** The built-in
  Las Palmas project cannot be deleted or persistently changed: it is a protected
  fixture the API re-seeds on start (`ghsci.api.builtin_examples`). Its results can
  still be missing (a re-seed after its definition changed wipes them), and then the
  analysis must be re-run before results are readable again.
- **Every deployed build gets a `CHANGELOG.md` line** on the day it ships.

## 7. What round 1 can and cannot tell us

It can tell us what blocks people, what they misread, and which outputs a domain expert
distrusts. It cannot tell us how usable the tool is in any comparable sense: there is no
instrument, no score, and no benchmark, and free-text reports are a biased sample of
whatever annoyed people enough to write in. Nothing from this round belongs in a
usability claim. That is what round 2 is for.

---

# Round 2 — designed, not running

Do not start any of this until round 1's blocking defects are fixed. Every instrument
below is an established one, used unmodified: a bespoke questionnaire has no benchmark to
compare against and no evidence that it measures what it claims to.

The delivery decision still has to be made before this can run — a survey tool, or the
items pasted into a document testers fill in and send back. It cannot be a link into this
repository: `ghsci` is private, so anything hosted here is a 404 for most of the cohort.

## R2.1 Goals, questions, metrics (GQM)

Nothing gets collected unless it answers a question in this table. When a new idea for
"something we should also ask" appears, it goes here first or it does not ship. Revisit
the table after round 1 — the tasks should be built around workflows people actually
attempted.

| # | Goal | Question | Metric | Source |
|---|------|----------|--------|--------|
| G1 | A researcher can get a defensible number out of GHSCI without us | Can they complete a realistic analysis task unaided? | Task completion rate; SEQ per task | Scripted tasks, observed + self-report |
| G1 | | Where exactly do they stall? | SEQ score per task; think-aloud stall points | SEQ, sessions |
| G2 | The tool is usable enough to hand to a collaborator | Is overall usability at or above the industry norm? | SUS score, mean + spread, vs the ~68 benchmark | Post-session form |
| G3 | The numbers it produces are trustworthy to domain experts | Would an expert publish these outputs? | Count and content of `methodology` reports; intent item | Expert-review task, `methodology` label |
| G3 | | Does anything look implausible for a city they know? | Free-text implausibility reports with an expected value | Expert-review task |

Every metric above needs a surface that records it. A rating a tester is asked for with
nowhere to write it down is not collected — that is the failure mode to design out first.

Deliberately **not** measured: aesthetics, feature popularity, NPS. None of them change
what we would build next, so collecting them only costs response rate.

## R2.2 The instruments

### Per task — SEQ (Single Ease Question)

After each task, one item:

> Overall, how difficult or easy was this task?
> 1 (Very difficult) … 7 (Very easy)

One validated item, three seconds, and it localises a problem to a specific task the way
no whole-application score can. Do not add "why" here — that is what the CIT prompts and
the expert-review task are for.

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
pick one instrument and keep it unchanged for the whole round, because the point is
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

A task asking each tester which number they would refuse to publish, plus a follow-up
with 3–5 colleagues on a city they know well: is each number plausible, and if not, what
did you expect? No test tier we have catches an implausible-but-well-formed result. These
file under `methodology`, never `bug`.

### Depth — think-aloud with five testers, RITE

Five moderated sessions. Nielsen and Landauer's result is that roughly 85% of usability
problems surface in the first five participants and the return collapses after; a sixth
session buys less than fixing what the first five found. Watch, do not rescue — a tester
you help is a finding you destroyed.

Use **RITE** (Rapid Iterative Testing and Evaluation): fix the blocking defect *between*
sessions, so sessions 3–5 test the fix rather than re-discovering the same wall.

Pre-warm every project these sessions will touch. A 15-minute wait inside a 45-minute
session is a third of your data gone.

## R2.3 Reading the results without fooling ourselves

- **Same wording, every release.** Changing the instrument destroys the trend, which is
  the only thing worth having. This is why round 2 must not start on a build that is
  about to be rewritten.
- **Always report n and spread, never a bare mean.** Below n=12, treat SUS as
  directional only. With 5–20 testers we are in that regime — say so in any summary that
  leaves this repo.
- **When stated preference and observed behaviour disagree, believe the behaviour.**
  `make beta-report` and the think-aloud sessions outrank the survey.
- **Say out loud that criticism is the deliverable.** Colleagues systematically
  under-report problems in a colleague's tool. At n=5–20 that bias is larger than any
  effect we are trying to measure, so it is named explicitly in the invitation.
- **Decide attribution and say which.** Whether responses are anonymous or attributable
  changes what people write; leaving it unsaid gets you the cautious version of both.
- **Pilot with one person before the cohort.** The wording is frozen once it goes out, so
  it has to be right at n=1, not at n=5.
- **No silent truncation.** If a summary covers only part of what came in, it says which
  part. `scripts/beta_report.py` states its own scope for the same reason.

---

## Appendix — the invitation

Sent as-is, to people who already know what GHSCI is. No attachment and no link into
this repository — everything a tester needs is in the message, and `ghsci` is private so
anything hosted here 404s for most of the cohort. `TESTING.md` is the longer version, for
anyone who asks for a document.

Short on purpose. Every caveat that earns its place is one a tester would otherwise file
as a bug (no login, shared workspace, 15-minute preparation); everything else was cut,
because a colleague who has to read three screens before opening the link does not open
the link.

> Subject: Would you spend an hour breaking GHSCI?
>
> Hi [name],
>
> GHSCI is finally usable and I'd love your eyes on it:
>
> <https://ghsci.hpc4ai.unito.it>
>
> Nothing to install. Las Palmas is already computed, so you can dig in straight away.
> Poke around for an hour: find a number you'd actually cite, compare a couple of
> indicators, try setting up a city you know. If any number looks wrong to you, that's
> what I most want to hear.
>
> Two warnings: no login and everyone shares one workspace, so nothing sensitive and
> please don't pass the link on. And preparing a new city takes ~15 minutes — slow, not
> broken.
>
> Please be harsh. "I couldn't work out what this screen wanted" is exactly what I need.
> There's a Report a problem button under Help (?) that fills in the technical details,
> or just reply to this email.
>
> Thanks!
> Rossano
