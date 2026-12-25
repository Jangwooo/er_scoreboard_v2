# AGENTS.md

Guidance for coding agents working in this repository. This file is the single source of truth for the plan, module boundaries, shared contracts and the current state. The match rules live in [docs/rule.md](docs/rule.md), and component details live in each component's own `AGENTS.md`. Keep it up to date when decisions change.

## Summary

- **Problem**: Eternal Return esports is broadcast on YouTube, but live scores are not shown per team in real time. Viewers have to work out for themselves how many points a team needs to reach the top 4 or win.
- **Goal**: Read score changes from the stream with OCR and show standings plus advancement/win conditions in real time.
- **Difficulty**: Medium overall. Most of the hard work is in the OCR core: one misread goes straight to every viewer, so stability matters more than anything.
- **Current state**: OCR core reads a YouTube link or video file with yt-dlp + ffmpeg (1 fps) and prints changed values to the console. The backend starts it over HTTP with the stream URL and the participating teams. tesseract runs in-process (~0.1 s per in-game frame). First live run (KEL Circuit 4, ~15 min, see `ocr_core/samples/live_logs/`): teams match, but TS/KS, leaderboard scores, elimination marks and the round number flicker frame to frame. Backend and frontend have a folder and a guide, but no code.
- **Next**: Multi-frame voting and rule checks (roadmap 4) to stop the flicker; capture live frames to fix leaderboard decimal validation and the skull threshold; then score events to the backend.

## Architecture

```
YouTube stream
      │
      ▼
  OCR core ──match state, score changes, teams with a deduction──▶ Backend ──SSE──▶ Frontend: user pages
      ▲                                                            │  │  ▲
      └───────────────── start / stop, teams ──────────────────────┘  │  └── teams, OCR control, adjustments ── Frontend: admin pages
                                                                      ▼
                                                                      DB
```

| Module | Domain | Stack | Difficulty | Status |
| --- | --- | --- | --- | --- |
| OCR core (`ocr_core/`) | Track score changes in the current stream. Detect the match state from the screen type and report it to the backend. Detect on-screen deduction notices (deaths to wild animals and the like) and report which team got one | Python 3.11+, OpenCV, tesseract, ffmpeg, yt-dlp | Medium-high | Stream input works; nothing is sent to the backend yet; no deduction detection |
| Backend (`backend/`) | Combine everything into the state of the whole match (rounds, totals, standings, checkpoints). Push live data to the frontend. Control the OCR core. Store past matches | FastAPI (Python everywhere) or Node/TypeScript, PostgreSQL, Redis, SSE | Medium-low | Not started |
| Frontend (`frontend/`) | Users: live score changes, gap to the teams above, points needed for a checkpoint in the next round, past matches. Admin: set the participating teams, request OCR start/stop, adjust scores | Next.js (React); admin pages in the same app behind auth | Low-medium | Not started |
| DB (schema in `backend/`) | Per-round results of past matches | PostgreSQL | Low | Not started |

- Decision: the OCR core takes a stream URL and reads the stream itself. The backend only hands over the URL and receives events. This is simpler than the backend relaying the stream.
- Decision: match rules are calculated in the backend only. The OCR core reports what is on the screen, and the frontend shows what the backend sends. Neither works out standings, checkpoints or gaps itself.
- Decision: admin pages control the OCR core through the backend, never directly.
- Decision: the DB has no top-level folder. Only the backend touches it, so its schema and migrations live in `backend/`.
- SSE, not WebSocket, for user push. Pushes go one way only.
- CPU only; no GPU needed.
- Deployment: Docker on a single VPS to start.

## Tournament rules

**[docs/rule.md](docs/rule.md) is the only source for scoring, ranking, advancement and win conditions** (2026 KEL regulations, in Korean). Read it before writing or changing any code that touches them, and do not copy its tables into other docs. Its test cases (`테스트 기준`) are the minimum tests for the score engine.

- Before changing logic marked `[해석]`, or anything under `규정에 답이 없는 것`, ask the user. Do not guess.
- Keep rules in a config file per tournament, not in code. The KEL values do not apply to the Masters.

What every module has to account for:

