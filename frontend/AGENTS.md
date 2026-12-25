# AGENTS.md — Frontend

Guidance for working in `frontend/`. The plan, shared contracts and conventions live in the [root AGENTS.md](../AGENTS.md), and the match rules in [docs/rule.md](../docs/rule.md); read both first. This file only covers what is specific to the frontend.

**Status**: no code yet. Planned stack: Next.js (React), with the admin pages in the same app behind auth.

## Domain

**User pages**

- Live score changes for every team.
- Each team's gap to the teams above it.
- In the checkpoint format: who holds a checkpoint this round, and how many points each other team needs to hold one next round.
- Past matches with per-round results.

**Admin pages**

- Set the participating teams of a match (code and names; the OCR core matches on-screen text against them).
- Request OCR start and stop, and see its status.
- Confirm or correct values in `review`, adjust scores, and enter the points and reason of a deduction.

## Rules

- Show what the backend sends. Do not calculate standings, checkpoints or gaps here, so the rules exist in one place.
- Talk only to the backend. The admin pages never call the OCR core directly.
- Mark in-game values as provisional; only results-screen values are final.
- Show scores with their .5; never round them.
- Do not show "advancement confirmed" or "eliminated" based on a maximum round score.

## Not defined yet

- The SSE payload. It will be defined in the root AGENTS.md under "Shared contracts".
- Setup, commands and tests. Add them here with the first code.
