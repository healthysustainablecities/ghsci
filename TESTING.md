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

Choose **Create account** and use the email address we invited. You get a link by email
to confirm it, and you are in. With another address, an administrator has to accept you
first.

You can also run it on your own machine (see [`INSTALL.md`](INSTALL.md)), but the
analysis of the prepared example takes about 15 minutes there, so you would be waiting
before you saw anything. The URL is much easier.

Three things to know, because not knowing them turns a normal experience into a bug
report:

- **Your projects are private to your account.** Other testers cannot see them. The
  administrators who run the server can.
- **Do not upload sensitive or unpublished data.** This is a test server: projects may be
  wiped during the beta, and we will wipe them after it. Download what you want to keep.
- **Analysis is slow on purpose, not broken.** Preparing data for a city-sized region
  takes about 15 minutes. It runs on the server: you can close the page and come back.

## What we would like you to do

Use it the way you would use a tool you were considering for real work. There is no
script to follow and nothing to hand in.

If you want somewhere to start:

- Choose **Use the example** to get your own copy of Las Palmas de Gran Canaria, already
  set up, and press **Run analysis**. When it finishes, find a number you would be
  willing to cite in a paper.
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

- **No scenarios, no city comparison.** Not built yet.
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