- **Kills are not kill points.** A kill is worth 0.5 or 1 KS depending on when and where it happens. Scores move in steps of 0.5 and are never rounded to integers.
- **On-screen scores do not include deductions.** The broadcast only shows a notice that a team got one; TS, KS, the leaderboard and the results screen stay as they were. The OCR core therefore has no deduction rules and only reports which team has a deduction. The backend keeps deductions separate, subtracts them from the totals, and recalculates standings and checkpoints when one is added, even after the round has ended.
- **Two match formats.** The 6-round points format sends the top 4 through and has no checkpoints. The checkpoint format runs 5–9 rounds.
- **Checkpoints are fixed at the start of a round** from the standings so far. Points scored during the round do not grant one retroactively.
- **Never show "advancement confirmed" or "eliminated" from a maximum round score.** Revives mean a round has no upper limit.
- **In-game team numbers are random.** Never use a panel slot number as a team id.
- **A round can be replayed**, so stored round results must be replaceable.

### What the service shows

- **Provisional total** = cumulative total through the previous round + current round TS − deductions. The first two come from the screen, the deductions from the backend's own records. The in-game leaderboard only updates at the end of a round, so this value is needed during a round. (TS meaning is still a hypothesis; see below.)
- **Both formats**: provisional standings and each team's gap to the teams above it.
- **6-round points format**: the gap to the 4th-place cutoff.
- **Checkpoint format**: which teams hold a checkpoint this round and which of them are still alive, plus the points each other team needs to hold one next round. That is the gap to the last team inside next round's checkpoint count, with ties settled by the ranking rules rather than by totals alone. If every holder is eliminated, no one can win this round.

## Broadcast screens

The live stream is 1920×1080; input details are in [ocr_core/AGENTS.md](ocr_core/AGENTS.md).

There are 4 screen types. Only in-game and results carry scores. Waiting screens come before the match; then in-game and results alternate each round; the venue camera cuts in between at any time.

| Screen | How to recognize it | Use |
| --- | --- | --- |
| Waiting | White NEXT box top-left, top bar, team list on the right | Classify only. The team list can be used to validate teams |
| Venue camera | No HUD, logo and sponsor banner at the bottom | Ignore; keep last confirmed values |
| In-game | Top-right bar "KEL CIRCUIT n \| LOWER MATCH \| ROUND m", LEADERBOARD bottom-right | Read. **Provisional** values |
| Results | Large LEADERBOARD on the left, placement point table (10/7/5/4/3/2/1/0) | Read. **Final** values |

### What we know about the in-game screen

- Each team panel has a "TS 5.0 KS 4.0" line. KS = kill points. TS is believed to be kill points + currently guaranteed placement points, i.e. this round's score so far. Evidence: TS−KS was 1.0 for every surviving team and 0 only for the eliminated team. **Unverified; check against VODs.**
- The bottom-right LEADERBOARD (93, 75, 66, …) is the cumulative total through the previous round and only updates when a round ends (confirmed).
- The team panel slots (01–08, left to right) are fixed and not sorted by score. Only the spectated team's panel moves up (by 30 px), and its TS/KS line moves with it, so the vertical position is searched per slot.
- Team names appear in three forms: Korean full name (waiting), English panel name, sometimes truncated ("Gyeongbuk Ascen..."), and a 3-letter code (leaderboard). An alias table maps them to one id.
- Round labels vary (LOWER GROUP, MATCH, FINALS); only the ROUND number is used.
- Scores can end in .5, so a dropped decimal point is a common misread (48.5 → 485). Format validation catches this.

## Shared contracts

These hold across components. Each component's own AGENTS.md links here instead of repeating them.

- **Never auto-apply a doubtful value.** A field that could not be read, falls below `min_confidence`, or fails format validation goes into `review` for admin confirmation. Do not guess. Accuracy comes before speed. Manual adjustment in the admin page is the safety net.
- **In-game values are provisional; results-screen values are final.** Waiting and camera screens are classified but not read, and the service keeps the last confirmed values.
- **Result keys are a contract.** The keys from the OCR core's `FrameResult.flat()` (`round`, `slotN.ts`, `leaderboardN.score`, …) are shared with the label files and the future backend. If you change them, update `ocr_core/samples/labels.yaml`, the tests and the READMEs together.
- **Teams come from the backend.** An admin sets the participating teams, and when the backend starts a stream (`POST /streams` on the OCR core, see `ocr_core/AGENTS.md`) it sends them as `[{"code": "GBA", "names": ["경북 어센더스", "Gyeongbuk Ascension"]}, ...]`. `code` is the team id in every OCR result; `names` are the aliases the OCR text is matched against. The OCR core keeps no team list of its own for streams.
- **OCR core → backend events** must cover three things: match state (screen type, round number), score changes, and which team has a deduction (the team only, no points). The format is not defined yet, and neither is the SSE payload (backend → frontend). Define them here when they are, not in a component file.

