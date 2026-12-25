# er_scoreboard_v2

이터널 리턴 e스포츠 유튜브 중계에서 점수를 OCR로 읽어 실시간 순위와 진출·우승 조건을 보여 주는 서비스입니다.

| 경로 | 역할 | 상태 |
| --- | --- | --- |
| [`ocr_core/`](ocr_core/README.md) | 스트림의 점수 변화 추적, 경기 상태 감지, 감점 받은 팀 알림 | 스트림 읽기 동작, 백엔드 전송과 감점 감지는 아직 |
| [`backend/`](backend/AGENTS.md) | 경기 진행 상황 취합, 실시간 전송, OCR 제어, 지난 경기 저장(DB) | 시작 전 |
| [`frontend/`](frontend/AGENTS.md) | 실시간 점수 페이지, 관리자 페이지 | 시작 전 |
| [`docs/rule.md`](docs/rule.md) | 2026 KEL 경기 규칙 | 점수·순위·진출 판정의 기준 |

전체 기획, 모듈 간 약속, 브랜치 규칙은 [AGENTS.md](AGENTS.md)에 있습니다.
