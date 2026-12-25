# OCR 코어

이터널 리턴 e스포츠 중계 프레임에서 점수 정보를 읽는 모듈입니다. 프레임 한 장을 받아 화면 종류를 분류하고, 인게임 화면과 집계 화면에서 값을 읽어 JSON으로 돌려줍니다. 유튜브 링크나 영상 파일을 주면 ffmpeg로 프레임을 뽑아 계속 읽고, 바뀐 값을 콘솔에 출력합니다. 기획은 [루트 AGENTS.md](../AGENTS.md), 경기 규칙은 [docs/rule.md](../docs/rule.md), 1단계 결과는 [AGENTS.md](AGENTS.md)에 정리되어 있습니다.

> `config/layout.yaml`은 2026 KEL CIRCUIT 3 유튜브 중계 샘플 4장(대기, 현장 카메라, 인게임, 집계)으로 보정했습니다. KEL 챔피언십 결승 녹화(6.2시간)로 정확도를 재 보니, 직접 라벨한 96장에서 칸의 99.8%를 맞게 읽었고 나머지는 모두 보류(`review`)였습니다. 틀린 값이 그대로 나간 칸은 없습니다. 자세한 수치는 [AGENTS.md](AGENTS.md)의 Accuracy에 있습니다. 글꼴과 배치가 다른 슈퍼 마스터즈 시즌13 라이브(2026-12-25)에서도 확인했습니다.

## 설치

시스템에 `tesseract`(libtesseract 포함)와 `ffmpeg`가 있어야 합니다.

```bash
sudo apt install tesseract-ocr ffmpeg   # Debian/Ubuntu
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
```

## 사용

```bash
python -m ocr_core frame.png --pretty
python -m ocr_core shot.jpg --crop 280,0,2560,1440   # 3120x1440 폰 스크린샷의 좌우 여백 제거
```

### 스트림

```bash
python -m ocr_core stream "https://www.youtube.com/watch?v=..." --teams teams.json   # 유튜브 라이브/영상
python -m ocr_core stream vod.mp4 --teams teams.json                               # 영상 파일
python -m ocr_core serve --port 8100                                               # 백엔드용 HTTP 서버
```

`teams.json`은 백엔드 요청의 `teams`와 같은 형식입니다. `--teams`를 빼면 `config/teams.yaml`을 씁니다.

```json
{"teams": [{"code": "GBA", "names": ["경북 어센더스", "Gyeongbuk Ascension"]}, {"code": "NRG"}]}
```

지금은 HTTP로 읽기를 시작하고 멈춥니다. 한 번에 한 경기만 읽습니다. 백엔드와의 통신은 gRPC로 바꿀 예정이고, 초안은 [ocr.proto](../proto/er/ocr/v1/ocr.proto)에 있습니다.

```
POST   /streams   {"url": "...", "teams": [...]}   → 202 시작 / 400 요청 오류 / 409 이미 읽는 중
GET    /streams                                     → 현재 세션 상태
DELETE /streams                                     → 중지
```

- 유튜브 링크는 yt-dlp로 실제 영상 주소를 얻어 ffmpeg에 넘깁니다. 프레임은 `layout.yaml`의 `stream.fps`(기본 1장/초)로 뽑아 1920×1080으로 맞춥니다.
- 라이브는 OCR이 밀리면 오래된 프레임을 버리고 최신 프레임을 읽습니다. 파일은 버리지 않습니다.
- 여러 프레임에서 같은 값이 나와야 확정하고, 확정값이 바뀐 필드만 출력합니다(아래 "값 확정"). `review`에 든 필드나 읽지 못한 필드는 마지막 값을 유지합니다.

```
[00:00:04] #4 ingame R6 (98 ms)
  slot1.ts  5.0 → 6.0
  slot1.ks  4.0 → 5.0
```

```python
from ocr_core import OcrCore
from ocr_core.frame import load_image

with OcrCore() as core:
    result = core.process(load_image("frame.png"))
    result.screen    # waiting | camera | ingame | results | unknown
    result.flat()    # {"round": 5, "slot1.ts": 5.0, "leaderboard1.score": 93, ...}
    result.review    # 자동 반영하면 안 되는 필드 → 관리자 확인으로
```