## Components

Each component has its own `AGENTS.md` for its domain, setup, commands, file layout, component rules and testing. Keep the status here up to date.

| Path | Guide | Status |
| --- | --- | --- |
| `ocr_core/` | [ocr_core/AGENTS.md](ocr_core/AGENTS.md) | Reads a stream URL (yt-dlp + ffmpeg) and prints changed values; HTTP API for the backend; ~0.1 s per in-game frame; first live run shows flickering values |
| `backend/` | [backend/AGENTS.md](backend/AGENTS.md) | Guide only, no code |
| `frontend/` | [frontend/AGENTS.md](frontend/AGENTS.md) | Guide only, no code |
| `docs/` | [docs/rule.md](docs/rule.md) | Match rules for 2026 KEL |

## Roadmap

The most important thing now is measuring accuracy on real broadcast frames; 4 samples say nothing about a full broadcast.

1. **Label VOD frames** (OCR core): collect frames from the local recordings in `ocr_core/samples/videos/`, label ground truth and extend the evaluation script. Verify the TS meaning (kills + guaranteed placement points) at the same time, and collect frames that show a deduction notice.
2. **Digit template matching** (OCR core): digits use a fixed font, so replace tesseract with a template-matching classifier that reads in milliseconds. Keep tesseract for team names and labels only. Less urgent now that in-process libtesseract reads an in-game frame in ~0.1 s; mainly worth it if accuracy on VODs is better.
3. **Change detection** (OCR core, tolerance-based): skip regions that did not change; read team names once per slot.
4. **Multi-frame voting and rule checks** (OCR core): sample ~1 fps with ffmpeg and confirm values by majority across frames. Rules: the round number and the cumulative totals never go down during a match, TS and KS never go down during a round, all scores are multiples of 0.5, and the placement points of the 8 teams add up to 32 at the end of a round without forfeits. On-screen scores do not include deductions, so any such drop is a misread (TS and KS do start over from 0 each round). On a violation, hold the value and alert the admin. The live/VOD frame feed (yt-dlp, ffmpeg) is done; voting goes on top of `ocr_core/changes.py`.
5. **Score engine** (backend): scoring, ranking, checkpoints and win conditions from [docs/rule.md](docs/rule.md) as pure logic with tests. It can be built and tested without OCR.
6. **Events and match state**: define the OCR event format, apply events in the backend, store round results in the DB.
7. **Live page and admin page** (frontend): define the SSE payload, then build the user pages and the admin controls.

## Risks

- **YouTube terms and broadcast rights**: pulling and analyzing the stream server-side may break YouTube's terms. Ask Nimble Neuron (the game's developer) first.
- **Delay**: the broadcast runs an estimated 10–30 s behind the venue, so results could act as spoilers.
- **Layout changes**: overlays can change per season or tournament, which is why layout config is kept separate from code.

## Open questions

- [ ] Is TS really kills + currently guaranteed placement points?
- [ ] Where on the screen does the deduction notice appear, and with what wording?
- [ ] Has Nimble Neuron been asked whether server-side stream analysis is allowed?
- [ ] Backend stack: FastAPI or Node/TypeScript?

Questions about the rules themselves are listed in [docs/rule.md](docs/rule.md) under `규정에 답이 없는 것`.

## Conventions

- Existing docs, code comments, docstrings and CLI help are in Korean; identifiers are in English. Follow the language of the file you are editing.
- Commit messages are in English: an imperative one-line subject, plus a body with the reason and verification results when needed.
- Commit on a feature branch, never directly on `main`. Each module has its own branch; changes to shared docs, rules or contracts go on a separate short-lived branch so every module can pick them up from `main`.

  | Branch | Scope |
  | --- | --- |
  | `main` | Integrated state that every module branch starts from |
  | `feat/ocr-core` | `ocr_core/` |
  | `feat/backend` | `backend/`, including the DB schema |
  | `feat/frontend` | `frontend/` |

- Only add large files such as sample images when they are needed. Videos are never committed; they go in `ocr_core/samples/videos/`, which is git-ignored.
