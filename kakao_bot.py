# 카카오톡 투표 봇 + 관리용 REST API
# uv run 시 아래 의존성을 자동 설치합니다 (pip install 불필요)
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27", "websockets>=15.0", "fastapi>=0.110", "uvicorn>=0.29", "gspread>=6,<7", "google-auth", "pillow>=10"]
# ///
"""
카톡 명령어 (앞의 ! 는 생략 가능, 단체방 멘션도 인식)
  !도움말                  봇 사용법
  !이름 홍길동             내 이름 등록 (카카오가 닉네임을 보내주지 않아 최초 1회 필요)
  !투표 261017 달월        '261017 달월' 참석/불참 투표 생성 (다음주 수요일 23시 마감)
  !참석 / !불참            투표하기
  !멤버                    참석 인원 확인
  !스쿼드                  스쿼드 구성 페이지 링크 안내
  !수정 장소 강남          진행중인 투표 장소 변경
  !수정 날짜 261024        진행중인 투표 날짜 변경 (마감일도 다시 계산)
  !수정 멤버 A B           참석 멤버 A를 B로 변경
  !삭제                    진행중인 투표 삭제

REST API (.env 에 API_KEY 를 넣으면 켜짐, 문서: http://서버:8000/docs)
  모든 요청에 헤더  X-API-Key: <API_KEY>  필요
"""
import asyncio
import copy
import json
from sheet_sync import sync_abilities_async, read_grade_sheet, export_grade_sheet_png
import os
import secrets
import shlex
import re
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
HERE = Path(__file__).parent
POLLS_FILE = HERE / "polls.json"
SCHEDULE_FILE = HERE / "schedule.json"  # 자동 투표를 이미 만든 날짜 기록 (재시작해도 중복 방지)

# 매주 토요일 10시에 자동으로 올리는 정기 투표 (날짜는 만드는 날로부터 다음 주 토요일)
WEEKLY_POLL = {
    "room": "bg2_aT-gVOURKGGR8EANLPFAp3utsa0xQOu1Mw",
    "place": "월곶",
    "desc": "정기풋살",
    "weekday": 5,  # 토요일 (월=0)
    "hour": 10,    # 오전 10시
    "minute": 0,

}
USERS_FILE = HERE / "users.json"
ROOM_MEMBERS_FILE = HERE / "room_members.json"
SQUAD_STATE_FILE = HERE / "squad_state.json"  # 스쿼드 페이지에 지금 올라간 팀이 어느 투표 것인지 (SQUAD_LOCK 안에서만 씀)
DORMANT_FILE = HERE / "dormant.json"  # 휴면 인원 (미응답 명단에서 제외)  # 방별 botUserKey -> 이름 (이 방에서 실제로 쓰인 키만)
SETTINGS_FILE = HERE / "settings.json"  # 경기 시간 같은 설정 (깃에 올리지 않음)
LINK_FILE = HERE / "link_codes.json"  # 일반/오픈채팅 연결용 임시 코드 (깃에 올리지 않음)
LINK_ATTEMPTS_FILE = HERE / "link_attempts.json"  # 연결 코드를 틀린 기록 (깃에 올리지 않음)
LINKS_FILE = HERE / "links.json"  # 같은 사람으로 묶인 카톡 키 목록 {묶음번호: [키, ...]} (깃에 올리지 않음)
DEFAULT_START_HOUR = 8
LOG_FILE = HERE / "events.log"
DEBUG = os.environ.get("DEBUG") == "1"

GW_URL = "wss://bot-gateway.kakao.com/gateway"
CALLBACK_URL = "https://kapi.kakao.com/v1/bot/callback"

HELP_TEXT = """📖 위켄봇 사용법
명령 앞에 @위켄봇 을 붙여요. 예) @위켄봇 참석
[값] 필수 · (값) 생략 가능 · … 여러 개

👋 시작
• 도움말 / 방키
• 이름 [이름] — 내 이름 등록
• 연결 (코드) — 지금은 사용 중지

🗳 투표 참여
• 투표 — 진행중인 투표
• 참석 (번호) / 불참 (번호)
• 멤버 / 미응답
• 용병 [이름1] (포지션) (N점) (이름2) …
   예) 용병 홍길동 ST/CB 15점 김철수
   포지션·점수는 이번 투표만 / 점수 1~40, 등록 선수도 가능
• 용병 (이름1) … 포지션삭제·점수삭제 — 이름 생략 = 전체
⏰ 마감: 다음 주 수요일 23:00

🛠 투표 관리
• 투표 [YYMMDD] [장소] (설명) — 새 투표
• 경기장 [날짜] [장소] … — 미리 정하면 투표에 자동 반영
   예) 경기장 1월 달월 / 경기장 1/2 1/9 달월 1/16 조남
• 경기장 — 조회 / 경기장삭제 (날짜) — 생략 = 전체
• 참석·불참 [이름1] (이름2) … — 대신 바꾸기
• 교체 [불참할 이름] [참석할 이름]
• 장소 [장소] / 날짜 [YYMMDD] / 시간 (시작 시각)
• 마감 (MM/DD) (HH:MM) — 마감 조회·변경, 시간 생략 = 23:00
• 투표종료·투표완료·투표삭제·투표조회 (번호)
• 이력 (번호) — 변경 이력
• 정기 ([요일] [HH:MM]) — 정기 투표 시각
※ 번호 생략 = 최근 투표, 투표조회는 전체 목록

⚽ 팀
• 스쿼드 / 팀짜기 / 팀다시짜기
• 팀조회 — 짜인 팀과 팀 점수
• 색변경 — 블랙팀 ↔ 화이트팀
• 팀짜기 매칭 — 6명↑ / 팀짜기 자체 — 10명↑
• 같은팀 [이름1] [이름2] (이름3) … / 다른팀 [이름1] [이름2]
   마감 후 고정 (새 투표 때 초기화)
• 같은팀·다른팀 — 이름 없이 = 지금 고정 조회
• 팀삭제 ([이름1] [이름2]) — 생략 = 고정 전체 삭제
• 휴식 [경기] [이름1] (이름2) … — 그 경기에 꼭 쉬기
   예) 휴식 2,3경기 김기항 / 휴식 2경기 김기항 3경기 이성학
   이번 투표만, 남은 휴식은 자동 / 마감 후엔 팀 다시 짬
• 휴식 — 지정 조회 / 휴식삭제 (이름) — 생략 = 전체

👥 선수
• 명단 / 명단삭제 [이름]
• 멘션확인 — 정기 투표 방에서 멘션 안 되는 사람
• 신규 [이름] [등급6개] [포지션1/포지션2]
   예) 신규 홍길동 BBCCBA ST/CB
• 포지션 [이름] (포지션1/포지션2)
• 포지션 [이름] (포지션1/포지션2) 고정 — 1순위 자리에서만
• 포지션 [이름] 고정해제
• 선출 [이름] (해제) / 선출 — 목록

📊 등급
• 점수 (이름1) … — 생략 = 등록 전체 + 이번 용병
• 등급 / 등급 참석 / 등급시트
• 등급 [이름1] (이름2) … — 보기
• 등급 [이름] [항목] [등급] — 예) 등급 홍길동 수비 A
• 등급 [이름] [등급6개] — 예) 등급 홍길동 BBAABB
   순서: 패스 리턴 수비 드리블 볼소유 골결정력

💤 회비 제외 — 뒤에 해제 붙이면 풀림
• 휴면·취준·학생 [이름1] (이름2) …
• 휴면 / 취준 / 학생 — 목록

💰 회비 — 월 생략 = 이번 달, 다른 해는 2026-12
• 회비 [이름] (월) / 회비 완납 (월) / 회비 미납 (월)

📒 결산 기록 — 날짜: 11/2(올해) 또는 2026-11-02
• 지각·노쇼 [이름] [금액] [날짜]
• 이자 [금액] [날짜]
• 지출 [항목] [금액] [날짜] (비고)

🗑 결산 지우기 — 값이 모두 맞아야 삭제
• 지각삭제·노쇼삭제 [날짜] [이름] [금액]
• 이자삭제 [날짜] [금액]
• 지출삭제 [날짜] [항목] [금액]

🖼 결산 이미지
• 결산시트 / 회비시트 / 지각시트 / 노쇼시트 / 이자시트 / 지출시트"""

VOTE_HINT = "👉 참석 또는 불참 을 입력해주세요."
def vote_buttons(poll: dict) -> list[dict]:
    """이 투표 전용 버튼. 누르면 '참석 #id' 가 전송돼 해당 투표에 기록된다."""
    return [
        {"label": "참석", "action": "message", "messageText": f"참석 #{poll['no']}"},
        {"label": "불참", "action": "message", "messageText": f"불참 #{poll['no']}"},
    ]
def dormant_names() -> set:
    """휴면 인원 목록 (미응답 명단에서 빠진다)."""
    return set(_load(DORMANT_FILE).get("names", []))


# 이미 휴면인 인원의 시작 년월 (파일에 기록이 없을 때 쓰는 기본값)
DORMANT_SINCE_SEED = {"안희수": "26.04", "김의빈": "26.07", "김동규": "26.08", "김동욱": "26.09"}


def dormant_since() -> dict:
    """{이름: 'YY.MM'} 휴면 시작 년월."""
    since = dict(DORMANT_SINCE_SEED)
    since.update(_load(DORMANT_FILE).get("since") or {})
    return since


def roster_names() -> list[str]:
    """weekenders-futsal 명단 (grades.json 에 등록된 선수 전체). 못 읽으면 빈 목록."""
    try:
        return [n for n in _load_squad_module("grades.py").PLAYER_ABILITIES.keys() if n not in dormant_names()]
    except Exception as e:
        print("명단 읽기 실패 (미응답 표시 생략):", repr(e))
        return []


def poll_summary(p: dict) -> str:
    """투표 요약 + 명단 중 아직 응답하지 않은 인원 (참석·불참 어느 쪽도 없는 선수)."""
    base = _poll_summary_base(p)
    responded = set(p["attend"].values()) | set(p["absent"].values())
    waiting = [n for n in roster_names() if n not in responded]
    if not waiting:
        return base
    return base + f"\n\n⏳ 미응답 {len(waiting)}명: {', '.join(waiting)}"


def poll_reply(poll: dict, now: datetime | None, text: str) -> tuple[str, list]:
    """진행중이면 문구 + 투표 카드(참석/불참 버튼), 마감됐으면 문구만(스쿼드 버튼은 유지)."""
    if is_closed(poll, now):
        return text, squad_buttons(poll, now)
    return f"{text}\n{poll_summary(poll)}", vote_buttons(poll)


def squad_buttons(poll: dict, now: datetime | None) -> list[dict]:
    """'스쿼드 만들기' 버튼은 더 이상 붙이지 않는다 (팀짜기는 명령어로만)."""
    return []


def _regen_or_card(poll: dict, now: datetime | None, text: str, regen: bool) -> tuple[str, list]:
    """마감된 투표의 참석자가 바뀌었으면 팀을 백그라운드로 자동 재구성한다 (버튼 없음). 진행 중이면 투표 카드."""
    if regen and is_closed(poll, now):
        start_squad(poll, "auto")
        return f"{text}\n⚽ 팀을 자동으로 다시 짜는 중이에요. 잠시 후 스쿼드 페이지에 반영됩니다.", []
    return poll_reply(poll, now, text)


SIDES = {"참석": "attend", "불참": "absent"}


# ============================ 저장소 ============================
# 상태 파일(polls/users/links 등)을 읽고 고치고 쓰는 동안 잡는 자물쇠.
# 명령 처리와 백그라운드 루프(자동 마감·알림)가 같은 파일을 동시에 건드리지 않게 한다.
_STATE_LOCK = threading.Lock()


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as e:
        # 깨진 파일을 빈 값으로 읽으면 다음 저장 때 전부 지워지므로 멈춘다
        raise RuntimeError(f"{path.name} 파일이 깨져서 읽을 수 없어요 ({e})") from e


def _save(path: Path, data: dict) -> None:
    # 스레드마다 다른 임시 파일을 써서 동시에 저장해도 서로 섞이지 않게 한다
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)  # 쓰는 도중 꺼져도 파일이 깨지지 않도록


# ============================ 날짜 계산 ============================
def parse_date(s: str) -> datetime | None:
    """'261017' → 2026-10-17"""
    try:
        return datetime.strptime(s, "%y%m%d").replace(tzinfo=KST)
    except (ValueError, TypeError):
        return None


def calc_deadline(base: datetime) -> datetime:
    """투표를 만든 날(base) 기준 다음주 수요일 23:00 (월요일 시작 기준)"""
    next_monday = base - timedelta(days=base.weekday()) + timedelta(days=7)
    return (next_monday + timedelta(days=2)).replace(hour=23, minute=0, second=0, microsecond=0)


def parse_deadline_arg(args: list[str], now: datetime) -> datetime | None:
    """['11/19'] / ['11/19', '21:00'] / ['11/19', '21'] → 마감 시각 (KST). 시간 생략 = 23:00. 형식이 틀리면 None.
    올해 날짜가 이미 한참 지났으면(예: 12월에 1/3) 내년으로 본다."""
    import re
    if not 1 <= len(args) <= 2:
        return None
    m = re.fullmatch(r"(\d{1,2})[/.](\d{1,2})", args[0])
    if not m:
        return None
    hh, mm = 23, 0
    if len(args) == 2:
        t = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(?:시)?", args[1])
        if not t:
            return None
        hh, mm = int(t.group(1)), int(t.group(2) or 0)
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            return None
    try:
        d = datetime(now.year, int(m.group(1)), int(m.group(2)), hh, mm, tzinfo=KST)
    except ValueError:
        return None
    if d < now - timedelta(days=180):
        d = d.replace(year=now.year + 1)
    return d


def fmt_deadline(iso: str) -> str:
    d = datetime.fromisoformat(iso)
    return f"{d:%m/%d}({'월화수목금토일'[d.weekday()]}) {d:%H:%M}"


# ============================ 투표 로직 (카톡·API 공용) ============================
# 투표 기록: poll["attend"] / poll["absent"] = {사용자키: 이름}  (입력 순서 유지)
class PollError(Exception):
    """사용자에게 그대로 보여줄 오류 메시지. code 는 API 응답 상태코드."""

    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.message, self.code = message, code


NO_POLL = "진행중인 투표가 없어요. 투표 날짜 장소 로 만들어주세요. 예) 투표 261017 달월"


def now_kst() -> datetime:
    return datetime.now(KST)


def is_closed(poll: dict, now: datetime | None = None) -> bool:
    return bool(poll.get("closed_at")) or (now or now_kst()) > datetime.fromisoformat(poll["deadline"])


def new_poll_id(polls: dict, room: str) -> str:
    used = {p.get("id") for p in polls.get(room) or []}
    while True:
        pid = secrets.token_hex(2)
        if pid not in used:
            return pid


def load_polls() -> dict:
    """{카톡방: [투표1, 투표2, ...]} (오래된 순). 예전 형식은 자동 변환하고, 투표마다 짧은 id(#xxxx)를 붙인다."""
    raw = _load(POLLS_FILE)
    polls, changed = {}, False
    for r, v in raw.items():
        lst = v if isinstance(v, list) else [v]
        if not isinstance(v, list):
            changed = True
        for p in lst:
            if not p.get("id"):
                p["id"] = new_poll_id({r: lst}, r)
                changed = True
            if not p.get("no"):  # 투표 번호: 한 번 붙으면 투표를 지워도 바뀌지 않는다
                p["no"] = next_no(lst)
                changed = True
            if p.get("date") and p.get("place") and p.get("title") != poll_title(p["date"], p["place"]):
                p["title"] = poll_title(p["date"], p["place"])  # 예전 제목('261121 달월')도 새 형식으로
                changed = True
        polls[r] = lst
    if changed:
        _save(POLLS_FILE, polls)
    return polls


def next_no(lst: list) -> int:
    return max([p.get("no") or 0 for p in lst] + [0]) + 1


def find_by_no(polls: dict, room: str, no: int) -> dict:
    for p in polls.get(room) or []:
        if p.get("no") == no:
            return p
    raise PollError(f"{no}번 투표가 없어요. 투표조회 로 번호를 확인해주세요.", 404)


def find_poll_by_id(polls: dict, room: str, pid: str) -> dict:
    """'#3' / '3' (투표 번호) 또는 예전 버튼의 짧은 id 로 투표를 찾는다."""
    key = pid.lower().lstrip("#")
    for p in polls.get(room) or []:
        if p.get("id") == key:
            return p
    if key.isdigit():
        return find_by_no(polls, room, int(key))
    raise PollError(f"#{pid} 투표를 찾을 수 없어요. 투표조회 로 확인해주세요.", 404)


def _require(polls: dict, room: str, now: datetime | None = None) -> dict:
    """현재 투표: 가장 최근 진행중 투표. 진행중인 투표가 없으면 가장 최근 투표(마감된 것)."""
    lst = polls.get(room) or []
    if not lst:
        raise PollError(NO_POLL, 404)
    opened = [p for p in lst if not is_closed(p, now)]
    return opened[-1] if opened else lst[-1]


def poll_title(date_str: str, place: str) -> str:
    """'261121', '달월' → '11월 21일 토요일 경기' (장소는 제목에 넣지 않는다)"""
    d = parse_date(date_str)
    if not d:
        return f"{date_str} 경기"
    return f"{d.month:02d}월 {d.day:02d}일 {'월화수목금토일'[d.weekday()]}요일 경기"


def _retitle(poll: dict) -> None:
    poll["title"] = poll_title(poll["date"], poll["place"])


def get_poll(room: str) -> dict:
    return _require(load_polls(), room)


def list_polls() -> dict:
    return load_polls()


def group_keys(user_key: str) -> list[str]:
    """이 키와 같은 사람으로 묶인 키 전부 (묶인 적 없으면 자기 키만)."""
    for keys in _load(LINKS_FILE).values():
        if user_key in keys:
            return list(keys)
    return [user_key]


PLAYER_NAME_RE = re.compile(r"[가-힣A-Za-z]+( [가-힣A-Za-z]+){0,2}")


def valid_player_name(name: str) -> bool:
    """이름은 한글·영문 1~3단어, 12자 이하만 허용한다 (따옴표·기호·줄바꿈은 막는다)."""
    return len(name) <= 12 and PLAYER_NAME_RE.fullmatch(name) is not None


def register_name(user_key: str, name: str) -> str:
    name = name.strip()
    if not name:
        raise PollError("이름을 입력해주세요.")
    if not valid_player_name(name):
        raise PollError("이름은 한글·영문 1~3단어, 12자 이하로 입력해주세요. 예) 이름 홍길동")
    group = set(group_keys(user_key))
    users = _load(USERS_FILE)
    if any(n == name and k not in group for k, n in users.items()):  # 동명이인 등록 불가 (같은 사람의 묶인 키는 제외)
        raise PollError(f"'{name}' 이름은 이미 다른 사람이 쓰고 있어요. 다른 이름을 입력해주세요.", 409)
    for k in group:  # 묶인 키 전부 같은 이름으로 바꾼다
        users[k] = name
    _save(USERS_FILE, users)
    polls = load_polls()  # 이미 투표했다면 명단의 이름도 갱신 (묶인 키 전부)
    for poll in (p for lst in polls.values() for p in lst):
        for side in ("attend", "absent"):
            for k in group:
                if k in poll[side]:
                    poll[side][k] = name
    _save(POLLS_FILE, polls)
    return name


def has_open_poll(polls: dict, room: str, now: datetime | None = None) -> bool:
    return any(not is_closed(p, now) for p in polls.get(room) or [])


def _actor_name(key: str) -> str:
    """이력에 남길 행위자 이름 (등록된 이름, 없으면 키 끝 6자리, 자동이면 '자동')."""
    if not key or key == "auto":
        return "자동"
    return _load(USERS_FILE).get(key) or key[-6:]


def record_history(before: dict, actor: str, cmd: str, now: datetime) -> None:
    """명령 실행 전(before)과 후를 비교해 바뀐 내용을 투표의 변경 이력에 남긴다."""
    polls = load_polls()
    bmap = {p.get("id"): p for lst in before.values() for p in lst or [] if p.get("id")}
    changed = False
    for lst in polls.values():
        for p in lst or []:
            b = bmap.get(p.get("id"))
            if b is None:  # 새로 만든 투표는 create_poll 에서 이미 기록한다
                continue
            entries = []
            for side, label in (("attend", "참석"), ("absent", "불참")):
                bn = set(b.get(side, {}).values())
                an = set(p.get(side, {}).values())
                if an - bn:
                    if cmd == "용병" and side == "attend":
                        label = "용병"
                    entries.append(f"{label} 추가: {', '.join(sorted(an - bn))}")
                if bn - an:
                    entries.append(f"{label} 취소: {', '.join(sorted(bn - an))}")
            if b.get("place") != p.get("place"):
                entries.append(f"장소: {b.get('place')} → {p.get('place')}")
            if b.get("date") != p.get("date"):
                entries.append(f"날짜: {b.get('date')} → {p.get('date')}")
            if not b.get("closed_at") and p.get("closed_at"):
                entries.append("마감")
            if entries:
                p.setdefault("history", []).append(
                    {"at": now.isoformat(), "by": actor, "cmd": cmd, "changes": entries})
                changed = True
    if changed:
        _save(POLLS_FILE, polls)


def add_history(poll: dict, actor: str, cmd: str, change: str, now: datetime | None = None) -> None:
    """투표 데이터는 그대로인 명령(같은팀·다른팀·팀짜기 등)을 그 투표의 변경 이력에 직접 남긴다."""
    polls = load_polls()
    for lst in polls.values():
        for p in lst or []:
            if p.get("id") == poll.get("id"):
                p.setdefault("history", []).append(
                    {"at": (now or now_kst()).isoformat(), "by": actor, "cmd": cmd, "changes": [change]})
                _save(POLLS_FILE, polls)
                return


def remember_place(place: str, now: datetime | None = None) -> None:
    """가장 최근에 정한 장소를 기록한다 (투표 생성·장소 변경 때마다 갱신)."""
    marks = _load(SCHEDULE_FILE)
    marks["last_place"] = {"place": place, "at": (now or now_kst()).isoformat()}
    _save(SCHEDULE_FILE, marks)


def last_place() -> str:
    """정기 투표에 쓸 기본 장소: 가장 최근에 정한 장소, 없으면 WEEKLY_POLL 기본값."""
    return (_load(SCHEDULE_FILE).get("last_place") or {}).get("place") or WEEKLY_POLL["place"]


# ---- 경기장 미리 정하기 (날짜별, schedule.json 의 venues 에 {'270102': '달월'} 로 저장) ----
VENUE_USAGE = ("사용법: 경기장 [날짜] [장소] …\n"
               "예) 경기장 1/2 달월 1/9 조남\n"
               "예) 경기장 1/2 1/9 달월 — 여러 날짜에 같은 장소\n"
               "예) 경기장 1월 달월 1/16 조남 — 한 달 전체 + 그날만 다르게\n"
               "경기장 — 조회 / 경기장삭제 (날짜) — 생략 = 전체")


def load_venues(now: datetime | None = None) -> dict:
    """오늘 이후 날짜에 정해 둔 경기장 {YYMMDD: 장소} (날짜순)."""
    today = (now or now_kst()).strftime("%y%m%d")
    return {d: v for d, v in sorted((_load(SCHEDULE_FILE).get("venues") or {}).items()) if d >= today}


def _save_venues(venues: dict) -> None:
    marks = _load(SCHEDULE_FILE)
    marks["venues"] = dict(sorted(venues.items()))
    _save(SCHEDULE_FILE, marks)


def _match_days(year: int, month: int, now: datetime) -> list[str]:
    """그 달의 정기 경기 날짜(정기 투표 요일, 오늘 이후) 목록."""
    d = datetime(year, month, 1, tzinfo=KST)
    out = []
    while d.month == month:
        if d.weekday() == weekly_schedule()["weekday"] and d.date() >= now.date():
            out.append(d.strftime("%y%m%d"))
        d += timedelta(days=1)
    return out


def _venue_dates(tok: str, now: datetime) -> tuple[list[str], bool] | None:
    """날짜 글자 → ([YYMMDD, ...], 한 달 전체인지). 날짜가 아니면 None. 연도를 빼면 다가오는 날짜로 본다."""
    tok = re.sub(r"\([월화수목금토일]\)$", "", tok)
    m = re.fullmatch(r"(\d{1,2})월|(이번달|다음달)", tok)
    if m:
        month = int(m.group(1)) if m.group(1) else (now.month if m.group(2) == "이번달" else now.month % 12 + 1)
        if not 1 <= month <= 12:
            raise PollError(f"월은 1~12월로 입력해 주세요: {tok}")
        days = _match_days(now.year + (month < now.month), month, now)
        if not days:
            raise PollError(f"{month}월에 남은 정기 경기 날짜가 없어요.")
        return days, True
    m = re.fullmatch(r"(\d{1,2})[/.](\d{1,2})", tok)
    try:
        if m:
            d = datetime(now.year, int(m.group(1)), int(m.group(2)), tzinfo=KST)
            if d.date() < now.date():
                d = d.replace(year=now.year + 1)
        elif re.fullmatch(r"\d{6}", tok):
            d = datetime.strptime(tok, "%y%m%d").replace(tzinfo=KST)
        elif re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", tok):
            d = datetime.strptime(tok, "%Y-%m-%d").replace(tzinfo=KST)
        else:
            return None
    except ValueError:
        raise PollError(f"날짜가 올바르지 않아요: {tok}")
    if d.date() < now.date() or d - now > timedelta(days=183):  # 지난 날짜를 쓰면 내년으로 넘어가므로 함께 막는다
        raise PollError(f"지난 날짜이거나 너무 먼 날짜예요: {tok}\n오늘부터 6개월 안의 날짜로 입력해 주세요.")
    return [d.strftime("%y%m%d")], False


def _venue_tokens(args: list[str]) -> list[str]:
    """'1월 2일' → '1/2', '1/2,1/9' → 두 개로 나눈다."""
    text = re.sub(r"(\d{1,2})월\s*(\d{1,2})일", r"\1/\2", " ".join(args))
    return [t for t in re.split(r"[\s,]+", text) if t]


def parse_venue_args(args: list[str], now: datetime) -> dict:
    """['1월', '달월', '1/16', '조남'] → {'270102': '달월', ..., '270116': '조남'}.
    날짜(여러 개 가능) 뒤에 오는 글자가 그 날짜들의 장소다. 날짜를 콕 집어 쓴 것이 한 달 전체보다 우선한다."""
    groups, dates, words = [], [], []

    def close():
        if not dates or not words:
            raise PollError(f"날짜와 장소를 짝지어 써 주세요. 아무것도 바꾸지 않았어요.\n{VENUE_USAGE}")
        groups.append((list(dates), " ".join(words).strip("\"'")))

    for tok in _venue_tokens(args):
        found = _venue_dates(tok, now)
        if found is None:
            words.append(tok)
            continue
        if words:  # 앞 묶음(날짜 → 장소)이 끝났다
            close()
            dates, words = [], []
        dates.append(found)
    close()
    whole, exact = {}, {}
    for found, place in groups:
        for days, is_month in found:
            for d in days:
                target = whole if is_month else exact
                if target.get(d, place) != place:
                    raise PollError(f"{fmt_venue_day(d)}에 장소가 두 개예요: {target[d]}, {place}\n아무것도 바꾸지 않았어요.")
                target[d] = place
    return dict(sorted({**whole, **exact}.items()))


def fmt_venue_day(d: str) -> str:
    day = parse_date(d)
    return f"{day.month}/{day.day}({'월화수목금토일'[day.weekday()]})"