## 처리 흐름

1. **정규화**: (선택) crop 후 1920×1080으로 맞춥니다.
2. **화면 분류**: 인게임은 색이 아니라 글자로 먼저 판단합니다. 상단 바의 색이 대회마다 다르기 때문입니다. 우상단에 `ROUND n`으로 끝나는 글자 줄이 있고, 하단 패널의 TS/KS 라벨이 보이거나 라운드 숫자가 읽히면 인게임입니다. 하이라이트 재방송에는 TS/KS가 있어도 `ROUND n`이 없습니다. 집계 화면도 색이 아니라 큰 `LEADERBOARD` 제목과 그 아래 8줄의 표가 있는지로 판단합니다. 대기와 카메라 화면만 아직 고정 요소(색상 영역, 템플릿)로 구분합니다. 대기와 현장 카메라 화면은 분류만 하고, 읽기는 하지 않습니다. 이때 서비스는 마지막 확정값을 유지합니다.
3. **인게임 추출**(임시값): 라운드 번호, 8개 슬롯의 TS/KS·팀명·탈락 여부, 우하단 누적 리더보드를 읽습니다.
   - 관전 중인 팀 패널만 30px 위로 올라옵니다. 회색 TS/KS 라벨이 보이는 위치를 슬롯마다 고릅니다. 절반 넘게 안 보이면 광고가 하단을 덮은 것으로 보고 점수를 읽지 않습니다.
   - "TS 5.0 KS 4.0" 줄은 오른쪽 정렬이라 값 위치가 길이에 따라 바뀝니다. 오른쪽부터 숫자를 읽되, 바로 왼쪽에 라벨이 보일 때만 믿습니다. 앞자리가 아이콘에 가려 10.5가 0.5로 읽히는 것을 막기 위해서입니다.
   - 탈락 여부는 TS − KS로 판정합니다. 이 값은 지금까지 보장된 순위 점수라서, 살아 있는 팀은 모두 같고 탈락한 팀보다 높습니다. 해골 표시는 선수 한 명이 죽었을 때도 나와서 쓰지 않습니다.
   - 인터뷰 중에 나오는 지난 경기 장면은 누적 점수판의 팀 구성이 참가팀과 다르면 버립니다. 집계 화면도 마찬가지라, 같은 방송에 나오는 다른 조의 순위표는 읽지 않습니다.
   - 처치자 없는 사망(금지구역, 야생 동물 등)을 우상단 킬 로그에서 찾아 감점받을 팀을 알립니다(아래 "감점 감지").
4. **집계 추출**(확정값): 순위별 팀명과 집계표 숫자를 읽습니다.
   - 집계표와 인게임 누적 점수판은 좌표를 정해 두지 않고 `LEADERBOARD` 글자를 기준으로 찾습니다(`ocr_core/board.py`). 제목 아래에서 같은 간격으로 놓인 8줄을 찾고, 글자가 모인 위치로 이름 칸과 숫자 칸을 정합니다. 그래서 대회마다 배치나 글꼴이 달라도 설정을 바꾸지 않습니다.
   - 숫자 칸 중 맨 오른쪽이 총점, 그 왼쪽이 킬 점수입니다. 이름 칸은 참가팀 이름과 가장 비슷하게 읽히는 칸입니다.
   - 인게임 점수판은 제목이 그대로면 앞에서 찾은 위치를 다시 씁니다.
