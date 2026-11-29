"""역 상세 데이터 적재 — temp-data의 원본 CSV를 SQLite에 적재한다.

적재 대상 (2·5·9호선만):
- 서울교통공사_서울 도시철도 열차운행시각표_*.csv → TrainSchedule + StationFirstLast
- 서울교통공사_편의시설 현황_*.csv → StationFacility

역 매칭: 역사명+호선 → stations.csv의 station_name+line 1차,
        역사코드(fare_station_code, 앞 0 제거) 2차 fallback.

사용: python scripts/load_detail_data.py [db_path] [temp_data_dir]
기본 temp_data_dir: <repo>/../temp-data
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import Database, init_db  # noqa: E402

TARGET_LINES = ("2", "5", "9")

# [로컬 보완] 편의시설 CSV의 호선 코드 → 노선 번호
LINE_CODE_MAP = {"01호선": "1", "02호선": "2", "03호선": "3", "04호선": "4",
                 "25호선": "5", "26호선": "6", "27호선": "7", "28호선": "8", "41호선": "9"}

# 주중주말 코드 → day_type
DAY_TYPE_MAP = {"DAY": "WEEKDAY", "SAT": "SATURDAY", "END": "HOLIDAY"}

# 편의시설 CSV 컬럼 → (facility_code, facility_name)
FACILITY_COLUMNS = {
    "문화공간여부": ("cultural_space", "문화공간"),
    "휠체어리프트여부": ("wheelchair_lift", "휠체어 리프트"),
    "만남의장소여부": ("meeting_place", "만남의 장소"),
    "환승주차장여부": ("transfer_parking", "환승 주차장"),
    "자전거보관소여부": ("bike_parking", "자전거 보관소"),
    "엘리베이터여부": ("elevator", "엘리베이터"),
    "유인보관소(티러기지)여부": ("manned_luggage", "유인 보관소"),
    "무인민원발급기여부": ("unmanned_civil_service", "무인 민원발급기"),
    "환전키오스크여부": ("exchange_kiosk", "환전 키오스크"),
    "수유실여부": ("nursing_room", "수유실"),
}


def _read_csv(path: Path, encoding: str = "euc-kr") -> list[dict[str, str]]:
    with open(path, encoding=encoding, newline="") as f:
        return list(csv.DictReader(f))


def load_station_index(db: Database) -> dict[tuple[str, str], str]:
    """(name, line) → station_id 매칭 인덱스. 괄호 포함 역명은 괄호 제거 버전도 함께 등록."""
    import re
    index: dict[tuple[str, str], str] = {}
    for r in db.query_all("SELECT station_id, name, line FROM Station"):
        name, line, sid = r["name"], r["line"], r["station_id"]
        index[(name, line)] = sid
        # "흑석(중앙대입구)" → "흑석" 별칭도 등록 (원본이 중복되지 않게)
        short = re.sub(r"\(.*?\)", "", name).strip()
        if short and short != name:
            index.setdefault((short, line), sid)
    return index


def match_station(
    name: str, line: str, station_index: dict[tuple[str, str], str], code_index: dict[str, str], code: str | None
) -> str | None:
    sid = station_index.get((name, line))
    if sid:
        return sid
    if code:
        return code_index.get(code.lstrip("0") or code)
    return None


def load_detail(db_path: str, temp_dir: Path, stations_csv: Path | None = None) -> dict[str, int]:
    init_db(db_path)
    db = Database(db_path)

    # stations.csv에서 fare_station_code 매핑 로드 (fallback용)
    code_index: dict[str, str] = {}
    if stations_csv and stations_csv.exists():
        for r in _read_csv(stations_csv, encoding="utf-8-sig"):
            code = (r.get("fare_station_code") or "").strip()
            if code:
                code_index[code] = r["node_id"]

    station_index = load_station_index(db)
    counts = {"schedule": 0, "facility": 0, "firstlast": 0, "unmatched_schedule": 0, "unmatched_facility": 0}

    try:
        with db._lock:
            db._conn.execute("BEGIN")
            db._conn.execute("DELETE FROM TrainSchedule")
            db._conn.execute("DELETE FROM StationFacility")
            db._conn.execute("DELETE FROM StationFirstLast")

            # --- 열차運行시각표 ---
            timetable_files = sorted(temp_dir.glob("서울교통공사_서울 도시철도 열차운행시각표_*.csv"))
            # [로컬 보완] 시각표 CSV가 없어도 편의시설만 적재할 수 있게 (시각표 표는 비운 채로 둠)
            if not timetable_files:
                print(f"열차운행시각표 CSV 없음: 시각표는 건너뜀 ({temp_dir})")
            else:
                # 파일명 날짜 기준 최신본 선택 (예: _20260901 가 _240810 보다 최신)
                latest = max(timetable_files, key=lambda p: p.name)
                schedule_rows: list[tuple] = []
                first_last: dict[tuple[str, str, str, str], list[str]] = {}

                for row in _read_csv(latest):
                    line = row["호선"].strip()
                    if line not in TARGET_LINES:
                        continue
                    name = row["역사명"].strip()
                    code = row["역사코드"].strip()
                    sid = match_station(name, line, station_index, code_index, code)
                    if not sid:
                        counts["unmatched_schedule"] += 1
                        continue
                    day_type = DAY_TYPE_MAP.get(row["주중주말"].strip(), "WEEKDAY")
                    direction = row["방향"].strip()
                    is_express = 1 if row["급행여부"].strip() == "1" else 0
                    dep = row["열차출발시간"].strip() or None
                    arr = row["열차도착시간"].strip() or None
                    schedule_rows.append(
                        (sid, line, day_type, direction, is_express, arr, dep,
                         row["출발역"].strip() or None, row["도착역"].strip() or None)
                    )
                    if dep:
                        key = (sid, line, direction, day_type)
                        first_last.setdefault(key, []).append(dep)

                db._conn.executemany(
                    "INSERT INTO TrainSchedule (station_id, line, day_type, direction, is_express,"
                    " arrival_time, departure_time, origin_station, destination_station)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    schedule_rows,
                )
                counts["schedule"] = len(schedule_rows)

                # 첫차·막차 집계
                fl_rows = []
                for (sid, line, direction, day_type), times in first_last.items():
                    fl_rows.append((sid, line, direction, day_type, min(times), max(times)))
                db._conn.executemany(
                    "INSERT INTO StationFirstLast (station_id, line, direction, day_type, first_departure, last_departure)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    fl_rows,
                )
                counts["firstlast"] = len(fl_rows)

            # --- 편의시설 (서울교통공사 + 9호선1단계 등 *편의시설*.csv 모두) ---
            facility_files = sorted(temp_dir.glob("*편의시설*.csv"))
            if facility_files:
                fac_rows: list[tuple] = []
                # [로컬 보완] 지선이 갈라지는 역(성수·신도림·강동)은 같은 이름·노선의 station_id가 2개 → 모두에 넣는다
                import re
                fac_index: dict[tuple[str, str], list[str]] = {}
                # (이미 db._lock을 잡고 있어 query_all을 쓰면 같은 잠금을 다시 기다리며 멈춤 → 연결을 직접 씀)
                for sid_, name_, line_ in db._conn.execute("SELECT station_id, name, line FROM Station").fetchall():
                    for key_name in {name_, re.sub(r"\(.*?\)", "", name_).strip()}:
                        if key_name:
                            fac_index.setdefault((key_name, line_), []).append(sid_)
                for fac_file in facility_files:
                    for row in _read_csv(fac_file):
                        raw_line = row["호선"].strip()  # "02호선", "25호선", "41호선" 등
                        name = row["역명"].strip()
                        # [로컬 보완] 서울교통공사 호선 코드: 01~04호선 = 1~4호선, 25~28호선 = 5~8호선,
                        # 41호선 = 9호선 2·3단계. ("25호선"은 2·5호선 환승역이 아님: 왕십리는 02호선·25호선 두 줄)
                        # 예전처럼 숫자를 하나씩 보면 "26호선"(6호선 합정)이 2호선 합정을 덮어썼다.
                        line = LINE_CODE_MAP.get(raw_line)
                        if line not in TARGET_LINES:
                            continue  # 2·5·9호선만 적재 (다른 노선 행은 건너뜀, 미매칭으로 세지 않음)
                        # 역번호(역사코드)는 운임 코드와 체계가 달라 쓰지 않고, 역명+호선으로만 맞춘다
                        sids = fac_index.get((name, line))
                        if not sids:
                            counts["unmatched_facility"] += 1
                            continue
                        for sid in sids:
                            for col, (fcode, fname) in FACILITY_COLUMNS.items():
                                if col in row:
                                    avail = 1 if row[col].strip().upper() == "Y" else 0
                                    fac_rows.append((sid, fcode, fname, avail))
                db._conn.executemany(
                    "INSERT OR REPLACE INTO StationFacility (station_id, facility_code, facility_name, available)"
                    " VALUES (?, ?, ?, ?)",
                    fac_rows,
                )
                counts["facility"] = len(fac_rows)

            db._conn.commit()
    except Exception:
        db._conn.rollback()
        raise
    finally:
        db.close()
    return counts


if __name__ == "__main__":
    db_path = sys.argv[1] if len(sys.argv) > 1 else "myway.db"
    temp_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT.parent / "temp-data"
    stations_csv = ROOT / "data" / "stations.csv"
    counts = load_detail(db_path, temp_dir, stations_csv)
    print(f"적재 완료: {db_path}")
    print(f"  TrainSchedule: {counts['schedule']}건 (미매칭 {counts['unmatched_schedule']}건)")
    print(f"  StationFirstLast: {counts['firstlast']}건")
    print(f"  StationFacility: {counts['facility']}건 (미매칭 역 {counts['unmatched_facility']}개)")
