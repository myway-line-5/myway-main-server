# MyWay 메인 서버

서울 지하철 2·5·9호선 경로 안내 앱 **MyWay**의 메인 서버 (Python + FastAPI).
3계층 구조: 앱(Kotlin) → **메인 서버(이 저장소)** → AI 서비스(Python·FastAPI).
API 명세는 서버 실행 후 FastAPI /docs (http://127.0.0.1:8000/docs).

## 실행법

### Windows

```powershell
# 1. venv 생성 + 활성화
python -m venv .venv
.venv\Scripts\activate

# 2. 의존성 설치
pip install -r requirements.txt

# 3. 환경변수 파일 준비 (.env는 gitignore — 커밋 금지)
Copy-Item .env.example .env

# 4. DB 스키마 생성 + 데이터 적재
python scripts\init_db.py myway.db
python scripts\load_data.py myway.db data

# (선택) 시각표·편의시설 적재 — 원본 CSV가 <repo>\..\temp-data에 있어야 함
python scripts\load_detail_data.py myway.db

# 5. 서버 실행
python main.py
```

(python 명령이 없다면 py -3 런처를 쓴다)

### Linux / macOS

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env

.venv/bin/python scripts/init_db.py myway.db
.venv/bin/python scripts/load_data.py myway.db data

# (선택) 시각표·편의시설 적재 — 원본 CSV가 <repo>/../temp-data에 있어야 함
.venv/bin/python scripts/load_detail_data.py myway.db

.venv/bin/python main.py
```

### 환경변수 (.env)

| 변수 | 필수 | 값 |
| --- | --- | --- |
| AI_SERVER_AUTH_TOKEN | O | AI 서버와 공유하는 Bearer 토큰. 생성: `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| AI_SERVER_BASE_URL | O | AI 서버 주소. 로컬 시연 기준 http://127.0.0.1:8000 (메인도 8000 포트를 쓰므로 동시 실행 시 AI 포트는 다르게 지정) |
| MYWAY_EXPECTED_AI_PROVIDER |  | AI 응답 X-AI-Provider 기대 모드. mock=모의 시험, gemini=실제 연동. 불일치 시 조건 미반영 (기본 mock) |
| MYWAY_DB_PATH |  | 메인 DB 파일 경로 (기본 myway.db) |
| AI_INTERPRET_TIMEOUT_SECONDS |  | AI 해석 타임아웃(초). 기본 25 = AI 처리 예산 20초 + 여유 |
| SEOUL_API_KEY |  | 서울시 실시간 지하철 API 인증키(열린데이터광장 발급). 없으면 실시간 엔드포인트가 not_configured |

나머지(세션 TTL·서울시 API 타임아웃·캐시 TTL 등)는 `.env.example` 참고.
토큰 또는 base URL이 없거나 http/https가 아니면 서버 시작이 검증 단계에서 실패한다. 토큰·인증키는 코드·저장소·채팅방에 절대 올리지 않는다 (.env는 gitignore).

## 테스트

```bash
python -m pytest
```

mock AI 스텁으로 AI 서버 없이 단위 테스트를 돌린다 (conditions·reset·interpret·realtime·routes·sessions·station_confirm·stations 8종).

## API 개요

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| GET | /v1/stations | 전체 역 목록 |
| GET | /v1/stations/search | 역 이름 검색 |
| GET | /v1/stations/{station_id}/detail | 역 상세 (편의시설·첫막차 등, 상세 데이터 적재 시) |
| POST | /v1/stations/resolve | 역 후보 확보 (동명·교정 제안) |
| POST | /v1/stations/confirm | 역 확정 |
| POST | /v1/stations/release | 확정 역 해제 |
| POST | /v1/stations/swap | 출발·도착 교체 |
| POST | /v1/conditions/interpret | 자연어 해석 (AI 서비스 경유) |
| POST | /v1/conditions/reset | 제한·선호만 초기화 (출발·도착역 유지) |
| POST | /v1/conditions/new-search | 조건 전체 초기화 (AI 모드 새 검색) |
| POST | /v1/routes/search | 경로 탐색. optimization 기준 3종 (shortest_time / minimum_transfer / minimum_fare), 응답에 요금·fare_version 포함 |
| GET | /v1/realtime/arrivals | 실시간 도착정보 (서울시 API를 메인이 대신 호출, 약 10초 캐시) |
| GET | /v1/realtime/trains/{train_no} | 고정한 열차의 현재 위치 |

세션 기반 엔드포인트는 X-Session-ID 헤더로 조건 상태를 구분한다. 상세 요청/응답 스키마는 /docs.

## 구성

```
app/
  config.py     환경변수 설정 (시작 시 검증)
  db.py         SQLite 메인 DB (Station / RouteEdge / StationFacility / TrainSchedule / StationFirstLast / meta)
  catalog.py    역 카탈로그 (시작 시 DB→메모리)
  sessions.py   세션 조건 상태 (X-Session-ID, 늦은 응답 폐기)
  conditions.py AI 계약 조건(snake_case) ↔ 앱 DTO(camelCase) 변환·검증
  ai_client.py  메인→AI HTTP 클라이언트 (urllib, 재시도 0회)
  routing.py    4번(myway-algorithm) 모듈 동적 로드 + 조건부 다익스트라 탐색
  seoul_client.py  서울시 실시간 API 클라이언트 (도착정보·열차 위치, 호출 한도 보호 캐시)
  schemas.py    요청/응답 DTO
  routers/
    stations.py    역 목록·검색·상세·resolve·confirm·release·swap
    interpret.py   자연어 해석 (AI 서비스 경유)
    conditions.py  조건 초기화·새 검색
    routes.py      경로 탐색 (optimization 기준·요금 포함)
    realtime.py    실시간 도착정보·열차 위치
  main.py       앱 팩토리 create_app()
scripts/
  init_db.py    스키마 생성
  load_data.py  전처리 산출물 CSV 적재 (필수 컬럼·참조 일치·수치 양수 검증)
  load_detail_data.py  시각표·편의시설 적재 (temp-data 원본 CSV, 2·5·9호선)
data/           전처리 산출물 (2·5호선 전체 + 9호선, 148 노드) + 임시 manifest.json
tests/          단위 테스트 (test_*.py 8종 + conftest)
```

manifest.json은 아직 임시 상태다(4번 myway-algorithm 정식 산출물 이관 대기). 정식 이관 시 data/와 manifest를 함께 교체한다.
