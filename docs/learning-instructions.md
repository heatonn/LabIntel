# Learning document instructions

How to produce the final "everything explained" learning document for this project.
When the project is done, point Claude (or anyone) at this file and say "write the final
learning document following docs/learning-instructions.md".

## Purpose

A tutor's walkthrough of the whole codebase, written for someone who can write basic
Python and wants to understand how a real project is put together. It must teach the
*concepts*, explain *why* each library and design decision was chosen over its
alternatives, and leave the reader able to rebuild the project without looking.

The V0.1 version (Milestones 0 to 4) exists and is the baseline for tone, depth and
structure:

- Claude Doc: https://claude.ai/artifact/GY582GiqJUN8iLqTcNgBLs
- PDF snapshot: `docs/Building-the-Jellyfin-Toolkit.pdf` (V0.1 complete, 3 Nov 2026)
- Companion: `docs/V0.1-Changes-by-Module.pdf` (every file, what changed per milestone and
  why; Claude Doc https://claude.ai/artifact/MaC9hbVgyGtwVmk7BrrqHe)

The final document extends that baseline to cover every later milestone (V0.1.1 tagging,
V0.1.2 web UI, V0.2 Compression Lab and VMAF, ...). Do not start from scratch; keep the
existing sections, update them where the code changed, and add new ones. Update the
changes-by-module document the same way, one section per module.

## Audience and voice

- Reader knows basic Python (functions, loops, lists, dicts) but not packaging, HTTP,
  testing, databases or project structure. Assume they learn fast.
- Explain every concept the first time it appears, with the smallest real example from
  the repo. Never say "obviously" or "simply".
- For every library and every design decision: what it is, what the alternative was,
  why this one. A choice without its alternative is not an explanation.
- Plain words, short sentences. Code shown is the real code from the repo, trimmed
  where noted. The repo is the source of truth; if the doc and the code disagree, the
  code is right.
- Size is not a constraint. Thoroughness is the goal.

## Required structure

**Part 1: Before the code** (concepts; each section ends with *Check yourself* questions)

1. How to use this guide, including the three ideas that run through the project
   (evidence over assumption; enforce in code, not by convention; keep the raw value
   next to the parsed one) and how to read code you did not write.
2. What we are building and the decisions behind it: the problem, the blueprint, each
   foundational decision and what it ruled out, the milestone sequence.
3. Python concepts the project uses, each tied to a line in the repo. Extend the current
   list as new features appear (e.g. SQLAlchemy sessions, `dataclasses`, async if used).
4. How programs talk over the network: HTTP, JSON, APIs, API keys, pagination.
5. The toolbox: terminal, virtual environments, pip/pyproject, git, editor.
6. *Add for later milestones:* relational databases and SQL basics (tables, keys,
   transactions, upserts, migrations); what a web framework does (for the FastAPI
   milestone); what a rules engine / pure function is (for the policy milestone).

**Part 2: The code, file by file** (one section per module, in the order you would
write them; each ends with a *Try it* exercise)

Existing (V0.1): project shape, configuration, CLI, HTTP client, API models, paging and
generators, the scan, time handling, testing, tooling, persistence (schema and store),
migrations, the Radarr connector and matching, facts and rules, the report and review
commands. Part 1 also has a relational-database primer.

To add as milestones land: the deletion tag and the write allowlist (V0.1.1, built 3 Nov
2026: `http.py` guard with `allow`, `radarr/tags.py`, migration 0003, `mark`/`unmark`/
`tag-log`; decision 0008), the file check (Milestone 5, if built), the web API and frontend
(V0.1.2), then Compression Lab and VMAF (V0.2) if they exist by then.

Each Part 2 section covers: what the file does; the concepts it uses; why it is built
this way and what the obvious alternative was; which tests cover it and what they
prove; the traps that were hit while writing it; a *Try it*.

Include a diagram wherever there is a flow, a state machine or an architecture
(the scan loop already has one; the policy decision order, the job/scan state machine
and the final architecture will each need one).

**Part 3: Reference**

- Decision register: one row per decision (decision, what it replaced, why). Extend the
  existing 25-row table; never delete a row, mark it superseded if it changed.
- Exercises: rebuild-from-memory checklist per milestone, plus the "build the next
  milestone yourself" track with traps but no solutions.
- Glossary: every term a basic-Python reader would not know.
- Further reading: official docs for each library, with what to look for.

## Material to pull from

- `docs/v0.1-plan.md`: milestones, rule order, regression test list.
- `docs/setup-notes.md`: facts verified on the real server.
- `docs/decisions/`: any recorded decision changes.
- `git log`: the actual order things were built in and the commit messages.
- The test suite: every test is a worked example; name the test that proves each claim.
- Real incidents from development, which make the best teaching material. Known ones
  so far: the SSH key sitting untracked next to the code; `dataDownload.py` passing a
  key path as a password; the 65x slow first scan and the details-once fix; the 1010 vs
  945 vs 863 movie-count gap and its three causes; the B008 ruff rule; the tests that were
  wrong before the code was (the failed admin's details request; the missing-movie link
  order); `DateCreated` being file mtime; Radarr's import dates clustering at its own
  setup; the thirteen misidentified titles found by file-name matching; the popularity
  threshold moved after reading the export; the `%` in Windows SQLite URLs vs configparser.

## Deliverables

1. The Claude Doc updated in place (same link as above), so inline edits and comments
   keep working.
2. A fresh PDF export saved as `docs/Building-the-Jellyfin-Toolkit.pdf`, replacing the
   Milestone 1 snapshot. Letter paper.
3. This file updated if the structure above changed.

## Process that worked

- Plant the outline first (headings only), then fill one section at a time in reading
  order so the reader can follow along.
- Write prose sections first, diagrams after.
- Keep existing text when extending; replace a section only when the code it describes
  changed.
- Spot-check the PDF after export (page count, first page, a code block, the last page).