def venue_list_text(now: datetime) -> str:
    """정해 둔 경기장과, 같은 달에 아직 정하지 않은 정기 경기 날짜."""
    venues = load_venues(now)
    if not venues:
        return f"🏟 미리 정해 둔 경기장이 없어요.\n정하지 않으면 정기 투표에 최근 장소({last_place()})를 써요.\n\n{VENUE_USAGE}"
    lines = ["🏟 미리 정해 둔 경기장"] + [f"• {fmt_venue_day(d)} {v}" for d, v in venues.items()]
    months = dict.fromkeys(d[:4] for d in venues)
    left = [d for ym in months for d in _match_days(2000 + int(ym[:2]), int(ym[2:]), now) if d not in venues]
    if left:
        lines.append(f"\n아직 안 정한 날: {', '.join(map(fmt_venue_day, left))}\n(정하지 않으면 최근 장소를 써요)")
    return "\n".join(lines)


def apply_venues_to_polls(venues: dict, now: datetime) -> list[str]:
    """이미 만들어진 투표 중 날짜가 같은 투표의 장소를 바꾼다. 안내 문구 목록을 돌려준다."""
    notes = []
    for room, lst in load_polls().items():
        for p in lst or []:
            new = venues.get(p.get("date"))
            old = p.get("place")
            if not new or new == old:
                continue
            poll = update_poll(room, place=new, no=p["no"])
            note = f"📍 '{poll['title']}' 투표 장소도 {old} → {new}(으)로 바꿨어요."
            if is_closed(poll, now) and "조남" in (old, new) and poll["attend"]:  # 조남만 7:7 이라 팀이 달라진다
                start_squad(poll, "auto")
                note += "\n⚽ 경기 방식이 달라져서 팀을 다시 짜는 중이에요."
            notes.append(note)
    return notes


def create_poll(room: str, date_str: str, place: str, creator: str,
                now: datetime | None = None, desc: str = "") -> dict:
    # 방과 상관없이 진행중인 투표가 있으면 새 투표를 만들지 않는다
    for r, lst in load_polls().items():
        for p in lst or []:
            if not is_closed(p, now):
                raise PollError(f"진행중인 투표가 있어서 새로 만들 수 없어요.\n{p['no']}번 · {p['title']} (마감 {fmt_deadline(p['deadline'])})\n마감된 뒤에 만들어 주세요.")
    date = parse_date(date_str)
    if not date:
        raise PollError("날짜는 YYMMDD 형식으로 입력해주세요. 예) 261017")
    place = (place or "").strip()
    if not place:
        raise PollError("장소를 입력해주세요.")
    polls = load_polls()
    if has_open_poll(polls, room, now):  # 진행중인 투표가 하나라도 있으면 새로 만들지 않는다
        raise PollError("진행중인 투표가 있어요. 먼저 투표를 마감(투표종료)하거나 삭제한 뒤 만들어 주세요.", 409)
    poll = {
        "date": date_str,
        "place": place,
        "id": new_poll_id(polls, room),
        "no": next_no(polls.get(room) or []),
        "desc": (desc or "").strip(),
        "title": "",
        "created": (now or now_kst()).isoformat(),
        "deadline": calc_deadline(now or now_kst()).isoformat(),
        "attend": {},
        "absent": {},
        "creator": creator,
        "start_hour": DEFAULT_START_HOUR,  # 새 투표는 기본 8시 (시간 명령으로 이 투표만 바꿀 수 있음)
    }
    _retitle(poll)
    poll["history"] = [{"at": poll["created"], "by": _actor_name(creator), "cmd": "투표",
                        "changes": [f"투표 생성: {poll['title']}"]}]
    polls.setdefault(room, []).append(poll)
    _save(POLLS_FILE, polls)
    remember_place(poll["place"], now)
    start_clear_fixed_pairs(poll["title"], room)  # 지난 투표의 같은팀/다른팀 고정은 새 투표에서 초기화
    return poll


def cast_vote(room: str, user_key: str, name: str, side: str,
              now: datetime | None = None, poll_id: str | None = None) -> dict:
    """side: 'attend' | 'absent'. poll_id 가 없으면 진행중인 가장 최근 투표에 기록한다."""
    polls = load_polls()
    poll = find_poll_by_id(polls, room, poll_id) if poll_id else _require(polls, room, now)
    if is_closed(poll, now):
        raise PollError(f"'{poll['title']}' 투표는 마감되었습니다.", 409)
    other = "absent" if side == "attend" else "attend"
    poll[other].pop(user_key, None)
    poll[side][user_key] = name
    _save(POLLS_FILE, polls)
    return poll


def set_attendance(room: str, name: str, side: str, no: int | None = None) -> dict:
    """투표의 참석/불참을 바꾼다 (번호 생략 시 가장 최근 투표). 마감 후에도 가능하다. 명단에 없으면 새로 넣는다."""
    if not valid_player_name(name):
        raise PollError(f"이름 형식이 맞지 않아요: {name}")
    polls = load_polls()
    if no is None:
        lst = polls.get(room) or []
        if not lst:
            raise PollError(NO_POLL, 404)
        poll = lst[-1]
    else:
        poll = find_by_no(polls, room, no)
    other = "absent" if side == "attend" else "attend"
    key = (next((k for k, n in poll["attend"].items() if n == name), None)
           or next((k for k, n in poll["absent"].items() if n == name), None))
    if key is None:
        users = _load(USERS_FILE)
        key = next((k for k, n in users.items() if n == name), f"manual:{name}")
    poll[other].pop(key, None)
    poll[side][key] = name
    _save(POLLS_FILE, polls)
    return poll


def remove_vote(room: str, name: str) -> dict:
    polls = load_polls()
    poll = _require(polls, room)
    found = False
    for side in ("attend", "absent"):
        for k in [k for k, n in poll[side].items() if n == name]:
            del poll[side][k]
            found = True
    if not found:
        raise PollError(f"명단에 '{name}'님이 없어요.", 404)
    _save(POLLS_FILE, polls)
    return poll


def update_poll(room: str, date_str: str | None = None, place: str | None = None,
                no: int | None = None) -> dict:
    polls = load_polls()
    poll = _require(polls, room) if no is None else find_by_no(polls, room, no)
    if date_str is not None:
        date = parse_date(date_str)
        if not date:
            raise PollError("날짜는 YYMMDD 형식으로 입력해주세요. 예) 261024")
        poll["date"] = date_str
        if not poll.get("deadline_custom"):  # '마감' 명령으로 직접 정한 마감은 날짜를 바꿔도 그대로 둔다
            base = datetime.fromisoformat(poll["created"]) if poll.get("created") else now_kst()
            poll["deadline"] = calc_deadline(base).isoformat()
    if place is not None:
        if not place.strip():
            raise PollError("장소를 입력해주세요.")
        poll["place"] = place.strip()
        remember_place(poll["place"])
    _retitle(poll)
    _save(POLLS_FILE, polls)
    return poll


def replace_member(room: str, a: str, b: str, no: int | None = None) -> dict:
    if not valid_player_name(b):
        raise PollError(f"이름 형식이 맞지 않아요: {b}")
    polls = load_polls()
    poll = _require(polls, room) if no is None else find_by_no(polls, room, no)
    key_a = next((k for k, n in poll["attend"].items() if n == a), None)
    if key_a is None:
        raise PollError(f"참석 명단에 '{a}'님이 없어요.", 404)
    users = _load(USERS_FILE)
    # B가 등록된 사용자면 그 키를, 아니면 수동 항목으로 추가
    key_b = next((k for k, n in users.items() if n == b), f"manual:{b}")
    poll["absent"].pop(key_b, None)
    poll["attend"] = {
        (key_b if k == key_a else k): (b if k == key_a else n)
        for k, n in poll["attend"].items()
        if k != key_b
    }
    _save(POLLS_FILE, polls)
    return poll


def close_poll(room: str, now: datetime | None = None, no: int | None = None) -> dict:
    """투표를 지금 바로 마감한다. no 가 없으면 진행중인 가장 최근 투표."""
    polls = load_polls()
    if no is None:
        poll = _require(polls, room, now)
    else:
        poll = find_by_no(polls, room, no)
    if is_closed(poll, now):
        raise PollError(f"'{poll['title']}' 투표는 이미 마감되었어요.", 409)
    poll["closed_at"] = (now or now_kst()).isoformat()
    _save(POLLS_FILE, polls)
    return poll


def room_polls(room: str) -> list[dict]:
    """이 카톡방의 투표 목록 (번호 = 목록 순서 + 1)"""
    return load_polls().get(room, [])


def get_poll_no(room: str, no: int) -> dict:
    return find_by_no(load_polls(), room, no)


def delete_poll(room: str, no: int | None = None) -> str:
    """no 가 없으면 가장 최근 투표를 삭제"""
    polls = load_polls()
    lst = polls.get(room) or []
    if not lst:
        raise PollError(NO_POLL, 404)
    if no is None:
        no = lst[-1]["no"]
    target = find_by_no(polls, room, no)
    lst.remove(target)
    title = target["title"]
    if not lst:
        del polls[room]
    _save(POLLS_FILE, polls)
    return title


MERC_USAGE = ("사용법: 용병 [이름1] (포지션) [이름2] (포지션) …\n"
              "예) 용병 홍길동 ST/CB 김철수\n"
              "포지션은 1순위/2순위 두 개예요. (ST, CM, RB, LB, CB)\n"
              "점수(이번 투표만): 용병 홍길동 15점 — 1~40점, 등록 선수도 가능\n"
              "삭제: 용병 홍길동 포지션삭제 / 용병 홍길동 점수삭제 (이름 생략 = 전체)")
MERC_SCORE_MIN, MERC_SCORE_MAX = 1, 40


# 봇이 쓰지 않는 포지션 이름. 용병 이름으로 잘못 등록되지 않게 막는 데만 쓴다
OTHER_POSITIONS = {"GK", "LW", "RW", "LM", "RM", "DM", "AM", "CF", "SS", "WB", "FW", "MF", "DF", "FP", "PV",
                   "CDM", "CAM", "LWB", "RWB"}
OTHER_POSITION_WORDS = {"공격수", "미드필더", "수비수", "골키퍼", "키퍼"}


def _wrong_position(tok: str, after_name: bool) -> bool:
    """올바른 포지션은 아니지만 포지션을 쓰려던 것으로 보이는 글자인지 (GK, STLW, CN …)."""
    if tok in OTHER_POSITION_WORDS:
        return True
    if not re.fullmatch(r"[A-Za-z]+", tok):
        return False
    up = tok.upper()
    known = POSITION_CODES | OTHER_POSITIONS
    if up in OTHER_POSITIONS:
        return True
    if len(up) == 4:  # 두 포지션을 붙여 쓴 경우. 대문자면 한쪽만 맞아도 오타로 본다 (Stan 같은 이름은 통과)
        hits = [up[:2] in known, up[2:] in known]
        return all(hits) or (tok == up and any(hits))
    return after_name and len(up) == 2 and tok == up


def parse_mercenary_tokens(tokens: list[str]) -> tuple[list[str], dict, dict]:
    """['홍길동', 'ST/CB', '15점', '김철수'] → (['홍길동', '김철수'], {'홍길동': ['ST', 'CB']}, {'홍길동': 15}).
    포지션·점수는 바로 앞 이름에 붙는다 (ST/CB, STCB, ST CB 모두 가능)."""
    def letters_if_position(tok: str) -> str | None:
        if not re.fullmatch(r"[A-Za-z/·]+", tok):
            return None
        letters = re.sub(r"[^A-Za-z]", "", tok).upper()
        codes = [letters[i:i + 2] for i in range(0, len(letters), 2)]
        looks = "/" in tok or "·" in tok or (codes and all(c in POSITION_CODES for c in codes))
        return letters if looks else None

    names, raw, scores = [], {}, {}
    for tok in tokens:
        m = re.fullmatch(r"(\d+)점", tok)
        if m:
            if not names:
                raise PollError(MERC_USAGE)
            v = int(m.group(1))
            if not MERC_SCORE_MIN <= v <= MERC_SCORE_MAX:
                raise PollError(f"점수는 {MERC_SCORE_MIN}~{MERC_SCORE_MAX}점으로 입력해 주세요. 아무것도 바꾸지 않았어요.")
            scores[last] = v
            continue
        if re.fullmatch(r"\d+", tok) or tok == "점수":  # '15' 처럼 '점'을 빼면 이름으로 추가되지 않게 막는다
            raise PollError(f"'{tok}' 을(를) 알 수 없어요. 점수는 '15점'처럼 써 주세요. 아무것도 바꾸지 않았어요.\n{MERC_USAGE}")
        letters = letters_if_position(tok)
        if letters is None:
            if _wrong_position(tok, bool(names)):
                raise PollError(f"'{tok}' 은(는) 쓸 수 없는 포지션이에요. 아무도 추가하지 않았어요.\n{MERC_USAGE}")
            if tok not in names:
                names.append(tok)
            last = tok
        elif not names:
            raise PollError(MERC_USAGE)
        else:
            raw[last] = raw.get(last, "") + letters
    positions = {}
    for n, letters in raw.items():
        first, second = letters[:2], letters[2:]
        if first not in POSITION_CODES or second not in POSITION_CODES:
            raise PollError(f"{n} 님의 포지션을 확인해 주세요.\n{MERC_USAGE}")
        positions[n] = [first, second]
    return names, positions, scores


def registered_player(name: str, abilities: set, positions: set) -> str | None:
    """팀을 짤 때 이 이름이 어느 등록 선수로 처리되는지 (용병이면 None).
    스쿼드 resolve_name 과 같은 규칙: 똑같은 이름 → 등록명의 뒷부분과 같은 선수 한 명 ('다엘' → '한다엘')."""
    if name in abilities:
        return name
    hits = sorted(n for n in abilities if n.endswith(name))
    if len(hits) > 1:
        raise PollError(f"'{name}' 은(는) 등록된 선수 여러 명과 겹쳐요: {', '.join(hits)}\n"
                        "성까지 붙여서 다시 입력해 주세요. 아무도 추가하지 않았어요.")
    return hits[0] if hits else (name if name in positions else None)


MERC_FIELDS = {"포지션": "merc_pos", "점수": "merc_score"}


def parse_merc_delete(tokens: list[str]) -> tuple[list[str], list[str]] | None:
    """'포지션삭제'·'점수삭제'(띄어 써도 됨)가 있으면 (지울 항목, 이름 목록(빈 목록 = 전체)), 없으면 None."""
    rest, kinds, i = [], [], 0
    while i < len(tokens):
        word = next((w for w in MERC_FIELDS if tokens[i] == w + "삭제" or tokens[i:i + 2] == [w, "삭제"]), None)
        if word:
            kinds.append(word)
            i += 1 if tokens[i] == word + "삭제" else 2
        else:
            rest.append(tokens[i])
            i += 1
    if any(t in ("포지션", "점수", "삭제") for t in rest):  # 명령 일부가 용병 이름으로 추가되지 않게 막는다
        raise PollError(f"아무것도 바꾸지 않았어요.\n{MERC_USAGE}\n용병을 명단에서 빼려면: 불참 [이름]")
    if not kinds:
        return None
    names, positions, scores = parse_mercenary_tokens(rest)
    if positions or scores:
        raise PollError(f"설정과 삭제는 따로 입력해 주세요. 아무것도 바꾸지 않았어요.\n{MERC_USAGE}")
    return list(dict.fromkeys(kinds)), names


def delete_merc_fields(room: str, kinds: list[str], names: list[str]) -> tuple[dict, dict, list[str]]:
    """가장 최근 투표의 용병 포지션·점수를 지운다 (이름이 없으면 전체, 참석 명단은 그대로).
    (투표, {항목: 지운 이름들}, 지울 게 없던 이름)"""
    polls = load_polls()
    lst = polls.get(room) or []
    if not lst:
        raise PollError(NO_POLL, 404)
    poll = lst[-1]
    deleted, had = {}, set()
    for kind in kinds:
        saved = poll.get(MERC_FIELDS[kind]) or {}
        gone = [n for n in (names or saved) if n in saved]
        had |= set(gone)
        if gone:
            deleted[kind] = gone
            poll[MERC_FIELDS[kind]] = {n: v for n, v in saved.items() if n not in gone}
    if deleted:
        _save(POLLS_FILE, polls)
    return poll, deleted, [n for n in names if n not in had]


REST_GAMES = 8  # 한 번에 하는 경기 수 (스쿼드 team_maker 의 NUM_GAMES)
REST_USAGE = ("사용법: 휴식 [경기] [이름1] (이름2) …\n"
              "예) 휴식 2경기 김기항 / 휴식 2,3,4경기 김기항 / 휴식 2~4경기 김기항\n"
              "사람마다 다르게: 휴식 2경기 김기항 3경기 이성학\n"
              f"경기는 1~{REST_GAMES}. 지정한 경기는 꼭 쉬고, 남은 휴식은 평소처럼 자동으로 정해요.\n"
              "휴식 — 지정 조회 / 휴식삭제 (이름) — 생략 = 전체")


def parse_rest_args(args: list[str]) -> dict[str, list[int]]:
    """['2,3,4경기', '김기항'] → {'김기항': [2, 3, 4]}. '2~4경기', '2 3 4경기', '2경기 3경기' 도 된다.
    사람마다 따로 쓸 수 있다: '2경기 김기항 3경기 이성학' → 김기항 2경기, 이성학 3경기
    (경기 → 이름 묶음이 끝나고 다시 경기가 나오면 새 묶음. '김기항 2경기 이성학 3경기' 순서도 된다)."""
    groups, games, names = [], set(), []
    names_after_games = False  # 이 묶음이 '경기 → 이름' 순서인지 ('이름 → 경기' 순서면 False)

    def close():
        if not games or not names:
            raise PollError(f"경기와 이름을 짝지어 써 주세요.\n{REST_USAGE}")
        if len(games) == REST_GAMES:
            raise PollError("모든 경기를 쉬게 할 수는 없어요. 안 오는 사람이면 '불참 [이름]'을 써 주세요.")
        groups.append((sorted(games), list(names)))

    for tok in args:
        body = tok[:-2] if tok.endswith("경기") else tok
        if body == "":
            continue
        if re.fullmatch(r"[\d,~\-]+", body):
            if games and names and names_after_games:  # 앞 묶음(경기 → 이름)이 끝났다 → 새 사람의 경기
                close()
                games, names = set(), []
            for part in filter(None, body.split(",")):
                m = re.fullmatch(r"(\d+)(?:[~\-](\d+))?", part)
                if not m:
                    raise PollError(f"경기 번호를 알 수 없어요: {tok}\n{REST_USAGE}")
                lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
                if not 1 <= lo <= hi <= REST_GAMES:
                    raise PollError(f"경기는 1~{REST_GAMES}경기로 입력해 주세요: {tok}")
                games.update(range(lo, hi + 1))
        else:
            if not valid_player_name(tok):
                raise PollError(f"이름 형식이 맞지 않아요: {tok}\n{REST_USAGE}")
            if games and names and not names_after_games:  # '김기항 2경기 이성학 3경기' 처럼 이름이 먼저 온 묶음
                close()
                games, names = set(), []
            if not names:
                names_after_games = bool(games)
            names.append(tok)
    if not games and not names:
        raise PollError(REST_USAGE)
    close()
    plan = {}
    for gs, ns in groups:
        for n in ns:
            if n in plan:
                raise PollError(f"{n} 님이 두 번 들어 있어요. 한 사람의 경기는 한 번에 써 주세요. 예) 휴식 2,3경기 {n}")
            plan[n] = gs
    return plan


def rest_list_text(poll: dict) -> str:
    rest = poll.get("rest") or {}
    if not rest:
        return f"💤 '{poll['title']}' 휴식 지정이 없어요.\n{REST_USAGE}"
    att = set(poll["attend"].values())
    lines = [f"💤 '{poll['title']}' 휴식 지정"]
    for n, games in rest.items():
        lines.append(f"• {n}: {', '.join(map(str, games))}경기" + ("" if n in att else " (아직 참석 아님)"))
    return "\n".join(lines)


def set_rests(room: str, names: list[str], plan: dict | None) -> tuple[dict, dict, list[str]]:
    """가장 최근 투표의 휴식 지정을 바꾼다. plan={이름: [경기]}, plan=None 이면 삭제 (names 가 비면 전체).
    (투표, {이름: (이전, 이후)}, 지정이 없던 이름)"""
    polls = load_polls()
    lst = polls.get(room) or []
    if not lst:
        raise PollError(NO_POLL, 404)
    poll = lst[-1]
    rest = dict(poll.get("rest") or {})
    changed, missing = {}, []
    for n in (names or list(rest)) if plan is None else names:
        old = rest.get(n)
        games = None if plan is None else plan[n]
        if games is None:
            if old is None:
                missing.append(n)
                continue
            del rest[n]
        elif old == games:
            continue
        else:
            rest[n] = games
        changed[n] = (old, games)
    if changed:
        poll["rest"] = rest
        _save(POLLS_FILE, polls)
    return poll, changed, missing


def score_text(names: list[str], poll: dict | None) -> str:
    """점수 조회. 이름이 없으면 등록 선수 전체 + 최근 투표의 용병. 이번 투표 점수를 정했으면 함께 보여 준다."""
    pull_squad()
    gm = _load_squad_module("grades.py")
    reg = gm.PLAYER_ABILITIES
    over = (poll or {}).get("merc_score") or {}
    att = list((poll or {}).get("attend", {}).values())
    default = gm.player_score("\u0000용병")  # 미등록 선수 기본 점수 (모든 항목 B)

    def full_of(n):
        hits = [r for r in reg if r == n] or [r for r in reg if r.endswith(n)]
        return hits[0] if len(hits) == 1 else None

    over_full = {}  # 등록 선수 이름 → (명령에 쓴 이름, 이번 투표 점수)
    for n, v in over.items():
        f = full_of(n)
        if f:
            over_full[f] = (n, v)

    def line(n, base):
        if n in over_full:
            return f"{n} {over_full[n][1]}점 (이번 투표, 원래 {base}점)"
        return f"{n} {base}점" + (" (선출)" if gm.is_seonchul(n) else "")

    title = f"'{poll['title']}'" if poll else "이번 투표"
    mercs = [n for n in att if not full_of(n)]
    if not names:
        order = sorted(reg, key=lambda n: (-gm.player_score(n), n))
        out = [f"📊 점수 (등록 {len(order)}명, 높은 순)"]
        out += [f"{i}. {line(n, gm.player_score(n))}" for i, n in enumerate(order, 1)]
        if mercs:
            out.append(f"\n🧢 {title} 용병")
            out += [f"• {n} {over[n]}점 (이번 투표)" if n in over else f"• {n} {default}점 (기본)" for n in mercs]
        out.append("\n등록 선수 점수는 6개 항목 A4·B3·C2·D1 합계예요.")
        return "\n".join(out)
    out = []
    for n in names:
        f = full_of(n)
        if f:
            ab = reg.get(f, {})
            detail = "선출 고정" if gm.is_seonchul(f) else " · ".join(f"{k}{ab.get(k, 'B')}" for k in gm.ABILITY_KEYS)
            who = f if f == n else f"{f} ({n})"
            out.append(f"📊 {line(f, gm.player_score(f)).replace(f, who, 1)}\n   {detail}")
        elif n in over:
            out.append(f"🧢 {n} {over[n]}점 ({title} 용병 점수)")
        elif n in att:
            out.append(f"🧢 {n} {default}점 ({title} 용병, 기본 점수)")
        else:
            hits = [r for r in reg if r.endswith(n)]
            if len(hits) > 1:
                out.append(f"❓ {n}: 여러 명과 겹쳐요 ({', '.join(hits)}). 성까지 써 주세요.")
            else:
                out.append(f"❓ {n}: 등록 선수도 {title} 용병도 아니에요. (용병이면 기본 {default}점)")
    return "\n".join(out)


def set_merc_scores(room: str, poll_id: str, scores: dict) -> tuple[dict, dict]:
    """이 투표에서만 쓰는 점수를 저장한다 (등급 파일은 그대로). (투표, 실제로 바뀐 점수)."""
    polls = load_polls()
    poll = next(p for p in polls[room] if p.get("id") == poll_id)
    saved = poll.get("merc_score") or {}
    changed = {n: v for n, v in scores.items() if saved.get(n) != v}
    if changed:
        poll["merc_score"] = {**saved, **changed}
        _save(POLLS_FILE, polls)
    return poll, changed


def set_merc_positions(room: str, poll_id: str, positions: dict) -> tuple[dict, dict]:
    """이 투표에서만 쓰는 용병 포지션을 저장한다 (정식 명단에는 넣지 않는다). (투표, 실제로 바뀐 포지션)."""
    polls = load_polls()
    poll = next(p for p in polls[room] if p.get("id") == poll_id)
    saved = poll.get("merc_pos") or {}
    changed = {n: v for n, v in positions.items() if saved.get(n) != v}
    if changed:
        poll["merc_pos"] = {**saved, **changed}
        _save(POLLS_FILE, polls)
    return poll, changed


def add_mercenaries(room: str, date_str: str | None, names: list[str],
                    now: datetime | None = None) -> tuple[dict, list[str], list[str]]:
    """해당 날짜 투표(날짜 생략 시 최근 투표)의 참석자 명단에 용병을 추가한다. (투표, 추가된 이름, 이미 명단에 있던 이름)"""
    bad = [n for n in names if not valid_player_name(n)]
    if bad:
        raise PollError(f"이름 형식이 맞지 않아요: {', '.join(bad)} (한글·영문 12자 이하)")
    polls = load_polls()
    if date_str is None:  # 날짜 생략 → 가장 최근 투표
        lst = polls.get(room) or []
        if not lst:
            raise PollError(NO_POLL, 404)
        poll = lst[-1]
    else:
        if not parse_date(date_str):
            raise PollError("날짜는 YYMMDD 형식으로 입력해주세요. 예) 용병 261017 홍길동")
        same = [p for p in polls.get(room) or [] if p["date"] == date_str]
        if not same:
            raise PollError(f"{date_str} 날짜의 투표가 없어요. 투표조회 로 확인해주세요.", 404)
        opened = [p for p in same if not is_closed(p, now)]
        poll = (opened or same)[-1]  # 마감 후에도 용병을 추가할 수 있다
    users = _load(USERS_FILE)
    added, skipped = [], []
    for name in names:
        if name in poll["attend"].values():
            skipped.append(name)
            continue
        # 등록된 사용자 이름이면 그 사람의 키를 써서, 나중에 본인이 참석해도 중복되지 않게 한다
        key = next((k for k, n in users.items() if n == name), f"manual:{name}")
        poll["absent"].pop(key, None)
        poll["attend"][key] = name
        added.append(name)
    if added:
        _save(POLLS_FILE, polls)
    return poll, added, skipped


SQUAD_URL = "http://136.111.179.34/"  # 이 VM의 nginx 가 /var/www/squad 를 보여 준다
SQUAD_PUBLISH_DIR = Path(os.environ.get("SQUAD_PUBLISH_DIR", "/var/www/squad"))
# 스쿼드 레포 경로 (팀짜기 결과 index.html 을 push 할 로컬 clone)
SQUAD_REPO = Path(os.environ.get("SQUAD_REPO", str(Path.home() / "weekenders-futsal")))


def _load_squad_module(filename: str):
    """weekenders-futsal 의 데이터 파일(positions.py, grades.py)을 읽어 모듈로 돌려준다."""
    import importlib.util
    path = SQUAD_REPO / filename
    if not path.exists():
        raise PollError(f"명단 파일을 찾을 수 없어요: {path}", 500)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def roster_text() -> str:
    """전체 명단: 이름 · 등급 · 선호 포지션. 등급은 능력치 합산(grades.py) 기준, 높은 순. 조회 전에 레포를 최신으로 받는다."""
    pull_squad()
    pos_mod = _load_squad_module("positions.py")
    positions, pinned = pos_mod.PLAYER_POSITIONS, getattr(pos_mod, "PINNED_POSITIONS", {})
    grades_mod = _load_squad_module("grades.py")
    abilities = grades_mod.PLAYER_ABILITIES
    max_score = len(grades_mod.ABILITY_KEYS) * 4  # 항목 수 × A(4점)

    def grade_of(n: str) -> str:
        if n not in abilities:
            return "-"  # 등급 미등록
        r = grades_mod.player_score(n) / max_score
        return "A" if r >= 0.80 else "B" if r >= 0.60 else "C" if r >= 0.40 else "D"

    names = list(positions) + [n for n in abilities if n not in positions]
    names.sort(key=lambda n: (-grades_mod.player_score(n), n))
    lines = []
    for i, n in enumerate(names, 1):
        pos = positions.get(n)
        pos_text = " / ".join(x for x in pos[:2] if x) if pos else "-"
        if n in pinned:
            pos_text += " 🔒"
        lines.append(f"{i}. {n} · {pos_text}")
    return f"👥 전체 명단 ({len(names)}명)\n(이름 · 포지션 1순위/2순위{' · 🔒 고정' if pinned else ''})\n" + "\n".join(lines)


