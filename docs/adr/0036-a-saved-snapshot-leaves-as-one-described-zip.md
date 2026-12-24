# 36. A saved snapshot leaves as one zip that describes itself

- **Status:** Accepted — 2026-12-24
- **Deciders:** Rossano (owner)
- **Related:** ADR 0031 (saved snapshots), ADR 0033 (running one again),
  `api/snapshot_export.py`

## Context

A snapshot lasts as long as the server that keeps it. To cite it, deposit it or read it
in ten years, it has to leave the server and make sense without the application. What
leaves can be published, so it must hold nothing that only the server may know, and
nothing its publisher does not let others pass on.

## Decision

1. **One zip, described as an RO-Crate 1.3,** the format research archives read, with the
   run in the Process Run Crate 0.6 profile. It holds the results, reports and input
   files as they were kept, byte for byte, the whole record as `snapshot.json`, and a
   `README.md` for people.
2. **Every file is hashed before the first byte is sent.** A download that has begun
   cannot say what is wrong with it. The zip is written as it is sent, so no copy is made
   on the server, and the same snapshot gives the same bytes.
3. **A timetable or a population file goes in only under a licence known to be open:**
   CC0, CC BY, CC BY-SA, ODbL, ODC-BY, PDDL or the public domain mark. Any other,
   "not stated" included, is listed with its name and SHA-256 and left out. The list
   errs on the side of leaving out.
4. **No server path, credential or timetable link goes in.** A timetable's link can hold
   a private key anywhere in it, so all are left out.
5. **There is no one licence.** Each input states its own, and the crate says so.

## Consequences

- Who has the zip can check every file, and ask a publisher for what was left out by its
  SHA-256.
- The area files the owner uploaded go in, whatever their licence.
- The crate names no publisher and no author: the application does not know who will
  publish it. The standard recommends both, and an archive asks for them on deposit.
- The zip cannot be loaded back into the application.
