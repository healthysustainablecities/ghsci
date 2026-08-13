# Vendored auth data

## common-passwords.txt

The §4.8 compromised-password blocklist (NIST SP 800-63B: verifiers SHALL
compare new passwords against commonly-used / compromised lists).

- **Source:** SecLists, `Passwords/Common-Credentials/xato-net-10-million-passwords-100000.txt`
  (github.com/danielmiessler/SecLists) — the top 100,000 of Mark Burnett's
  10-million-password corpus.
- **Licence:** MIT (SecLists).
- **Fetched:** 2026-08-08.
- **SHA-256:** `1472aafa2561df5e3293aee252aee3ca660c12b399a283cf808bb01b39be388b`
- **Checked:** after NFC normalization, case-folded, by `auth/passwords.py`.
  The 15-character minimum already rejects most of this list; the check exists
  for long-but-common entries and to keep the control compliant if the policy
  minimum is ever lowered.

**Update process:** fetch the current file from SecLists `master`, replace,
update the hash and date here, and mention it in the PR description. Never
edit entries by hand — provenance is the point.
