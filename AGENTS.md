# AGENTS.md

Guidance for coding agents working in this repository. This file is the single source of truth for the plan, module boundaries, shared contracts and the current state. The match rules live in [docs/rule.md](docs/rule.md), and component details live in each component's own `AGENTS.md`. Keep it up to date when decisions change.

## Summary

- **Problem**: Eternal Return esports is broadcast on YouTube, but live scores are not shown per team in real time. Viewers have to work out for themselves how many points a team needs to reach the top 4 or win.
- **Goal**: Read score changes from the stream with OCR and show standings plus advancement/win conditions in real time.
- **Difficulty**: Medium overall. Most of the hard work is in the OCR core: one misread goes straight to every viewer, so stability matters more than anything.
- **Current state**: OCR core reads a YouTube link or video file with yt-dlp + ffmpeg (1 fps) and prints changed values to the console. It can be started over HTTP with the stream URL and the participating teams; gRPC will replace that API (draft contract in `proto/`, not implemented). tesseract runs in-process (~0.1 s per in-game frame). Scores are read with glyph templates and confirmed over several frames. Score tables are found by the word `LEADERBOARD`, not by coordinates. No wrong value got through on the full KEL Championship finals recording, and the scores read live in rounds 1 and 3 of the Super Masters on 2026-12-25 matched the results screens (see "Accuracy" in [ocr_core/AGENTS.md](ocr_core/AGENTS.md)). OCR accuracy work is finished for now. Backend and frontend have a folder and a guide, but no code.
- **Next**: Start the backend with the score engine, and implement the gRPC server in the OCR core.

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

OCR core ↔ backend is gRPC. The OCR core is the server; the backend connects, starts a session and subscribes to its events.

| Module | Domain | Stack | Difficulty | Status |
| --- | --- | --- | --- | --- |
| OCR core (`ocr_core/`) | Track score changes in the current stream. Detect the match state from the screen type and report it to the backend. Detect on-screen deduction notices (deaths to wild animals and the like) and report which team got one | Python 3.11+, OpenCV, tesseract, ffmpeg, yt-dlp, gRPC (server, planned) | Medium-high | Stream input works; finds teams with a deduction; nothing is sent to the backend yet |
| Backend (`backend/`) | Combine everything into the state of the whole match (rounds, totals, standings, checkpoints). Push live data to the frontend. Control the OCR core. Store past matches | Go, gRPC (client), PostgreSQL, SSE | Medium-low | Not started |
| Frontend (`frontend/`) | Users: live score changes, gap to the teams above, points needed for a checkpoint in the next round, past matches. Admin: set the participating teams, request OCR start/stop, adjust scores | Next.js (React); admin pages in the same app behind auth | Low-medium | Not started |
| DB (schema in `backend/`) | Per-round results of past matches | PostgreSQL | Low | Not started |

- Decision: the OCR core takes a stream URL and reads the stream itself. The backend only hands over the URL and receives events. This is simpler than the backend relaying the stream.
- Decision: the backend is written in Go and talks to the OCR core over gRPC. The reason is one typed contract for Go and Python, not speed: a 6-hour broadcast gave fewer than 600 events. Browsers still get SSE.
- Decision: no Redis while there is a single backend process; it keeps the live state in memory.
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
- **Deductions reach the screen late.** During a round the broadcast only shows a notice; TS and KS stay as they were. The results screen, and the in-game leaderboard after it, already include them. The OCR core therefore has no deduction rules and only reports which team has a deduction. The backend subtracts it right away so the provisional total is correct during the round, and **replaces its total with the results-screen total** when that appears. Never subtract the same deduction from a results-screen total again.
  Evidence from the KEL Championship finals: round 3 DG ended on TS 9.5 but its total rose by 8.5; round 7 DTS 8.0 and 7.0.
- **A deduction can disappear again.** In the Super Masters on 2026-12-25, GIN's total after round 1 included a deduction of 1, but its total after round 2 was 1 higher than round 1 plus round 2. So take the results-screen total even if it is higher than expected, and do not keep subtracting an old deduction.
- **Not every reported death costs a point.** With 2 teams left there is no deduction: JNE's `금지구역` death at the end of round 2 of that match was not subtracted. The OCR core reports it anyway, so the backend has to check how many teams are alive.
- **Two match formats.** The 6-round points format sends the top 4 through and has no checkpoints. The checkpoint format runs 5–9 rounds.
- **Checkpoints are fixed at the start of a round** from the standings so far. Points scored during the round do not grant one retroactively.
- **Never show "advancement confirmed" or "eliminated" from a maximum round score.** Revives mean a round has no upper limit.
- **In-game team numbers are random.** Never use a panel slot number as a team id.
- **A round can be replayed**, so stored round results must be replaceable.

### What the service shows

- **Provisional total** = cumulative total through the previous round + current round TS − deductions of the current round. The first two come from the screen, the deductions from the backend's own records. The results screen then replaces it with the exact total. The in-game leaderboard only updates at the end of a round, so this value is needed during a round. For a team that wins the round, the final TS may be on screen for only one frame.
- **Both formats**: provisional standings and each team's gap to the teams above it.
- **6-round points format**: the gap to the 4th-place cutoff.
- **Checkpoint format**: which teams hold a checkpoint this round and which of them are still alive, plus the points each other team needs to hold one next round. That is the gap to the last team inside next round's checkpoint count, with ties settled by the ranking rules rather than by totals alone. If every holder is eliminated, no one can win this round.

