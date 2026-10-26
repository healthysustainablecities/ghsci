# GHSCI closed beta — what we would like you to do

An hour of your time, and whatever you think is wrong with it. There is no script and no
questionnaire: use it, and tell us what stopped you.

Blunt is what we want. "I had no idea what this screen wanted from me" is a finding, not
a complaint, and it is worth more to us than a polite "looks good".

**Time:** about an hour, once. Less is fine — a single report from ten minutes of use is
still a report.

## Getting in

**The URL:** <https://ghsci.hpc4ai.unito.it> — one shared instance, nothing to install.
If the page does not load, tell us and stop there; nothing else will work either.

You can also run it on your own machine (see [`INSTALL.md`](INSTALL.md)), but the
prepared example is not seeded by default and the analysis takes about 15 minutes, so
you would be waiting before you saw anything. The URL is much easier.

Three things to know, because not knowing them turns a normal experience into a bug
report:

- **There is no login yet, and everyone shares one workspace.** You can see, edit and
  delete everyone else's projects, and they can do the same to yours. Name anything
  you create `beta-<your initials>-<city>` so we can tell whose is whose. Please do not
  pass the URL on — the invitation list is the only access control there is.
  Accounts are built and will be switched on for this instance during a short
  maintenance window (`docs/DEPLOY.md`); you will get an invite link by email,
  and from then on you will see only your own projects.
- **Do not upload sensitive or unpublished data.** Anyone who can reach the URL can
  read it. Treat everything on this instance as disposable and public — we will wipe
  it after the beta.
- **Analysis is slow on purpose, not broken.** Preparing data for a city-sized region
  takes about 15 minutes. There are two prepared Las Palmas projects in the list so you
  do not have to wait to see results.

## What we would like you to do

Use it the way you would use a tool you were considering for real work. There is no
script to follow and nothing to hand in.

If you want somewhere to start:

- Open the prepared **Las Palmas 2025 — reference run (legacy 4.16 inputs)** project and
  find a number you would be willing to cite in a paper. It is legacy GHSCI 4.16's own
  Las Palmas run: every input (map, population, timetable, region) ships with the app
  and is pinned, so every instance on the same release gives the same figures. The
  other one, **Las Palmas de Gran Canaria**, fetches the latest OpenStreetMap map, so
  its numbers move when the map is refreshed; that is the choice for current data, not
  for a citation.
- Compare two indicators for that city — say food access against public transport
  access — and see whether the app lets you reach a conclusion.
- Set up a project for a small city you know, as far as the app will take you.
- Ask yourself which number in here you would *not* put in a publication, and why. You
  know this methodology; your doubts about the outputs are worth more to us than your
  doubts about the buttons.

What we are after is the moments you got stuck, confused, or suspicious. If you cannot
work out how to do something, that *is* the result — tell us rather than asking us.

## Known limitations — please do not report these

These are already on our list. Reporting them buries the findings we do not know about.

- **No scenarios, no city comparison, no report export.** Not built yet.
- **No login, shared workspace, no privacy.** Deliberate for this beta.
- **Data preparation takes ~15 minutes** on a city-sized region.
- **"Service unavailable" / 503 while others are working.** The server accepts a
  limited number of concurrent requests and rejects the rest immediately rather than
  queueing them. Wait a moment and retry — it is not a crash, and nothing is lost.
- **Projects created before a settings change may ask for a field that did not exist
  when you made them.** Fill it in and continue.
- **Maps may render slowly** on the beta server; a faster tile path is not enabled there.

## How to report

In the app: **Help (?) → Report a problem**. On a failed analysis, use **Report this
failure** in the "Technical details" panel. Both open a report already carrying the app
version and the ids we need, under a short set of headings. **No account required.**

It opens in your mail client. If nothing happens when you click it, write to
**rossano.schifanella@unito.it** directly and paste in whatever the app was showing you.

Please keep the headings and send one problem per report — separate reports are what let
us route, count and close things. Filling in each heading takes about a minute:

- **What kind of report it is** — bug, confusion, missing, methodology, or idea. It
  decides who picks it up; "a number looks wrong" and "a button looks wrong" go to
  different people.
- **What you were trying to do** — the goal, not the clicks.
- **What you expected to happen**, and **what happened instead**. This pair is the whole
  report; without it we are guessing at which of the two is wrong.
- **Any error message, quoted exactly** — paraphrased errors are not searchable.
- **Whether it happens again** when you retry. "Once, and never since" is still worth
  sending, as long as you say so.
- **The impact on you** — blocked, slowed down, or merely annoying.

A screenshot is worth adding for anything visual. Give the report a one-line subject that
would tell you which problem it was six weeks from now.

If you have access to our GitHub repository, **Help → Report on GitHub** files the same
thing as an issue, which is easier for us to track. Use it if you can; it makes no
difference to the report itself if you cannot.

Either way it sends version numbers and ids only. No logs, no data, nothing you typed.

## What happens next

We post what was reported, what we fixed, and what we decided not to fix, once a week
for the length of the beta. If you told us something and it does not appear there, we
lost it — please chase us.
