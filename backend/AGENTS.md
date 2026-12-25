# AGENTS.md — Backend

Guidance for working in `backend/`. The plan, broadcast screens, shared contracts and conventions live in the [root AGENTS.md](../AGENTS.md), and the match rules in [docs/rule.md](../docs/rule.md); read both first. This file only covers what is specific to the backend.

**Status**: no code yet. The stack is still open (FastAPI or Node/TypeScript); ask the user before scaffolding.

## Domain

- **Match progress**: combine OCR events and admin adjustments into the state of the whole match: current round, round scores, deductions, totals, standings, checkpoints and the winner.
- **Score engine**: the only implementation of the match rules in this repository.
- **Live updates**: push the state to the frontend over SSE.
- **OCR control**: start and stop the OCR core with the stream URL and the participating teams (`/streams`, see [ocr_core/AGENTS.md](../ocr_core/AGENTS.md)). Admin requests go through here.
- **Storage**: save the per-round results of past matches. The DB schema and migrations live in this folder.

Not in this module: reading the stream (OCR core) and rendering (frontend).

## Rules

- The score engine is pure logic, with no DB, network or OCR access, so it can be tested alone. Start with the cases under `테스트 기준` in [docs/rule.md](../docs/rule.md).
- Rule values (placement points, checkpoint counts, number of rounds, teams that advance) come from a config per tournament.
- In-game TS/KS do not include deductions, but the results screen and the leaderboard after it do. While a round runs, subtract its deductions from the provisional total. When the results screen arrives, replace the total with the on-screen one and do not subtract them again. Recalculate standings and checkpoints in both cases.
- Store deductions separately from round scores. The difference between (previous total + final TS) and the results-screen total is the deduction actually applied; if it does not match the stored ones, flag it for the admin and keep the results-screen total.
- A deduction entered after the results screen (docs/rule.md allows this) is not in that total yet: subtract it until the next results screen shows a total that includes it.
- Fix the checkpoint teams when a round starts and keep them for that round.
- Stored round results must be replaceable, because a round can be replayed.
- The OCR event carries no points. For a death without a killer apply 1 point per dead player right away, following docs/rule.md (none when only 2 teams are left). For any other deduction wait until an admin enters the points and reason; do not guess the amount.
- Store scores so that 0.5 steps stay exact, and allow totals below 0 after deductions.
- Identify teams by `code`, never by the in-game team number or panel slot.
- Values in the OCR core's `review` are not applied until an admin confirms them.

## What to store

For each match: tournament, format, date and the 8 teams. For each round and team: placement, KS and round score. For each deduction: team, round, points and reason. Column names and types are not decided yet.

## Not defined yet

- Score event format from the OCR core and the SSE payload. Define both in the root AGENTS.md under "Shared contracts".
- Setup, commands and tests. Add them here with the first code.