## Broadcast screens

The live stream is 1920×1080; input details are in [ocr_core/AGENTS.md](ocr_core/AGENTS.md).

The descriptions below are from the KEL overlay. Colors, fonts and the position of the tables change per tournament; the word `LEADERBOARD` with 8 rows, `ROUND n` at the top right and the TS/KS panels were the same in the Super Masters.

There are 4 screen types. Only in-game and results carry scores. Waiting screens come before the match; then in-game and results alternate each round; the venue camera cuts in between at any time.

| Screen | How to recognize it | Use |
| --- | --- | --- |
| Waiting | White NEXT box top-left, top bar, team list on the right | Classify only. The team list can be used to validate teams |
| Venue camera | No HUD, logo and sponsor banner at the bottom | Ignore; keep last confirmed values |
| In-game | Top-right bar "KEL CIRCUIT n \| LOWER MATCH \| ROUND m", LEADERBOARD bottom-right | Read. **Provisional** values |
| Results | Large LEADERBOARD title and a table of 8 rows (KEL: title on the left; Super Masters: above the table), placement point table (10/7/5/4/3/2/1/0) | Read. **Final** values. Also shown for the other group of the same broadcast, which is ignored |

### What we know about the in-game screen

- Each team panel has a "TS 5.0 KS 4.0" line. KS = kill points. TS = kill points + currently guaranteed placement points, i.e. this round's score so far. Confirmed on the KEL Championship finals: 6,927 fully read frames fit the placement table, and the last TS matches the results screen except for deductions.
- A death without a killer costs the team 1 point (exception: only 2 teams left, see docs/rule.md). It shows up in two places:
  - The top-right kill feed, for about 7 s: `금지구역 💀 [5] DG_Curry`, with the cause where the killer's team number and name would be. The number is the panel slot, which gives the team.
  - A box at the left edge, middle height, for about 3 s: `플레이어 사망 / 원인: 금지구역`. It names no team. It can be missed: in the All-Star match a split screen covered it, and only the kill feed showed the death afterwards.
- Only `금지구역` (restricted area) was seen so far; other causes, such as wild animals, are expected to change only that word (user, not seen on screen yet). So recognize the death by the missing killer number and by the box title, not by the cause. Two other kill-feed lines have no killer either and are not deductions: `전멸 💀 [2] DAEJEON AutoArms` (team wiped out) and a green heart (revive).
- A skull on a portrait does not mean the team is out; it also shows for one dead or respawning player.
- Round 1 has no LEADERBOARD (a logo is shown instead), and an ad covers the bottom of the screen for about 15 s at the start of a round.
- The bottom-right LEADERBOARD (93, 75, 66, …) is the cumulative total through the previous round and only updates when a round ends (confirmed).
- The team panel slots (01–08, left to right) are fixed and not sorted by score. Only the spectated team's panel moves up (by 30 px), and its TS/KS line moves with it, so the vertical position is searched per slot.
- Team names appear in three forms: Korean full name (waiting), English panel name, sometimes truncated ("Gyeongbuk Ascen..."), and a 3-letter code (KEL leaderboard; the Super Masters shows the full English name there). An alias table maps them to one id.
- Round labels vary (LOWER GROUP, MATCH, FINALS); only the ROUND number is used.
- Scores can end in .5, so a dropped decimal point is a common misread (48.5 → 485). KEL writes whole numbers as 48, the Super Masters as 48.0.

## Shared contracts

These hold across components. Each component's own AGENTS.md links here instead of repeating them.

- **Never auto-apply a doubtful value.** A field that could not be read, falls below `min_confidence`, or fails format validation goes into `review` for admin confirmation. Do not guess. Accuracy comes before speed. Manual adjustment in the admin page is the safety net.
- **In-game values are provisional; results-screen values are final.** Waiting and camera screens are classified but not read, and the service keeps the last confirmed values.
- **Result keys are a contract.** The keys from the OCR core's `FrameResult.flat()` (`round`, `slotN.ts`, `leaderboardN.score`, …) are shared with the label files and the tests. They stay inside the OCR core; the backend gets team codes instead of slot and rank keys. If you change them, update `ocr_core/samples/labels.yaml`, the tests and the READMEs together.
- **Teams come from the backend.** An admin sets the participating teams, and the backend sends them when it starts a session (`StartSession`), each with a `code` (`GBA`) and `names` (`경북 어센더스`, `Gyeongbuk Ascension`). `code` is the team id in every OCR result; `names` are the aliases the OCR text is matched against. The OCR core keeps no team list of its own for streams.
- **OCR core ↔ backend: [proto/er/ocr/v1/ocr.proto](proto/er/ocr/v1/ocr.proto)** (draft) is the only definition of the calls and events; field meanings are in its comments. Change it on a shared branch, run `buf lint proto`, and regenerate the code on both sides. The rules behind it:
  - An event holds everything confirmed in one frame, and the backend applies it as a whole. Otherwise viewers could briefly see wrong standings.
  - Events are numbered per session, and the OCR core keeps all of them until the next session. After a lost connection the backend continues from the last number it processed. Without this a missed change would leave a wrong score, and a missed deduction would never come again.
  - If the OCR core restarts, the old session is gone. The backend starts a new one, keeps its own match state, and must not count a deduction twice that both sessions report.
  - A leaderboard or results table is sent only when all 8 rows were confirmed and match the current frame. Rows confirmed one by one can mix a new team with an old score.
  - A deduction names the team only, no points, one per dead player. The team is empty when it could not be read, and an admin fills it in.
  - An unset field means "not known yet", never 0.