POSITION_CODES = {"ST", "CM", "RB", "LB", "CB"}


def parse_position_args(args: list[str]):
    """포지션 입력을 (이름, 1순위, 2순위)로 바꾼다. 실패하면 None.
    ST/CB, STCB, ST CB, ST · CB, ST / CB, stcb, st cb 를 모두 받는다."""
    tail = []
    i = len(args)
    while i > 0 and re.fullmatch(r"[A-Za-z/·,]+", args[i - 1]):
        tail.insert(0, args[i - 1])
        i -= 1
    name = " ".join(args[:i]).strip()
    letters = re.sub(r"[^A-Za-z]", "", "".join(tail)).upper()
    if not name or len(letters) != 4:
        return None
    first, second = letters[:2], letters[2:]
    if first not in POSITION_CODES or second not in POSITION_CODES:
        return None
    return name, first, second


PIN_MARK = "고정"  # positions.json 의 세 번째 값. weekenders-futsal positions.py 의 PIN_MARKS 와 같아야 함


def split_pin(args: list[str]) -> tuple[list[str], bool | None]:
    """맨 뒤의 '고정'·'고정해제'(고정 해제)를 떼어 낸다. (나머지, True=고정 / False=해제 / None=안 씀)"""
    if args[-2:] == ["고정", "해제"]:
        return args[:-2], False
    if args and args[-1] in ("고정", "고정해제"):
        return args[:-1], args[-1] == "고정"
    return args, None


def read_position(pos: list) -> tuple[str, str | None, bool]:
    """positions.json 의 값 → (1순위, 2순위 또는 None, 고정 여부). 하나만 적혀 있어도 고정이다."""
    second = pos[1] if len(pos) > 1 else None
    pinned = second is None or (len(pos) > 2 and str(pos[2]).strip().lower() in (PIN_MARK, "fixed", "pin"))
    return pos[0], second, pinned


def update_positions_json(path: Path, name: str, first: str | None, second: str | None,
                          pin: bool | None = None) -> tuple[str, str | None, bool]:
    """positions.json 에서 선수 포지션을 바꾸거나(없으면 추가) 저장한다. 다른 선수 데이터는 그대로 둔다.
    포지션이 None 이면 고정 여부만, pin 이 None 이면 포지션만 바꾼다. 저장된 (1순위, 2순위, 고정 여부)를 돌려준다."""
    data = json.loads(path.read_text(encoding="utf-8"))
    old = read_position(data[name]) if name in data else None
    if first is None:
        if not old:
            raise PollError(f"{name} 은(는) 포지션 등록이 없어요. 예) 포지션 {name} RB/CB 고정")
        first, second = old[:2]
    if pin is None:
        pin = bool(old and old[2])
    if second is None and not pin:  # 하나만 적힌 값은 그 자체로 고정이라, 풀려면 2순위가 있어야 한다
        raise PollError(f"{name} 은(는) 2순위가 없어요. 2순위와 함께 써 주세요. "
                        f"예) 포지션 {name} {first}/{'CM' if first == 'ST' else 'ST'} 고정해제")
    data[name] = [first] if second is None else [first, second] + ([PIN_MARK] if pin else [])
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return first, second, pin


def position_text(name: str) -> str:
    """선수의 선호 포지션을 positions.json 에서 읽어 보여 준다 (읽기만 함)."""
    pull_squad()
    data = json.loads((SQUAD_REPO / "positions.json").read_text(encoding="utf-8"))
    if name not in data:
        return f"❓ {name} 은(는) 포지션 등록이 없어요. 등록: 포지션 {name} ST/CB"
    first, second, pinned = read_position(data[name])
    text = f"📍 {name} 선호 포지션: {first}" + (f" / {second}" if second else "")
    return text + (f"\n🔒 {first} 고정" if pinned else "")


def set_player_position(name: str, first: str | None, second: str | None, pin: bool | None = None) -> str:
    """선호 포지션·고정 여부를 positions.json 에 저장하고 GitHub 에 커밋·푸시한다. 없던 선수는 새로 추가한다."""
    import subprocess
    path = SQUAD_REPO / "positions.json"
    if not path.exists():
        raise PollError(f"포지션 파일을 찾을 수 없어요: {path}", 500)
    with SQUAD_LOCK:
        pull_squad()
        # 고정을 모르는 스쿼드 코드에 고정 값을 쓰면 팀 짜기가 멈춘다
        if pin and not hasattr(_load_squad_module("positions.py"), "PINNED_POSITIONS"):
            raise PollError("스쿼드 코드가 포지션 고정을 아직 지원하지 않아요")
        first, second, pinned = update_positions_json(path, name, first, second, pin)
        label = f"{first}/{second}" if second else first

        def run(*args):
            return subprocess.run(["git", *args], cwd=SQUAD_REPO, capture_output=True, text=True, timeout=60)

        run("add", "positions.json")
        r = run("commit", "-m", f"선호 포지션 변경: {name} {label}{' 고정' if pinned else ''}")
        if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
            raise PollError(f"커밋 실패: {(r.stderr or r.stdout).strip()[:200]}", 500)
        r = run("push", "origin", "HEAD")
        if r.returncode != 0:
            raise PollError(f"GitHub 푸시 실패: {(r.stderr or r.stdout).strip()[:200]}", 500)
    msg = f"✅ {name} 선호 포지션을 {label}(으)로 저장하고 GitHub에 올렸어요."
    if pinned:
        msg += f"\n🔒 {first} 고정 (풀기: 포지션 {name} 고정해제)"
    elif pin is False:
        msg += "\n🔓 고정 해제"
    return msg


ABILITY_KEYS = ["패스", "리턴", "수비", "드리블", "볼소유", "골결정력"]  # weekenders-futsal grades.py 와 같아야 함
GRADE_CODES = {"A", "B", "C", "D"}
GRADE_USAGE = ("사용법\n"
               "· 등급 김민규 — 현재 등급 조회\n"
               "· 등급 김민규 수비 A — 항목 하나만 수정\n"
               "· 등급 김민규 B B A A B B — 6개 항목 전체 등록\n"
               "  (순서: 패스 리턴 수비 드리블 볼소유 골결정력 / 등급: A B C D)")


