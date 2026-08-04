# Changelog

One line per deployed build, newest first, keyed by the `code_version` string
(`<git-sha-short>[-dirty]/<package-version>`) that the app reports in
`GET /api/v1/health` and stamps on every run and incident row — and therefore on every
beta report a tester sends. A tester who reported something must be able to find the line
where it was fixed. See [`FEEDBACK.md`](FEEDBACK.md).

Add the line on the day the build ships, not later.

## Unreleased

- Closed-beta groundwork: `TESTING.md` test plan, `FEEDBACK.md` measurement plan,
  in-app **Help → Report a problem** and **Report this failure** opening a prefilled
  GitHub issue, and `make beta-report` for weekly Layer 0 metrics.
- Removed the developer-only `/parity-check` legacy comparison route and its document.