- **Backend → frontend**: the SSE payload is not defined yet. Define it here when it is, not in a component file.

## Components

Each component has its own `AGENTS.md` for its domain, setup, commands, file layout, component rules and testing. Keep the status here up to date.

| Path | Guide | Status |
| --- | --- | --- |
| `ocr_core/` | [ocr_core/AGENTS.md](ocr_core/AGENTS.md) | Reads a stream URL (yt-dlp + ffmpeg) and prints confirmed changes; HTTP API to start and stop, to be replaced by gRPC; ~0.1 s per in-game frame; no wrong value on the finals recording, checked on 3 live rounds of another tournament |
| `backend/` | [backend/AGENTS.md](backend/AGENTS.md) | Guide only, no code |
| `frontend/` | [frontend/AGENTS.md](frontend/AGENTS.md) | Guide only, no code |
| `proto/` | [ocr.proto](proto/er/ocr/v1/ocr.proto) | Contract between the OCR core and the backend. Draft; no code uses it yet |
| `docs/` | [docs/rule.md](docs/rule.md) | Match rules for 2026 KEL |

## Roadmap

Steps 1, 2 and 4 are done: checked on one full KEL recording and 3 live rounds of the Super Masters. Step 3 is optional now that a frame takes ~0.1 s.

1. **Label VOD frames** (OCR core): collect frames from the local recordings in `ocr_core/samples/videos/`, label ground truth and extend the evaluation script. Still missing: a death with a cause other than `금지구역`.
2. **Digit template matching** (OCR core): digits use a fixed font, so replace tesseract with a template-matching classifier that reads in milliseconds. Keep tesseract for team names and labels only. Less urgent now that in-process libtesseract reads an in-game frame in ~0.1 s; mainly worth it if accuracy on VODs is better.
3. **Change detection** (OCR core, tolerance-based): skip regions that did not change; read team names once per slot.
4. **Multi-frame voting and rule checks** (OCR core): sample ~1 fps with ffmpeg and confirm values by majority across frames. Rules: the round number and the cumulative totals never go down during a match, TS and KS never go down during a round, all scores are multiples of 0.5, and the placement points of the 8 teams add up to 32 at the end of a round without forfeits. TS and KS never include deductions, so a drop within a round is a misread (they do start over from 0 each round). A cumulative total can drop only if a deduction is larger than the round score. On a violation, hold the value and alert the admin. The live/VOD frame feed (yt-dlp, ffmpeg) is done; voting goes on top of `ocr_core/changes.py`.
5. **Score engine** (backend): scoring, ranking, checkpoints and win conditions from [docs/rule.md](docs/rule.md) as pure logic with tests. It can be built and tested without OCR.
6. **Events and match state**: the event format is drafted in `proto/`. Implement the gRPC server in the OCR core, apply events in the backend, store round results in the DB. Also tell the backend when no frame has been read for some seconds: during the live run the reader once hung for 10 minutes without any error.
7. **Live page and admin page** (frontend): define the SSE payload, then build the user pages and the admin controls.

## Risks

- **YouTube terms and broadcast rights**: pulling and analyzing the stream server-side may break YouTube's terms. Ask Nimble Neuron (the game's developer) first.
- **Delay**: the broadcast runs an estimated 10–30 s behind the venue, so results could act as spoilers.
- **Layout changes**: overlays can change per season or tournament, which is why layout config is kept separate from code.

## Open questions

- [x] Is TS really kills + currently guaranteed placement points? Yes, see "What we know about the in-game screen".
- [x] Where does the deduction notice appear, and with what wording? In the kill feed and in a box on the left, see the same section.
- [ ] Does a death to a wild animal really look the same in the kill feed apart from the word? Not seen on screen yet.
- [ ] Has Nimble Neuron been asked whether server-side stream analysis is allowed?
- [x] Backend stack? Go, with gRPC to the OCR core.
- [ ] Should the format of the Super Masters survival stage be supported? The top 4 advance after 4 rounds. It is not in docs/rule.md, which only covers KEL.
- [ ] How does an admin correction reach the OCR core? The draft has no call for it: the backend keeps the corrected value, but the OCR core goes on comparing with its own.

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

- Sample images and videos are never committed; they are git-ignored under `ocr_core/samples/` (videos in `ocr_core/samples/videos/`). Their ground truth (yaml, json) is committed.