5. **숫자 읽기**: 숫자를 읽고 결과를 검증합니다.
   - 점수와 라운드 숫자는 방송 글꼴의 글자 견본(`config/templates/glyphs/`)과 한 글자씩 비교해 읽습니다. 가려졌거나 두 숫자와 비슷하면 읽지 않습니다.
   - 회색 TS/KS 라벨은 라이브 화질에서 흰 숫자보다 많이 뭉개져서 기준을 따로 낮게 둡니다(`label_min_score`). 숫자의 기준은 그대로입니다.
   - 라운드 숫자는 바탕색과의 차이로 글자 줄의 맨 끝 글자를 찾아 읽습니다. 밝은 바탕에 어두운 글자여도 됩니다.
   - 순위표는 대회마다 글꼴이 달라서, 견본 여러 벌 중 그 표가 가장 많이 읽히는 것 하나로 읽습니다. 맞는 견본이 없는 처음 보는 글꼴이면 소수점을 모양으로 찾아 정수부와 소수부를 따로 tesseract로 읽고, 결과가 갈리면 비워 둡니다.
   - 견본이 없는 칸(8·9라운드 번호, 글꼴이 다른 대회의 라운드 번호 등)은 tesseract로 읽습니다. 먼저 빠른 경로(타이트 크롭 → 4배 확대 → Otsu → psm 7)를 씁니다.
   - tesseract는 프로세스를 매번 띄우지 않고 libtesseract를 프로세스 안에서 부릅니다. 워커 스레드마다 엔진을 하나씩 띄워 스트림이 끝날 때까지 재사용합니다(`tesseract.backend: lib`).
   - 결과가 형식 검증(예: 소수점 필수, 0.5 단위)에 실패하면 psm 13을 포함한 4개 변형으로 다시 읽어 다수결합니다.
   - 같은 바이트의 크롭은 캐시에서 바로 돌려줍니다.
   - 신뢰도가 `min_confidence`보다 낮거나 읽지 못한 필드는 `review` 목록에 들어갑니다.
6. **팀 매칭**: 한글 정식명, 잘린 영문 패널명(`Gyeongbuk Ascen...`), 3글자 코드를 백엔드가 준 참가팀 목록의 같은 팀 id로 모읍니다. 한 화면에 팀은 한 번씩만 나오므로 확실한 줄부터 정하고, 나머지는 남은 팀에서 찾습니다. 두 팀과 똑같이 비슷하면 비워 둡니다.
7. **규칙 검사**: 8팀의 TS − KS가 순위 점수표와 맞지 않거나, 누적 점수판이나 집계표가 점수순이 아니거나, 집계표의 총점 − FK가 정수가 아니거나, 총점이 FK보다 작으면 관련된 칸을 `review`에 넣습니다.

### 값 확정

`ocr_core/changes.py`가 프레임별 값을 모아 내보낼 값을 정합니다. 기준은 `layout.yaml`의 `confirm`에 있습니다.

- 최근 3번 읽은 값 중 2번이 같으면 확정합니다.
- 다음 라운드로 넘어가는 것은 10번 연속 같아야 확정합니다. 그동안 읽은 값은 모아 두었다가 함께 반영합니다.
- 인게임 화면이 끝날 때, 마지막 프레임의 모든 TS/KS가 규칙 검사를 통과했으면 한 번만 읽었어도 확정합니다. 우승 팀의 최종 점수는 한 프레임만 나오는 일이 많습니다.
- 라운드 안에서 TS/KS가 줄거나, 슬롯의 팀이 바뀌거나, 라운드 번호가 돌아가는 변화는 반영하지 않고 알립니다.
- 10프레임 연속으로 읽지 못한 칸만 관리자 확인 대상으로 알립니다.

### 감점 감지

처치자 없이 죽으면 그 팀이 감점을 받습니다. `ocr_core/deaths.py`가 화면의 두 곳을 봅니다.

- **킬 로그**(우상단, 약 7초): `금지구역 💀 [5] DG_Curry`처럼 처치자가 없는 줄을 찾습니다. 라이브에서는 처치자의 번호 칸이 뭉개져 안 보이기도 해서, 해골 왼쪽 글자가 선수 이름(`GSL_Nizika`)이어도 일반 킬로 봅니다. 죽은 선수의 번호가 하단 패널의 슬롯 번호라서 팀을 알 수 있습니다. `전멸` 줄(빨간 글자), 기절(주황 하트), 부활(초록 하트)은 감점이 아닙니다.
- **알림 상자**(왼쪽 가운데, 약 3초): `플레이어 사망 / 원인: 금지구역`. 팀이 나오지 않고 화면 분할에 가려지기도 해서, 킬 로그에서 놓친 사망이 없는지 확인하는 데만 씁니다.

