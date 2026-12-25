# AGENTS.md — OCR core

Guidance for working in `ocr_core/`. The plan, broadcast screens, shared contracts and conventions live in the [root AGENTS.md](../AGENTS.md), and the match rules in [docs/rule.md](../docs/rule.md); read both first. This file only covers what is specific to the OCR core.

## Domain

- **Score changes**: track every score change in the current stream.
- **Match state**: detect it from the screen type and the round number, and report it to the backend.
- **Deductions**: detect a death without a killer (restricted area, wild animal, …) and report the team, once per dead player. Nothing else: no points, no recalculation, no check for the "only 2 teams left" exception. In-game TS/KS never include deductions, so a TS or KS that drops within a round is a misread.

Not in this module: totals, standings, checkpoints and win conditions (backend).

## Input

- The live input stream is **1920×1080**. This is the native coordinate space of `config/layout.yaml`, so stream frames need no crop or resize.
- `--crop` exists only for the phone screenshots in `samples/` (3120×1440, video area `280,0,2560,1440`). Do not build the live path around it.

## Setup

```bash
cd ocr_core
sudo apt install tesseract-ocr ffmpeg  # system dependencies (libtesseract comes with tesseract-ocr)
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
```

## Common commands

Run everything from `ocr_core/`.

```bash
pytest                                                   # full test suite (needs tesseract)
python -m ocr_core frame.png --pretty                    # read one 1920x1080 frame
python -m ocr_core shot.jpg --crop 280,0,2560,1440       # phone screenshot sample
python -m ocr_core stream <youtube-url|file> --teams teams.json   # read a stream, print changed values
python -m ocr_core serve --port 8100                     # HTTP API for the backend (see Stream API)
python scripts/draw_layout.py frame.png --out /tmp/overlay.png   # draw layout boxes for calibration
python scripts/benchmark.py samples/labels.yaml          # accuracy per preprocessing variant

# accuracy on the KEL Championship finals recording (needs samples/videos/, see "Accuracy")
ffmpeg -i samples/videos/sample_eng.mp4 -vf fps=1 -q:v 2 -start_number 0 samples/videos/frames/eng/%05d.jpg
python scripts/scan_frames.py samples/videos/frames/eng --teams samples/kel_championship_finals/teams.json --out scan.jsonl
python scripts/eval_finals.py scan.jsonl --errors
python scripts/build_glyphs.py samples/videos/frames/eng   # rebuild the glyph templates
python scripts/build_glyphs.py <frames> --tables samples/super_masters_s13/results.yaml --font s13   # table fonts of another tournament
```

## Stream API

**To be replaced by gRPC.** The contract with the backend is [ocr.proto](../proto/er/ocr/v1/ocr.proto) (draft, not implemented). The HTTP API below is what runs today; remove it once the gRPC server works, since nothing else uses it.

One HTTP request starts reading a stream; only one match is read at a time.

```
POST   /streams  {"url": "https://www.youtube.com/watch?v=...",
                  "teams": [{"code": "GBA", "names": ["경북 어센더스", "Gyeongbuk Ascension"]}, ...]}
                 → 202 started / 400 bad request / 409 already reading
GET    /streams  → current (or last) session status: state, frames, dropped, last_ms, error
DELETE /streams  → stop
```

- `teams` comes from the backend, so the OCR core only does OCR. `code` becomes the team id; every entry in `names` (Korean name, English panel name, …) is an alias. `config/teams.yaml` is only the fallback for the single-frame CLI and the sample tests.
- YouTube links are resolved with yt-dlp; local files and other URLs go straight to ffmpeg. ffmpeg samples `stream.fps` frames per second (default 1) scaled to 1920×1080.
- Live input drops stale frames and always reads the newest one if OCR falls behind; files are read frame by frame without dropping.
- Confirmed changes are printed to stdout per frame (`ocr_core/changes.py`, see "Confirming values"). Waiting and camera screens only print the screen switch.
- Output is console only.