def delete_roster_player(name: str) -> str:
    """명단(grades.json)과 포지션(positions.json)에서 선수를 지우고 GitHub 에 커밋·푸시한다."""
    import subprocess
    gpath = SQUAD_REPO / "grades.json"
    ppath = SQUAD_REPO / "positions.json"
    if not gpath.exists():
        raise PollError(f"grades.json 을 찾을 수 없어요: {gpath}", 500)
    with SQUAD_LOCK:
        pull_squad()
        gdata = json.loads(gpath.read_text(encoding="utf-8"))
        in_repo = name in gdata
    if not in_repo:  # 이전에 시트 정리만 실패했을 수 있으니 시트는 다시 정리해 본다
        try:
            import sheet_sync as ss
            out = ss.remove_member_rows(name)
        except Exception as e:
            out = f"⚠️ 시트 삭제 실패: {e}"
        if all(line.endswith("그대로") for line in out.splitlines()):
            return f"{name} 은(는) 명단에 없어요."
        return f"🗑️ {name} 은(는) 명단에 없어서 시트만 정리했어요\n{out}"
    with SQUAD_LOCK:
        gdata = json.loads(gpath.read_text(encoding="utf-8"))  # 방금 받았으니 다시 pull 하지 않고 다시 읽기만 한다
        if name not in gdata:
            return f"{name} 은(는) 명단에 없어요."
        del gdata[name]
        gpath.write_text(json.dumps(gdata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        files = ["grades.json"]
        pdata = json.loads(ppath.read_text(encoding="utf-8")) if ppath.exists() else {}
        if name in pdata:
            del pdata[name]
            ppath.write_text(json.dumps(pdata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            files.append("positions.json")

        def run(*args):
            return subprocess.run(["git", *args], cwd=SQUAD_REPO, capture_output=True, text=True, timeout=60)

        run("add", *files)
        r = run("commit", "-m", f"명단 삭제: {name}")
        if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
            raise PollError(f"커밋 실패: {(r.stderr or r.stdout).strip()[:200]}", 500)
        r = run("push", "origin", "HEAD")
        if r.returncode != 0:
            raise PollError(f"GitHub 푸시 실패: {(r.stderr or r.stdout).strip()[:200]}", 500)
    msg = f"🗑️ {name} 명단에서 삭제했어요 (GitHub 반영)"
    try:
        import sheet_sync as ss
        msg += "\n" + ss.remove_member_rows(name)
    except Exception as e:
        msg += f"\n⚠️ 시트 삭제 실패: {e}"
    return msg


def _secret_name(base: str) -> str:
    """공개 폴더에 올릴 이미지 이름. 추측할 수 없도록 비밀 토큰을 붙인다 (토큰은 schedule.json 에 저장, 깃에 올리지 않음)."""
    marks = _load(SCHEDULE_FILE)
    tok = marks.get("img_token")
    if not tok:
        tok = secrets.token_urlsafe(16)
        marks["img_token"] = tok
        _save(SCHEDULE_FILE, marks)
    return f"{base}_{tok}.png"


def grade_sheet_text() -> str:
    """등급 시트 A1:J25 를 이미지로 만들어 스쿼드 웹 폴더에 올리고 링크를 돌려준다."""
    png = SQUAD_PUBLISH_DIR / _secret_name("grade_sheet")
    export_grade_sheet_png(png)
    import time
    globals()["PENDING_IMAGE"] = {"url": f"{SQUAD_URL.rstrip('/')}/{png.name}?v={int(time.time())}",
                                  "alt": "등급 시트 (A1:J25)"}
    return ""


def _pop_date(args: list[str], now: datetime) -> tuple[str, list[str]]:
    """인자에서 날짜 토큰(2026-11-02, 11/2, 11.2)을 찾아 뺀다. 날짜는 필수다."""
    import re
    from datetime import date
    for i, tok in enumerate(args):
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.]\d{1,2}", tok):
            if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", tok):
                y, m, d = (int(x) for x in tok.split("-"))
            else:
                y = now.year
                m, d = (int(x) for x in re.split(r"[/.]", tok))
            try:
                day = date(y, m, d)
            except ValueError:
                raise ValueError(f"날짜가 올바르지 않아요: {tok}")
            return day.strftime("%Y-%m-%d"), args[:i] + args[i + 1:]
    raise ValueError("날짜를 입력해 주세요 (예: 11/2 또는 2026-11-02).")


def _parse_dues_month(args: list[str], now: datetime) -> tuple[int, int]:
    """회비 월 인자 → (연도, 월). 생략 = 이번 달, '12'·'12월' = 올해, '2026-12' = 그 해."""
    if not args:
        return now.year, now.month
    m = re.fullmatch(r"(?:(\d{4})[-./])?(\d{1,2})월?", args[0])
    if not m or len(args) > 1:  # 알 수 없는 글자를 이번 달로 처리하면 엉뚱한 달에 납부된다
        raise ValueError(f"월을 알 수 없어요: {' '.join(args)}\n예) 11 / 2026-12 (생략 = 이번 달)")
    year, month = int(m.group(1) or now.year), int(m.group(2))
    if not 1 <= month <= 12:
        raise ValueError("월은 1~12 사이로 입력해 주세요.")
    return year, month


def ledger_command(cmd: str, args: list[str], now: datetime) -> str:
    """결산 시트 명령 (관리자 전용). 날짜의 연도에 맞는 탭을 쓴다. 잘못된 입력은 ValueError 로 안내 문구를 던진다."""
    import sheet_sync as ss
    day, year = now.strftime("%Y-%m-%d"), now.year
    if cmd in ("지각", "노쇼", "이자", "지출"):  # 날짜는 필수
        day, args = _pop_date(args, now)
        year = int(day[:4])
    where = f"({day}, {year}년 결산 시트 반영)"

    def amount_of(tok: str) -> int:
        t = tok.replace(",", "")
        if not t.isdigit():
            raise ValueError(f"금액은 숫자로 입력해 주세요: {tok}")
        return int(t)

    if cmd == "회비":
        if args and args[0] == "미납":
            year, month = _parse_dues_month(args[1:], now)
            label = f"{month}월" if year == now.year else f"{year}년 {month}월"
            unpaid = ss.ledger_unpaid(month, year)
            if not unpaid:
                return f"✅ {label} 회비 미납자가 없어요."
            return f"📋 {label} 회비 미납 {len(unpaid)}명: " + ", ".join(unpaid)
        if args and args[0] == "완납":
            year, month = _parse_dues_month(args[1:], now)
            return ss.ledger_pay_all(month, year)
        if not args:
            raise ValueError("사용법: 회비 이름 [월]  (예: 회비 김기항 11, 월 생략 시 이번 달)")
        year, month = _parse_dues_month(args[1:], now)
        return ss.ledger_pay_dues(args[0], month, year)
    if cmd in ("지각", "노쇼"):
        if len(args) < 2:
            raise ValueError(f"사용법: {cmd} 이름 금액 날짜  (예: {cmd} 김기항 5000 11/2)")
        name, amt = args[0], amount_of(args[1])
        if name not in ss.ledger_members(year):
            raise ValueError(f"결산 명단에 없는 이름이에요: {name}")
        ss.ledger_add(cmd, [day, name, amt], year)
        return f"✅ {cmd} {name} {amt:,}원 추가 {where}"
    if cmd == "이자":
        if not args:
            raise ValueError("사용법: 이자 금액 날짜  (예: 이자 100 11/2)")
        amt = amount_of(args[0])
        ss.ledger_add("이자", [day, "정기이자", amt], year)
        return f"✅ 정기이자 {amt:,}원 추가 {where}"
    if cmd == "지출":
        if len(args) < 2:
            raise ValueError("사용법: 지출 항목 금액 날짜 [비고]  (예: 지출 생수 3900 11/2 2L*6)")
        item, amt = args[0], amount_of(args[1])
        note = " ".join(args[2:])
        ss.ledger_add("지출", [day, item, amt, note], year)
        return f"✅ 지출 {item} {amt:,}원 추가 {where}"
    if cmd in ("지각삭제", "노쇼삭제", "이자삭제", "지출삭제"):
        kind = cmd[:-2]
        date_str, rest = _pop_date(args, now)
        if kind == "이자":
            if len(rest) != 1:
                raise ValueError("사용법: 이자삭제 날짜 금액  (예: 이자삭제 11/2 100)")
            key, amt = None, amount_of(rest[0])
        elif kind == "지출":
            if len(rest) != 2:
                raise ValueError("사용법: 지출삭제 날짜 항목 금액  (예: 지출삭제 11/2 생수 3900)")
            key, amt = rest[0], amount_of(rest[1])
        else:
            if len(rest) != 2:
                raise ValueError(f"사용법: {cmd} 날짜 이름 금액  (예: {cmd} 11/2 김기항 5000)")
            key, amt = rest[0], amount_of(rest[1])
        row = ss.ledger_delete(kind, date_str, key, amt)
        return f"🗑️ {kind} 기록 삭제 완료 ({date_str}, 삭제 전 시트 {row}행)"
    raise ValueError("알 수 없는 결산 명령이에요.")


LEDGER_IMAGE_CMDS = {"회비시트": "회비", "지각시트": "지각", "노쇼시트": "노쇼", "이자시트": "이자", "지출시트": "지출"}


def ledger_image_text(cmd: str) -> str:
    """결산 시트 한 블록을 이미지로 만들어 스쿼드 웹 폴더에 올리고, 이미지 답장을 준비한다."""
    import time
    import sheet_sync as ss
    kind = LEDGER_IMAGE_CMDS[cmd]
    rng = ss.ledger_view_range(kind)
    png = SQUAD_PUBLISH_DIR / _secret_name(f"ledger_{kind}")
    ss.export_range_png(ss.LEDGER_SHEET_ID, ss.ledger_gid(), rng, png)
    globals()["PENDING_IMAGE"] = {"url": f"{SQUAD_URL.rstrip('/')}/{png.name}?v={int(time.time())}",
                                  "alt": f"{kind} 시트 ({rng})"}
    return ""


LEDGER_COMMANDS = {"회비", "지각", "노쇼", "이자", "지출", "지각삭제", "노쇼삭제", "이자삭제", "지출삭제",
                   "결산시트", "회비시트", "지각시트", "노쇼시트", "이자시트", "지출시트"}


def _remember_ledger_room(room: str | None) -> None:
    """결산 명령을 마지막으로 쓴 방을 기록한다. 연도 전환 결과를 회원 방이 아니라 이 방에만 알린다."""
    data = _load(SETTINGS_FILE)
    if room and data.get("ledger_room") != room:
        data["ledger_room"] = room
        _save(SETTINGS_FILE, data)


# 연도 전환 상태: 탭이 있는 걸 확인한 해 / 연속 실패 횟수 / 실패를 마지막으로 알린 날
_ledger_roll = {"ok_year": None, "fails": 0, "told": None}


def roll_ledger_year() -> None:
    """1월 1일 오전 9시(KST) 이후, 새 해 결산 탭이 없으면 만들고 결산 명령을 쓰던 방에 알린다.
    실패는 두 번 연속일 때만 하루 한 번 알리고, 올해 탭을 이미 확인했으면 잠깐의 연결 오류는 알리지 않는다."""
    import sheet_sync as ss
    now = now_kst()
    made = False
    try:
        if now >= now.replace(month=1, day=1, hour=9, minute=0, second=0, microsecond=0):
            made = ss.ensure_year_ledger(now.year)
            _ledger_roll.update(ok_year=now.year, fails=0)
    except Exception as e:
        print("결산 연도 전환 오류:", repr(e))
        _ledger_roll["fails"] += 1
        if _ledger_roll["ok_year"] != now.year and _ledger_roll["fails"] >= 2 and _ledger_roll["told"] != now.date():
            _ledger_roll["told"] = now.date()
            why = str(e) if isinstance(e, ValueError) else type(e).__name__
            notify_room_sync(_load(SETTINGS_FILE).get("ledger_room"),
                             f"⚠️ '{now.year}년 결산' 탭을 확인하거나 만들지 못했어요. ({why})\n30분마다 다시 시도해요.")
        return
    if made:
        print(f"{now.year}년 결산 탭 생성 (이월금 반영)")
        notify_room_sync(_load(SETTINGS_FILE).get("ledger_room"),
                         f"📒 '{now.year}년 결산' 탭을 만들었어요.\n이월금은 {now.year - 1}년 잔액과 연결돼 있어요.\n"
                         f"{now.year - 1}년 기록은 날짜에 연도까지 쓰면 그 해 탭에 들어가요. 예) {now.year - 1}-12-30")
    try:
        ss.fix_ledger_totals()
    except Exception as e:
        print("계 수식 정리 실패:", repr(e))


async def ledger_year_loop(stop: asyncio.Event) -> None:
    """30분마다 새 해 결산 탭이 필요한지 확인한다. 봇이 꺼져 있었어도 켜지면 바로 만든다."""
    while not stop.is_set():
        try:
            await asyncio.to_thread(roll_ledger_year)
        except Exception as e:
            print("결산 연도 전환 오류:", repr(e))
        try:
            await asyncio.wait_for(stop.wait(), timeout=1800)
        except asyncio.TimeoutError:
            pass


def ledger_all_image_text() -> str:
    """이자·지각·노쇼·지출 블록을 한 장의 이미지로 만들어 이미지 답장을 준비한다."""
    import time
    import sheet_sync as ss
    png = SQUAD_PUBLISH_DIR / _secret_name("ledger_all")
    ss.export_range_png(ss.LEDGER_SHEET_ID, ss.ledger_gid(), ss.ledger_wide_range(), png)
    globals()["PENDING_IMAGE"] = {"url": f"{SQUAD_URL.rstrip('/')}/{png.name}?v={int(time.time())}",
                                  "alt": "결산 이자·지각·노쇼·지출"}
    return ""


def set_seonchul(name: str, on: bool) -> str:
    """grades.py 의 SEONCHUL_PLAYERS 목록에 선출을 넣거나 뺀다. 바꾼 뒤 GitHub 에 커밋·푸시한다."""
    import subprocess
    if not _valid_grade_name(name):
        raise PollError("선출 이름 형식이 맞지 않아요. 예) 선출 홍길동")
    path = SQUAD_REPO / "grades.py"
    if not path.exists():
        raise PollError(f"grades.py 를 찾을 수 없어요: {path}", 500)
    with SQUAD_LOCK:
        pull_squad()
        src = path.read_text(encoding="utf-8")
        m = re.search(r"SEONCHUL_PLAYERS = \[(.*?)\]", src, re.S)
        if not m:
            raise PollError("grades.py 에서 SEONCHUL_PLAYERS 목록을 찾을 수 없어요.", 500)
        names = re.findall(r'^\s*"([^"]+)"', m.group(1), re.M)  # 주석(# ...) 줄은 제외
        if on and name in names:
            return f"⭐ {name} 은(는) 이미 선출이에요."
        if not on and name not in names:
            return f"{name} 은(는) 선출 목록에 없어요."
        names = names + [name] if on else [n for n in names if n != name]
        body = "SEONCHUL_PLAYERS = [\n" + "".join(f'    "{n}",\n' for n in names) + "]"
        path.write_text(src[:m.start()] + body + src[m.end():], encoding="utf-8")

        def run(*args):
            return subprocess.run(["git", *args], cwd=SQUAD_REPO, capture_output=True, text=True, timeout=60)

        run("add", "grades.py")
        r = run("commit", "-m", f"선출 {'등록' if on else '해제'}: {name}")
        if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
            raise PollError(f"커밋 실패: {(r.stderr or r.stdout).strip()[:200]}", 500)
        r = run("push", "origin", "HEAD")
        if r.returncode != 0:
            raise PollError(f"GitHub 푸시 실패: {(r.stderr or r.stdout).strip()[:200]}", 500)
    if on:
        return f"⭐ {name} 선출 등록 완료 (합산점수 고정, GitHub 반영)"
    return f"✅ {name} 선출 해제 완료 (GitHub 반영)"


def _valid_grade_name(name: str) -> bool:
    """이름은 한글/영문 1~3단어, 12자 이하만 허용. 기호·구분자가 섞이면 저장하지 않는다."""
    import re
    if any(k in name for k in ABILITY_KEYS):
        return False  # 항목 이름이 섞인 입력 (예: 김기항패스A)
    return bool(name) and len(name) <= 12 and re.fullmatch(r"[가-힣A-Za-z]+( [가-힣A-Za-z]+){0,2}", name) is not None


def parse_grade_args(args: list[str]) -> tuple[str, str, dict | None]:
    """반환 (이름, 모드, 값). 모드: view(조회) / item(항목 수정) / all(전체 등록) / error.
    구분자(·,)는 무시. 뒤 6개가 등급이면 전체 등록. 뒤에서부터 '항목 등급' 또는 '항목등급' 쌍을 모아 항목 수정.
    아무 항목도 없으면 이름만으로 조회."""
    def is_grade(tok: str) -> bool:
        return tok.upper() in GRADE_CODES
    def is_glued(tok: str) -> bool:
        return len(tok) >= 2 and tok[:-1] in ABILITY_KEYS and is_grade(tok[-1:])
    args = [a for a in args if a not in ("·", ",", "/")]
    if not args:
        return "", "error", None
    # 붙여 쓴 6글자 등급 (예: BBCCBA) → 공백으로 풀어서 전체 등록으로 처리
    if len(args) >= 2 and re.fullmatch(r"[ABCDabcd]{6}", args[-1]):
        args = args[:-1] + list(args[-1].upper())
    # A~D 글자만 여러 개 붙은 토큰(예: BBCC)은 형식 오류
    if any(re.fullmatch(r"[A-Z]{2,}", a) for a in args):  # 영문 대문자만 붙은 토큰은 등급 형식 오류
        return "", "error", None
    if len(args) >= 7 and all(is_grade(a) for a in args[-6:]):
        return " ".join(args[:-6]), "all", dict(zip(ABILITY_KEYS, [a.upper() for a in args[-6:]]))
    changes, i = {}, len(args)
    while i > 0:
        tok = args[i - 1]
        if is_glued(tok):
            changes.setdefault(tok[:-1], tok[-1:].upper()); i -= 1
        elif i >= 2 and args[i - 2] in ABILITY_KEYS and is_grade(tok):
            changes.setdefault(args[i - 2], tok.upper()); i -= 2
        else:
            break
    name_tokens = args[:i]
    if changes:
        # 이름 쪽에 항목/등급 토큰이 섞여 있으면 잘못된 입력 (예: '김기항 패스A 리턴A')
        if not name_tokens or any(t in ABILITY_KEYS or is_grade(t) or is_glued(t) for t in name_tokens):
            return "", "error", None
        return " ".join(name_tokens), "item", changes
    if any(is_grade(a) or a in ABILITY_KEYS or is_glued(a) for a in args[-6:]):
        return "", "error", None  # 등급/항목 토큰이 있는데 형식이 안 맞음
    return " ".join(args), "view", None


def _to_fullwidth(s: str) -> str:
    """영문·기호를 전각 문자로 바꾼다 (한글과 같은 폭으로 보이게)."""
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in s)


def _em(s: str) -> int:
    """한글·전각 문자 1글자 = 1em. 칸 맞춤 계산용."""
    import unicodedata
    return sum(1 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)


GRADE_ABBR = {"패스": "패", "리턴": "리", "수비": "수", "드리블": "드", "볼소유": "볼", "골결정력": "골"}


def _grade_table_lines(names: list[str], gm, compact: bool = False) -> list[str]:
    """등급 표 줄 목록 (머리글 + 선수별 행). 전각 문자·공백으로 칸을 맞춘다."""
    keys = gm.ABILITY_KEYS
    SP = "\u3000"
    name_em = max([_em("이름")] + [_em(n) for n in names])
    label = (lambda k: GRADE_ABBR.get(k, k)) if compact else (lambda k: k)
    key_em = {k: _em(label(k)) for k in keys}

    def left(text: str, em: int) -> str:
        return text + SP * (em - _em(text))

    def center(text: str, em: int) -> str:
        pad = em - _em(text)
        lft = pad // 2
        return SP * lft + text + SP * (pad - lft)

    lines = ["｜".join([left("이름", name_em)] + [label(k) for k in keys])]
    for n in names:
        ab = gm.PLAYER_ABILITIES[n]
        cells = [left(n, name_em)] + [center(_to_fullwidth(ab.get(k, "-")), key_em[k]) for k in keys]
        lines.append("｜".join(cells))
    return lines


def grades_table_text() -> str:
    """전체 등급표: 합계(점수) 높은 순. grades.json 기준 (읽기만 함)."""
    pull_squad()
    gm = _load_squad_module("grades.py")
    names = sorted(gm.PLAYER_ABILITIES.keys(), key=lambda n: (-gm.player_score(n), n))
    return f"📊 등급표 ({len(names)}명)\n" + "\n".join(_grade_table_lines(names, gm, compact=False))


def grades_view_text(names: list[str]) -> str:
    """입력한 여러 명의 등급을 등급표와 같은 틀로 보여 준다. 미등록 이름은 아래에 따로 표시."""
    pull_squad()
    gm = _load_squad_module("grades.py")
    found = [n for n in names if n in gm.PLAYER_ABILITIES]
    missing = [n for n in names if n not in gm.PLAYER_ABILITIES]
    if not found:
        return f"❓ 등급 미등록: {', '.join(missing)}\n등록: 등급 이름 B B A A B B"
    text = f"📊 등급 조회 ({len(found)}명)\n" + "\n".join(_grade_table_lines(found, gm, compact=True))
    if missing:
        text += f"\n❓ 미등록: {', '.join(missing)}"
    return text


def grade_text(name: str, abilities: dict) -> str:
    parts = []
    for k in ABILITY_KEYS:
        parts.append(f"{k}{abilities[k]}" if k in abilities else f"{k}-(미입력·B기본)")
    return f"⭐ {name} 등급\n" + " · ".join(parts)


GRADE_SNAPSHOT = HERE / "grade_snapshot.json"  # 마지막으로 시트와 맞춘 능력치 (깃에 올리지 않음)


def sync_grades_from_sheet() -> int:
    """등급 시트에서 바뀐 능력치를 grades.json 에 반영한다. 반영한 선수 수를 돌려준다.
    스냅샷과 비교해서 '시트에서 바뀐 값'만 골라 반영하므로 봇이 방금 바꾼 값을 되돌리지 않는다."""
    try:
        sheet = read_grade_sheet()
    except Exception as e:
        print("등급 시트 읽기 실패:", repr(e))
        return 0
    if not GRADE_SNAPSHOT.exists():
        _save(GRADE_SNAPSHOT, sheet)  # 처음 실행: 현재 시트를 기준으로 삼는다
        return 0
    snap = _load(GRADE_SNAPSHOT)
    pull_squad()
    gpath = SQUAD_REPO / "grades.json"
    bot = json.loads(gpath.read_text(encoding="utf-8")) if gpath.exists() else {}
    applied = 0
    for name, abil in sheet.items():
        if name not in bot:
            continue
        old = snap.get(name, {})
        changes = {k: v for k, v in abil.items()
                   if v in GRADE_CODES and v != old.get(k) and v != bot[name].get(k)}
        if changes:
            try:
                set_player_grades(name, "item", changes)
                applied += 1
            except Exception as e:
                print("시트 변경 반영 실패:", name, repr(e))
    _save(GRADE_SNAPSHOT, sheet)
    return applied


async def grade_sync_loop(stop: asyncio.Event) -> None:
    """1분마다 등급 시트를 읽어 바뀐 능력치를 봇에 반영한다."""
    while not stop.is_set():
        try:
            await asyncio.to_thread(sync_grades_from_sheet)
        except Exception as e:
            print("등급 시트 동기화 오류:", repr(e))
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except asyncio.TimeoutError:
            pass


def set_player_grades(name: str, mode: str, changes: dict | None) -> str:
    """grades.json 을 고치고 GitHub 에 커밋·푸시한다. view 는 조회만, item 은 입력 항목만, all 은 6개 전체를 바꾼다."""
    import subprocess
    path = SQUAD_REPO / "grades.json"
    if not path.exists():
        raise PollError(f"등급 파일을 찾을 수 없어요: {path}", 500)
    with SQUAD_LOCK:
        pull_squad()
        data = json.loads(path.read_text(encoding="utf-8"))
        if mode == "view":
            if name not in data:
                return f"❓ {name} 은(는) 등급 파일에 없어요. 등록: 등급 {name} B B A A B B"
            return grade_text(name, data[name])
        abilities = {} if mode == "all" else dict(data.get(name, {}))
        abilities.update(changes or {})
        data[name] = {k: abilities[k] for k in ABILITY_KEYS if k in abilities}
        sync_abilities_async(name, dict(data[name]))  # 봇 -> 시트 (실패해도 봇 동작은 계속)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        def run(*args):
            return subprocess.run(["git", *args], cwd=SQUAD_REPO, capture_output=True, text=True, timeout=60)

        run("add", "grades.json")
        r = run("commit", "-m", f"등급 변경: {name}")
        if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
            raise PollError(f"커밋 실패: {(r.stderr or r.stdout).strip()[:200]}", 500)
        r = run("push", "origin", "HEAD")
        if r.returncode != 0:
            raise PollError(f"GitHub 푸시 실패: {(r.stderr or r.stdout).strip()[:200]}", 500)
    what = "전체 등록" if mode == "all" else "항목 수정"
    return f"✅ {name} {what} 완료 (GitHub 반영)\n" + grade_text(name, data[name])


NEW_USAGE = ("사용법: 신규 이름 등급6개 포지션\n"
             "예) 신규 김기항 BBCCBA ST/CB\n"
             "   신규 김기항 B B C C B A ST CB\n"
             "(등급: A B C D 6개 순서 패스 리턴 수비 드리블 볼소유 골결정력 / 포지션: ST CM RB LB CB)")


def parse_new_player_args(args: list[str]):
    """신규 이름 등급6개 포지션 → (이름, {항목:등급}, 1순위, 2순위). 형식이 안 맞으면 None.
    구분자(/ · ,)는 토큰 사이 기호로 보고 나눈다. 뒤에서 포지션 2개(4글자), 그 앞에서 등급 6글자를 찾는다."""
    toks = []
    for a in args:
        toks += [t for t in re.split(r"[/·,]", a) if t]
    i = len(toks)
    pos = ""
    while i > 0 and len(pos) < 4 and re.fullmatch(r"[A-Za-z]+", toks[i - 1]):
        pos = toks[i - 1] + pos
        i -= 1
    if len(pos) != 4:
        return None
    j = i
    grade = ""
    while j > 0 and len(grade) < 6 and re.fullmatch(r"[A-Za-z]+", toks[j - 1]):
        grade = toks[j - 1] + grade
        j -= 1
    grade = grade.upper()
    if len(grade) != 6 or any(c not in GRADE_CODES for c in grade):
        return None
    first, second = pos[:2].upper(), pos[2:].upper()
    if first not in POSITION_CODES or second not in POSITION_CODES:
        return None
    name = " ".join(toks[:j]).strip()
    if not _valid_grade_name(name):
        return None
    return name, dict(zip(ABILITY_KEYS, list(grade))), first, second


def add_new_player(name: str, grades6: dict, first: str, second: str) -> str:
    """신규 선수를 grades.json 과 positions.json 에 함께 추가하고 GitHub 에 커밋·푸시한다. 이미 있는 이름은 막는다."""
    import subprocess
    gpath = SQUAD_REPO / "grades.json"
    ppath = SQUAD_REPO / "positions.json"
    if not gpath.exists() or not ppath.exists():
        raise PollError("등급/포지션 파일을 찾을 수 없어요", 500)
    with SQUAD_LOCK:
        pull_squad()
        gdata = json.loads(gpath.read_text(encoding="utf-8"))
        pdata = json.loads(ppath.read_text(encoding="utf-8"))
        if name in gdata or name in pdata:
            return f"❓ {name} 은(는) 이미 등록돼 있어요. 등급은 '등급', 포지션은 '포지션' 명령으로 바꿔 주세요."
        gdata[name] = grades6
        pdata[name] = [first, second]
        gpath.write_text(json.dumps(gdata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        ppath.write_text(json.dumps(pdata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        def run(*args):
            return subprocess.run(["git", *args], cwd=SQUAD_REPO, capture_output=True, text=True, timeout=60)

        run("add", "grades.json", "positions.json")
        r = run("commit", "-m", f"신규 선수 등록: {name}")
        if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
            raise PollError(f"커밋 실패: {(r.stderr or r.stdout).strip()[:200]}", 500)
        r = run("push", "origin", "HEAD")
        if r.returncode != 0:
            raise PollError(f"GitHub 푸시 실패: {(r.stderr or r.stdout).strip()[:200]}", 500)
    return f"✅ 신규 {name} 등록 완료 (GitHub 반영)\n" + grade_text(name, grades6) + f"\n포지션: {first}/{second}"


# 장소별 주소와 사진 (사진은 /var/www/squad 에 올려 둔 파일)
PLACE_INFO = {
    "달월": {"addr": "경기 시흥시 월곶동 956-15", "img": "dalwol.jpeg"},
    "월곶": {"addr": "경기도 시흥시 월곶동 520-256", "img": "wolgot.png"},
    "조남": {"addr": "경기도 시흥시 조남동 산19-1", "img": "jonam.png"},  # 조남은 7:7 로 짠다
}


def place_text(place: str) -> str:
    info = PLACE_INFO.get(place)
    if not info:
        return f"📍 장소: {place}"
    from urllib.parse import quote
    map_url = f"https://map.kakao.com/?q={quote(info['addr'])}"
    lines = [f"📍 장소: {place}", f"🏠 주소: {info['addr']}", f"🗺 지도: {map_url}"]
    if info.get("img"):
        lines.append(f"🖼 사진: {SQUAD_URL}{info['img']}")
    return "\n\n".join(lines)


def latest_poll_any_room() -> dict | None:
    """방과 상관없이 가장 최근에 만든 투표 (일반채팅방에서 스쿼드를 해도 장소를 가져온다)."""
    all_polls = [p for lst in load_polls().values() for p in (lst or [])]
    if not all_polls:
        return None
    def _created(p: dict) -> datetime:
        c = p.get("created")  # 예전 투표는 created 가 비어 있을 수 있다 → 가장 오래된 것으로 취급
        return datetime.fromisoformat(c) if c else datetime.min.replace(tzinfo=KST)
    return max(all_polls, key=_created)


def get_start_hour(poll: dict | None = None) -> int:
    """이 투표의 경기 시작 시각(시). 저장된 값이 없으면 기본 8시."""
    h = (poll or {}).get("start_hour", DEFAULT_START_HOUR)
    return h if isinstance(h, int) and 0 <= h <= 22 else DEFAULT_START_HOUR


def set_poll_start_hour(poll: dict, h: int) -> None:
    """투표 하나의 경기 시작 시각만 바꾼다 (다른 투표에는 영향 없음)."""
    polls = load_polls()
    for lst in polls.values():
        for p in lst or []:
            if p.get("id") == poll.get("id") and p.get("created") == poll.get("created"):
                p["start_hour"] = h
    _save(POLLS_FILE, polls)


def notice_rules(poll: dict | None = None) -> str:
    """경기 시간(2시간)과 지각 체크 시각을 이 투표의 시작 시각으로 만든다. 예) 7 → 07:00~09:00, 07시 01분부터"""
    h = get_start_hour(poll)
    return (f"⏰ 경기 시간: {h:02d}:00~{h + 2:02d}:00\n"
            f"- 지각 체크: {h:02d}시 01분부터\n"
            "- 노쇼: 경기 시작 후 1시간 경과 시점부터")


def make_squad(room: str) -> str:
    """스쿼드 응답 = 주간 공지 (장소·주소·지도·사진 + 시간·규칙 + 스쿼드 링크). 장소는 가장 최근 투표 기준."""
    try:
        poll = latest_poll_any_room()
    except Exception:
        poll = None
    parts = ["📢 이번 주 풋살 공지", f"👥 스쿼드 구성 페이지: {SQUAD_URL}"]
    if poll:
        parts.append(place_text(poll["place"]))
    parts.append(notice_rules(poll))
    parts.append("다들 늦지 않게 와주세요!")
    return "\n\n".join(parts)


def poll_extra(poll: dict) -> dict:
    """팀을 짤 때 쓰는 이번 투표만의 값 (용병 포지션·점수, 휴식 지정)."""
    return {k: poll.get(k) or {} for k in ("merc_pos", "merc_score", "rest")}


def _match_attendee(name: str, players: list[str], resolve) -> str | None:
    """명령에 쓴 이름을 팀짜기에 쓰는 이름으로 ('기항' → '김기항'). 없거나 여러 명과 겹치면 None."""
    try:
        full = resolve(name, players)
    except Exception:
        return None
    return full if full in players else None


def build_squad_html(members: list[str], game_mode: str = "auto", seven: bool = False,
                     extra: dict | None = None) -> list[str]:
    """weekenders-futsal 레포의 export_html.generate_html 로 index.html 생성.
    extra: 이번 투표에만 쓰는 값 (poll_extra). 파일에는 저장하지 않는다.
    적용하지 못한 휴식·점수 지정 안내 목록을 돌려준다."""
    extra = extra or {}
    positions = extra.get("merc_pos")
    import importlib.util

    export_path = SQUAD_REPO / "export_html.py"
    if not export_path.exists():
        raise PollError(f"스쿼드 레포를 찾을 수 없어요: {SQUAD_REPO}", 500)

    # export_html.py 를 동적 로드 (team_maker/grades/positions 등 같은 폴더에서 import 됨)
    spec = importlib.util.spec_from_file_location("squad_export", export_path)
    mod = importlib.util.module_from_spec(spec)
    for _m in ("members", "team_maker", "grades", "positions"):  # 매번 최신 파일을 읽도록 캐시 제거
        sys.modules.pop(_m, None)
    sys.path.insert(0, str(SQUAD_REPO))  # team_maker 등 import 가능하게
    spec.loader.exec_module(mod)
    if positions:  # team_maker 와 같은 dict 를 고쳐야 반영된다. 등록된 선수의 포지션은 덮어쓰지 않는다
        table = sys.modules["positions"].PLAYER_POSITIONS
        for n, pos in positions.items():
            table.setdefault(n, tuple(pos))
    tm = sys.modules["team_maker"]
    warns = []
    scores, rests = extra.get("merc_score") or {}, extra.get("rest") or {}
    if (scores or rests) and not hasattr(tm, "FORCED_REST"):
        warns.append("스쿼드 코드가 휴식·점수 지정을 아직 지원하지 않아요")
    elif scores or rests:
        players = tm.resolve_names(members)  # 팀짜기에 실제로 쓰는 이름 (민규 → 김민규)
        tm.SCORE_OVERRIDE.clear(); tm.FORCED_REST.clear(); tm.REST_WARNINGS.clear()
        for n, v in scores.items():
            full = _match_attendee(n, players, tm.resolve_name)
            if full:
                tm.SCORE_OVERRIDE[full] = v
        for n, games in rests.items():
            full = _match_attendee(n, players, tm.resolve_name)
            if full:
                tm.FORCED_REST[full] = set(games)
    # save_members=True: 투표 인원(보정된 이름)을 weekenders-futsal 의 members.py 에도 저장
    mod.SEVEN_V_SEVEN = seven  # 조남: 14명 자체를 7:7(벤치 0)로 짠다
    # 팀 배정은 난수로 섞으므로, 인원·모드·7:7 여부로 시드를 고정해 같은 조건이면 팀이 바뀌지 않게 한다
    import random, hashlib
    seed_src = f"{','.join(sorted(members))}|{game_mode}|{seven}"
    random.seed(int(hashlib.md5(seed_src.encode("utf-8")).hexdigest()[:8], 16))
    mod.generate_html(players=members, game_mode=game_mode, open_browser=False, save_members=True)
    return warns + list(getattr(tm, "REST_WARNINGS", []))


def push_squad(commit_msg: str) -> bool:
    """weekenders-futsal 레포의 members.py 를 커밋·push. 성공하면 True.
    시간 초과 같은 오류도 False 로 돌려준다 (페이지를 올리는 다음 단계까지 멈추지 않게)."""
    import subprocess

    def run(*args):
        return subprocess.run(["git", *args], cwd=SQUAD_REPO,
                              capture_output=True, text=True, timeout=60)

    def nothing_to_push() -> bool:  # 원격에 없는 커밋이 하나도 없는지 (확인할 수 없으면 False)
        branch = run("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        r = run("rev-list", "--count", f"origin/{branch}..HEAD")
        return r.returncode == 0 and r.stdout.strip() == "0"

    try:
        run("add", "members.py")  # index.html 은 푸시하지 않는다 (웹 폴더로만 복사). 인원 저장(members.py)만 커밋
        # 커밋할 것(members.py)이 있는지만 본다. 새로 만든 index.html 은 늘 바뀌어 있지만 커밋 대상이 아니다
        if run("diff", "--cached", "--quiet").returncode != 0:
            r = run("commit", "-m", commit_msg)
            if r.returncode != 0:
                print("squad commit 실패:", r.stderr or r.stdout)
                return False
        if nothing_to_push():
            return True
        r = run("push", "origin", "HEAD")  # 지난번에 못 올린 커밋이 있으면 같이 올라간다
        if r.returncode != 0:
            # 올릴 커밋이 없어도 로컬이 원격보다 뒤처져 있으면 거절된다 → 원격을 다시 확인해 본다
            if run("fetch", "origin").returncode == 0 and nothing_to_push():
                return True
            print("squad push 실패:", r.stderr)
            return False
        return True
    except (OSError, subprocess.TimeoutExpired) as e:
        print("squad push 오류:", repr(e))
        return False


def _squad_head() -> str | None:
    """스쿼드 레포의 지금 커밋 (확인할 수 없으면 None)."""
    import subprocess
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=SQUAD_REPO, capture_output=True, text=True, timeout=60)
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def pull_squad() -> bool:
    """팀배정 로직 최신화: export_html 호출 전에 weekenders-futsal 을 pull. 성공하면 True.
    실패해도 로컬 파일로 계속 진행한다. 충돌로 rebase 가 멈춰 있으면 되돌려서 다음 명령이 막히지 않게 한다."""
    import subprocess
    ok = False
    try:
        r = subprocess.run(["git", "pull", "--rebase", "--autostash", "origin", "HEAD"],
                           cwd=SQUAD_REPO, capture_output=True, text=True, timeout=60)
        ok = r.returncode == 0
        if not ok:
            print("squad pull 실패 (로컬 파일로 진행):", (r.stderr or r.stdout).strip()[:300])
    except (OSError, subprocess.TimeoutExpired) as e:
        print("squad pull 경고 (무시하고 진행):", repr(e))
    git_dir = SQUAD_REPO / ".git"
    if not ok and ((git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists()):
        try:
            subprocess.run(["git", "rebase", "--abort"], cwd=SQUAD_REPO, capture_output=True, text=True, timeout=60)
            print("squad pull: rebase 충돌 → 되돌림 (밀리지 않은 로컬 커밋은 그대로 남음)")
        except (OSError, subprocess.TimeoutExpired) as e:
            print("squad rebase 되돌리기 실패:", repr(e))
    return ok


SQUAD_LOCK = threading.Lock()  # 팀 구성은 한 번에 하나씩


def restore_squad_html() -> None:
    """생성된 index.html 의 변경을 레포에서 되돌린다 (푸시 대상이 아니므로 작업 흔적을 남기지 않는다)."""
    import subprocess
    try:
        subprocess.run(["git", "checkout", "--", "index.html"], cwd=SQUAD_REPO,
                       capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        print("index.html 복원 경고:", repr(e))


def publish_squad() -> bool:
    """만든 index.html 을 웹 서버 폴더로 복사한다 (GitHub push 없음). 성공하면 True."""
    import shutil
    try:
        SQUAD_PUBLISH_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SQUAD_PUBLISH_DIR / "index.html.tmp"
        shutil.copyfile(SQUAD_REPO / "index.html", tmp)
        tmp.replace(SQUAD_PUBLISH_DIR / "index.html")  # 복사 도중 페이지가 깨지지 않도록 교체
        # 봇 폴더(~/wekend-bot/index.html)에도 같은 파일을 복사한다
        home_tmp = HERE / "index.html.tmp"
        shutil.copyfile(SQUAD_REPO / "index.html", home_tmp)
        home_tmp.replace(HERE / "index.html")
        restore_squad_html()  # 레포의 index.html 은 만든 변경을 버리고 원래 상태로
        return True
    except OSError as e:
        print("squad 복사 실패:", repr(e))
        return False


def clear_seonchul_locked() -> bool:
    """grades.py 의 SEONCHUL_PLAYERS 를 비우고 GitHub 에 커밋·푸시한다. SQUAD_LOCK 을 잡은 상태에서 호출.
    순서: git pull → 목록 비우기 → 커밋 → push (거절되면 pull 후 한 번 더 push)."""
    import subprocess

    def run(*args):
        return subprocess.run(["git", *args], cwd=SQUAD_REPO, capture_output=True, text=True, timeout=60)

    path = SQUAD_REPO / "grades.py"
    if not path.exists():
        print("선출 초기화 건너뜀: grades.py 없음")
        return False
    if not pull_squad():  # 먼저 최신으로 받는다
        print("선출 초기화: pull 실패 (건너뜀)")
        return False
    src = path.read_text(encoding="utf-8")
    m = re.search(r"SEONCHUL_PLAYERS = \[(.*?)\]", src, re.S)
    if not m or not re.findall(r'^\s*"([^"]+)"', m.group(1), re.M):
        return False  # 이미 비어 있음
    path.write_text(src[:m.start()] + "SEONCHUL_PLAYERS = [\n]" + src[m.end():], encoding="utf-8")
    run("add", "grades.py")
    r = run("commit", "-m", "선출 목록 초기화 (마감)")
    if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
        print("선출 초기화 커밋 실패:", r.stderr)
        return False
    r = run("push", "origin", "HEAD")
    if r.returncode != 0:  # 그 사이 원격이 바뀌었으면 받고 한 번 더 시도
        pull_squad()
        r = run("push", "origin", "HEAD")
    if r.returncode != 0:
        print("선출 초기화 푸시 실패:", r.stderr)
        return False
    return True


def clear_members_locked() -> bool:
    """members.py 의 MEMBERS 를 비운다 (SQUAD_LOCK 을 잡은 상태에서 호출)."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("export_html", SQUAD_REPO / "export_html.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.update_members_file([])
        return True
    except Exception as e:
        print("명단 초기화 오류:", repr(e))
        return False


# ---- 백그라운드 작업 실패 알림 ----
# 명령으로 시작한 작업은 명령을 입력한 방, 자동 작업(자동 마감 등)은 그 투표가 있는 방으로 알린다.
_CMD_CTX = threading.local()


def _poll_room_of(poll: dict) -> str | None:
    return next((r for r, lst in load_polls().items() if any(p.get("id") == poll.get("id") for p in lst or [])), None)


def _notify_target(poll: dict | None = None, room: str | None = None) -> str | None:
    """실패를 알릴 방: 지금 처리 중인 명령의 방 → 지정한 방 → 투표가 있는 방."""
    return getattr(_CMD_CTX, "room", None) or room or (_poll_room_of(poll) if poll else None)


def notify_room_sync(room: str | None, text: str) -> None:
    """백그라운드 스레드에서 방에 짧은 안내를 보낸다 (실패 알림용). 보내지 못해도 예외를 내지 않는다."""
    token = os.environ.get("BOT_TOKEN")
    if not room or not token:
        print("실패 알림을 보낼 방이나 토큰이 없어요:", text)
        return
    try:
        import httpx
        body = {"botGroupKey": room, "skillResponse": {"version": "2.0", "template": {
            "outputs": [{"simpleText": {"text": text}}]}}}
        r = httpx.post("https://kapi.kakao.com/v1/bot/send_message", json=body,
                       headers={"Authorization": f"KakaoAK {token}"}, timeout=10)
        print("실패 알림 전송:", r.status_code, r.text)
    except Exception as e:
        print("실패 알림 전송 오류:", repr(e))


MIN_SELF_PLAYERS = 10  # 이 인원부터 블랙/화이트로 나누고 고정 조건을 쓴다 (모자라면 외부 매칭)
MIN_TEAM_PLAYERS = 6  # 팀을 짤 수 있는 최소 인원 (매칭 6명↑, 자체 10명↑)


class _ShortHanded(Exception):
    """참석 인원이 모자라 팀을 짜지 않을 때 (실패 아님, 안내만)."""


def _build_and_publish_locked(title: str, members: list[str], game_mode: str, seven: bool,
                              poll_id: str | None, extra: dict | None,
                              commit_msg: str | None = None) -> tuple[bool, bool, list[str]]:
    """팀을 짜서 push 하고 페이지에 올린다. (push 성공, 페이지 성공, 적용 못 한 지정 안내). SQUAD_LOCK 안에서 호출.
    페이지가 실제로 바뀐 뒤에만 어느 투표의 팀인지 기록한다."""
    warns = build_squad_html(members, game_mode, seven, extra)
    st = _load(SQUAD_STATE_FILE)
    swapped = bool(st.get("swapped")) and poll_id is not None and st.get("poll_id") == poll_id
    if swapped:  # 같은 투표의 팀을 다시 짜도 '색변경' 은 유지한다
        path = SQUAD_REPO / "index.html"
        new = None
        try:
            new = swap_team_colors(path.read_text(encoding="utf-8"))
        except Exception as e:  # 페이지 형식이 바뀌었어도 새 팀은 기본 색으로 올린다
            print("색변경 유지 실패:", repr(e))
            swapped = False
        if new:
            path.write_text(new, encoding="utf-8")
    pushed = push_squad(commit_msg or f"팀 구성 업데이트: {title}")  # GitHub 에 커밋·푸시
    ok = publish_squad()  # VM 웹 페이지 갱신
    if ok:
        _save(SQUAD_STATE_FILE, {"title": title, "poll_id": poll_id, "swapped": swapped,
                                 "at": now_kst().isoformat()})
    return pushed, ok, warns


def rest_warning_text(title: str, warns: list[str]) -> str:
    return (f"ℹ️ '{title}' 휴식 지정 중 적용하지 못한 게 있어요 (팀은 짰어요)\n"
            + "\n".join(f"• {w}" for w in warns) + "\n'휴식'으로 지정을 확인할 수 있어요.")


def _squad_job(title: str, members: list[str], game_mode: str, seven: bool = False, reset_members: bool = False,
               notify: str | None = None, poll_id: str | None = None, extra: dict | None = None) -> None:
    fail, warns = None, []
    with SQUAD_LOCK:
        try:
            pull_squad()
            if reset_members:  # 기본 마감: 최신 pull → 명단 초기화 → push → 참석자로 팀짜기
                clear_members_locked()
                push_squad(f"명단 초기화: {title}")
            if not members:
                print(f"팀짜기 {title}: 참석자가 없어 건너뜀")
                return
            if len(members) < MIN_TEAM_PLAYERS:  # 인원이 모자라면 팀을 짜지 않고 안내만
                print(f"팀짜기 {title}: 참석자 {len(members)}명이라 건너뜀")
                raise _ShortHanded()
            pushed, ok, warns = _build_and_publish_locked(title, members, game_mode, seven, poll_id, extra)
            print(f"팀짜기 {title}: {'완료' if ok else '실패'}" + ("" if pushed else " (GitHub push 실패)"))
            if not ok:
                fail = "스쿼드 페이지를 갱신하지 못했어요"
            elif not pushed:
                fail = "팀은 짰지만 GitHub 에 저장하지 못했어요"
        except Exception as e:
            if isinstance(e, _ShortHanded) or type(e).__name__ == "NotEnoughPlayersError":
                fail = "short"
            else:
                print(f"팀짜기 {title} 오류:", repr(e))
                fail = f"오류가 났어요 ({type(e).__name__})"
    if warns and fail != "short":
        notify_room_sync(notify, rest_warning_text(title, warns))
    if fail == "short":
        need = 10 if game_mode == "self" else MIN_TEAM_PLAYERS
        if len(members) < need:
            msg = (f"📭 '{title}' 참석자가 {len(members)}명이라 팀을 짜지 않았어요.\n"
                   f"{need}명 이상이 되면 '팀다시짜기'로 짜 주세요.")
        else:
            msg = (f"📭 '{title}' 참석자 {len(members)}명으로는 팀 인원이 맞지 않아 팀을 짜지 못했어요.\n"
                   "'팀짜기 매칭' 또는 '팀짜기 자체'로 다시 시도해 주세요.")
        notify_room_sync(notify, msg)
    elif fail:  # 잠금을 푼 뒤에 알린다
        notify_room_sync(notify, f"⚠️ '{title}' 팀 구성 실패: {fail}.\n잠시 후 '팀다시짜기'로 다시 시도해 주세요.")


def start_squad(poll: dict, game_mode: str = "auto", reset_members: bool = False) -> None:
    """팀 구성을 백그라운드에서 시작한다 (봇 응답이 멈추지 않도록). 실패하면 방에 알린다."""
    members = list(poll["attend"].values())
    seven = poll.get("place") == "조남"  # 조남 장소면 7:7
    threading.Thread(target=_squad_job, args=(poll["title"], members, game_mode, seven, reset_members,
                                              _notify_target(poll), poll.get("id"), poll_extra(poll)),
                     daemon=True).start()


def mark_squad_started(poll_id: str, now: datetime) -> dict | None:
    """이 투표의 팀 구성을 아직 안 했다면 표시하고 그 투표를 돌려준다 (중복 방지)."""
    polls = load_polls()
    for lst in polls.values():
        for p in lst:
            if p.get("id") == poll_id:
                if p.get("squad_at"):
                    return None
                p["squad_at"] = now.isoformat()
                _save(POLLS_FILE, polls)
                return p
    return None


def close_due_polls(now: datetime) -> list[tuple[str, dict]]:
    with _STATE_LOCK:
        return _close_due_polls_unlocked(now)


def _close_due_polls_unlocked(now: datetime) -> list[tuple[str, dict]]:
    """마감 시각이 막 지난(10분 이내) 투표를 마감 처리하고 팀을 짠다. 예전 투표는 건드리지 않는다."""
    polls = load_polls()
    started = []
    for room, lst in polls.items():
        for p in lst:
            if p.get("closed_at") or p.get("squad_at"):
                continue
            passed = now - datetime.fromisoformat(p["deadline"])
            if timedelta(0) <= passed < timedelta(minutes=10):
                p["closed_at"] = p["deadline"]
                p["squad_at"] = now.isoformat()
                p.setdefault("history", []).append(
                    {"at": now.isoformat(), "by": "자동", "cmd": "자동 마감", "changes": ["마감"]})
                started.append((room, p))
    if started:
        _save(POLLS_FILE, polls)
        for _, p in started:
            start_squad(p, reset_members=True)  # 기본 마감: 명단 초기화 → 참석자 추가 → 팀짜기
    return started


def fix_open_deadlines(now: datetime) -> int:
    """생성일 기록이 없던 진행중 투표(업데이트 전에 만든 투표)는 지금을 생성일로 보고 마감을 다시 계산한다."""
    polls = load_polls()
    fixed = 0
    for lst in polls.values():
        for p in lst:
            if p.get("created") or p.get("closed_at") or is_closed(p, now):
                continue
            p["created"] = now.isoformat()
            p["deadline"] = calc_deadline(now).isoformat()
            fixed += 1
    if fixed:
        _save(POLLS_FILE, polls)
    return fixed


def _html_const(src: str, name: str):
    """스쿼드 페이지에 들어 있는 'const 이름 = JSON;' 값을 읽는다 (없으면 None)."""
    m = re.search(r"const " + name + r" = (.*?);\n", src)
    return json.loads(m.group(1)) if m else None


def _replace_html_const(src: str, name: str, value) -> str:
    text = json.dumps(value, ensure_ascii=False).replace("</", "<\\/")  # <script> 안에서 안전하게
    return re.sub(r"const " + name + r" = .*?;\n", lambda _: f"const {name} = {text};\n", src, count=1)


def _swap_svg_color(svg: str) -> str:
    """경기장 그림에서 선수 원과 글자의 색만 검정 ↔ 흰색으로 바꾼다 (잔디·라인은 그대로)."""
    if not svg:
        return svg
    circle = {'fill="#1e1e1e" stroke="#555"': 'fill="#f5f5f5" stroke="#bbb"',
              'fill="#f5f5f5" stroke="#bbb"': 'fill="#1e1e1e" stroke="#555"'}
    letter = {"#ffffff": "#111111", "#111111": "#ffffff"}
    svg, n1 = re.subn(r'(<circle r="30" )(fill="#\w+" stroke="#\w+")',
                      lambda m: m.group(1) + circle.get(m.group(2), m.group(2)), svg)
    svg, n2 = re.subn(r'(text-anchor="middle" fill=")(#\w+)"',
                      lambda m: m.group(1) + letter.get(m.group(2), m.group(2)) + '"', svg)
    if not n1 or not n2:
        raise ValueError("스쿼드 페이지의 그림 형식이 달라요")
    return svg


def swap_team_colors(src: str) -> str | None:
    """스쿼드 페이지에서 블랙팀과 화이트팀을 맞바꾼다 (선수 구성·경기 순서·벤치는 그대로).
    외부 매칭처럼 두 팀이 없으면 None, 페이지 형식이 다르면 ValueError."""
    data, small = _html_const(src, "DATA"), _html_const(src, "SMALL")
    if not data and not small:
        return None

    def flip(d: dict, a: str, b: str) -> None:
        if (a in d) != (b in d):
            raise ValueError(f"스쿼드 페이지 형식이 달라요 ({a}/{b})")
        if a in d:
            d[a], d[b] = d[b], d[a]

    label = {"블랙": "화이트", "화이트": "블랙"}
    if small:
        flip(small, "team_a", "team_b")
        flip(small, "score_a", "score_b")
        return _replace_html_const(src, "SMALL", small)
    for sec in data:  # 메인팀·스페어팀 모두
        flip(sec, "team_a", "team_b")
        for g in sec["games"]:
            flip(g, "bench_a", "bench_b")
            flip(g, "bench_a_list", "bench_b_list")
            g["player_team"] = {k: label.get(v, v) for k, v in g.get("player_team", {}).items()}
            for c in g["cases"]:
                c["black"], c["white"] = _swap_svg_color(c["white"]), _swap_svg_color(c["black"])
    return _replace_html_const(src, "DATA", data)


def _page_players(src: str) -> list[str]:
    data, small, ext = (_html_const(src, k) for k in ("DATA", "SMALL", "EXT"))
    if data or small:
        t = data[0] if data else small
        return t["team_a"] + t["team_b"]
    return list((ext or {}).get("players") or [])


def _same_players(players: list[str], poll: dict) -> bool:
    """페이지의 선수와 투표 참석자가 같은지 (페이지는 '민규'를 '김민규'로 보정해서 보여 준다)."""
    att = list(poll["attend"].values())
    return len(att) == len(players) and all(any(p == a or p.endswith(a) for a in att) for p in players)


def _built_poll(state: dict, players: list[str]) -> dict | None:
    """지금 올라간 팀이 어느 투표 것인지 찾는다: 기록한 id → 기록한 제목(예전 기록) → 선수가 같은 투표."""
    polls = [p for lst in load_polls().values() for p in lst or []]
    if state.get("poll_id"):
        hits = [p for p in polls if p.get("id") == state["poll_id"]]
    elif state.get("title"):
        hits = [p for p in polls if p["title"] == state["title"]]
    else:
        hits = [p for p in polls if _same_players(players, p)]
    return max(hits, key=lambda p: p.get("created") or "", default=None)


def read_squad_teams() -> str:
    """지금 스쿼드 페이지에 올라가 있는 팀과 팀 점수를 카톡용 글자로 정리한다.
    저장소의 index.html 은 페이지에 올린 뒤 예전 내용으로 되돌려지므로, 실제로 올라간 파일을 읽는다."""
    path = SQUAD_PUBLISH_DIR / "index.html"
    if not path.exists():
        return "아직 짜인 팀이 없어요. 투표가 마감되면 팀을 짜요."
    src = path.read_text(encoding="utf-8")
    data, small, ext = (_html_const(src, k) for k in ("DATA", "SMALL", "EXT"))
    if not (data or small or ext):
        return "아직 짜인 팀이 없어요. 투표가 마감되면 팀을 짜요."
    players = _page_players(src)
    state = _load(SQUAD_STATE_FILE)
    built = _built_poll(state, players)
    title = built["title"] if built else state.get("title")
    try:
        base = _load_squad_module("grades.py").player_score
        override = {}  # 이번 투표 점수 (명령에 쓴 이름 → 페이지 이름)
        for n, v in ((built or {}).get("merc_score") or {}).items():
            hits = [p for p in players if p == n] or [p for p in players if p.endswith(n)]
            if len(hits) == 1:
                override[hits[0]] = v
        score = lambda n: override.get(n, base(n))
    except Exception as e:  # 점수를 못 읽어도 팀은 보여 준다
        print("팀 점수 읽기 실패:", repr(e))
        score = None

    def line(label: str, team: list[str]) -> str:
        pts = ""
        if score and team:
            total = sum(score(n) for n in team)
            pts = f" · 총 {total}점 (평균 {total / len(team):.1f})"
        return f"{label} {len(team)}명{pts}\n{', '.join(team)}"

    out = [f"⚽ {title} 팀" if title else "⚽ 지금 올라간 팀"]
    if data or small:
        t = data[0] if data else small
        a, b = t["team_a"], t["team_b"]
        if small:
            out[0] += " (소수 자체전)"
        out += [line("⚫ 블랙", a), line("⚪ 화이트", b)]
        if score and a and b:
            ta, tb = sum(map(score, a)), sum(map(score, b))
            if len(a) == len(b):
                out.append(f"⚖️ 총점 차이 {abs(ta - tb)}점")
            else:  # 인원이 다르면 총점이 아니라 평균으로 비교한다
                out.append(f"⚖️ 평균 차이 {abs(ta / len(a) - tb / len(b)):.1f}점 (인원이 달라서 평균으로 비교)")
    else:
        out += ["외부 매칭이라 한 팀이에요.", line("👥 참석", players)]

    cur = latest_poll_any_room()  # 올라간 팀이 최신 투표와 다르면 알려 준다
    if cur and (built is None or built.get("id") != cur.get("id")):
        if not is_closed(cur):
            out.append(f"ℹ️ '{cur['title']}' 투표는 진행중이라 마감 후에 팀을 짜요.")
        else:
            out.append(f"⚠️ 최신 투표 '{cur['title']}'(참석 {len(cur['attend'])}명)의 팀은 아직 없어요. 위는 이전에 짠 팀이에요.")
    elif cur and not _same_players(players, cur):
        out.append(f"⚠️ 팀을 짠 뒤 참석자가 바뀌었어요. (지금 {len(cur['attend'])}명) 팀을 다시 짜는 중이면 잠시 후 다시 확인해 주세요.")
    updated = datetime.fromtimestamp(path.stat().st_mtime, KST)
    out.append(f"\n🕒 {updated:%m/%d %H:%M} 기준 · 자세히: {SQUAD_URL}")
    return "\n".join(out)


def swap_uniforms() -> tuple[str, dict | None]:
    """올라간 페이지의 블랙팀 ↔ 화이트팀 색을 바꾼다. (안내 문구, 바뀐 투표)를 돌려준다."""
    if not SQUAD_LOCK.acquire(timeout=2):  # 팀을 짜는 중이면 봇 전체가 멈추지 않게 바로 안내한다
        return "⏳ 지금 팀을 짜는 중이에요. 잠시 후 다시 입력해 주세요.", None
    try:
        path = SQUAD_PUBLISH_DIR / "index.html"
        if not path.exists():
            return "아직 짜인 팀이 없어요.", None
        src = path.read_text(encoding="utf-8")
        new = swap_team_colors(src)
        if new is None:
            return "지금은 블랙팀·화이트팀이 없어요. (외부 매칭이거나 아직 팀이 없어요)", None
        state = _load(SQUAD_STATE_FILE)
        built = _built_poll(state, _page_players(src))
        tmp = path.with_name("index.html.tmp")
        tmp.write_text(new, encoding="utf-8")
        tmp.replace(path)
        try:  # 봇 폴더의 복사본도 맞춘다 (실패해도 웹페이지는 이미 바뀌었으므로 계속한다)
            home_tmp = HERE / "index.html.tmp"
            home_tmp.write_text(new, encoding="utf-8")
            home_tmp.replace(HERE / "index.html")
        except OSError as e:
            print("색변경: 봇 폴더 복사 실패:", repr(e))
        if built:
            state.update(title=built["title"], poll_id=built.get("id"))
        state["swapped"] = not state.get("swapped")
        _save(SQUAD_STATE_FILE, state)
    finally:
        SQUAD_LOCK.release()
    return "🔄 블랙팀 ↔ 화이트팀 색을 바꿨어요.\n\n" + read_squad_teams(), built


def read_fixed_pairs() -> tuple[list[tuple], list[tuple]]:
    """members.py 의 (같은팀 고정, 다른팀 고정) 목록을 읽는다 (조회용, 파일만 읽음)."""
    import ast, re
    src = (SQUAD_REPO / "members.py").read_text(encoding="utf-8")
    out = []
    for key in ("FIXED_SAME_TEAM", "FIXED_DIFF_TEAM"):
        m = re.search(key + r"\s*=\s*(\[.*?\])", src, flags=re.S)
        out.append([tuple(x) for x in ast.literal_eval(m.group(1))] if m else [])
    return out[0], out[1]


def fixed_text(same: list[tuple], diff: list[tuple]) -> str:
    def fmt(lst):
        return ", ".join(" · ".join(g) for g in lst) if lst else "없음"
    return f"📌 팀 고정\n같은 팀: {fmt(same)}\n다른 팀: {fmt(diff)}"


def change_fixed(same: list[tuple], diff: list[tuple], kind: str, names: list[str]) -> tuple[list, list]:
    """고정 목록에 변경을 적용한 새 (같은팀, 다른팀) 목록을 돌려준다.
    same=묶음 추가(안에 들어가는 기존 묶음·다른팀 쌍은 정리), diff=쌍 추가,
    none=이 이름들이 모두 들어 있는 고정 삭제, all=전체 삭제."""
    s = set(names)
    if kind == "all":
        return [], []
    if kind == "none":
        return [g for g in same if not s <= set(g)], [g for g in diff if not s <= set(g)]
    if kind == "same":
        return ([g for g in same if not set(g) <= s] + [tuple(names)],
                [g for g in diff if not set(g) <= s])
    return [g for g in same if set(g) != s], [g for g in diff if set(g) != s] + [tuple(names)]


def fixed_conflict(same: list[tuple], diff: list[tuple], members: list[str]) -> str | None:
    """이번 참석자 기준으로 고정 조건이 서로 맞지 않으면 이유를 돌려준다 (문제없으면 None)."""
    present = set(members)
    group = {n: {n} for n in present}
    for g in same:  # 같은팀 A·B, B·C 는 A·B·C 한 묶음이 된다
        here = [n for n in g if n in present]
        merged = set().union(*(group[n] for n in here)) if here else set()
        for n in merged:
            group[n] = merged
    for a, b in diff:
        if a in present and b in present and b in group[a]:
            return f"{a} · {b} 은(는) 같은 팀으로 묶여 있어서 다른 팀이 될 수 없어요"
    if len(members) < MIN_SELF_PLAYERS:  # 팀을 나누지 않으므로 팀당 인원은 따지지 않는다
        return None
    limit = (len(present) + 1) // 2
    big = max(group.values(), key=len, default=set())
    if len(big) > limit:
        names = ", ".join(n for n in members if n in big)
        return f"한 팀은 최대 {limit}명인데 {len(big)}명이 묶여요 ({names})"
    return None


def update_fixed_locked(kind: str, names: list[str]) -> bool:
    """members.py 의 FIXED_SAME_TEAM / FIXED_DIFF_TEAM 에 변경을 저장한다. SQUAD_LOCK 을 잡은 상태에서 호출."""
    path = SQUAD_REPO / "members.py"
    same, diff = change_fixed(*read_fixed_pairs(), kind, names)

    def fmt(lst):
        return "[" + ", ".join("(" + ", ".join(f'"{x}"' for x in g) + ")" for g in lst) + "]"

    src = path.read_text(encoding="utf-8")
    src, n1 = re.subn(r"FIXED_SAME_TEAM\s*=\s*\[.*?\]", "FIXED_SAME_TEAM = " + fmt(same), src, count=1, flags=re.S)
    src, n2 = re.subn(r"FIXED_DIFF_TEAM\s*=\s*\[.*?\]", "FIXED_DIFF_TEAM = " + fmt(diff), src, count=1, flags=re.S)
    if n1 == 0 or n2 == 0:
        print("고정 조건 저장 실패: members.py 에서 FIXED_* 항목을 찾지 못함")
        return False
    path.write_text(src, encoding="utf-8")
    return True


FIXED_WORDS = {"same": "같은팀", "diff": "다른팀", "none": "팀삭제", "all": "팀삭제 전체"}


def _fixed_job(poll: dict, kind: str, names: list[str], actor: str, notify: str | None = None) -> None:
    """백그라운드: git pull → 고정 조건 변경 → 팀짜기 → push → 스쿼드 페이지 갱신. 안 되면 방에 알린다.
    고정을 거는 명령은 팀이 짜질 때만 저장하고, 이력은 실제로 바뀐 뒤에만 남긴다."""
    title, members = poll["title"], list(poll["attend"].values())
    seven = poll.get("place") == "조남"
    who = " · ".join(names)
    what = f"{FIXED_WORDS[kind]} {who}".strip()
    msg = f"고정 조건 변경: {FIXED_WORDS[kind]} {' '.join(names)}".strip()
    path = SQUAD_REPO / "members.py"
    adding = kind in ("same", "diff")
    note, saved, warns = None, False, []
    with SQUAD_LOCK:
        before = head = None
        try:
            pull_squad()
            old = read_fixed_pairs()
            new = change_fixed(*old, kind, names)
            bad = fixed_conflict(*new, members) if adding else None
            before, head = path.read_text(encoding="utf-8"), _squad_head()
            if bad:
                note = f"⚠️ {what} 저장 안 함: {bad}."
            elif kind == "none" and new == old:  # 지울 게 없으면 팀도 다시 짜지 않는다
                note = f"ℹ️ {who} 이(가) 모두 들어 있는 고정이 없어서 지우지 않았어요.\n\n{fixed_text(*old)}"
            elif not update_fixed_locked(kind, names):
                note = f"⚠️ {what} 저장 실패 (members.py 형식을 확인해 주세요)."
            else:
                if not adding:  # 지우는 명령은 팀짜기와 상관없이 먼저 저장한다
                    saved = True
                    push_squad(msg)
                pushed, ok, warns = _build_and_publish_locked(title, members, "auto", seven, poll.get("id"),
                                                              poll_extra(poll), msg if adding else None)
                saved = True
                print(f"고정 팀짜기 {title}: {'완료' if ok else '실패'}" + ("" if pushed else " (GitHub push 실패)"))
                if not ok:
                    note = f"⚠️ {what} 은(는) 저장했지만 스쿼드 페이지를 갱신하지 못했어요. '팀다시짜기'로 다시 시도해 주세요."
                elif not pushed:
                    note = f"⚠️ {what} 은(는) 팀에 적용했지만 GitHub 에 저장하지 못했어요. '팀다시짜기'로 다시 시도해 주세요."
        except Exception as e:
            print(f"고정 팀짜기 {title} 오류:", repr(e))
            err = type(e).__name__
            if not adding:
                note = f"⚠️ {what} 처리 중 오류가 났어요 ({err}). '같은팀'으로 남은 고정을 확인해 주세요."
            elif head and _squad_head() not in (None, head):  # 이미 커밋했으면 되돌리지 않는다
                saved = True
                note = f"⚠️ {what} 은(는) 저장했지만 마무리하지 못했어요 ({err}). '팀다시짜기'로 다시 시도해 주세요."
            else:
                if before is not None:
                    path.write_text(before, encoding="utf-8")
                why = ("조건을 모두 만족하는 팀을 찾지 못했어요. 묶는 인원을 줄여 보세요"
                       if isinstance(e, ValueError) and "고정 조건" in str(e) else f"오류가 났어요 ({err})")
                note = f"⚠️ {what} 저장 안 함: {why}."
    # 여기부터는 SQUAD_LOCK 을 푼 상태 (_STATE_LOCK 을 잡은 명령이 SQUAD_LOCK 을 기다릴 수 있다)
    if saved:
        change = {"same": f"같은 팀 고정: {who}", "diff": f"다른 팀 고정: {who}",
                  "none": f"고정 해제: {who}", "all": "고정 전체 해제"}[kind]
        try:
            with _STATE_LOCK:
                add_history(poll, actor, FIXED_WORDS[kind].split()[0], change)
        except Exception as e:
            print("고정 이력 기록 오류:", repr(e))
    if note:
        notify_room_sync(notify, note)
    if warns:
        notify_room_sync(notify, rest_warning_text(title, warns))


def _clear_fixed_job(title: str, notify: str | None = None) -> None:
    """백그라운드: git pull → 같은팀/다른팀 고정 전체 삭제 → push (팀은 다시 짜지 않는다). 이미 비었으면 커밋 없음."""
    fail = None
    with SQUAD_LOCK:
        try:
            pull_squad()
            if not update_fixed_locked("all", []):
                fail = "members.py 형식을 확인해 주세요"
            elif not push_squad(f"새 투표로 고정 조건 초기화: {title}"):
                fail = "GitHub 에 저장하지 못했어요"
        except Exception as e:
            print(f"고정 조건 초기화 {title} 오류:", repr(e))
            fail = f"오류가 났어요 ({type(e).__name__})"
    if fail:
        notify_room_sync(notify, f"⚠️ 새 투표의 같은팀/다른팀 고정 초기화 실패: {fail}.\n'팀삭제'로 직접 지워 주세요.")


def start_clear_fixed_pairs(title: str, room: str | None = None) -> None:
    threading.Thread(target=_clear_fixed_job, args=(title, _notify_target(room=room)), daemon=True).start()


def start_fixed_pair(kind: str, names: list[str], poll: dict, actor: str) -> None:
    """같은팀/다른팀 고정을 바꾸고 팀을 백그라운드에서 다시 짠다. 안 되면 방에 알린다."""
    threading.Thread(target=_fixed_job, args=(poll, kind, names, actor, _notify_target(poll)), daemon=True).start()


def make_team(room: str, no: int | None = None, game_mode: str = "auto") -> str:
    """수동 팀짜기: 최근(또는 지정) 투표 참석자로 팀을 짠다. 결과는 잠시 뒤 링크에 반영된다."""
    if no is None:  # 방과 상관없이 가장 최근 투표 (스쿼드 명령과 같은 기준)
        poll = latest_poll_any_room()
        if poll is None:
            raise PollError(NO_POLL, 404)
    else:
        poll = get_poll_no(room, no)
    members = list(poll["attend"].values())
    if not members:
        raise PollError("참석자가 없어요. 참석 투표부터 받아주세요.")
    min_n = {"self": 10, "match": 6, "auto": 6}.get(game_mode, 6)
    if len(members) < min_n:
        if game_mode == "self":
            raise PollError(f"자체전은 10명 이상이어야 해요. (현재 {len(members)}명)\n9명 이하면 '팀짜기 매칭'으로 짜 주세요.")
        raise PollError(f"팀을 짜려면 최소 {min_n}명이 필요해요. (현재 {len(members)}명)")
    start_squad(poll, game_mode)
    return (f"⚽ 팀 구성을 시작했어요. ({poll['title']}, {len(members)}명)\n"
            f"👉 {SQUAD_URL}\n(바로 반영됩니다)")


# ============================ 카톡 명령 처리 ============================
def _poll_summary_base(p: dict) -> str:
    att, absn = list(p["attend"].values()), list(p["absent"].values())
    return "\n".join([
        f"🗳 {p['title']}" + (f"\n📝 {p['desc']}" if p.get("desc") else "")
        + (f"\n📍 장소: {p['place']}" if p.get("place") else ""),
        f"마감: {fmt_deadline(p['closed_at'] if p.get('closed_at') else p['deadline'])}"
        + (" (마감됨)" if p.get("closed_at") else ""),
        f"\n참석 {len(att)}명: {', '.join(att) if att else '-'}",
        f"\n불참 {len(absn)}명: {', '.join(absn) if absn else '-'}",
    ])


COMMANDS = {"도움말", "이름", "투표", "참석", "불참", "멤버", "스쿼드", "명단", "포지션", "등급", "신규", "장소", "날짜", "투표종료", "투표완료", "투표조회", "투표삭제", "용병", "팀짜기", "팀다시짜기", "시간", "연결", "선출", "같은팀", "다른팀", "팀삭제", "교체", "방키", "미응답", "휴면", "취준", "학생", "이력", "정기", "명단삭제", "등급시트", "회비", "지각", "노쇼", "이자", "지출", "회비시트", "지각시트", "노쇼시트", "이자시트", "지출시트", "지각삭제", "노쇼삭제", "이자삭제", "지출삭제", "결산시트", "마감", "멘션확인", "팀조회", "색변경", "휴식", "휴식삭제", "점수", "경기장", "경기장삭제"}
ALIASES = {"투표완료": "투표종료"}  # 마감 전에 투표를 끝내는 말 두 가지 모두 같은 명령


def parse_command(text: str) -> tuple[str, list[str]] | None:
    """메시지에서 (명령, 인자들) 을 꺼낸다. 명령이 아니면 None.
    - 맨 앞 단어가 명령이면 인식 ('!' 는 있어도 없어도 됨): "참석", "!투표 261017 달월"
    - 단체방 멘션이 앞에 붙은 경우도 인식: "@위켄봇 도움말", "@위켄 봇 !멤버"
    - 문장 중간의 단어는 무시: "나 내일 참석" → 명령 아님
    """
    words = (text or "").split()
    if not words:
        return None
    start = 0
    if words[0].startswith("@"):  # 멘션: 봇 이름에 띄어쓰기가 있어도 3단어까지 건너뜀
        start = next((i for i in range(1, min(len(words), 4)) if words[i].lstrip("!/") in COMMANDS), None)
        if start is None:
            return None
    cmd, args = words[start].lstrip("!/"), words[start + 1:]  # "/참석" 도 읽지만 처리 단계에서 무시한다
    if cmd not in COMMANDS:
        return None
    if cmd == "투표" and args[:1] in (["종료"], ["완료"], ["조회"]):  # "투표 종료/완료/조회" 도 허용
        cmd, args = "투표" + args[0], args[1:]
        if cmd == "투표완료":
            cmd = "투표종료"
    cmd = ALIASES.get(cmd, cmd)
    return cmd, args


def _slash_command(text: str) -> bool:
    """명령 단어를 '/'로 시작해 보냈는지 ("/참석", "@위켄봇 /참석")."""
    words = (text or "").split()
    if words and words[0].startswith("@"):
        words = words[1:4]
    return any(w.startswith("/") and w.lstrip("!/") in COMMANDS for w in words[:3])


BOT_MENTION = "@위켄"  # 단체방에서 봇을 부르는 이름 (@위켄봇, @위켄 봇 모두)
UNKNOWN_HINT = "❓ 알 수 없는 명령이에요.\n사용법은 @위켄봇 도움말 을 입력해주세요."


def _remember_room_member(room: str, user_key: str) -> None:
    """이 방에서 메시지를 보낸 등록자의 키를 기록한다 (멘션에 쓰려면 이 방의 키여야 한다)."""
    if not room or not user_key:
        return
    name = _load(USERS_FILE).get(user_key)
    if not name:
        return
    data = _load(ROOM_MEMBERS_FILE)
    members = data.setdefault(room, {})
    if members.get(user_key) != name:
        members[user_key] = name
        _save(ROOM_MEMBERS_FILE, data)


def room_key_names(room: str) -> dict:
    """이 방에서 유효한 {이름: botUserKey}. 투표 기록 + 이 방에서 보낸 메시지 기준."""
    out = {}
    for lst in (load_polls().get(room) or []):
        for k, n in list(lst.get("attend", {}).items()) + list(lst.get("absent", {}).items()):
            if n and k and not str(k).startswith("manual:"):
                out.setdefault(n, k)
    for k, n in (_load(ROOM_MEMBERS_FILE).get(room) or {}).items():
        out.setdefault(n, k)
    return out


# 투표 상태를 바꾸거나 보는 명령은 방과 상관없이 '진행중인 투표'를 기준으로 한다
POLL_SCOPED = {"마감", "참석", "불참", "투표종료", "투표삭제", "투표조회", "이력", "멤버", "장소", "날짜", "교체", "용병",
               "팀짜기", "팀다시짜기", "시간", "같은팀", "다른팀", "팀삭제", "미응답", "휴식", "휴식삭제", "점수"}


# 마감 뒤에도 다음 투표가 생기기 전까지는 가장 최근 투표를 대상으로 하는 명령
LATEST_SCOPED = {"참석", "불참", "멤버", "이력", "용병", "마감", "휴식", "휴식삭제", "점수"}


def latest_poll_room() -> str | None:
    """가장 최근에 만든 투표가 있는 방의 키 (마감 여부 상관없음). 없으면 None."""
    latest = latest_poll_any_room()
    if latest is None:
        return None
    return next((r for r, lst in load_polls().items() if any(p.get("id") == latest.get("id") for p in lst or [])), None)


def open_poll_room(now: datetime | None = None) -> str | None:
    """진행중인 투표가 있는 방의 키 (여러 개면 가장 최근에 만든 것). 없으면 None."""
    best = None
    for r, lst in load_polls().items():
        for p in lst or []:
            if not is_closed(p, now):
                created = p.get("created") or ""
                if best is None or created > best[0]:
                    best = (created, r)
    return best[1] if best else None


def _poll_room(cmd: str, args: list[str], room: str, now: datetime | None) -> str:
    """이 명령이 다룰 투표가 있는 방. 투표 생성(인자 있는 '투표')은 입력한 방에 만든다."""
    if cmd == "투표":
        if args:  # 투표 날짜 장소 → 생성
            return room
        return open_poll_room(now) or room
    if cmd in LATEST_SCOPED:  # 진행중 투표가 없으면 가장 최근(마감된) 투표의 방 (다음 투표가 생기기 전까지)
        return open_poll_room(now) or latest_poll_room() or room
    if cmd in POLL_SCOPED:
        return open_poll_room(now) or room
    return room


def handle(text: str, user_key: str, room: str, now: datetime | None = None) -> tuple[str, list] | None:
    """카톡 명령 진입점. 상태 파일 잠금을 잡고 처리한다."""
    with _STATE_LOCK:
        _CMD_CTX.room = room  # 이 명령이 시작한 백그라운드 작업이 실패하면 이 방에 알린다
        try:
            return _handle_unlocked(text, user_key, room, now)
        finally:
            _CMD_CTX.room = None


def _handle_unlocked(text: str, user_key: str, room: str, now: datetime | None = None) -> tuple[str, list] | None:
    """카톡 명령어를 처리하고 (답장 텍스트, 버튼 목록) 을 돌려준다. 명령어가 아니면 None."""
    _remember_room_member(room, user_key)
    parsed = parse_command(text)
    if parsed and _slash_command(text):  # "/참석" 같은 슬래시 명령은 모든 방에서 무시
        return None
    if not parsed:
        # 봇을 불렀는데 명령을 모르면 도움말 안내 (일반 대화에는 답하지 않는다)
        if (text or "").startswith(BOT_MENTION) and len((text or "").split()) >= 2:
            if room in LIMITED_ROOMS:
                return "이 방에서는 참석·불참·이름 명령만 쓸 수 있어요.", []
            return UNKNOWN_HINT, []
        return None
    cmd, args = parsed
    scope = _poll_room(cmd, args, room, now)  # 진행중 투표가 있는 방 (없으면 이 방)
    before = copy.deepcopy(load_polls())
    try:
        result = _dispatch(cmd, args, user_key, scope, now, origin=room)
    except PollError as e:
        result = (e.message, [])
    try:
        record_history(before, _actor_name(user_key), cmd, now or now_kst())
    except Exception as e:  # 이력 기록 실패가 명령 응답을 막지 않도록
        print("이력 기록 오류:", repr(e))
    _remember_room_member(room, user_key)  # 연결 등으로 이름이 방금 생긴 경우에도 이 방의 키를 기록한다
    return result


def _parse_no(s: str) -> int:
    s = s.rstrip("번")
    if not s.isdigit():
        raise PollError("번호는 숫자로 입력해주세요. 예) 투표삭제 1")
    return int(s)


DUES_EXEMPT = ("취준", "학생")  # 회비대상여부(C열)에 그대로 적는 회비 제외 사유 (휴면도 같은 방식)


def dues_status_text(names: list[str], status: str, on: bool) -> str:
    """결산 시트 회비대상여부를 바꾸고 결과 문구를 돌려준다.
    등록: status 로 바꾼다. 해제: 지금 값이 status 일 때만 'O'(회비 대상)로 되돌린다. 실패해도 명령은 계속한다."""
    import sheet_sync as ss
    try:
        if on:
            changed, missing, kept = ss.ledger_set_dues_status(names, status)
        else:
            changed, missing, kept = ss.ledger_set_dues_status(names, "O", only_if=status)
    except Exception as e:
        return f"⚠️ 결산 시트 회비대상여부 반영 실패: {e}"
    lines = []
    if changed:
        lines.append(f"💰 회비대상여부 → {status if on else 'O'}: {', '.join(changed)}")
    if kept:
        why = f"이미 {status}" if on else f"{status} 아님"
        lines.append(f"회비대상여부 그대로 ({why}): {', '.join(kept)}")
    if missing:
        lines.append(f"결산 명단에 없어요: {', '.join(missing)}")
    return "\n".join(lines)


ALLOWED_NAMES = {"김민규", "이성학", "김기항"}  # 관리자 키를 처음 만들 때만 쓰는 이름 (권한은 키로 확인)
OPEN_COMMANDS = {"이름", "참석", "불참"}  # 이름 등록과 참석/불참은 누구나 쓸 수 있다 (연결은 막음)
# 이 방들에서는 관리자를 포함해 누구나 아래 명령만 쓸 수 있다 (방키 명령으로 확인한 방의 키)
LIMITED_ROOMS = {"bg2_aT-gVOURKGGR8EANLPFAp3utsa0xQOu1Mw"}
LIMITED_ROOM_COMMANDS = {"이름", "참석", "불참"}
ADMIN_FILE = HERE / "admins.json"  # 관리자 botUserKey 목록 (깃에 올리지 않음)


def admin_keys() -> set:
    """관리자 키 목록 + .env 의 ADMIN_KEYS(쉼표 구분).
    admins.json 이 없으면 지금 users.json 에서 ALLOWED_NAMES 이름으로 등록된 키로 한 번만 만든다.
    이후에는 이름을 바꾸거나 같은 이름을 등록해도 권한이 따라가지 않는다."""
    data = _load(ADMIN_FILE)
    if "keys" not in data:
        users = _load(USERS_FILE)
        data = {"keys": sorted(k for k, n in users.items() if n in ALLOWED_NAMES)}
        _save(ADMIN_FILE, data)
        print(f"관리자 키 {len(data['keys'])}개로 admins.json 생성")
    keys = set(data["keys"])
    keys |= {k.strip() for k in os.environ.get("ADMIN_KEYS", "").split(",") if k.strip()}
    return keys


def is_admin(user_key: str) -> bool:
    """이 키(또는 같은 사람으로 묶인 키)가 관리자 키인지."""
    return bool(set(group_keys(user_key)) & admin_keys())


def _dispatch(cmd: str, args: list[str], user_key: str, room: str, now: datetime | None,
              origin: str | None = None) -> tuple[str, list]:
    if cmd in ("장소", "날짜") or (cmd == "멤버" and args):  # 수정 없이: 장소 달월 / 날짜 261031 / 멤버 김기항 김민규
        args, cmd = [cmd] + args, "수정"
    if cmd == "교체":  # 교체 김기항 김민규 → 김기항 불참, 김민규 참석 (멤버 수정과 같은 동작)
        args, cmd = ["멤버"] + args, "수정"
    if (origin or room) in LIMITED_ROOMS and cmd not in LIMITED_ROOM_COMMANDS:
        return "이 방에서는 참석·불참·이름 명령만 쓸 수 있어요.", []
    if cmd not in OPEN_COMMANDS:  # 이름·참석·불참 외에는 지정된 멤버만 쓸 수 있다 (도움말 포함)
        my_name = _load(USERS_FILE).get(user_key)
        if not my_name:
            return "먼저 '@위켄봇 이름 [닉네임]'으로 이름을 등록해 주세요.", []
        if not is_admin(user_key):
            return "이 명령은 지정된 멤버만 쓸 수 있어요.", []
    if cmd in LEDGER_COMMANDS:
        _remember_ledger_room(origin or room)

    if cmd == "도움말":
        return HELP_TEXT, []

    if cmd == "휴면":  # 휴면 김기항 김민규 → 미응답 명단에서 뺀다 / 휴면 김기항 해제 → 되돌림 / 휴면 → 목록(시작 년월)
        names = set(dormant_names())
        since = dormant_since()
        if not args:
            if not names:
                return "휴면 인원이 없어요.", []
            order = sorted(names, key=lambda n: (since.get(n) or "~", n))  # 시작 년월순
            lines = [f"{n} '{since[n]}" if since.get(n) else n for n in order]
            return "휴면 인원 :\n" + "\n".join(lines), []
        if args[0] == "해제" or args[-1] == "해제":  # 휴면 해제 김기항 / 휴면 김기항 해제 둘 다 가능
            targets = [a for a in (args[1:] if args[0] == "해제" else args[:-1]) if a and a != "해제"]
            if not targets:
                return "사용법: 휴면 해제 김기항  (또는 휴면 김기항 해제)", []
            names -= set(targets)
            _save(DORMANT_FILE, {"names": sorted(names),
                                 "since": {k: v for k, v in since.items() if k in names}})
            return f"휴면 해제: {', '.join(targets)}\n" + dues_status_text(targets, "휴면", False), []
        stamp = (now or now_kst()).strftime("%y.%m")  # 이미 기록된 시작 년월은 바꾸지 않는다
        for a in args:
            since.setdefault(a, stamp)
        names |= set(args)
        _save(DORMANT_FILE, {"names": sorted(names),
                             "since": {k: v for k, v in since.items() if k in names}})
        return f"휴면 등록: {', '.join(args)} (미응답 명단에서 빠져요)\n" + dues_status_text(args, "휴면", True), []

    if cmd in DUES_EXEMPT:  # 취준 김기항 → 회비대상여부 '취준' / 취준 김기항 해제 → 'O' / 취준 → 목록 (학생도 같음)
        if not args:
            try:
                import sheet_sync as ss
                names = ss.ledger_names_with_status(cmd)
            except Exception as e:
                return f"결산 시트 읽기 실패: {e}", []
            return (f"{cmd} 인원 :\n" + "\n".join(names)) if names else f"{cmd} 인원이 없어요.", []
        on = not (args[0] == "해제" or args[-1] == "해제")
        targets = [a for a in args if a != "해제"]
        if not targets:
            return f"사용법: {cmd} 김기항 / {cmd} 김기항 해제 / {cmd} (목록)", []
        bad = [a for a in targets if not valid_player_name(a)]
        if bad:
            return f"이름 형식이 맞지 않아요: {', '.join(bad)}", []
        return f"{cmd} {'등록' if on else '해제'}: {', '.join(targets)}\n" + dues_status_text(targets, cmd, on), []

    if cmd == "미응답":  # 미응답 → 진행중인 투표(방 무관) 에서 아직 참석·불참을 누르지 않은 사람 (이름 나열)
        opened = [p for lst in load_polls().values() for p in (lst or []) if not is_closed(p, now)]
        poll = max(opened, key=lambda p: datetime.fromisoformat(p.get("created") or "1900-01-01T00:00:00+09:00")) if opened else latest_poll_any_room()
        if poll is None:
            raise PollError(NO_POLL, 404)
        responded = set(poll["attend"].values()) | set(poll["absent"].values())
        waiting = [n for n in roster_names() if n not in responded]
        if not waiting:
            return "모두 응답했어요. 👏", []
        keys = room_key_names(origin or room)  # 명령을 입력한 이 방에서 유효한 키
        mentions, shown, plain = {}, [], []
        for i, n in enumerate(waiting[:15]):  # 멘션은 한 답장에 최대 15명
            k = keys.get(n)
            if k:
                tag = f"u{i}"
                mentions[tag] = {"type": "botUserKey", "id": k}
                shown.append("{{#mentions." + tag + "}}")
            else:
                shown.append(n)
            plain.append(n)
        head = f"⏳ 미응답 {len(waiting)}명: "
        tail = f"\n참석 여부 부탁드려요! 마감: {fmt_deadline(poll['deadline'])}"
        if mentions:
            globals()["PENDING_MENTIONS"] = {"text": head + ", ".join(shown) + tail,
                                             "plain": head + ", ".join(plain) + tail,
                                             "mentions": mentions,
                                             "card": "참석 여부를 아래 버튼으로 눌러 주세요."}
        return head + ", ".join(plain) + tail, vote_buttons(poll)

    if cmd == "방키":  # 이 방의 키 (정기 투표 방 설정용)
        return f"이 방의 키예요.\n{room}", []

    if cmd == "마감":  # 마감 → 지금 마감 시각 / 마감 11/19 → 11/19 23:00 / 마감 11/19 21:00
        polls = load_polls()
        poll = _require(polls, room, now)
        if not args:
            state = "마감됨" if is_closed(poll, now) else "진행중"
            return (f"⏳ '{poll['title']}' ({state}) 마감: {fmt_deadline(poll.get('closed_at') or poll['deadline'])}\n"
                    "바꾸려면: 마감 [MM/DD] (HH:MM)  예) 마감 11/19 21:00"), []
        if is_closed(poll, now):
            return f"'{poll['title']}' 투표는 이미 마감됐어요. 진행중인 투표의 마감만 바꿀 수 있어요.", []
        new = parse_deadline_arg(args, now or now_kst())
        if new is None:
            return "사용법: 마감 [MM/DD] (HH:MM)  예) 마감 11/19 · 마감 11/19 21:00 (시간 생략 = 23:00)", []
        if new <= (now or now_kst()):
            return "마감은 지금보다 뒤로 정해 주세요.", []
        old = poll["deadline"]
        poll["deadline"] = new.isoformat()
        poll["deadline_custom"] = True
        _save(POLLS_FILE, polls)
        marks = _load(SCHEDULE_FILE)  # 마감 1시간 전 알림을 새 마감 기준으로 다시 보낼 수 있게
        if poll.get("id") in marks.get("reminded", []):
            marks["reminded"] = [x for x in marks["reminded"] if x != poll["id"]]
            _save(SCHEDULE_FILE, marks)
        add_history(poll, _actor_name(user_key), cmd, f"마감: {fmt_deadline(old)} → {fmt_deadline(poll['deadline'])}", now)
        return f"⏳ '{poll['title']}' 마감을 {fmt_deadline(old)} → {fmt_deadline(poll['deadline'])} 으로 바꿨어요.", []

    if cmd == "팀조회":  # 짜인 팀을 카톡에 글자로
        try:
            return read_squad_teams(), []
        except Exception as e:
            print("팀 결과 읽기 오류:", repr(e))
            return f"⚠️ 팀 결과를 읽지 못했어요. 스쿼드 페이지에서 확인해 주세요: {SQUAD_URL}", []

    if cmd == "색변경":  # 블랙팀 ↔ 화이트팀 유니폼 색 바꾸기 (팀 구성은 그대로)
        try:
            msg, built = swap_uniforms()
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            print("색변경 오류:", repr(e))
            return f"⚠️ 색을 바꾸지 못했어요. ({type(e).__name__})", []
        if built:
            add_history(built, _actor_name(user_key), cmd, "블랙팀 ↔ 화이트팀", now)
        return msg, []

    if cmd == "멘션확인":  # 정기 투표 방에서 멘션이 되는 사람 / 안 되는 사람
        mroom = WEEKLY_POLL["room"]
        keys = room_key_names(mroom)
        roster = roster_names()
        if not roster:
            return "⚠️ 선수 명단을 읽지 못했어요.", []
        ok = [n for n in roster if n in keys]
        miss = [n for n in roster if n not in keys]
        lines = [f"🔔 멘션 확인 (정기 투표 방)", f"✅ 멘션 됨 {len(ok)}명 / 명단 {len(roster)}명"]
        if miss:
            lines.append(f"❌ 멘션 안 됨 {len(miss)}명: {', '.join(miss)}")
            lines.append("→ 정기 투표 방에서 한 번 참석·불참을 누르면 멘션돼요.")
        else:
            lines.append("모두 멘션돼요.")
        odd = sorted(n for n in keys if n not in roster and n not in dormant_names())
        if odd:
            lines.append(f"\n❓ 명단에 없는 이름으로 등록된 사람: {', '.join(odd)}")
            lines.append("→ 명단 이름과 다르면 '이름 [명단 이름]'으로 다시 등록해 주세요.")
        return "\n".join(lines), []

    if cmd == "시간":  # 시간 7 → 이번 투표 07:00~09:00 / 시간 10 → 10:00~12:00 (새 투표는 기본 8시)
        poll = latest_poll_any_room()
        if not args:
            h = get_start_hour(poll)
            return f"⏰ 현재 경기 시간: {h:02d}:00~{h + 2:02d}:00\n사용법: 시간 7 (7:00~9:00으로 변경)", []
        t = args[0].rstrip("시")
        if not t.isdigit() or not 0 <= int(t) <= 22:
            return "사용법: 시간 [시작 시각 0~22]\n예) 시간 7 → 07:00~09:00", []
        if poll is None:
            raise PollError(NO_POLL, 404)
        set_poll_start_hour(poll, int(t))
        h = int(t)
        return f"⏰ 이번 투표 경기 시간을 {h:02d}:00~{h + 2:02d}:00으로 바꿨어요.", []

    if cmd == "연결":  # 연결 → 이 방용 코드 발급 / 연결 4827 → 다른 방에서 받은 코드로 같은 사람 묶기
        now_ts = now_kst()
        codes = {c: v for c, v in _load(LINK_FILE).items() if datetime.fromisoformat(v["exp"]) > now_ts}
        if not args:
            my_name = _load(USERS_FILE).get(user_key)
            if not my_name:
                return "먼저 '@위켄봇 이름 [닉네임]'으로 이름을 등록해 주세요.", []
            code = f"{secrets.randbelow(900000) + 100000}"
            while code in codes:
                code = f"{secrets.randbelow(900000) + 100000}"
            codes[code] = {"key": user_key, "name": my_name,
                           "exp": (now_ts + timedelta(minutes=10)).isoformat()}
            _save(LINK_FILE, codes)
            return (f"🔗 연결 코드: {code}\n10분 안에 다른 방에서 '@위켄봇 연결 {code}'을 입력해 주세요."), []
        attempts = _load(LINK_ATTEMPTS_FILE)
        rec = attempts.get(user_key) or {}
        if rec.get("until") and datetime.fromisoformat(rec["until"]) > now_ts:
            return "연결 코드를 여러 번 틀려서 30분 동안 막혔어요. 잠시 뒤에 다시 시도해 주세요.", []
        entry = codes.get(args[0])
        if not entry:
            recent = [t for t in rec.get("fails", []) if datetime.fromisoformat(t) > now_ts - timedelta(minutes=10)]
            recent.append(now_ts.isoformat())
            rec = {"fails": recent} if len(recent) < 5 else {"until": (now_ts + timedelta(minutes=30)).isoformat()}
            attempts[user_key] = rec
            _save(LINK_ATTEMPTS_FILE, attempts)
            _save(LINK_FILE, codes)
            return "코드가 맞지 않거나 만료됐어요. '@위켄봇 연결'로 새 코드를 받아 주세요.", []
        if entry["key"] == user_key:
            return "같은 방에서 받은 코드예요. 다른 방에서 입력해 주세요.", []
        my_name = _load(USERS_FILE).get(user_key)
        # 관리자 키와 묶이면 다른 키도 관리자가 되므로 막는다 (관리자 새 키는 .env ADMIN_KEYS 로 추가)
        if is_admin(entry["key"]) or is_admin(user_key) \
                or entry["name"] in ALLOWED_NAMES or my_name in ALLOWED_NAMES:
            return "관리자 이름은 연결 기능으로 바꿀 수 없어요.", []
        # 두 키를 한 묶음으로 저장하고, 묶인 키 전부 같은 이름으로 맞춘다
        merged = set(group_keys(entry["key"])) | set(group_keys(user_key))
        links = {g: ks for g, ks in _load(LINKS_FILE).items()
                 if not (set(ks) & merged)}
        links[entry["key"]] = sorted(merged)
        _save(LINKS_FILE, links)
        users = _load(USERS_FILE)
        for k in merged:
            users[k] = entry["name"]
        _save(USERS_FILE, users)
        del codes[args[0]]
        _save(LINK_FILE, codes)
        return f"✅ 연결됐어요. 이 방에서도 '{entry['name']}'(으)로 인식합니다.", []

    if cmd == "이름":
        if not args:
            current = _load(USERS_FILE).get(user_key, "없음")
            return f"사용법: @위켄봇 이름 [닉네임]\n현재 등록된 이름: {current}", []
        name = register_name(user_key, " ".join(args))
        return f"이름을 '{name}'(으)로 등록했어요.", []

    if cmd == "투표" and not args:  # "@위켄봇 투표" → 진행중인 최근 투표 카드 (버튼으로 참석·불참)
        opened = [p for p in room_polls(room) if not is_closed(p, now)]
        if not opened:
            raise PollError("진행중인 투표가 없어요.\n새로 만들려면: @위켄봇 투표 261017 달월")
        poll = opened[-1]
        return f"{poll_summary(poll)}\n\n{VOTE_HINT}", vote_buttons(poll)

    if cmd == "투표":
        try:  # 따옴표로 묶은 장소("강남역 2번출구")를 한 덩어리로 읽는다
            tokens = shlex.split(" ".join(args))
        except ValueError:
            tokens = args
        if len(tokens) == 1:  # 장소를 빼면 미리 정한 경기장을 쓴다
            planned = load_venues(now).get(tokens[0])
            if planned:
                tokens = [tokens[0], planned]
        if len(tokens) < 2:
            return ("사용법: 투표 날짜 장소 [설명]\n예) 투표 261017 달월\n예) 투표 261017 달월 1차 회식\n"
                    "예) 투표 261017 \"강남역 2번출구\" 회식"), []
        poll = create_poll(room, tokens[0], tokens[1], user_key, now, desc=" ".join(tokens[2:]))
        return f"투표가 생성되었습니다!\n{poll_summary(poll)}\n\n{VOTE_HINT}", vote_buttons(poll)

    if cmd in SIDES:
        if args and not (args[0].startswith("#") or args[0].isdigit()) \
                and is_admin(user_key):
            # 관리자: 참석 김기항 / 불참 김기항 → 그 사람의 참석·불참을 바꾼다 (마감 후에도 가능)
            names = [a.strip('"') for a in args if a.strip('"')]  # 띄어쓰기로 여러 명 가능: 참석 김기항 김민규
            cur = (load_polls().get(room) or [])
            if not cur:
                raise PollError(NO_POLL, 404)
            side = SIDES[cmd]
            already = set(cur[-1][side].values())  # 이미 같은 상태인 사람은 건드리지 않는다
            changed = [nm for nm in names if nm not in already]
            if not changed:  # 바뀐 게 없으면 팀을 다시 짜지 않는다
                return f"{', '.join(names)}님은 이미 {cmd} 상태예요.", []
            poll = None
            for nm in changed:
                poll = set_attendance(room, nm, side)
            return _regen_or_card(poll, now, f"{', '.join(changed)}님을 {cmd}으로 바꿨어요.", True)
        polls = load_polls()
        pid = None
        if args and (args[0].startswith("#") or args[0].isdigit()):  # "참석 2" 또는 버튼의 "참석 #2"
            pid = args[0].lstrip("#")
            args = args[1:]
            if not pid:
                raise PollError("투표 번호 형식이 잘못됐어요. 예) 참석 2")
            find_poll_by_id(polls, room, pid)  # 없는 투표면 여기서 안내
        else:
            _require(polls, room, now)
        if args:  # 일반 사용자는 이름 없이 '참석'·'불참'만 (이름을 붙이는 건 관리자만)
            return ("이름을 붙인 참석·불참은 관리자만 쓸 수 있어요.\n본인은 '참석' 또는 '불참'만 입력해주세요.\n"
                    "(이름 등록은 '이름 홍길동')"), []
        name = _load(USERS_FILE).get(user_key)
        if not name:
            return "먼저 이름을 알려주세요.\n예) 이름 홍길동\n(본인 이름을 최초 등록해주세요.)", []
        target = find_poll_by_id(polls, room, pid) if pid else _require(polls, room, now)
        if user_key in target[SIDES[cmd]]:  # 이미 같은 상태(참석중 또는 불참중)면 아무 응답도 하지 않는다
            return None
        poll = cast_vote(room, user_key, name, SIDES[cmd], now, poll_id=pid)
        return f"{name}님 {cmd}으로 기록했어요.\n{poll_summary(poll)}", vote_buttons(poll)

    if cmd == "멤버":  # 멤버 → 최근 투표, 멤버 2 → 2번 투표
        if args:
            poll = get_poll_no(room, _parse_no(args[0]))
        else:
            poll = get_poll(room)
        att = list(poll["attend"].values())
        absn = list(poll["absent"].values())
        status = "마감" if is_closed(poll, now) else "진행중"
        body = "\n".join(f"{i}. {n}" for i, n in enumerate(att, 1)) or "참석자가 없어요."
        abody = ", ".join(absn) if absn else "-"
        return (f"🗳 {poll['no']}번 · {poll['title']} ({status})\n"
                f"참석 {len(att)}명\n{body}\n"
                f"불참 {len(absn)}명: {abody}"), []

    if cmd == "포지션":  # 포지션 김기항 ST/CB (ST CB, STCB, ST·CB, stcb 등 모두 가능)
        usage = ("사용법: 포지션 이름 1순위/2순위\n"
                 "예) 포지션 김기항 ST/CB\n"
                 "(띄어쓰기·구분자 없이 STCB 도 가능 / 포지션: ST, CM, RB, LB, CB)\n"
                 "고정: 포지션 김기항 ST/CB 고정 (1순위 자리에서만) / 포지션 김기항 고정해제")
        args, pin = split_pin(args)
        parsed = parse_position_args(args)
        if not parsed:
            name = " ".join(args).strip()  # 이름만 쓰면 조회 (예: 포지션 김기항)
            if args and not any(re.search(r"[A-Za-z]", a) for a in args) and _valid_grade_name(name):
                if pin is not None:  # 포지션 김기항 고정 / 고정해제 → 포지션은 그대로
                    return set_player_position(name, None, None, pin), []
                return position_text(name), []
            return usage, []
        name, first, second = parsed
        return set_player_position(name, first, second, pin), []

    if cmd == "신규":  # 신규 김기항 BBCCBA ST/CB → 신규 선수를 등급·포지션과 함께 등록
        parsed = parse_new_player_args(args)
        if not parsed:
            return NEW_USAGE, []
        name, grades6, first, second = parsed
        msg = add_new_player(name, grades6, first, second)
        if msg.startswith("✅"):
            try:
                import sheet_sync as ss
                msg += "\n" + ss.add_member_rows(name, grades6, first, second)
            except Exception as e:
                msg += f"\n⚠️ 시트 추가 실패: {e}"
        return msg, []

    if cmd == "선출":  # 선출 홍길동 → 등록 / 선출 홍길동 해제 → 해제 / 선출 → 목록 (합산점수 40점 고정)
        if not args:
            names = _load_squad_module("grades.py").SEONCHUL_PLAYERS
            return ("⭐ 선출 목록: " + ", ".join(names)) if names else "선출 목록이 비어 있어요.", []
        if len(args) >= 2 and args[-1] in ("해제", "취소"):
            return set_seonchul(" ".join(args[:-1]), False), []
        name = " ".join(args)
        msg = set_seonchul(name, True)  # 선출 명단에 등록 (GitHub 반영)
        try:  # 용병처럼 최근 투표의 참석자에도 넣는다 (이미 참석자면 선출 명단에만 남는다)
            poll, added, _ = add_mercenaries(room, None, [name], now)
        except PollError:
            return msg + "\n(진행중인 투표가 없어 참석자 추가는 건너뛰었어요.)", []
        if added:
            msg += f"\n'{poll['title']}' 참석자에 추가했어요."
        else:
            msg += "\n이미 참석자예요. 선출 명단에만 등록했어요."
        return _regen_or_card(poll, now, msg, bool(added))

    if cmd == "등급":  # 등급 → 전체 등급표 / 등급 김민규 → 조회 / 등급 김민규 수비 A / 등급 김민규 B B A A B B
        args = [a for a in args if a != "등급"]  # 입력에 '등급' 단어가 섞여도 무시
        if args == ["참석"]:  # 등급 참석 → 스쿼드용 명단(weekenders-futsal 의 members.py MEMBERS) 등급을 한번에
            names = list(getattr(_load_squad_module("members.py"), "MEMBERS", []))
            if not names:
                return "스쿼드용 명단(MEMBERS)이 비어 있어요.", []
            return grades_view_text(names), []
        if not args:
            return grades_table_text(), []
        names = [a for a in args if a not in ("·", ",", "/")]
        name, mode, changes = parse_grade_args(args)
        if mode == "view":  # 이름만 여러 개 → 여러 명 조회
            if not all(_valid_grade_name(n) for n in names):
                return GRADE_USAGE, []
            return grades_view_text(names), []
        if mode == "error":
            return GRADE_USAGE, []
        return set_player_grades(name, mode, changes), []

    if cmd in ("회비", "지각", "노쇼", "이자", "지출", "지각삭제", "노쇼삭제", "이자삭제", "지출삭제"):  # 결산 시트 (관리자 전용)
        try:
            return ledger_command(cmd, args, now or now_kst()), []
        except ValueError as e:
            return str(e), []
        except Exception as e:
            return f"결산 시트 처리 실패: {e}", []
    if cmd == "결산시트":  # 결산시트 지각 → 지각 블록 이미지 (관리자 전용)
        if not args:
            try:
                return ledger_all_image_text(), []
            except Exception as e:
                return f"결산 시트 캡처 실패: {e}", []
        kinds = ("회비", "지각", "노쇼", "이자", "지출")
        if args[0] not in kinds:
            return "사용법: 결산시트 회비|지각|노쇼|이자|지출  (예: 결산시트 지각)", []
        try:
            return ledger_image_text(args[0] + "시트"), []
        except Exception as e:
            return f"{args[0]} 시트 캡처 실패: {e}", []
    if cmd in ("회비시트", "지각시트", "노쇼시트", "이자시트", "지출시트"):  # 결산 시트 블록 이미지 (관리자 전용)
        try:
            return ledger_image_text(cmd), []
        except Exception as e:
            return f"{cmd} 캡처 실패: {e}", []
    if cmd == "등급시트":  # 등급시트 → 등급 시트 A1:J25 캡처 링크
        try:
            return grade_sheet_text(), []
        except Exception as e:
            return f"등급 시트 캡처 실패: {e}", []
    if cmd == "명단삭제":  # 명단삭제 김민규 → 명단·포지션에서 삭제 (GitHub 반영)
        name = " ".join(args).strip()
        if not name:
            return "사용법: 명단삭제 이름", []
        return delete_roster_player(name), []
    if cmd == "명단":  # weekenders-futsal 의 전체 명단
        return roster_text(), []

    if cmd == "스쿼드":  # 스쿼드 페이지 주소만 안내
        return make_squad(room), []

    if cmd == "팀삭제" and not args:  # 팀삭제 → 같은팀/다른팀 고정 전체 초기화
        poll = latest_poll_any_room()
        if poll is None:
            raise PollError(NO_POLL, 404)
        if not is_closed(poll, now):
            return "같은팀/다른팀은 투표가 마감된 뒤에만 쓸 수 있어요. 먼저 투표를 마감해 주세요.", []
        att = list(poll["attend"].values())
        if len(att) < 6:
            return f"팀을 짜려면 참석자가 6명 이상이어야 해요. (현재 {len(att)}명)", []
        start_fixed_pair("all", [], poll, _actor_name(user_key))
        return ("🗑️ 같은팀/다른팀 고정 조건을 모두 지우고 팀을 다시 짜는 중이에요.\n"
                "잠시 후 스쿼드 페이지에 반영돼요. 안 되면 이 방에 알려드릴게요."), []

    if cmd in ("같은팀", "다른팀", "팀삭제"):  # 팀삭제 김민규 김기항 → 두 사람의 고정 조건 삭제 / 같은팀 김민규 김기항 → 같은 팀 고정 / 다른팀 … → 다른 팀 고정 (저장 후 팀 다시 짜기)
        if not args and cmd in ("같은팀", "다른팀"):  # 이름 없이 → 지금 걸린 고정 조건 조회
            try:
                same, diff = read_fixed_pairs()
            except Exception as e:
                print("고정 조건 읽기 오류:", repr(e))
                return "⚠️ 고정 조건을 읽지 못했어요. (스쿼드 저장소의 members.py 확인 필요)", []
            return fixed_text(same, diff), []
        if len(args) < 2 or (cmd == "다른팀" and len(args) != 2):
            return ("사용법: 같은팀 [이름1] [이름2] (이름3) … / 다른팀 [이름1] [이름2] / 팀삭제 [이름1] [이름2] (전체 초기화는 팀삭제만)\n"
                    "이름 없이 같은팀 또는 다른팀 → 지금 고정 조회\n예) 같은팀 김민규 김기항 이성학"), []
        if len(set(args)) != len(args):
            return "같은 이름이 두 번 들어 있어요.", []
        poll = latest_poll_any_room()
        if poll is None:
            raise PollError(NO_POLL, 404)
        if not is_closed(poll, now):  # 투표가 마감된 뒤에만 고정 조건을 정한다
            return "같은팀/다른팀은 투표가 마감된 뒤에만 쓸 수 있어요. 먼저 투표를 마감해 주세요.", []
        att = list(poll["attend"].values())
        missing = [x for x in args if x not in att]
        if missing:
            return f"참석자 명단에 없어요: {', '.join(missing)}", []
        if len(att) < 6:
            return f"팀을 짜려면 참석자가 6명 이상이어야 해요. (현재 {len(att)}명)", []
        kind = {"같은팀": "same", "다른팀": "diff", "팀삭제": "none"}[cmd]
        if kind != "none":  # 안 되는 조건은 미리 알려 준다 (최종 확인은 백그라운드 작업에서 다시 한다)
            try:
                bad = fixed_conflict(*change_fixed(*read_fixed_pairs(), kind, args), att)
            except Exception as e:
                print("고정 조건 확인 건너뜀:", repr(e))
                bad = None
            if bad:
                return f"⚠️ {bad}.\n지금 고정은 '같은팀'으로 볼 수 있고, '팀삭제 [이름1] [이름2]'로 지울 수 있어요.", []
        start_fixed_pair(kind, args, poll, _actor_name(user_key))  # 이력은 실제로 저장된 뒤에 남긴다
        who = " · ".join(args)
        if kind == "none":
            head = f"🗑️ {who} 고정 조건을 지우고 팀을 다시 짜는 중이에요."
        else:
            head = f"📌 {who} → {'같은 팀' if kind == 'same' else '다른 팀'}으로 팀을 다시 짜는 중이에요."
        text = f"{head}\n잠시 후 스쿼드 페이지에 반영돼요. 안 되면 이 방에 알려드릴게요."
        if kind != "none" and len(att) < MIN_SELF_PLAYERS:
            text += (f"\nℹ️ 지금 참석자가 {len(att)}명이라 고정은 저장만 하고 적용되지 않아요. "
                     f"({MIN_SELF_PLAYERS}명부터 적용)")
        return text, []

    if cmd in ("팀짜기", "팀다시짜기"):  # 팀다시짜기 = 같은 동작 (현재 참석자로 팀을 다시 짜고 members.py 교체)
        # 팀짜기 → 최근 투표 참석자로 자동 모드(인원 따라 매칭/자체) / 팀짜기 2 → 2번 투표
        # 팀짜기 매칭 / 자체 → 모드 지정 (매칭=외부 상대, 자체=자체전)
        no = None
        game_mode = "auto"
        for a in args:
            t = a.lstrip("#").rstrip("번")
            if t.isdigit():
                no = int(t)
            elif a in ("매칭", "외부"):
                game_mode = "match"
            elif a in ("자체", "자체전"):
                game_mode = "self"
        msg = make_team(room, no, game_mode)
        poll = latest_poll_any_room() if no is None else get_poll_no(room, no)
        mode_word = {"match": " (매칭)", "self": " (자체전)"}.get(game_mode, "")
        add_history(poll, _actor_name(user_key), cmd, f"팀 구성{mode_word}: {len(poll['attend'])}명", now)
        return msg, []

    if cmd == "수정":
        usage = ("사용법: 장소 [새 장소] / 날짜 [YYMMDD] / 멤버 [불참할 이름] [참석할 이름]\n"
                 "가장 최근 투표를 고칩니다.")
        no = None  # 맨 앞의 숫자 = 수정할 투표 번호 (예: 수정 2 장소 강남역)
        if args and args[0].lstrip("#").isdigit():
            no, args = int(args[0].lstrip("#")), args[1:]
        if not args:
            get_poll(room) if no is None else get_poll_no(room, no)
            return usage, []
        sub, sub_args = args[0], args[1:]
        if sub == "장소":
            if not sub_args:
                return "사용법: 장소 [새 장소]", []
            poll = update_poll(room, place=" ".join(sub_args), no=no)
            if is_closed(poll, now):  # 마감된 투표의 장소가 바뀌면 팀을 다시 짠다 (같은 인원·같은 규칙이면 팀은 그대로)
                start_squad(poll, "auto")
                return (f"{poll['no']}번 투표 장소를 {poll['place']}(으)로 바꿨어요.\n"
                        "⚽ 팀을 다시 짜는 중이에요. 잠시 후 스쿼드 페이지에 반영됩니다."), []
        elif sub == "날짜":
            if not sub_args or not parse_date(sub_args[0]):
                get_poll(room)
                return "사용법: 날짜 [YYMMDD]  예) 날짜 261031", []
            poll = update_poll(room, date_str=sub_args[0], no=no)
        elif sub == "멤버":  # 수정 멤버 김기항 김민규 → 김기항 불참, 김민규 참석 (이미 그 상태인 사람은 건드리지 않음)
            if len(sub_args) != 2:
                return "사용법: 멤버 [불참할 이름] [참석할 이름]\n예) 멤버 김기항 김민규", []
            out_name, in_name = sub_args
            polls0 = load_polls()
            p0 = (polls0.get(room) or [None])[-1] if no is None else find_by_no(polls0, room, no)
            if p0 is None:
                raise PollError(NO_POLL, 404)
            if in_name in p0["attend"].values():  # 들어올 사람이 이미 참석이면 교체 자체를 하지 않는다
                return f"{in_name}님은 이미 참석 명단에 있어서 교체하지 않았어요.\n{poll_summary(p0)}", []
            changes, poll = [], p0
            if out_name in p0["attend"].values():
                poll = set_attendance(room, out_name, SIDES["불참"], no=no)
                changes.append(f"{out_name}님을 불참")
            if in_name not in p0["attend"].values():
                poll = set_attendance(room, in_name, SIDES["참석"], no=no)
                changes.append(f"{in_name}님을 참석")
            if not changes:  # 이미 원하는 상태면 팀을 다시 짜지 않는다
                return f"바뀐 내용이 없어요. 참석 명단을 그대로 둘게요.\n{poll_summary(p0)}", []
            text = f"{', '.join(changes)}으로 바꿨어요."
            if is_closed(poll, now):  # 마감된 투표의 참석자가 바뀌면 팀을 자동으로 다시 짠다
                start_squad(poll, "auto")
                return (f"{text}\n"
                        "⚽ 팀을 자동으로 다시 짜는 중이에요. 잠시 후 스쿼드 페이지에 반영됩니다."), []
            return poll_reply(poll, now, text)
        else:
            return "수정할 항목은 장소 / 날짜 / 멤버 중 하나예요.", []
        return f"{poll['no']}번 투표를 수정했어요.\n{poll_summary(poll)}", []

    if cmd in ("휴식", "휴식삭제"):  # 휴식 2,3경기 김기항 → 그 경기에 꼭 쉬기 (이번 투표만, 남은 휴식은 자동)
        if cmd == "휴식" and args[:1] == ["삭제"]:
            cmd, args = "휴식삭제", args[1:]
        lst = load_polls().get(room) or []
        if not lst:
            raise PollError(NO_POLL, 404)
        if cmd == "휴식" and not args:
            return rest_list_text(lst[-1]), []
        if cmd == "휴식삭제":
            bad = [n for n in args if not valid_player_name(n)]
            if bad:
                return f"이름 형식이 맞지 않아요: {', '.join(bad)}\n{REST_USAGE}", []
            poll, changed, missing = set_rests(room, args, None)
        else:
            plan = parse_rest_args(args)  # {이름: [경기]} 사람마다 경기가 다를 수 있다
            poll, changed, missing = set_rests(room, list(plan), plan)
        att = set(poll["attend"].values())
        lines = []
        for n, (old, new) in changed.items():
            if new is None:
                lines.append(f"🗑️ {n} 휴식 지정을 지웠어요 ({', '.join(map(str, old))}경기)")
                add_history(poll, _actor_name(user_key), "휴식삭제", f"휴식 지정 삭제: {n}", now)
            else:
                was = f" (전에는 {', '.join(map(str, old))}경기)" if old else ""
                lines.append(f"💤 {n} → {', '.join(map(str, new))}경기 휴식{was}"
                             + ("" if n in att else " · 아직 참석자가 아니라 참석하면 적용돼요"))
                add_history(poll, _actor_name(user_key), "휴식", f"휴식 지정: {n} {', '.join(map(str, new))}경기", now)
        if missing:
            lines.append(f"휴식 지정이 없어요: {', '.join(missing)}")
        if not changed:
            lines.append("바뀐 내용이 없어요." if not missing else "")
            return "\n".join(l for l in lines if l), []
        if any(n in att for n in changed) and is_closed(poll, now):
            start_squad(poll, "auto")
            lines.append("⚽ 팀을 다시 짜는 중이에요. 잠시 후 스쿼드 페이지에 반영되고, 못 지킨 지정은 이 방에 알려드려요.")
        elif not is_closed(poll, now):
            lines.append("ℹ️ 마감 후 팀을 짤 때 적용돼요. 남은 휴식은 평소처럼 자동으로 정해요.")
        return "\n".join(lines), []

    if cmd == "점수":  # 점수 → 등록 선수 전체 + 이번 용병 / 점수 이성학 → 그 사람 (용병 포함)
        lst = load_polls().get(room) or []
        bad = [n for n in args if not valid_player_name(n)]
        if bad:
            return f"이름 형식이 맞지 않아요: {', '.join(bad)}\n사용법: 점수 (이름1) (이름2) …", []
        return score_text(args, lst[-1] if lst else None), []

    if cmd == "용병":
        try:  # 띄어쓰기가 있는 닉네임은 따옴표로 묶는다: 용병 261017 "홍 길동" 김철수
            tokens = shlex.split(" ".join(args))
        except ValueError:
            return "따옴표가 짝이 맞지 않아요. 예) 용병 261017 \"홍 길동\" 김철수", []
        if not tokens:
            return MERC_USAGE, []
        target = parse_merc_delete(tokens)
        if target is not None:  # 용병 홍길동 포지션삭제·점수삭제 → 그 값만 지운다 (참석은 그대로)
            kinds, targets = target
            poll, deleted, missing = delete_merc_fields(room, kinds, targets)
            what = "·".join(kinds)
            lines = []
            for kind, gone in deleted.items():
                text = ", ".join(gone)
                lines.append(f"🗑️ 용병 {kind}{'을' if kind == '포지션' else '를'} 지웠어요: {text} (참석은 그대로)")
                add_history(poll, _actor_name(user_key), cmd, f"용병 {kind} 삭제: {text}", now)
            if missing:
                lines.append(f"정해진 {what}가 없어요: {', '.join(missing)}")
            if not lines:
                lines.append(f"이번 투표에 정해진 용병 {what}가 없어요.")
            if not deleted:
                return "\n".join(lines), []
            # 참석하지 않는 사람의 값만 지웠으면 팀은 그대로라 다시 짜지 않는다
            regen = any(n in poll["attend"].values() for gone in deleted.values() for n in gone)
            if not regen and is_closed(poll, now):
                return "\n".join(lines), []
            return _regen_or_card(poll, now, "\n".join(lines), regen)
        names, positions, scores = parse_mercenary_tokens(tokens)
        registered = {}  # 입력한 이름 → 등록된 선수 이름. 정식 선수는 '포지션' 명령으로만 바꾼다
        if positions or scores:
            abilities = set(_load_squad_module("grades.py").PLAYER_ABILITIES)
            table = set(_load_squad_module("positions.py").PLAYER_POSITIONS)
            found = {n: registered_player(n, abilities, table) for n in {**positions, **scores}}
            registered = {n: full for n, full in found.items() if full}
        if scores:  # 등록 선수는 정식 이름으로 다룬다 ('기항 30점' → 김기항이 두 번 참석하지 않게)
            names = list(dict.fromkeys(registered.get(n, n) if n in scores else n for n in names))
            scores = {registered.get(n, n): v for n, v in scores.items()}
            registered.update({full: full for full in registered.values()})
        poll, added, skipped = add_mercenaries(room, None, names, now)  # 항상 가장 최근 투표에 추가
        poll, changed = set_merc_positions(room, poll["id"],
                                           {n: v for n, v in positions.items() if n not in registered})
        poll, score_changed = set_merc_scores(room, poll["id"], scores)  # 점수는 등록 선수도 이번 투표만 바꿀 수 있다
        lines = []
        if added:
            lines.append(f"용병 {', '.join(added)}님을 '{poll['title']}' 참석자에 추가했어요.")
        if changed:
            text = ", ".join(f"{n} {'/'.join(v)}" for n, v in changed.items())
            lines.append(f"📍 용병 포지션: {text} (이번 투표에만 적용)")
            add_history(poll, _actor_name(user_key), cmd, f"용병 포지션: {text}", now)
        if score_changed:
            gm = _load_squad_module("grades.py")
            def one(n, v):
                full = registered.get(n)
                if not full:
                    return f"{n} {v}점"
                return f"{n} {v}점 (원래 {gm.player_score(full)}점" + ("" if full == n else f", {full} 님으로 처리") + ")"
            text = ", ".join(one(n, v) for n, v in score_changed.items())
            lines.append(f"📊 이번 투표 점수: {text}")
            add_history(poll, _actor_name(user_key), cmd, f"점수: {', '.join(f'{n} {v}점' for n, v in score_changed.items())}", now)
        already = [n for n in skipped if n not in changed and n not in score_changed]
        if already:
            lines.append(f"이미 명단에 있어요: {', '.join(already)}")
        for n in positions:
            if n in registered:
                full = registered[n]
                who = f"{n} 님은 등록된 선수예요." if full == n else f"{n} 님은 팀을 짤 때 등록된 선수 {full} 님으로 처리돼요."
                lines.append(f"{who} 포지션은 '포지션 {full} {'/'.join(positions[n])}'로 바꿔 주세요.")
        if not lines:
            lines.append("바뀐 내용이 없어요.")
        return _regen_or_card(poll, now, "\n".join(lines), bool(added or changed or score_changed))

    if cmd == "투표종료":
        no = _parse_no(args[0]) if args else None
        poll = close_poll(room, now, no)
        att = list(poll["attend"].values())
        # 카드 설명은 400자까지만 보이므로 짧게 쓴다. 버튼을 누르면 '@위켄봇 팀짜기'가 입력된다.
        text = (f"🔒 '{poll['title']}' 투표를 마감했습니다.\n"
                f"참석 {len(att)}명: {', '.join(att) if att else '-'}")
        if not att:  # 참석자가 없어도 스쿼드 명단은 마감 기준으로 비운다
            start_squad(poll, "auto", reset_members=True)
            return text + "\n\n📭 참석자가 없어서 스쿼드 명단을 비웠어요.", []
        start_squad(poll, "auto", reset_members=True)  # 수동 마감: 명단 덮어쓰기(초기화 후 참석자로 팀 짜기)
        return text + f"\n\n⚽ 팀을 자동으로 짜는 중이에요. 잠시 후 스쿼드 페이지에 반영됩니다.", []

    if cmd == "정기":  # 정기 → 현재 설정 / 정기 토 10:00 → 매주 토요일 10:00 에 정기 투표 생성
        sched = weekly_schedule()
        now_txt = f"{WEEKDAY_CHARS[sched['weekday']]}요일 {sched['hour']:02d}:{sched['minute']:02d}"
        if not args:
            return f"정기 투표는 매주 {now_txt}에 자동으로 만들어져요.\n변경: 정기 토 10:00", []
        if len(args) < 2:
            raise PollError("사용법: 정기 요일 시각  예) 정기 토 10:00")
        day = args[0].replace("요일", "")
        if day not in WEEKDAY_CHARS or len(day) != 1:
            raise PollError("요일은 월~일 중에서 입력해주세요. 예) 정기 토 10:00")
        t = args[1].replace("시", "")
        h_txt, _, m_txt = t.partition(":")
        if not (h_txt.isdigit() and (m_txt == "" or m_txt.isdigit())):
            raise PollError("시각은 HH:MM 형식으로 입력해주세요. 예) 정기 토 10:00")
        h, m = int(h_txt), int(m_txt or 0)
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise PollError("시각이 올바르지 않아요. 예) 정기 토 10:00")
        marks = _load(SCHEDULE_FILE)
        marks["weekly_schedule"] = {"weekday": WEEKDAY_CHARS.index(day), "hour": h, "minute": m}
        _save(SCHEDULE_FILE, marks)
        return f"정기 투표 시각을 매주 {day}요일 {h:02d}:{m:02d}으로 바꿨어요.", []

    if cmd in ("경기장", "경기장삭제"):  # 경기장 1월 달월 1/16 조남 → 날짜별로 미리 정하고, 정기 투표가 열릴 때 자동 반영
        at = now or now_kst()
        if cmd == "경기장" and args[:1] == ["삭제"]:
            cmd, args = "경기장삭제", args[1:]
        if cmd == "경기장" and not args:
            return venue_list_text(at), []
        venues = load_venues(at)
        if cmd == "경기장삭제":
            targets = list(venues)
            if args:
                targets = []
                for tok in _venue_tokens(args):
                    found = _venue_dates(tok, at)
                    if found is None:
                        return f"날짜를 알 수 없어요: {tok}\n예) 경기장삭제 1/2 / 경기장삭제 1월 / 경기장삭제 (전체)", []
                    targets += found[0]
            gone = [d for d in venues if d in targets]
            if not gone:
                return "지울 경기장이 없어요.", []
            _save_venues({d: v for d, v in venues.items() if d not in gone})
            return ("🗑️ 경기장을 지웠어요: " + ", ".join(f"{fmt_venue_day(d)} {venues[d]}" for d in gone)
                    + "\n이미 만들어진 투표의 장소는 그대로예요."), []
        plan = parse_venue_args(args, at)
        _save_venues({**venues, **plan})
        lines = ["🏟 경기장을 저장했어요."]
        lines += [f"• {fmt_venue_day(d)} {v}" + (f" (전에는 {venues[d]})" if venues.get(d, v) != v else "")
                  for d, v in plan.items()]
        notes = apply_venues_to_polls(plan, at)
        if len(notes) < len(plan):  # 아직 투표가 없는 날짜가 있다
            notes.append(("나머지는 " if notes else "") + "투표가 열릴 때 자동으로 들어가요.")
        lines.append("\n" + "\n".join(notes))
        unknown = [v for v in dict.fromkeys(plan.values()) if v not in PLACE_INFO]
        if unknown:
            lines.append(f"ℹ️ 주소가 등록되지 않은 장소예요: {', '.join(unknown)} (등록된 장소: {', '.join(PLACE_INFO)})")
        return "\n".join(lines), []

    if cmd == "이력":  # 이력 → 진행중(또는 최근) 투표의 변경 이력 / 이력 2 → 2번 투표
        poll = get_poll_no(room, _parse_no(args[0])) if args else get_poll(room)
        hist = poll.get("history") or []
        if not hist:
            return f"'{poll['title']}' 투표의 변경 이력이 없어요.", []
        lines = [f"{h['at'][5:16].replace('T', ' ')} {h['by']} · {h['cmd']}: {'; '.join(h['changes'])}"
                 for h in hist[-20:]]
        return f"[{poll['title']} 변경 이력]\n" + "\n".join(lines), []

    if cmd == "투표조회":
        if not args:  # 투표조회 → 전체 방의 투표 목록 (방과 상관없이)
            args = ["전체"]
        if args and args[0] == "전체":  # 투표조회 전체 → 방별 목록 / 투표조회 전체 1 2 → 1번 방의 2번 투표
            rooms = [(r, lst) for r, lst in load_polls().items() if lst]
            if not rooms:
                raise PollError(NO_POLL, 404)
            if len(args) >= 3:
                if not (args[1].isdigit() and args[2].lstrip("#").rstrip("번").isdigit()):
                    return "사용법: 투표조회 전체 [방번호] [투표번호]  예) 투표조회 전체 1 2", []
                ri, pno = int(args[1]), int(args[2].lstrip("#").rstrip("번"))
                if not 1 <= ri <= len(rooms):
                    return f"방번호는 1~{len(rooms)} 사이로 입력해 주세요.", []
                r, lst = rooms[ri - 1]
                poll = next((p for p in lst if p.get("no") == pno), None)
                if poll is None:
                    return f"방 {ri}에는 {pno}번 투표가 없어요.", []
                status = "🔒 마감" if is_closed(poll, now) else "🟢 진행중"
                return f"[방 {ri} · {pno}번 · {status}]\n{poll_summary(poll)}", []
            blocks = []
            for i, (r, lst) in enumerate(rooms, 1):
                lines = [f"{p.get('no')}번 {'🔒' if is_closed(p, now) else '🟢'} {p['title']} (참석 {len(p['attend'])}명)"
                         for p in lst]
                blocks.append(f"[방 {i} · …{r[-6:]}]\n" + "\n".join(lines))
            return ("[전체 투표 목록] 🟢진행중 🔒마감\n\n" + "\n\n".join(blocks)
                    + "\n\n상세: 투표조회 전체 방번호 투표번호  예) 투표조회 전체 1 2"), []
        if args:  # 투표조회 2 → 2번 투표 상세
            no = _parse_no(args[0])
            poll = get_poll_no(room, no)
            status = "🔒 마감" if is_closed(poll, now) else "🟢 진행중"
            return f"[{no}번 · {status}]\n{poll_summary(poll)}", []
        lst = room_polls(room)
        if not lst:
            raise PollError(NO_POLL, 404)
        lines = [
            f"{p.get('no')}번 {'🔒' if is_closed(p, now) else '🟢'} {p['title']} (참석 {len(p['attend'])}명)"
            for p in lst
        ]
        return "[투표 목록] 🟢진행중 🔒마감\n" + "\n".join(lines) + "\n\n상세: 투표조회 번호 / 삭제: 투표삭제 번호", []

    if cmd == "투표삭제":
        no = _parse_no(args[0]) if args else None
        return f"'{delete_poll(room, no)}' 투표를 삭제했습니다.", []

    return "모르는 명령어예요. 도움말 을 입력해보세요.", []


# ============================ REST API ============================
def poll_view(room: str, p: dict) -> dict:
    """API 응답: 날짜, 장소, 참석 멤버"""
    return {
        "date": p["date"],
        "place": p["place"],
        "members": list(p["attend"].values()),
    }


def make_api(api_key: str):
    from typing import Literal

    from fastapi import Depends, FastAPI, Header, HTTPException
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel, Field

    def auth(x_api_key: str = Header(..., description="`.env` 의 API_KEY")):
        if x_api_key != api_key:
            raise HTTPException(401, "API 키가 올바르지 않아요.")

    def _api_state_lock():
        # API 요청도 명령과 같은 잠금 안에서 상태 파일을 고친다
        with _STATE_LOCK:
            yield

    app = FastAPI(
        title="위켄 봇 API",
        description="카카오톡 투표 봇의 투표 데이터를 조회·관리합니다. 모든 요청에 `X-API-Key` 헤더가 필요합니다.\n\n"
        "`room` 은 카톡방 키입니다. `GET /polls` 로 확인하세요.",
        version="1.0",
        dependencies=[Depends(auth), Depends(_api_state_lock)],
    )

    @app.exception_handler(PollError)
    async def _poll_error(_, e: PollError):
        return JSONResponse(status_code=e.code, content={"detail": e.message})

    class PollCreate(BaseModel):
        date: str = Field(..., examples=["261017"], description="YYMMDD")
        place: str = Field(..., examples=["달월"])
        desc: str = Field("", examples=["1차 회식"], description="설명 (선택)")

    class PollUpdate(BaseModel):
        no: int | None = Field(None, examples=[2], description="투표 번호 (생략 시 진행중인 최근 투표)")
        date: str | None = Field(None, examples=["261024"], description="YYMMDD")
        place: str | None = Field(None, examples=["강남"])

    class CloseBody(BaseModel):
        no: int | None = Field(None, examples=[2], description="투표 번호 (생략 시 진행중인 최근 투표)")

    class Vote(BaseModel):
        name: str = Field(..., examples=["홍길동"])
        status: Literal["참석", "불참"] = "참석"
        poll: str | None = Field(None, examples=["2"], description="투표 번호 (예: 2). 없으면 진행중인 최근 투표")

    class Mercenary(BaseModel):
        date: str = Field(..., examples=["261017"], description="YYMMDD")
        names: list[str] = Field(..., examples=[["홍길동", "김철수"]])

    class MemberChange(BaseModel):
        no: int | None = Field(None, examples=[2], description="투표 번호 (생략 시 진행중인 최근 투표)")
        old: str = Field(..., examples=["홍길동"], description="바꿀 참석자 이름")
        new: str = Field(..., examples=["김철수"], description="새 이름")

    @app.get("/rooms", summary="카톡방 키 목록 (다른 API의 {room} 에 사용)")
    def rooms():
        return [{"room": r, "title": lst[-1]["title"]} for r, lst in list_polls().items()]

    @app.get("/polls", summary="모든 카톡방의 투표 목록")
    def all_polls():
        return [
            {"no": p["no"], **poll_view(r, p)}
            for r, lst in list_polls().items()
            for p in lst
        ]

    @app.get("/polls/{room}", summary="투표 상세")
    def one_poll(room: str):
        return poll_view(room, get_poll(room))

    @app.get("/polls/{room}/members", summary="참석 인원 (!멤버 / !멤버 번호)")
    def members(room: str, no: int | None = None):
        p = get_poll(room) if no is None else get_poll_no(room, no)
        return {"title": p["title"], "count": len(p["attend"]), "members": list(p["attend"].values())}

    @app.post("/polls/{room}", status_code=201, summary="투표 생성 (!투표)")
    def create(room: str, body: PollCreate):
        return poll_view(room, create_poll(room, body.date, body.place, "api", desc=body.desc))

    @app.patch("/polls/{room}", summary="날짜·장소 수정 (!수정 날짜 / !수정 장소)")
    def update(room: str, body: PollUpdate):
        if body.date is None and body.place is None:
            raise PollError("date 또는 place 중 하나는 있어야 해요.")
        return poll_view(room, update_poll(room, body.date, body.place, no=body.no))

    @app.post("/polls/{room}/votes", summary="이름으로 참석/불참 기록")
    def vote(room: str, body: Vote):
        if not valid_player_name(body.name):
            raise PollError("이름 형식이 맞지 않아요. 한글·영문 12자 이하로 입력해 주세요.")
        users = _load(USERS_FILE)
        key = next((k for k, n in users.items() if n == body.name), f"manual:{body.name}")
        return poll_view(room, cast_vote(room, key, body.name, SIDES[body.status], poll_id=body.poll))

    @app.delete("/polls/{room}/votes/{name}", summary="명단에서 사람 빼기")
    def unvote(room: str, name: str):
        return poll_view(room, remove_vote(room, name))

    @app.put("/polls/{room}/members", summary="참석 멤버 변경 (!수정 번호 멤버 A B)")
    def change_member(room: str, body: MemberChange):
        return poll_view(room, replace_member(room, body.old, body.new, no=body.no))

    @app.post("/polls/{room}/squad", summary="스쿼드 구성 (!스쿼드)")
    def squad(room: str):
        return {"result": make_squad(room)}

    @app.post("/polls/{room}/mercenaries", summary="용병 추가 (용병 날짜 이름)")
    def mercenaries(room: str, body: Mercenary):
        poll, _, _ = add_mercenaries(room, body.date, body.names)
        return poll_view(room, poll)

    @app.post("/polls/{room}/close", summary="지금 바로 투표 마감 (투표종료 / 투표완료)")
    def close(room: str, body: CloseBody | None = None):
        return poll_view(room, close_poll(room, no=body.no if body else None))

    @app.get("/polls/{room}/list", summary="카톡방의 투표 목록 (투표조회)")
    def room_list(room: str):
        return [{"no": p["no"], **poll_view(room, p)} for p in room_polls(room)]

    @app.get("/polls/{room}/{no}", summary="번호로 투표 조회 (투표조회 번호)")
    def by_no(room: str, no: int):
        return {"no": no, **poll_view(room, get_poll_no(room, no))}

    @app.delete("/polls/{room}/{no}", summary="번호로 투표 삭제 (투표삭제 번호)")
    def delete_no(room: str, no: int):
        return {"deleted": delete_poll(room, no)}

    @app.delete("/polls/{room}", summary="최근 투표 삭제 (삭제)")
    def delete(room: str):
        return {"deleted": delete_poll(room)}

    @app.get("/users", summary="등록된 이름 목록")
    def users():
        return sorted(set(_load(USERS_FILE).values()))

    return app


async def serve_api(stop: asyncio.Event) -> None:
    api_key = os.environ.get("API_KEY", "").strip()
    if not api_key:
        print("API 꺼짐 (.env 에 API_KEY 를 넣으면 켜집니다)")
        return
    import uvicorn

    port = int(os.environ.get("API_PORT", "8000"))
    config = uvicorn.Config(make_api(api_key), host="0.0.0.0", port=port, log_level="warning")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # Ctrl+C 는 봇 본체가 처리
    print(f"API 켜짐: http://localhost:{port}/docs")
    task = asyncio.create_task(server.serve())
    await stop.wait()
    server.should_exit = True
    await task


# ============================ 게이트웨이 ============================
def log(line: str) -> None:
    if DEBUG:
        print(line)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")


UPDATE_EXIT_CODE = 3          # run_bot.sh 가 이 코드를 받으면 즉시 재시작
UPDATE_CHECK_SEC = int(os.environ.get("UPDATE_CHECK_SEC", "30"))  # GitHub 새 커밋 확인 주기(초). 서버는 300 권장


def git(*args: str) -> str:
    """봇 폴더에서 git 명령을 실행하고 출력을 돌려준다. 실패하면 빈 문자열."""
    import subprocess

    try:
        r = subprocess.run(["git", *args], cwd=HERE, capture_output=True, text=True, timeout=60)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


async def watch_updates(start_head: str, stop: asyncio.Event) -> None:
    """GitHub에 새 커밋이 올라오면 받아오고, 코드가 바뀌었으면 재시작을 요청한다."""
    auto_push = os.environ.get("AUTO_PUSH") == "1" and (HERE / "auto_push.sh").exists()
    while not stop.is_set():
        await asyncio.sleep(UPDATE_CHECK_SEC)
        # 개발 맥: 폴더에서 바뀐 파일이 있으면 자동 커밋·푸시 (.env 에 AUTO_PUSH=1)
        if auto_push and await asyncio.to_thread(git, "status", "--porcelain"):
            import subprocess

            print("변경된 파일 감지 → GitHub에 커밋·푸시")
            await asyncio.to_thread(subprocess.run, ["bash", str(HERE / "auto_push.sh")], cwd=HERE)
        await asyncio.to_thread(git, "fetch", "-q", "origin")
        behind = await asyncio.to_thread(git, "rev-list", "--count", "HEAD..@{u}")
        if behind and behind != "0":
            print(f"GitHub에 새 커밋 {behind}개 → 받아오는 중")
            await asyncio.to_thread(git, "pull", "--ff-only", "-q")
        head = await asyncio.to_thread(git, "rev-parse", "HEAD")
        if head and head != start_head:
            print(f"새 버전 감지 ({start_head[:7]} → {head[:7]}) → 재시작합니다")
            stop.set()


class WeeklySkipped(Exception):
    """이번 주 정기 투표를 진행중인 투표 때문에 건너뛰었다."""


WEEKDAY_CHARS = "월화수목금토일"  # 인덱스 = datetime.weekday() (월=0)


def weekly_schedule() -> dict:
    """정기 투표 요일·시각: '정기' 명령으로 바꾼 값이 있으면 그 값, 없으면 WEEKLY_POLL 기본값."""
    base = {"weekday": WEEKLY_POLL["weekday"], "hour": WEEKLY_POLL["hour"], "minute": WEEKLY_POLL["minute"]}
    base.update(_load(SCHEDULE_FILE).get("weekly_schedule") or {})
    return base


def _make_weekly_poll(now: datetime) -> dict | None:
    """토요일 10시대에 정기 투표를 한 번만 만든다. 만들었으면 그 투표, 아니면 None."""
    cfg = WEEKLY_POLL
    sched = weekly_schedule()
    if now.weekday() != sched["weekday"] or now.hour != sched["hour"] or now.minute != sched["minute"]:
        return None
    today = now.date().isoformat()
    marks = _load(SCHEDULE_FILE)
    if marks.get("weekly") == today:  # 오늘 이미 만듦
        return None
    # 다음 주 토요일: 오늘 이후 가장 가까운 토요일 (토요일에 만들면 +7일, 일요일에 만들면 +6일)
    ahead = (sched["weekday"] - now.weekday()) % 7 or 7
    poll_date = (now.date() + timedelta(days=ahead)).strftime("%y%m%d")
    polls = load_polls()
    if any(p["date"] == poll_date for p in polls.get(cfg["room"]) or []):
        marks["weekly"] = today
        _save(SCHEDULE_FILE, marks)
        return None
    if has_open_poll(polls, cfg["room"], now):  # 진행중인 투표가 있으면 이번 주는 건너뛴다
        marks["weekly"] = today
        _save(SCHEDULE_FILE, marks)
        raise WeeklySkipped()
    try:
        place = load_venues(now).get(poll_date) or last_place()  # 미리 정한 경기장 → 없으면 최근 장소
        poll = create_poll(cfg["room"], poll_date, place, "auto", now, desc=cfg["desc"])
    except PollError:  # 다른 방에 진행중인 투표가 있으면 이번 주는 건너뛴다
        marks["weekly"] = today
        _save(SCHEDULE_FILE, marks)
        raise WeeklySkipped()
    marks = _load(SCHEDULE_FILE)  # create_poll 이 최근 장소를 저장했으므로 다시 읽는다
    marks["weekly"] = today
    _save(SCHEDULE_FILE, marks)
    print(f"정기 투표 생성: {poll['title']} #{poll['no']}")
    return poll


REMINDER_ON = os.environ.get("REMINDER_ON") == "1"  # .env 에 REMINDER_ON=1 일 때만 알림을 보낸다
REMIND_BEFORE = timedelta(hours=1)  # 마감 1시간 전 (마감 23:00 → 22:00)
MORNING_REMIND_DAYS = (0, 1, 2)  # 월·화·수 오전에도 미응답 알림
MORNING_REMIND_HOUR = 9          # 9:00~9:59 사이에 하루 한 번 (봇이 잠깐 꺼져 있어도 이 안에 켜지면 보낸다)


def weekly_tick(now: datetime) -> tuple[str, dict | None]:
    with _STATE_LOCK:
        return _weekly_tick_unlocked(now)


def _weekly_tick_unlocked(now: datetime) -> tuple[str, dict | None]:
    """정기 투표를 확인하고 결과를 돌려준다: ('created', 투표) / ('skipped', None) / ('', None)."""
    try:
        poll = _make_weekly_poll(now)
    except WeeklySkipped:
        return "skipped", None
    return ("created", poll) if poll else ("", None)


async def send_weekly_notice(token: str, poll: dict) -> None:
    """정기 투표가 열렸다는 안내와 참석/불참 버튼을 보낸다."""
    text = (f"🗳 다음 주 정기풋살 투표가 열렸어요!\n"
            f"⚽ {poll['title']} ⚽\n"
            f"📍 장소: {poll['place']}\n"
            f"참석 여부 부탁드려요.\n\n"
            f"⏳ 마감: {fmt_deadline(poll['deadline'])}")
    await send_room_message(token, WEEKLY_POLL["room"], text, {}, vote_buttons(poll))


async def send_auto_close_notice(token: str, room: str, poll: dict) -> None:
    """자동 마감 때 방에 마감 안내와 스쿼드 링크를 보낸다 (수동 투표종료와 같은 내용)."""
    att = list(poll["attend"].values())
    text = f"🔒 '{poll['title']}' 투표를 마감했습니다.\n참석 {len(att)}명: {', '.join(att) if att else '-'}"
    if not att:
        text += "\n\n📭 참석자가 없어서 스쿼드 명단을 비웠어요."
    else:
        text += f"\n\n⚽ 팀을 자동으로 짜는 중이에요. 잠시 후 스쿼드 페이지에 반영됩니다."
    await send_room_message(token, room, text, {}, [])


def _mark_once(field: str, value: str) -> bool:
    """marks[field] 가 value 가 아니면 value 로 바꾸고 True. 이미 같으면 False (잠금 안에서 처리)."""
    with _STATE_LOCK:
        marks = _load(SCHEDULE_FILE)
        if marks.get(field) == value:
            return False
        marks[field] = value
        _save(SCHEDULE_FILE, marks)
        return True


def _add_reminded(poll_id: str) -> None:
    with _STATE_LOCK:
        marks = _load(SCHEDULE_FILE)
        marks.setdefault("reminded", []).append(poll_id)
        _save(SCHEDULE_FILE, marks)


DUES_AMOUNT = "5,000원"
DUES_ACCOUNT = os.environ.get("DUES_ACCOUNT", "").strip()  # 회비 입금 계좌 (.env, 저장소에 두지 않음)


async def maybe_send_dues(token: str, now: datetime) -> None:
    """매월 1일 9시 이후 처음 한 번, 정기 투표 방에 회비 입금 안내를 보낸다 (멘션 없음)."""
    if now.day != 1 or now.hour < 9:
        return
    if not DUES_ACCOUNT:  # .env 에 DUES_ACCOUNT 가 없으면 안내를 보내지 않는다
        return
    key = now.strftime("%Y-%m")
    if not _mark_once("dues", key):  # 이번 달에 이미 보냄 (먼저 표시해서 중복 발송을 막는다)
        return
    text = (f"💰 {now.month}월 회비 안내\n"
            f"회비: {DUES_AMOUNT}\n"
            f"입금 계좌: {DUES_ACCOUNT}\n"
            f"입금 후 확인 부탁드립니다. 감사합니다!")
    await send_room_message(token, WEEKLY_POLL["room"], text, {}, [])


async def send_weekly_skipped(token: str) -> None:
    await send_room_message(token, WEEKLY_POLL["room"],
                            "이번 주 정기 투표는 진행중인 투표가 있어서 건너뛰었어요.", {}, [])


async def send_room_message(token: str, room: str, text: str, mentions: dict, buttons: list) -> None:
    """봇이 방에 먼저 메시지를 보낸다 (/v1/bot/send_message). 멘션이 실패하면 평문으로 한 번 더 보낸다."""
    import httpx

    headers = {"Authorization": f"KakaoAK {token}", "Content-Type": "application/json"}

    def body(outputs: list, extra: dict | None = None) -> dict:
        sr = {"version": "2.0", "template": {"outputs": outputs}}
        if extra:
            sr["extra"] = extra
        return {"botGroupKey": room, "skillResponse": sr}

    async with httpx.AsyncClient() as client:
        bodies = [body([{"simpleText": {"text": text}}], {"mentions": mentions} if mentions else None)]
        for b in bodies:
            resp = await client.post("https://kapi.kakao.com/v1/bot/send_message", json=b, headers=headers)
            print("REMIND SENT:", resp.status_code, resp.text)
            try:
                ok = resp.status_code == 200 and resp.json().get("errorCount", 0) == 0
            except ValueError:
                ok = False
            if ok:
                break
        else:
            plain = {"botGroupKey": room, "skillResponse": {"version": "2.0", "template": {"outputs": [
                {"simpleText": {"text": text}}]}}}
            await client.post("https://kapi.kakao.com/v1/bot/send_message", json=plain, headers=headers)
        if buttons:  # 참석·불참 버튼은 별도 카드로
            card = {"textCard": {"description": "참석 여부를 아래 버튼으로 눌러 주세요.", "buttons": buttons}}
            resp = await client.post("https://kapi.kakao.com/v1/bot/send_message",
                                     json=body([card]), headers=headers)
            print("REMIND CARD:", resp.status_code, resp.text)


def reminder_due(now: datetime) -> list[tuple[str, dict]]:
    """지금 마감 1시간 전~마감 전 사이이고 아직 알림을 안 보낸 진행중 투표 목록 (방, 투표)."""
    marks = _load(SCHEDULE_FILE)
    sent = set(marks.get("reminded", []))
    due = []
    room = WEEKLY_POLL["room"]  # 미응답 알림은 정기 투표 방에서만 보낸다
    for p in load_polls().get(room) or []:
        if p.get("id") in sent or is_closed(p, now):
            continue
        deadline = datetime.fromisoformat(p["deadline"])
        if deadline - REMIND_BEFORE <= now < deadline:
            due.append((room, p))
    return due


def morning_reminder_due(now: datetime) -> list[tuple[str, dict]]:
    """월·화·수 9시대이면 정기 투표 방의 진행중 투표 목록 (하루 한 번만, 확인하면서 오늘 날짜를 기록한다)."""
    if now.weekday() not in MORNING_REMIND_DAYS or now.hour != MORNING_REMIND_HOUR:
        return []
    room = WEEKLY_POLL["room"]
    opened = [p for p in load_polls().get(room) or [] if not is_closed(p, now)]
    if not opened or not _mark_once("morning_reminded", now.strftime("%Y-%m-%d")):
        return []
    return [(room, p) for p in opened]


async def send_unanswered(token: str, room: str, p: dict, head: str) -> None:
    """투표 p 의 미응답 인원을 멘션해서 알린다 (참석·불참 버튼 포함). 모두 응답했으면 보내지 않는다."""
    responded = set(p["attend"].values()) | set(p["absent"].values())
    waiting = [n for n in roster_names() if n not in responded]
    if not waiting:
        return
    keys = room_key_names(room)
    mentions, shown = {}, []
    for i, n in enumerate(waiting[:15]):  # 멘션은 한 답장에 최대 15명
        k = keys.get(n)
        if k:
            tag = f"u{i}"
            mentions[tag] = {"type": "botUserKey", "id": k}
            shown.append("{{#mentions." + tag + "}}")
        else:
            shown.append(n)
    text = (f"{head}\n아직 응답하지 않은 분 {len(waiting)}명: " + ", ".join(shown)
            + f"\n⚽ {p['title']} ⚽\n참석 여부 부탁드려요.\n\n⏳ 마감: {fmt_deadline(p['deadline'])}")
    await send_room_message(token, room, text, mentions, vote_buttons(p))


async def remind_unanswered_loop(token: str, stop: asyncio.Event) -> None:
    """30초마다 확인해서 미응답 알림을 보낸다: 마감 1시간 전(투표당 한 번), 월·화·수 오전 9시(하루 한 번)."""
    while not stop.is_set():
        if REMINDER_ON:
            now = now_kst()
            for room, p in reminder_due(now):
                try:
                    _add_reminded(p["id"])  # 먼저 표시해서 중복 발송을 막는다
                    await send_unanswered(token, room, p, "⏰ 마감 1시간 전이에요!")
                except Exception as e:
                    print("미응답 알림 오류:", repr(e))
            for room, p in morning_reminder_due(now):
                try:
                    await send_unanswered(token, room, p, "☀️ 좋은 아침이에요!")
                except Exception as e:
                    print("아침 미응답 알림 오류:", repr(e))
        try:
            await asyncio.wait_for(stop.wait(), timeout=30)
        except asyncio.TimeoutError:
            pass


async def weekly_poll_loop(token: str, stop: asyncio.Event) -> None:
    """30초마다 시간을 확인해서 정기 투표를 만든다 (1분에 최소 두 번 확인하므로 놓치지 않는다)."""
    while not stop.is_set():
        try:
            kind, poll = weekly_tick(now_kst())
            if REMINDER_ON and kind == "created":
                await send_weekly_notice(token, poll)
            elif REMINDER_ON and kind == "skipped":
                await send_weekly_skipped(token)
        except Exception as e:
            print("정기 투표 오류:", repr(e))
        try:
            if REMINDER_ON:
                await maybe_send_dues(token, now_kst())
        except Exception as e:
            print("회비 안내 오류:", repr(e))
        try:
            for room, p in close_due_polls(now_kst()):  # 마감 시각이 지나면 자동 마감 + 팀 구성
                if REMINDER_ON and room == WEEKLY_POLL["room"]:
                    await send_auto_close_notice(token, room, p)
        except Exception as e:
            print("자동 마감 오류:", repr(e))
        try:
            await asyncio.wait_for(stop.wait(), timeout=30)
        except asyncio.TimeoutError:
            pass


def purge_old_public_images() -> None:
    """예전 방식(추측 가능한 이름)으로 올라간 이미지를 지운다. 실패해도 봇은 계속 돈다."""
    names = ["grade_sheet.png", "ledger_all.png"] + [f"ledger_{k}.png" for k in ("회비", "지각", "노쇼", "이자", "지출")]
    for n in names:
        try:
            (SQUAD_PUBLISH_DIR / n).unlink(missing_ok=True)
        except OSError as e:
            print("예전 공개 이미지 삭제 실패:", n, repr(e))


async def main() -> int:
    import websockets

    token = os.environ.get("BOT_TOKEN")
    if not token:
        sys.exit('BOT_TOKEN 환경변수가 없습니다. .env 파일이나 export BOT_TOKEN="봇 인증 토큰" 으로 설정하세요.')

    start_head = git("rev-parse", "HEAD")
    fix_open_deadlines(now_kst())  # 생성일 기준 마감 (진행중 투표 한 번 보정)
    pull_squad()  # 봇을 켤 때마다 스쿼드 레포를 최신으로
    purge_old_public_images()
    print(f"봇 시작 (버전 {start_head[:7] or '알수없음'})")
    stop = asyncio.Event()
    if start_head:
        asyncio.create_task(watch_updates(start_head, stop))
    api_task = asyncio.create_task(serve_api(stop))
    weekly_task = asyncio.create_task(weekly_poll_loop(token, stop))
    grade_task = asyncio.create_task(grade_sync_loop(stop))
    year_task = asyncio.create_task(ledger_year_loop(stop))
    reminder_task = asyncio.create_task(remind_unanswered_loop(token, stop))

    retry = 1
    while not stop.is_set():
        try:
            await run_gateway(websockets, token, stop)
            retry = 1
        except Exception as e:  # 연결 끊김 등 → 잠시 후 재접속
            if stop.is_set():
                break
            print(f"연결 끊김: {e!r} → {retry}초 후 재접속")
            await asyncio.sleep(retry)
            retry = min(retry * 2, 60)
    await api_task
    await weekly_task
    await reminder_task
    return UPDATE_EXIT_CODE


async def run_gateway(websockets, token: str, stop: asyncio.Event) -> None:
    async with websockets.connect(GW_URL) as ws:
        hello = json.loads(await ws.recv())
        await ws.send(json.dumps({"op": 2, "d": {"token": token}}))
        await ws.recv()
        print("게이트웨이 연결 성공")

        interval = hello["d"]["heartbeat_interval"] / 1000
        hb = asyncio.create_task(heartbeat(ws, interval))
        closer = asyncio.create_task(close_on(stop, ws))
        try:
            async for raw in ws:
                event = json.loads(raw)
                if event.get("t") != "MESSAGE_CREATE":
                    continue
                d = event["d"]
                log("RAW " + json.dumps(event, ensure_ascii=False))
                user_key = d.get("botUserKey", "unknown")
                room = d.get("botGroupKey", "default")
                content = d.get("content", "")
                print(f"RECV {user_key[-6:]}: {content}")
                result = None
                try:
                    # 팀짜기처럼 오래 걸리는 작업(git push 등)이 연결 유지를 막지 않도록 별도 스레드에서 처리
                    result = await asyncio.to_thread(handle, content or "", user_key, room)
                except Exception as e:  # 명령 처리 오류가 봇 전체를 멈추지 않도록
                    print("ERROR:", repr(e))
                    result = ("처리 중 오류가 발생했어요.", [])
                if result and d.get("callbackToken"):
                    await reply(token, d["callbackToken"], *result)
        finally:
            hb.cancel()
            closer.cancel()
        if not stop.is_set():
            raise ConnectionError("게이트웨이가 연결을 닫음")


async def close_on(stop: asyncio.Event, ws) -> None:
    await stop.wait()
    await ws.close()


async def heartbeat(ws, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        await ws.send(json.dumps({"op": 1}))


PENDING_MENTIONS = None  # 멘션 답장 준비 (미응답 명령이 설정, reply 가 사용 후 비움)
PENDING_IMAGE = None  # 이미지 답장 준비 (등급시트가 설정, reply 가 사용 후 비움)


async def reply(token: str, callback_token: str, text: str, buttons: list) -> None:
    """답장을 보낸다. 멘션 답장은 텍스트를 먼저 보내고, 버튼이 있으면 카드를 따로 보낸다.
    버튼 카드는 거부되면 텍스트로 다시 보낸다."""
    global PENDING_MENTIONS
    pending, PENDING_MENTIONS = PENDING_MENTIONS, None
    import httpx

    headers = {"Authorization": f"KakaoAK {token}", "X-Bot-Callback-Token": callback_token}

    def body_of(outputs: list) -> dict:
        return {"skillResponse": {"version": "2.0", "template": {"outputs": outputs}}}

    async def send_first_ok(client, bodies: list) -> None:
        for body in bodies:
            resp = await client.post(CALLBACK_URL, json=body, headers=headers)
            print("SENT:", resp.status_code, resp.text)
            log("SENT " + json.dumps({"status": resp.status_code, "resp": resp.text, "body": body}, ensure_ascii=False))
            try:
                ok = resp.status_code == 200 and resp.json().get("errorCount", 0) == 0
            except ValueError:
                ok = False
            if ok:
                return

    async with httpx.AsyncClient() as client:
        image = globals().get("PENDING_IMAGE")  # 이미지만 보내는 답장 (등급시트)
        globals()["PENDING_IMAGE"] = None
        if image:
            await send_first_ok(client, [body_of([{"simpleImage": {"imageUrl": image["url"], "altText": image["alt"]}}])])
            return
        if pending:  # 멘션 답장 → 실패하면 이름만 적힌 평문 답장
            mention_body = {"skillResponse": {"version": "2.0",
                                              "template": {"outputs": [{"simpleText": {"text": pending["text"]}}]},
                                              "extra": {"mentions": pending["mentions"]}}}
            await send_first_ok(client, [mention_body, body_of([{"simpleText": {"text": pending["plain"]}}])])
            if buttons:  # 참석·불참 버튼은 별도 카드로
                card_text = pending.get("card", "아래 버튼을 눌러 주세요.")
                await send_first_ok(client, [body_of([{"textCard": {"description": card_text, "buttons": buttons}}]),
                                             body_of([{"simpleText": {"text": card_text}}])])
            return

        bodies = [body_of([{"simpleText": {"text": text}}])]
        if buttons:
            card = {"textCard": {"description": text[:400], "buttons": buttons}}
            bodies.insert(0, body_of([card]))
        await send_first_ok(client, bodies)

if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("\n봇을 종료합니다.")