원인에 따라 문구만 바뀔 것으로 보고 문구는 비교하지 않습니다. 상자가 함께 보이면 두 번, 안 보이면 네 번 읽었을 때 사망 한 건에 한 번만 알립니다. 그사이 한 번이라도 처치자가 보이면 일반 킬입니다. 상자가 함께 나왔으면 더 많이 읽힌 쪽을 따릅니다. 팀을 확정하지 못하면 팀을 비워 관리자 확인으로 넘깁니다. 몇 점을 뺄지는 백엔드가 정합니다.

```
[02:54:03] #10443 ingame R3 (92 ms)
  처치자 없는 사망: DG (DG_Curry)
```

## 구성

| 파일 | 역할 |
| --- | --- |
| `config/layout.yaml` | 좌표, 색상 범위, 임계값, 숫자 형식 |
| `config/teams.yaml` | 팀 별칭 표 (CIRCUIT 3 샘플에서 옮김, 코드↔이름 대응 일부는 추정) |
| `config/templates/glyphs/` | 글꼴별 숫자·라벨 견본. `scripts/build_glyphs.py`로 만듦 |
| `config/templates/death/` | 감점 감지용 견본(상자 제목, 해골, 팀 번호 칸). 같은 스크립트로 만듦 |
| `samples/` | 정답 라벨 `labels.yaml`과 샘플 프레임. 이미지와 영상은 git에 올리지 않고 로컬에만 둠 |
| `samples/kel_championship_finals/` | KEL 챔피언십 결승 녹화의 정답 (무작위 96장, 집계 화면 7장, 감점 2건, 팀 목록) |
| `samples/super_masters_s13/` | 슈퍼 마스터즈 시즌13 라이브의 프레임 두 장과 정답, 집계 화면 값, 팀 목록 |
| `ocr_core/frame.py` | 정규화, crop, 색상 비율, 템플릿 매칭 |
| `ocr_core/classifier.py` | 화면 분류기 |
| `ocr_core/glyphs.py` | 글자 견본 비교로 숫자 읽기 |
| `ocr_core/digits.py` | 숫자·텍스트 읽기, 형식 검증, 다수결, 캐시 |
| `ocr_core/tessapi.py` | libtesseract를 ctypes로 호출, 스레드마다 엔진 하나를 유지 |
| `ocr_core/stream.py` | yt-dlp로 주소 얻기, ffmpeg 프레임 읽기, 스트림 세션 |
| `ocr_core/changes.py` | 여러 프레임으로 값 확정, 시간 규칙 검사, 콘솔 출력 형식 |
| `ocr_core/server.py` | 백엔드용 HTTP API |
| `ocr_core/teams.py` | 팀 별칭 매칭 |
| `ocr_core/ingame.py` | 인게임 판단, 라운드 번호와 팀 패널 추출 |
| `ocr_core/board.py` | `LEADERBOARD` 글자를 기준으로 누적 점수판과 집계표를 찾아 읽음 |
| `ocr_core/deaths.py` | 처치자 없는 사망(감점) 감지 |
| `ocr_core/pipeline.py` | `OcrCore`: 전체 흐름과 검토 필드 판정 |
| `scripts/draw_layout.py` | 설정 박스와 찾은 순위표를 프레임 위에 그려 보정을 돕는 스크립트 |
| `scripts/benchmark.py` | 정답 라벨로 전처리 변형별 정확도를 재는 스크립트 |
| `scripts/scan_frames.py` | 프레임 폴더를 병렬로 읽어 프레임마다 한 줄씩 JSON으로 저장 |
| `scripts/eval_finals.py` | 스캔 결과를 결승 정답과 비교 (확정 전, 확정 후) |
| `scripts/build_glyphs.py` | 라벨한 프레임의 절반으로 글자 견본을, 1~3라운드로 감점 감지 견본을 만듦. `--tables`로 다른 대회의 순위표 글꼴도 만듦 |