## Pipeline

1. **Normalize** to 1920×1080 (optional crop first, for samples only).
2. **Classify** the screen. In-game and results are decided by text; only waiting and camera still use fixed probes (color regions, templates) from `layout.yaml`. In-game is decided first, not by color, because the top bar changes per tournament (`is_ingame`): a line of letters ending in the round number at the top right, plus either a TS/KS label or a readable round number. TS/KS alone is not enough, since highlight replays show the panels too. Results is any other frame with a large `LEADERBOARD` title and a table of 8 rows below it.
3. **In-game extraction** (provisional): round number; per slot TS/KS, team name and elimination; bottom-right cumulative leaderboard.
   - A panel is found by its grey TS/KS labels. If more than half are missing, an ad covers the bottom and all panels count as hidden (not `review`).
   - Elimination comes from TS−KS, the placement points a team is guaranteed so far: living teams share the highest value. The skull icon is not used, because it also shows for a single dead or respawning player.
   - Footage of an earlier match (shown during interviews) looks like the in-game screen. If the leaderboard does not hold this match's teams, the frame becomes `unknown`. The same check applies to the results screen, because one broadcast can show two groups.
   - Deaths without a killer are read from the kill feed, see "Deductions" below.
   - The round number is the last letter of the top-right line, found by its contrast with the bar, so it works for light text on dark and dark text on light.
4. **Tables** (`board.py`): the results table (final) and the in-game cumulative leaderboard are found from the word `LEADERBOARD`, which every tournament shows, although font, colors and position differ. No table coordinates are configured, only the area to search in.
   - tesseract gives word positions. Below the title, 8 rows at equal distance are fitted, and columns come from where words line up. If tesseract missed a row, every possible position is tried and kept only if exactly one lets all 8 totals be read.
   - The rightmost number column is the total, the one left of it the kill score. The name column is the one that reads closest to the participating teams (rank badges next to the name otherwise read as letters).
   - The in-game position is reused while the title stays the same, and searched again after 3 frames with an unread cell (`relocate_after`).
   - A small `LEADERBOARD` on another screen (the break screen of the Super Masters) is not a results screen: its title is too small (`min_title_height`).
