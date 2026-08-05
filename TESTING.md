# GHSCI closed beta — what we'd like you to do

Thank you for giving this an hour. Blunt is what we want: "I had no idea what this
screen wanted from me" is a finding, not a complaint, and it is more useful to us
than a polite "looks good".

**Time needed:** about 45 minutes for tasks 1–5. Task 6 is optional and takes an
extra 20 minutes, most of it waiting.

## Before you start

**The URL:** <https://ghsci.hpc4ai.unito.it> — one shared instance, nothing to install.

Three things to know, because not knowing them turns a normal experience into a bug
report:

- **There is no login, and everyone shares one workspace.** You can see, edit and
  delete everyone else's projects, and they can do the same to yours. Name anything
  you create `beta-<your initials>-<city>` so we can tell whose is whose.
- **Do not upload sensitive or unpublished data.** Anyone who can reach the URL can
  read it. Treat everything on this instance as disposable and public — we will wipe
  it after the beta.
- **Analysis is slow on purpose, not broken.** Preparing data for a city-sized region
  takes about 15 minutes. Tasks 1–5 use a city we prepared in advance, so you will not
  wait for any of them.

**Does it work?** Open the URL. You should get a welcome screen offering "Explore the
Las Palmas example". If you see that, the instance is healthy — if you do not, stop and
tell us, because nothing below will work either.

## Your tasks

Each task is a goal, not a set of clicks — if you cannot find how to do it, that is the
result we are looking for, so please tell us rather than asking us. After each one,
answer a single question: **overall, how difficult or easy was that task?** on a scale
of 1 (very difficult) to 7 (very easy).

**1. What is the population density of the Las Palmas study region?** (~3 min)
Open the Las Palmas example and find the figure you would cite in a paper.
*Done when:* you can write down a number and say what its units are.

**2. Which is better in Las Palmas — access to fresh food, or access to public
transport?** (~7 min)
*Done when:* you can name the winner and say which figure convinced you.

**3. Where in the city is walkability worst?** (~7 min)
*Done when:* you can point at a part of the map and say roughly how bad it is there.

**4. Set up a new project for a small city you know, ready to run — but do not run
it.** (~15 min)
Take it as far as the app will let you before actually starting the analysis. Name it
`beta-<your initials>-<city>`.
*Done when:* the app tells you it is ready to run, or you get stuck and can say where.

**5. Tell us one number in this application you would not put in a publication, and
why.** (~10 min)
This is the question we most want answered, and there is no wrong answer. You know this
methodology; we want your doubts about the outputs, not about the buttons.

**6. Optional — run the analysis on your project from task 4.** (~20 min, mostly
waiting)
Only do this if you have the time to leave it running. Tell us what you thought was
happening while you waited.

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

## How to report anything

In the app: **Help (?) → Report a problem**. On a failed analysis, use **Report this
failure** in the "Technical details" panel. Both open a report already carrying the app
version and the ids we need, under a short set of headings. It opens in your mail client,
so you can attach a screenshot. **No account required.**

Please keep the headings and send one problem per report — separate reports are what let
us route, count and close things. Filling in each heading takes about a minute:

- **What you were trying to do** — the goal, not the clicks.
- **What you expected to happen**, and **what happened instead**. This pair is the whole
  report; without it we are guessing at which of the two is wrong.
- **Any error message, quoted exactly** — paraphrased errors are not searchable.
- **Whether it happens again** when you retry. "Once, and never since" is still worth
  sending, as long as you say so.
- **The impact on you** — blocked, slowed down, or merely annoying.

A screenshot is worth adding for anything visual. Give the report a one-line subject that
would tell you which problem it was six weeks from now.

If you do have access to our GitHub repository, **Help → Report on GitHub** files the
same thing as an issue, which is easier for us to track. Use it if you can; it makes no
difference to the report itself if you cannot.

Either way it sends version numbers and ids only. No logs, no data, nothing you typed.

## What happens next

We post what was reported, what we fixed, and what we decided not to fix, once a week
for the length of the beta. If you told us something and it does not appear there, we
lost it — please chase us.