## 좌표 보정

오버레이가 바뀌는 시즌이나 대회에는 다시 보정합니다. 상단 바의 색이나 글꼴, 순위표의 위치만 바뀐 것이라면 좌표는 고칠 것이 없습니다(대기·현장 카메라 화면은 아직 색으로 구분합니다).

1. 실제 중계 프레임을 `samples/`에 넣습니다. 대기, 현장 카메라, 인게임, 집계 화면을 화면별로 한 장 이상 넣으세요.
2. 박스를 그려 확인합니다.

   ```bash
   python scripts/draw_layout.py samples/ingame.jpg --crop 280,0,2560,1440 --out /tmp/overlay.png
   ```

3. `config/layout.yaml`의 좌표와 HSV 범위를 고치고, 박스가 맞을 때까지 2번을 반복합니다.
4. 글꼴이 바뀌었으면 견본을 새로 만듭니다. 순위표는 견본이 없어도 읽지만 못 읽는 칸이 많습니다.
   - 순위표만 바뀌었으면 집계 화면의 값을 `samples/super_masters_s13/results.yaml`처럼 적고, `layout.yaml`의 `glyphs.fonts`에 새 글꼴을 추가한 뒤 만듭니다. 0~9가 모두 모이기 전에는 `min_score`를 0.92 이상으로 두세요. 견본이 없는 숫자를 비슷한 숫자로 읽지 않게 하기 위해서입니다.

     ```bash
     python scripts/build_glyphs.py <프레임 폴더> --tables samples/super_masters_s13/results.yaml --font s13
     ```
   - TS/KS 글꼴이 바뀌었으면 `samples/kel_championship_finals/`처럼 프레임을 라벨합니다.
5. `config/teams.yaml`을 참가팀에 맞게 고칩니다.
6. `samples/labels.yaml`에 새 프레임의 정답을 추가합니다(형식은 `labels.example.yaml`).
7. 테스트와 벤치마크를 돌립니다.

   ```bash
   pytest
   python scripts/benchmark.py samples/labels.yaml
   ```


## 테스트

```bash
pytest
```

- `test_digits.py`, `test_teams.py`, `test_classifier.py`: tesseract 없이 도는 로직 테스트입니다.
- `test_pipeline_synthetic.py`: 설정 좌표대로 그린 합성 프레임으로 파이프라인 전체를 tesseract와 함께 돌립니다. 실제 방송 정확도가 아니라, 구성 요소가 서로 맞물리는지를 확인합니다.
- `test_board.py`: `LEADERBOARD` 글자로 표 찾기, 배치가 다른 집계 화면, 소수점과 글꼴 처리를 확인합니다.
- `test_deaths.py`: 킬 로그 줄과 알림 상자 감지, 사망 한 건에 한 번만 알리는지를 확인합니다.
- `test_samples.py`: `samples/labels.yaml`과 `samples/super_masters_s13/labels.yaml`의 실제 프레임으로 회귀 테스트를 합니다. 이미지는 git에 없으므로, 로컬에 없으면 건너뜁니다.
- `test_stream.py`: 변경 추적, 참가팀 요청 검증, 소스 판별, ffmpeg 프레임 읽기를 확인합니다(ffmpeg가 없으면 마지막 테스트는 건너뜀).

## 아직 하지 않은 것

기획 문서의 다음 단계에 해당하는 부분입니다.

- 대기·현장 카메라 화면을 색 대신 글자로 구분하기
- gRPC 서버를 만들어 백엔드로 점수 변화, 경기 상태, 감점 보내기 (지금은 콘솔 출력만). 끝나면 HTTP API는 없앱니다
- 금지구역이 아닌 원인(야생 동물 등)의 사망 화면 확인하기. 두 녹화 영상에는 없었습니다
- 8·9라운드 번호 견본 만들기
- 변화 감지로 바뀌지 않은 영역 다시 읽지 않기