5. **Digit reading**: every score and the round number are compared glyph by glyph with templates of the broadcast font (`glyphs.py`, `config/templates/glyphs/`). A glyph that is covered or close to two digits is not read. TS and KS are only accepted next to their label, so a covered leading digit cannot turn 10.5 into 0.5. The grey labels blur much more than the white digits on a live stream, so they have their own lower threshold (`label_min_score`); the digit threshold is unchanged.
   Tables can have a different font per tournament, so a kind can list several (`glyphs: [results, s13_kills, s13_total]`); each column is read with the one font that reads most of it. If no font reads half of the column, the font is unknown: the decimal point is found by shape and the integer and the decimal are read separately by tesseract with a majority vote. That fallback is less accurate, so it is never used once a font has read this kind of table: the table is then only covered or fading.
   Font options: `stretch` evens out the brightness per cell (the leader's row is yellow and darker), `always_decimal` refuses a number without a point (20.0 would become 200), `dot_min_score` is a lower threshold for the point alone, which is faint in the leader's row. A font that lacks some digits needs `min_score` ≥ 0.92, so that a missing digit is left unread instead of read as a similar one (6 and 8 reach 0.897).
   Number kinds without `glyphs` in `layout.yaml`, rounds 8–9 (no template yet) and round numbers in another font fall back to tesseract: tight crop → 4× upscale → Otsu → tesseract psm 7. tesseract runs in-process through the libtesseract C API (`tessapi.py`, ctypes): each worker thread (`ocr.workers`, 4) creates one engine on first use and keeps it until `OcrCore.close()`, i.e. until the stream ends. `tesseract.backend: cli` switches back to one process per call. If format validation fails (e.g. decimal required, 0.5 steps), retry with 4 variants including psm 13 and take a majority vote. Identical crops are served from a byte cache. Low-confidence or unreadable fields go to `review`.
6. **Team matching**: Korean name, truncated English name and code all resolve to one id from the backend's team list. Each team appears once per screen, so clear rows are settled first and the rest are matched against the teams left (DIN is DJN if GIN is on another row). A tie between two teams is left empty.
7. **Rule checks**: values go to `review` if the 8 TS−KS values do not fit the placement table, a table is not in descending order (only the row that breaks it, if removing one row fixes it), total − FK is not an integer, or the total is below FK.

### Confirming values

`ChangeTracker` (`changes.py`, settings under `confirm` in `layout.yaml`) decides what leaves the module:

- A value is confirmed when 2 of the last 3 readings agree.
- A new round needs 10 equal readings in a row, because it clears the per-round values. Readings taken meanwhile are applied together with it.
- When the in-game screen ends, the last frame is confirmed on its own if all TS/KS were read and pass the rule checks. The winner's final score is often on screen for only one frame.
- Impossible changes (round going back; TS/KS dropping, a slot changing team or an elimination undone within a round) are held and reported once.
- A field is reported for review only after 10 unreadable frames in a row; item icons cover numbers for a few seconds all the time.

### Deductions

A death without a killer shows in two places (`deaths.py`, coordinates under `ingame.death_notice` in `layout.yaml`):

| | Kill feed, top right | Box, left edge at middle height |
| --- | --- | --- |
| Looks like | `금지구역 💀 [5] DG_Curry` | `플레이어 사망 / 원인: 금지구역` |
| On screen | about 7 s | about 3 s |
| Names the team | yes, the number is the panel slot | no |
| Role here | detection | cross-check |

- **Kill feed**: read on every in-game frame. A line is a death if it has a red skull, a victim number and white text before the skull. It is a normal kill if that text has a killer number or is a player name (`GSL_Nizika`), otherwise a death without a killer. Both checks are needed: on a live stream the killer's number can blur until it is not found. That also leaves out `전멸 💀 [5] Daegu Guardians` (team wiped out, red text), knockdowns (orange heart) and revives (green heart). The cause itself is never compared, because it is expected to be the only part that differs.
- **Box**: only the title is compared, since the cause below it changes. It cannot be the trigger: at 27:00 of the All-Star recording a split screen covered it, and only the kill feed showed the death afterwards.
- **Team**: the slot of the victim number. If the player name starts with another team's code (`DG_Curry`), or the slot is confirmed as another team, the team stays empty.
- **`ChangeTracker`** reports a death after 2 readings if the box is also up, after 4 (`death_votes_no_box`) if not, and only once while the line stays up. Without the box, one reading with a killer makes the whole line a normal kill; with the box, the majority decides, because a killer number was found by mistake in the first 1–2 readings of a real `금지구역` death (Super Masters, round 2). A death goes out with team `None` for an admin if the team never became clear, or if the box appeared but no line was found within 10 frames.
- Deaths are events, not state, so they are in `FrameResult.deaths` and `FrameChanges.deaths`, not in `flat()`.

| File | Role |
| --- | --- |
| `config/layout.yaml` | Coordinates, color ranges, thresholds, number formats |
| `config/teams.yaml` | Team alias table |
| `config/templates/glyphs/` | Digit and label templates per font, built by `scripts/build_glyphs.py` |
| `config/templates/death/` | Box title, skull and team number templates for `deaths.py`, same script |
| `samples/` | Ground truth `labels.yaml` and the sample frames. Images and videos are git-ignored and stay local |
| `samples/videos/` | Local recordings for VOD work, git-ignored: `sample_eng.mp4` (6.2 h) is the 2026 KEL Championship finals, rounds 1–7; `sample_kor.mp4` (4.6 h) is the 2026 All-Star match with a different overlay. Both 1920×1080 |
| `samples/super_masters_s13/` | Live run on 2026-12-25 (Super Masters season 13, KEL group A): two labeled frames, the results screens and the team list |
| `samples/kel_championship_finals/` | Ground truth for `sample_eng.mp4`: 96 random frames, the 7 results screens, the 2 deductions and the team list |
| `ocr_core/frame.py` | Normalize, crop, color fraction, template matching |
| `ocr_core/classifier.py` | Screen classifier |
| `ocr_core/glyphs.py` | Reads numbers by comparing glyph templates |
| `ocr_core/digits.py` | Digit/text reading, format validation, majority vote, cache |
| `ocr_core/tessapi.py` | libtesseract via ctypes; one long-lived engine per thread |
| `ocr_core/teams.py` | Team alias matching |
| `ocr_core/ingame.py` | Decides in-game, reads the round number and the team panels |
| `ocr_core/board.py` | Finds and reads the leaderboard and the results table from the word `LEADERBOARD` |
| `ocr_core/deaths.py` | Finds deaths without a killer in the kill feed and the box |
| `ocr_core/runner.py` | Runs field reads in parallel on a thread pool |
| `ocr_core/pipeline.py` | `OcrCore`: full flow and review decisions |
| `ocr_core/labels.py` | Loads ground truth labels for tests and the benchmark |
| `ocr_core/stream.py` | Source resolution (yt-dlp), ffmpeg frame reader, `StreamSession` |
| `ocr_core/changes.py` | Confirms values over several frames, applies the time rules, formats changes for the console |
| `ocr_core/server.py` | HTTP API (`POST/GET/DELETE /streams`) |
| `ocr_core/cli.py` | Single-frame, `stream` and `serve` commands |
| `scripts/draw_layout.py` | Draws config boxes and the tables it found on a frame for calibration |
| `scripts/benchmark.py` | Accuracy per preprocessing variant against labels |
| `scripts/scan_frames.py` | Reads a folder of frames in parallel and writes one JSON line per frame |
| `scripts/eval_finals.py` | Compares a scan with the finals ground truth, before and after confirming |
| `scripts/build_glyphs.py` | Builds the glyph templates from half of the labeled frames, and the death templates from rounds 1–3; with `--tables`, the table fonts of another tournament |

## Accuracy

Measured on the full KEL Championship finals recording (22,326 frames at 1 fps, 8,881 of them in-game). Ground truth is 96 randomly chosen frames plus the 7 results screens, labeled by hand.

| | tesseract (before) | Glyph templates (now) |
| --- | --- | --- |
| Labeled fields correct | 80.4% | 99.8% |
| Labeled fields wrong and not in `review` | 75 | 0 |
| In-game frames recognized | 7,485 | 8,881 |
| Mean time per in-game frame (8 processes in parallel) | 186 ms | 88 ms |
| Mean time per results frame | – | 262 ms (17 ms with fixed coordinates; the table is searched in every frame) |
| Mean time per other frame | – | 19 ms (1 ms before results was decided by text) |

- The templates were built from every other labeled in-game frame. On the 31 in-game frames that were not used, accuracy went from 81.3% to 99.5%, and wrong fields from 31 to 0.
- After confirming, all 2,926 labeled in-game fields were correct within 2 s; 2 of them had already changed on screen by then. The whole recording gave 2 review requests and no rule violation.
- Deductions: exactly 2 were reported, both correct (round 3 DG at 2:54:03, round 7 DTS at 5:38:17), 1 s after they appeared. A highlight replay of one was ignored. The last in-game TS minus these deductions equals the increase on the results screen for all 56 team-rounds.
- The same rules also report exactly the 2 `금지구역` deaths in the All-Star recording (0:27:02, 3:29:47), out of 2,875 death lines read. Templates come from rounds 1–3 only, but the thresholds were set while looking at all 4 deaths.
- Results screens: 352 frames, every value correct. 2 more frames, where a transition graphic covers the table, are `unknown`.
- All-Star recording (other overlay, same TS/KS font), every 5th frame: 97.8% of TS/KS fields read. 1,255 of the 1,256 fully read frames fit the placement table; in the other one the broadcast itself showed a wrong value for one frame.

### Live run, 2026-12-25

Super Masters season 13, KEL group A, rounds 1–3. Other table layout and fonts than KEL, same TS/KS panels. The results screens, read by eye, are the ground truth (`samples/super_masters_s13/results.yaml`).

- Previous total + last in-game TS, and previous kill score + last KS, against the results screen:

  | Round | Kill score | Total | Note |
  | --- | --- | --- | --- |
  | 1 | 8/8 | 8/8 | after subtracting the one reported deduction (GIN) |
  | 2 (replayed from the recording) | 8/8 | 7/8 | GIN is 1 higher than expected: the deduction of round 1 was taken back. JNE had a `금지구역` death with 2 teams left, and the results screen does not subtract it |
  | 3 | 8/8 | 8/8 | no deduction |

- Results screen of round 3, read with templates from rounds 1–2 only: 15 of 16 numbers correct, none wrong. 18.5 was left unread, because there was no 8 yet. 8 and 0 reach 0.884 in that font, so a threshold of 0.80 could have read 10.5.
- In-game leaderboard in the second half of round 3, with templates built up to the first half: 5,428 of 5,456 scores read (99.5%), none wrong.
- In-game leaderboard at the start of round 4, all scores new and templates from rounds 1–3: all 848 scores in 106 frames correct.
- The fonts still lack 8 and 9 in `s13_total` and `s13_board`.
- The reader hung for 10 minutes in round 3 without an error (see `_read_run` in `glyphs.py`, fixed). 1 fps recordings do not contain most transition frames, so a clean rescan does not rule out such a problem.

## Stage 1 results

These numbers are from the 4 phone screenshots and the earlier tesseract-only reader.

On the 4 samples (waiting, camera, in-game, results) the screen type and every value matched ground truth: 16 TS/KS, 8 leaderboard, 16 results-table numbers, 8 team names, elimination marks and the round number.

Benchmark on the 40 known numbers:

| Method | Correct / 40 |
| --- | --- |
| No Otsu + psm 7 (4× scale) | 29 |
| Otsu + psm 7 (4–8× scale; scale barely matters) | 37 |
| Otsu + psm 7 + tight crop | 38 |
| Above + psm 13 fallback (full pipeline) | 40 |

- Tight cropping alone fixed a results-table 5.5 read as 9.5; margins and borders were throwing off thresholding and recognition.
- Fields that always have a decimal (TS/KS, results table) use format validation to reject misreads like 40.0 or 165.0.
- A bold "60" was only read by psm 13, which is why the fallback vote includes psm 13.
- No-Otsu was the least stable and often fell through to the slow path.

**Speed** (2 cores, after parallelizing): in-game 14.6 s → 7.6 s per frame, results 7.0 s → 3.8 s. Spawning a tesseract process per call dominates.

**Speed with in-process libtesseract** (8-core aarch64, same 4 samples, cache off): in-game 1.9 s → 0.1 s per frame, results 1.2 s → 0.08 s, versus the CLI backend on the same machine. Output is identical to the CLI on all 240 benchmark calls. The first frame takes a few hundred ms longer while the engines load.

**Stream check**: the 4 samples encoded as an H.264 video (1920×1080) and read through `stream` matched all 73 label values.

## Not implemented yet

- No gRPC server and no output to the backend: score changes, match state and deductions only go to the console. `ChangeTracker` confirms field by field, so the server has to group fields per team and hold a leaderboard or results table back until all 8 rows match the frame (on the finals recording 81 frames had a mixed or unfinished table).
- No region-level change detection; every sampled frame is fully read (roadmap step 3). Team names are the only fields still read by tesseract every frame.

## Known limitations

- Accuracy was measured on one full recording and 3 live rounds of another tournament, and the thresholds were tuned while looking at them.
- Only `금지구역` deaths were seen. Wild animal deaths are expected to look the same apart from that word, but neither recording has one.
- Rounds 8 and 9 have no digit template and are read by tesseract.
- The All-Star match is not supported: teams play in pairs and the leaderboard differs, so its frames become `unknown` as another match.
- The waiting and camera screens are still recognized by color, so another tournament's versions are not recognized yet.
- First live run, 2026-10-11, KEL Circuit 4 round 3 (`samples/live_logs/`, team list in the same folder). Teams matched almost every frame (two 1-frame swaps to ROX). Not checked against ground truth. The problems below were seen before the glyph templates and confirming were added; see "Live run, 2026-12-25" for the current reader:
  - TS/KS often go to `review` (about a third of frames have one); on one run all 16 were in `review` on the first in-game frame.
  - TS always read equal to KS. This is correct while no team is eliminated.
  - Leaderboard scores flip 7.5↔75.0 and 15.0↔1.0: the leaderboard format allows integers, so a dropped decimal or digit passes validation.
  - Elimination marks flip False↔True; the 0.80 skull threshold looks wrong for compressed live video.
  - Round read as 30 for one frame; 1–2 s `unknown` frames appear mid in-game.
  - tesseract prints debug statistics (`Total count=0 …`) to the console for empty crops.
- The result cache only hits on byte-identical crops; live video has compression noise, so the hit rate may be low.
- Teams NRG, GIN, JSD, BS: only the codes are confirmed; name mappings are guesses.

## Rules

The cross-component rules (doubtful values go to `review`, provisional vs final values, the `FrameResult.flat()` key contract) are in the root AGENTS.md under "Shared contracts". On top of those:

- **No coordinates, colors or thresholds in code.** They live in `config/layout.yaml` as `[x, y, w, h]` in 1920×1080 frame space. When the overlay changes (it can change per season or tournament), edit the config, not the code.
- Team names resolve to the id (3-letter code) in `config/teams.yaml`. Do not fill in code↔name mappings without evidence; mark guesses as guesses in a comment.

## Testing

- Run `pytest` after every change; everything must pass (94 tests today).
- For changes to reading or confirming, also rescan the finals recording and compare with "Accuracy". 틀림 (wrong) must stay 0.
- `tests/test_samples.py` is a regression test on real broadcast frames from `samples/labels.yaml` and `samples/super_masters_s13/labels.yaml`. If it fails, accuracy dropped: do not edit expected values to make it pass. Change a label only with evidence the label itself is wrong.
- The images are not in git, so this test is skipped on a machine without them: run it where they exist before trusting a green run.
- When handling a new screen or tournament, add frames to `samples/` (local only) and commit their ground truth in `labels.yaml` (format in `labels.example.yaml`). Prefer real 1920×1080 stream frames over phone screenshots.
- Keep the logic tests (`test_digits.py`, `test_teams.py`, `test_classifier.py`) runnable without tesseract.
- For changes that affect speed, report processing time before and after.

## Recalibrating for a new overlay

1. Put real frames in `samples/`, at least one per screen type.
2. Draw the boxes: `python scripts/draw_layout.py samples/x.png --out /tmp/overlay.png`.
3. Fix coordinates and HSV ranges in `config/layout.yaml`; repeat step 2 until boxes line up.
4. If the table font changed, write the results screens down like `samples/super_masters_s13/results.yaml`, add the fonts to `layout.yaml` and run `scripts/build_glyphs.py <frames> --tables <results.yaml> --font <name>`. If the TS/KS font changed, label frames like `samples/kel_championship_finals/`. The position of the tables needs no calibration.
5. Update `config/teams.yaml` for the participating teams.
6. Add ground truth for the new frames to `samples/labels.yaml`.
7. Run `pytest` and `python scripts/benchmark.py samples/labels.yaml`.
