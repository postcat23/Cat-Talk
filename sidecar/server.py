"""Cat-Talk 사이드카: stdin/stdout JSON 라인으로 upstream ChatService/Store를 노출한다.

dispatch/request/poll/close는 src/bongo_chat/desktop.py의 Controller에서 Qt·updates·
notifications·merger를 뺀 포팅이다. worker는 run_worker를 기본 아바타 글루(default_avatar)로 감싸 spawn한다.
요청: {"id": <int>, "args": {"action": "...", ...}}  응답: {"id": <int>, "result": {...}}
"""
from collections import OrderedDict, deque
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import queue
import re
import sqlite3
import sys
import threading
import time
from uuid import uuid4

# spawn 자식도 이 모듈을 재import하므로 경로 설정은 모듈 최상단에 둔다.
# PyInstaller 번들(prod)은 bongo_chat을 번들 안에 넣으므로 소스 트리의 src/를 쓰지 않는다(D-036).
if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bongo_chat.profiles import steam_profile_uri
from bongo_chat.protocol import is_meow_message
from bongo_chat.reactions import png
from bongo_chat.service import ChatService, NOTIFICATION_KEYS
from bongo_chat.worker import unavailable
from default_avatar import run_worker_with_default
from invite_view import INVITE_ID, InviteView
from volatile_store import VolatileStore
import warns as warn_model
import playlist as pl_model
import worker_guard
from play_tally import praise_tally, warn_tally
from diag import enable_faulthandler, mark

MAX_REQUEST = 32768
# 렌더러로 보내지 않는 worker 프로필 키: Steam 차단 판정(D-033), 경고·칭찬 멤버 데이터 원문(D-052·1.0.8 — 집계값 warns·praises만
# 보낸다), 플리 원문(D-053 — 검증한 합집합 playlist만 보낸다)
INTERNAL_PROFILE_KEYS = {"steam_blocked", "cattalk_warns", "cattalk_wanted", "cattalk_praise", "cattalk_praised", "cattalk_pl"}
CATTALK_ID = "cattalk-"     # 경고·칭찬·플리 멤버 데이터 쓰기 명령 id 접두(채팅 send 명령과 결과를 가른다)
PLAYLIST_OPS = ("pl_add", "pl_remove")
MAX_PLAYLIST_EVENTS = 32     # 렌더러가 아직 받아 가지 않은 추가 알림 상한
# 플리 재입장 복원(사용자 명세, 2026-11-18): 멤버가 로비에 (다시) 보인 뒤 이 시간 안에 생긴 곡은 알리지 않는다 — 재입장 복원으로
# 다시 올라온 곡과 입장 직후 동기화. 복원은 입장 뒤 1~3초 안에 끝난다(입장 직후 이 시간 안에 새로 넣은 곡도 알림 없이 목록에만 들어간다)
PL_SETTLE = 10.0
PL_RESTORE_TRIES = 3        # 한 번 입장에서 복원 쓰기를 다시 보내는 상한(연결이 바뀌는 중 실패 등)
PL_MEMORY_LOBBIES = 32      # 기억해 두는 로비 수 상한(오래된 것부터 잊는다)
WARN_OP_RETRY = 5.0          # 같은 정리 쓰기를 다시 보내기 전 기다리는 시간(프로필에 반영되기 전 중복 방지)
CONSUME_OPS = ("consume", "praise_consume")   # 발동 뒤 내 항목 정리(경고·칭찬). 표식 유예(MARKER_GRACE)는 play_tally에 있다
# worker 교체(D-051): worker가 '게임이 꺼졌는데 이 프로세스가 아직 Steam에 Bongo Cat으로 잡혀 있다'고 알리면(steam_released,
# 1.0.9부터 그때만 — D-057) stop을 걸고 스스로 끝나기를 기다리는 상한. 그 worker는 교체 대기 중이라 곧 끝난다. 넘기면 terminate한다.
WORKER_RETIRE_GRACE = 5.0
# 교체가 아닌 worker 종료(크래시·강제 종료) 뒤 새 worker를 띄우기까지. 업스트림이 같은 프로세스에서 재시도하는 간격(3초)과 같다.
WORKER_RESPAWN_DELAY = 3.0
# 안전망 재생성 백오프(1.0.9, 사용자 명세): 60초 안에 이미 3번 다시 띄웠으면 다음은 5→10→20초…(최대 60초)를 두고 띄운다.
# worker가 60초 살아 있으면 처음으로 돌린다. 정상 교체(게임 종료·계약 갱신)는 한 번씩이라 걸리지 않는다 — 1.0.8까지의 로그오프 교체
# 루프(0.5초마다, 2026-11-18 21분에 2,255개) 같은 반복만 막는다.
WORKER_SWAP_WINDOW = 60.0
WORKER_SWAP_LIMIT = 3
WORKER_BACKOFF_START = 5.0
WORKER_BACKOFF_MAX = 60.0
WORKER_STABLE_RESET = 60.0
# terminate 뒤 실제 종료 확인(1.0.9): 기다림을 늘려 가며 최대 3번. 합 4초 — 종료 정리(join 3초 + 이것)가 Electron의 8초 안에 든다
WORKER_TERMINATE_WAITS = (1.0, 1.0, 2.0)
# 아바타 PNG는 view에 싣지 않고 id만 보낸다(600ms 폴링마다 수십 KB×참여자×2가 되는 것을 막는다).
# 메모리에만 두고 렌더러가 avatars 액션으로 한 번씩 받아 간다.
MAX_AVATARS = 256
MAX_AVATAR_REQUEST = 64
# bongo_chat.localization.LANGUAGES 사본 — 그 모듈은 PySide6를 import해 사이드카에서 쓸 수 없다.
LANGUAGES = ("system", "ko", "en")
# upstream desktop.py Controller.request와 동일한 9개. 그 외(invalid_query·invalid_setting·
# account_changed·invalid_merge_limit·request_too_large 포함)는 request_failed로 접힌다.
ALLOWED_ERRORS = {
    "connection_changed", "development_limit_50", "control_character", "storage_failed_before_send",
    "legal_unavailable", "invalid_steam_id", "steam_profile_unavailable", "steam_profile_failed",
    "block_unavailable", "warn_unavailable", "warn_command",
    # 칭찬(1.0.8, 경고의 거울): 대상이 지금 로비에 없음 등 / '@이름 칭찬!'이 채팅 경로로 옴(정상이면 안 옴)
    "praise_unavailable", "praise_command", "praise_self",
    # 플리(D-053): 추가·삭제를 보낼 수 없음 / 보이는 로비 목록에 이미 있음 / 내 목록이 10개 / '/플리'가 채팅 경로로 옴(정상이면 안 옴)
    "playlist_unavailable", "playlist_remove_unavailable", "playlist_exists", "playlist_full", "playlist_command",
}
# Cat-Talk 드로어 전용 설정(upstream 화이트리스트 밖): key -> (기본값, 검증). 창 배치는 window-state.json이 맡는다.
UI_SETTINGS = {
    "chat_opacity": (100, lambda value: type(value) is int and 20 <= value <= 100),
    "presence_notices": (True, lambda value: type(value) is bool),
    "clear_cats": (False, lambda value: type(value) is bool),
    "auto_open_chest": (False, lambda value: type(value) is bool),
    # 드로어 '플레이 > 경고'(기본 켜기). 렌더러만 읽는다 — 끄면 내 화면의 노란 카드·전단과 내 '@경고!' 입력만 멈추고,
    # 집계·발동·처형 정리(consume)는 그대로 돈다(다른 사용자 화면에 영향 없음)
    "play_warn": (True, lambda value: type(value) is bool),
    # 드로어 '플레이 > 칭찬'(1.0.8, 기본 켜기). 경고와 같은 성격 — 끄면 내 화면의 별 표시·칭찬 도장과 내 '@칭찬!' 입력만 멈춘다
    "play_praise": (True, lambda value: type(value) is bool),
    # 드로어 '플레이 > 이벤트 모션'(1.0.10, 기본 켜기). 렌더러만 읽는다 — 끄면 트리거 문구가 와도 내 화면에 효과를 띄우지 않는다(로컬 발동)
    "play_event": (True, lambda value: type(value) is bool),
}
# 렌더러가 알리는 공개수배 전단·칭찬 도장(1.0.8) 처리 결과(진단 로그 전용, 결과 코드만): 끝까지 재생 / 같은 대상과 묶여 생략 /
# 플레이 > 경고(칭찬) 꺼짐 / 가려진 채 1분 지남 / 대상이 목록에 없음
WANTED_DISPLAY = ("shown", "coalesce", "off", "expired", "absent")
NOT_WIRED = {
    "merge_connect", "merge_start", "merge_stop", "merge_acknowledge", "merge_maximum", "merge_group",
    "legal", "check_updates", "restart_update", "update_permission",
}
# Steam 개인 계정 steamID64의 기준값(universe 1·type 1·instance 1, account id 0).
# 교환 제안 페이지의 partner는 steamID64 - 기준값, 곧 32비트 account id다.
STEAM_ID64_BASE = 76561197960265728


def steam_trade_uri(service, steam_id, context):
    """Steam 앱에서 여는 교환 요청 페이지 URI. 대상 검증은 프로필 열기(service.profile_uri)와 같은 순서·같은 에러다.

    형식(bongo_chat.profiles와 같은 숫자·64비트 규칙)이 아니거나 기준값 미만이면 invalid_steam_id,
    연결 context가 바뀌었거나 현재 참여자가 아니면 steam_profile_unavailable. upstream은 호출만 한다.
    교환은 전용 steam:// 딥링크가 없어 https 페이지를 steam://openurl/로 감싼다(프로필처럼 Steam 클라이언트에서 열린다).
    """
    if (not isinstance(steam_id, str)
            or re.fullmatch(r"[1-9][0-9]{0,19}", steam_id) is None
            or not STEAM_ID64_BASE <= int(steam_id) <= (1 << 64) - 1):
        raise ValueError("invalid_steam_id")
    if context != service.context() or steam_id not in service.profile_targets():
        raise ValueError("steam_profile_unavailable")
    return f"steam://openurl/https://steamcommunity.com/tradeoffer/new/?partner={int(steam_id) - STEAM_ID64_BASE}"


def diag_code(value):
    """진단 표식에 싣는 코드 값: 40자 이하 ASCII 영숫자·밑줄만 그대로, 아니면 '?'(worker가 보낸 값도 다시 거른다)."""
    if isinstance(value, str) and value and len(value) <= 40 and value.isascii() and value.replace("_", "").isalnum():
        return value
    return "?"


# 참여자 닉네임 덮어쓰기(D-032): 업스트림 범용 KV(settings)를 계정 네임스페이스 키로 쓴다(upstream 무수정).
# 값은 {steam_id: name} JSON이고 재실행·로비 이동 뒤에도 남는다. 이름은 앞뒤 공백 제거 후 15자(코드 포인트) 이하.
NICKNAME_MAX = 15


def nickname_key(account):
    return f"nicknames:{account}"


# 게임 고양이 숨김 목록(D-033 3단계)에 넣는 Steam ID 형식(bongo_chat.profiles의 정규 uint64 문자열 규칙과 같은 숫자 모양).
# 목록은 게임 폴더 파일의 한 줄씩이 되므로 다른 문자가 섞이지 않게 거른다.
STEAM_ID64_TEXT = re.compile(r"[1-9][0-9]{0,19}")


def data_dir():
    """데이터 폴더. Electron main이 CATTALK_DATA로 넘긴다(창 상태·패처 백업과 같은 폴더, D-041).
    없으면(사이드카 단독 실행) main과 같은 기본값 %LOCALAPPDATA%\\CatTalk — 전에는 CatTalk-dev였고 옮기지 않는다."""
    configured = os.environ.get("CATTALK_DATA")
    if configured:
        return Path(configured)
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CatTalk"


class Sidecar:
    def __init__(self, data, offline=False, read_only=False):
        # D-003: 채팅 계열은 인메모리(종료 시 소멸), settings만 디스크.
        started = time.monotonic()
        self.store = VolatileStore(data / "settings.sqlite3")
        self.service = ChatService(self.store)
        mark("db_open", seconds=round(time.monotonic() - started, 3))
        self.diag_state = None   # 마지막으로 남긴 (state, notice, lobby_verified, send_enabled) — 바뀔 때만 표식
        self.known_accounts = set()
        self.avatar_images = OrderedDict()   # id -> data URI
        self.default_avatar = None   # (id, data URI): 게임 기본 고양이. 아바타 미해결 시 렌더러 플레이스홀더
        self.incoming_count = 0   # 수락된 타인 메시지 누적 수. 렌더러가 증가를 보고 알림을 판단한다
        self.steam_hidden = set()   # Steam '모든 대화 차단'한 사람(D-033 2단계). 앱 차단 목록(service.blocked)과 별개
        self.steam_hidden_account = ""
        # Steam '모든 대화 차단'한 사람 전체(worker 열거, D-040). 게임 고양이 숨김 목록에만 쓴다. None = 열거 실패(또는 아직 모름)
        self.steam_ignored = None
        self.steam_ignored_account = ""   # 전체 목록 응답(성공·실패)을 받은 계정
        self.hidden_pushed = None   # main에 마지막으로 알린 게임 고양이 숨김 목록(D-033 3단계). 이번 실행에서 아직 없으면 None
        # 호환 상태(1.0.8 ②): worker가 판정을 마친 상태의 (빌드, 모르는 기능, 멈춘 게이트). main이 원격 매니페스트를 언제 받을지 정한다
        self.compat_status = None
        self.compat_pushed = None
        self.worker = None
        self.read_only = read_only
        self.retire_by = None   # 교체를 요청한 worker를 끝내는 중이면 강제 종료 기한(monotonic). 끝나면 새 worker를 띄운다
        self.respawn_at = None   # 지난 worker가 끝났고 새 worker를 띄울 시각(monotonic) — 크래시 지연·안전망 백오프
        # worker 생명주기(1.0.9, D-057): 이 사이드카가 어떻게 끝나든 worker도 끝내는 잡(첫 spawn 때 만든다), worker PID 기록
        # (다음 시작 때 남은 것 정리), 안전망 백오프(최근 재생성 시각·단계·지금 worker를 띄운 시각)
        self.job = None
        self.registry = worker_guard.WorkerRegistry(data / worker_guard.REGISTRY_NAME)
        self.respawn_times = deque()
        self.backoff_level = 0
        self.spawned_at = 0.0
        # 경고·공개수배(D-052)와 칭찬(1.0.8, 경고의 거울): 로비 멤버 데이터 집계·발동(play_tally.PlayTally — 같은 상태 기계).
        # 원문은 worker가 멤버 프로필(cattalk_warns·cattalk_wanted / cattalk_praise·cattalk_praised)에 싣는다
        self.warn = warn_tally()
        self.praise = praise_tally()
        self.warn_ops = {}         # 진행 중인 cattalk 쓰기(경고·칭찬·플리): 명령 id → (op 키, 보낸 시각, op)
        # 플리 공유(D-053): 지금 로비 멤버의 cattalk.pl(검증한 [(영상, 시각)]), 렌더러가 다음 view에서 한 번 받아 갈 추가 알림,
        # 추가 알림 기준(로비별, 멤버마다 마지막으로 본 영상 집합 — 처음 보는 멤버의 기존 곡은 알리지 않는다), 쓰기 실패 코드
        self.pl_members = {}
        self.pl_events = []
        self.pl_base_lobby = None
        self.pl_known = {}
        self.pl_failed = []
        # 재입장 복원(사용자 명세, 2026-11-18): 계정:로비 ID → 그 로비의 내 곡 [(영상, 시각)]. 앱 실행 중 메모리에만 둔다(디스크에 안 씀).
        # 지금 있는 로비(계정:로비, 로비 밖이면 None), 이번 입장에서 복원 판정이 남았는지, 복원이 필요했던 입장의 키(내 목록이 채워지기 전까지
        # 기억을 빈 값으로 덮지 않는다 — 복원이 늦거나 실패해도 다음 재입장에 다시 복원), 이번 입장의 복원 시도 수,
        # 멤버를 이번에 처음 본 때(monotonic — PL_SETTLE 판정)
        self.pl_memory = OrderedDict()
        self.pl_present = None
        self.pl_entry = False
        self.pl_hold = None
        self.pl_restore_tries = 0
        self.pl_seen_at = {}
        # 친구 목록·캣톡 초대(feat/lobby-invite 2인 실측 베타): worker 글루(steam_invite)가 보낸 상태와 main으로 보낼 입장 열기 알림
        self.invite = InviteView()
        self.chat_blocks_sent = None   # worker에 마지막으로 보낸 (계정, 앱 차단 목록) — 같은 로비 P2P 채팅(2026-12-28). 새 worker면 비운다
        self.closed = False
        self.last_prune = time.monotonic()
        self.context = mp.get_context("spawn")
        self.commands = self.context.Queue(maxsize=64)
        self.events = self.context.Queue(maxsize=2048)
        self.stop = self.context.Event()
        if offline:
            self.service.update(unavailable("offline"))
        else:
            self.reap_leftover_workers()
            self.spawn_worker()

    def reap_leftover_workers(self):
        """시작 때 이전 실행이 남긴 worker를 끝낸다(1.0.9, D-057). 1.0.9+는 PID 기록으로, 설치본은 1.0.8 이하 고아도
        시그니처(같은 실행 파일 + worker 실행 인자 + 부모 없음)로. 개발 실행은 기록으로만(임의 Python 프로세스는 건드리지 않는다)."""
        legacy = sys.executable if getattr(sys, "frozen", False) else None
        try:
            counts = worker_guard.reap_leftovers(self.registry.path, legacy)
        except Exception as exc:   # 정리 실패가 사이드카 시작을 막지 않는다
            mark("worker_reap_failed", error=type(exc).__name__)
            return
        if any(counts.values()):
            mark("worker_reap", **counts)

    def spawn_worker(self):
        # worker마다 stop을 새로 둔다(교체할 worker만 멈춘다). 큐는 이어 쓴다: 옛 worker는 정상 종료로 끝나 큐를 깨끗이 놓고,
        # 남은 명령은 새 worker가 연결 context 불일치로 failed 처리한다(업스트림이 같은 프로세스에서 재시도할 때와 같다).
        # render_avatars=True: 디코딩은 worker가 검증된 채팅 준비를 publish한 뒤에 시작한다.
        self.stop = self.context.Event()
        self.chat_blocks_sent = None   # 새 worker는 앱 차단 목록을 모른다 — 다시 보낸다(update_chat_blocks)
        self.worker = self.context.Process(target=run_worker_with_default,
            args=(self.commands, self.events, self.stop, self.read_only, True), daemon=True)
        self.worker.start()
        self.spawned_at = time.monotonic()
        mark("worker_spawn", pid=self.worker.pid)
        self.guard_worker(self.worker.pid)

    def guard_worker(self, pid):
        """1.0.9(D-057): 새 worker를 이 사이드카의 잡에 넣고(사이드카가 어떻게 끝나든 OS가 worker도 끝낸다) PID를 기록한다.
        잡을 못 만들거나 못 넣어도 worker는 돈다 — worker 쪽 부모 감시가 두 번째 겹이다."""
        if self.job is None:
            self.job = worker_guard.WorkerJob.create()
        if self.job is not None and not self.job.assign(pid):
            mark("worker_job_assign", ok=False)
        self.registry.record(pid)

    def retire_worker(self):
        """교체를 요청한 worker(게임이 꺼졌는데 Steam에 Bongo Cat으로 잡혀 있음 — 1.0.9 worker는 그때만 요청한다)와 계약 갱신 때
        worker를 끝낸다. Steam은 그 프로세스가 끝나야 Bongo Cat '실행 중'을 푼다(D-019). stop만 걸고 기다린다 — worker는 교체
        대기(stop.wait) 중이라 곧 끝난다. 새 worker는 tend_worker가 띄운다."""
        if self.closed or self.worker is None or self.retire_by is not None or not self.worker.is_alive():
            return
        mark("worker_retire", pid=self.worker.pid)
        self.stop.set()
        self.retire_by = time.monotonic() + WORKER_RETIRE_GRACE

    def tend_worker(self):
        """worker 교체(게임 종료 = steam_released, 계약 갱신)와 예기치 않은 종료 뒤 재시작을 맡는다. poll마다 부른다(메인 스레드라
        짧게 끝낸다). 1.0.9(D-057): 다시 띄우기 전 안전망 백오프(respawn_delay), terminate 뒤 실제 종료 확인(end_worker),
        끝난 worker의 PID 기록 정리. 새 worker를 띄우지 못하면(OSError 등) 사이드카는 살려 두고 WORKER_RESPAWN_DELAY 뒤 다시 띄운다."""
        if self.closed or self.worker is None:
            return
        now = time.monotonic()
        if self.respawn_at is not None:   # 지난 worker는 끝났고 새 worker를 기다리는 중(크래시 지연·백오프·spawn 실패)
            if now >= self.respawn_at:
                self.respawn_at = None
                self.respawn()
            return
        if self.worker.is_alive():
            if self.retire_by is None or now < self.retire_by:
                if self.backoff_level and now - self.spawned_at >= WORKER_STABLE_RESET:
                    self.backoff_level = 0   # 60초 살아 있으면 안전망을 처음으로(사용자 명세)
                    mark("worker_backoff_reset")
                return
            self.end_worker()
            mark("worker_terminated", pid=self.worker.pid)
            # 쓰는 도중 끊긴 프로세스는 큐를 망가뜨릴 수 있어 새 큐로 바꾼다(남은 이벤트는 이번 poll에서 이미 비웠다)
            self.replace_queues()
        retired = self.retire_by is not None
        self.retire_by = None
        if retired:
            mark("worker_retired", pid=self.worker.pid, exitcode=self.worker.exitcode)
        else:
            # 교체가 아닌 종료(크래시·강제 종료 등): 지금처럼 끊김을 알리고, 잠시 뒤 새 worker로 다시 연결한다
            mark("worker_stopped", exitcode=self.worker.exitcode)
            try:
                self.service.update(unavailable("worker_stopped"))
            except (sqlite3.Error, OSError):
                self.service.storage_error = True
        if not self.worker.is_alive():
            self.registry.forget(self.worker.pid)   # 끝내지 못한 worker는 기록을 남긴다 — 다음 시작 때 정리
        delay = self.respawn_delay(now, 0.0 if retired else WORKER_RESPAWN_DELAY)
        if delay > 0:
            self.respawn_at = now + delay
        else:
            self.respawn()

    def respawn(self):
        self.respawn_times.append(time.monotonic())
        try:
            self.spawn_worker()
        except Exception as exc:
            mark("worker_spawn_failed", error=type(exc).__name__)
            self.respawn_at = time.monotonic() + WORKER_RESPAWN_DELAY

    def respawn_delay(self, now, base):
        """안전망 재생성 백오프(1.0.9, 사용자 명세): 최근 60초 안에 이미 3번 다시 띄웠으면 5→10→20초…(최대 60초)를 둔다.
        한 번 걸리면 지연이 길어져 60초 창이 비어도 단계를 유지하고, worker가 60초 살아 있을 때만 처음으로 돌아간다(tend_worker).
        base = 원래 지연(교체 0초, 크래시 3초)."""
        while self.respawn_times and now - self.respawn_times[0] > WORKER_SWAP_WINDOW:
            self.respawn_times.popleft()
        if self.backoff_level == 0 and len(self.respawn_times) < WORKER_SWAP_LIMIT:
            return base
        delay = min(WORKER_BACKOFF_START * 2 ** self.backoff_level, WORKER_BACKOFF_MAX)
        self.backoff_level += 1
        mark("worker_respawn_backoff", delay=delay, recent=len(self.respawn_times))
        return max(base, delay)

    def end_worker(self):
        """terminate 뒤 실제로 끝났는지 확인한다(1.0.9). 남아 있으면 기다림을 늘려 다시 terminate하고(최대 3번) 표식을 남긴다.
        끝내지 못하면 False — 그 worker의 PID 기록은 남겨 다음 시작 때 정리하고, 이 사이드카가 끝나면 잡이 끝낸다."""
        for attempt, wait in enumerate(WORKER_TERMINATE_WAITS, 1):
            self.worker.terminate()  # 이 앱의 자식 worker만. 게임 프로세스는 건드리지 않는다.
            self.worker.join(wait)
            if not self.worker.is_alive():
                if attempt > 1:
                    mark("worker_terminate_retry", pid=self.worker.pid, attempts=attempt)
                return True
        mark("worker_terminate_failed", pid=self.worker.pid)
        return False

    def update_warns(self):
        """경고·공개수배(D-052)와 칭찬(1.0.8) 집계. 종류마다 같은 상태 기계(play_tally.PlayTally)가 대상별 총횟수를 세고,
        THRESHOLD에 닿은 대상의 발동을 한 번 띄우고, 내 항목 정리(consume) 쓰기를 worker로 보낸다."""
        state = self.service.state
        queue = lambda op: self.queue_cattalk(op, self.service.context())   # noqa: E731 — 두 종류가 같은 큐를 쓴다
        self.warn.update(state, queue)
        self.praise.update(state, queue)

    def update_playlist(self):
        """플리 공유(D-053). 로비 전원의 cattalk.pl을 검증해 두고, 이미 본 멤버의 목록에 새 영상이 생기면 추가 알림을 쌓는다.
        켜질 때·로비를 옮길 때·멤버를 처음 볼 때 이미 있던 곡은 기준으로만 삼는다(지각 입장자도 지금 목록은 받되 알림은 없다).
        멤버가 나가면 Steam이 그 값을 지우므로 기준에서도 뺀다(다시 들어오면 그때 값이 새 기준).
        멤버가 로비에 (다시) 보인 뒤 PL_SETTLE 안에 생긴 곡도 알리지 않는다(재입장 복원으로 다시 올라온 곡 — 내 화면·남의 화면 모두).
        내 곡은 로비별로 기억해 두고, 같은 로비에 다시 들어왔는데 Steam이 내 목록을 비워 주면 기억한 곡을 다시 쓴다(remember_playlist)."""
        state = self.service.state
        account, lobby = state.get("account", ""), state.get("lobby", "")
        members = set(state.get("members") or [])
        if not (account and lobby and state.get("lobby_verified")):
            self.pl_members = {}
            self.pl_present = None   # 로비 밖: 다음 입장 때 모두를 다시 처음 보는 것으로 하고 복원을 판정한다
            self.pl_seen_at = {}
            return
        now = time.monotonic()
        if self.pl_base_lobby != lobby:
            self.pl_base_lobby, self.pl_known, self.pl_events = lobby, {}, []
        key = f"{account}:{lobby}"
        if self.pl_present != key:
            self.pl_present, self.pl_entry, self.pl_restore_tries = key, True, 0
        for uid in members:
            self.pl_seen_at.setdefault(uid, now)
        for uid in [uid for uid in self.pl_seen_at if uid not in members]:
            del self.pl_seen_at[uid]
        current = {}
        for uid, profile in (state.get("profiles") or {}).items():
            if uid in members and isinstance(profile, dict) and "cattalk_pl" in profile:
                current[uid] = pl_model.parse(profile.get("cattalk_pl"))
        for uid, entries in current.items():
            known = self.pl_known.get(uid)
            if known is not None and now - self.pl_seen_at.get(uid, now) >= PL_SETTLE:
                for video, t in entries:
                    if video not in known:
                        self.pl_events.append({"id": f"{lobby}:{uid}:{video}:{t}", "video": video, "by": uid})
                del self.pl_events[:-MAX_PLAYLIST_EVENTS]
            self.pl_known[uid] = {video for video, _ in entries}
        for uid in [uid for uid in self.pl_known if uid not in members]:
            del self.pl_known[uid]
        self.pl_members = current
        self.remember_playlist(key, current.get(account))

    def remember_playlist(self, key, mine):
        """재입장 복원(사용자 명세, 2026-11-18). mine = Steam이 준 이 로비의 내 곡(아직 못 읽었으면 None).
        입장 직후 한 번: 내 목록이 비었고 이 로비에서 기억한 곡이 있으면 원래 등록 시각 그대로 다시 쓰는 명령을 보낸다(worker도 비었을 때만 쓴다).
        그 밖에는 지금 내 목록을 기억한다(지운 곡은 기억에서도 빠진다). 복원이 필요했던 입장에서는 내 목록이 채워지기 전까지 기억을
        빈 값으로 덮지 않는다(복원이 늦거나 PL_RESTORE_TRIES번 모두 실패해도 다음 재입장에 다시 복원한다)."""
        if mine is None:
            return
        if self.pl_entry:
            self.pl_entry = False
            saved = self.pl_memory.get(key)
            if not mine and saved:
                self.pl_hold = key
                if self.pl_restore_tries < PL_RESTORE_TRIES:
                    self.pl_restore_tries += 1
                    if self.queue_cattalk({"op": "pl_restore", "entries": [[video, t] for video, t in saved]}, self.service.context()):
                        mark("playlist_restore", entries=len(saved), attempt=self.pl_restore_tries)   # 개수만(영상 ID·로비는 남기지 않는다)
                    else:
                        self.pl_entry = True   # 큐가 가득 찼으면 다음 틱에 다시
                return
        if self.pl_hold == key and not mine:
            return
        self.pl_hold = None
        self.pl_memory[key] = list(mine)
        self.pl_memory.move_to_end(key)
        while len(self.pl_memory) > PL_MEMORY_LOBBIES:
            self.pl_memory.popitem(last=False)

    def playlist_visible(self):
        """플리를 보여 줄 멤버(D-053, 사용자 결정 — 차단한 사람의 곡은 내 화면에서 뺀다): 지금 로비 멤버 − 앱 차단 − Steam 차단.
        앱 차단 목록을 아직 못 읽었으면 나만(업스트림이 상대 대화를 보류하는 것과 같은 단계)."""
        state = self.service.state
        members = set(state.get("members") or [])
        if not state.get("lobby_verified"):
            return set()
        blocked = self.service.blocked
        if blocked is None:
            return members & {state.get("account", "")}
        return members - set(blocked) - self.steam_hidden

    def invite_hidden(self):
        """친구 목록·받은 초대에서 뺄 사람(사용자 명세 — 차단 사용자 제외): 앱 차단 ∪ Steam 차단. 앱 차단 목록을 아직 못 읽었으면 None
        (목록을 비운다 — 업스트림이 상대 대화를 보류하는 것과 같은 단계)."""
        blocked = self.service.blocked
        return None if blocked is None else set(blocked) | self.steam_hidden

    def update_chat_blocks(self):
        """같은 로비 P2P 채팅(사용자 결정 2026-12-28 — 차단한 사람의 P2P는 받지 않는다): worker에 지금 계정의 앱 차단 목록을 보낸다.
        Steam 차단은 worker가 직접 본다. 바뀔 때와 worker를 새로 띄운 뒤에만 보낸다. 목록을 아직 못 읽었으면 보내지 않는다 —
        worker는 목록이 올 때까지 같은 로비 P2P를 아무에게서도 받지 않는다. 큐가 차면 다음 poll에 다시 보낸다."""
        service = self.service
        account = service.state.get("account", "")
        if self.closed or not account or service.blocked is None or service.block_account != account:
            return
        ids = sorted(uid for uid in service.blocked if isinstance(uid, str) and STEAM_ID64_TEXT.fullmatch(uid))
        if (account, ids) == self.chat_blocks_sent:
            return
        try:
            self.commands.put_nowait(self.invite.command({"op": "blocks", "account": account, "ids": ids}))
        except queue.Full:
            return
        self.chat_blocks_sent = (account, ids)

    def invite_ops(self, ops):
        """받은 초대 결정(shown·drop — 보안 수정 2026-12-03)을 worker 명령으로 보낸다. 보내지 못한 결정은 다음 기회에 다시 정한다."""
        for index, op in enumerate(ops):
            try:
                if self.closed:
                    raise queue.Full
                self.commands.put_nowait(self.invite.command(op))
            except queue.Full:
                for rest in ops[index:]:
                    self.invite.undecide(rest["nonce"])
                break

    def queue_cattalk(self, op, context):
        """경고·칭찬·플리 멤버 데이터 쓰기를 worker로 보낸다(채팅 send와 같은 큐, cattalk 필드로 구분). 같은 정리 쓰기는 반영될 때까지
        다시 보내지 않는다. 보냈으면 True. 큐가 가득 차면 False(경고·칭찬은 다시 누르면 되고, 정리는 다음 집계에서 다시 시도한다)."""
        key = f"{op['op']}:{op['target']}:{op.get('when')}" if op["op"] in CONSUME_OPS else None
        now = time.monotonic()
        if key and any(k == key and now - sent < WARN_OP_RETRY for k, sent, _ in self.warn_ops.values()):
            return True
        command = {"type": "send", "id": CATTALK_ID + uuid4().hex, "cattalk": op, "context": context, "queued": now}
        try:
            self.commands.put_nowait(command)
        except queue.Full:
            mark("warn_queue_full", op=op["op"])
            return False
        self.warn_ops[command["id"]] = (key, now, op)
        mark("warn_queued", op=op["op"])
        return True

    def warn_result(self, event):
        entry = self.warn_ops.pop(event.get("id"), None)
        status = event.get("status")
        mark("warn_result", op=entry[2].get("op") if entry else "unknown",
             status=status if isinstance(status, str) and status.isascii() and len(status) <= 40 else type(status).__name__,
             seconds=round(time.monotonic() - entry[1], 3) if entry else None)
        if entry and entry[2].get("op") == "warn" and event.get("status") != "accepted":
            self.warn.failed += 1   # 렌더러가 다음 view에서 '경고하지 못했습니다' 안내
        if entry and entry[2].get("op") == "praise" and event.get("status") != "accepted":
            self.praise.failed += 1   # 칭찬도 같은 안내(1.0.8)
        if entry and entry[2].get("op") in PLAYLIST_OPS and status != "accepted":
            # 플리(D-053): 사이드카 사전 검사를 지난 뒤 worker가 거절 — 다른 창·동시 추가로 꽉 찼거나 이미 있음, 또는 연결이 바뀜
            fallback = "playlist_unavailable" if entry[2]["op"] == "pl_add" else "playlist_remove_unavailable"
            self.pl_failed.append({"pl_full": "playlist_full", "pl_exists": "playlist_exists"}.get(status, fallback))
            del self.pl_failed[:-8]
        if entry and entry[2].get("op") == "pl_restore" and status != "accepted":
            # 재입장 복원 실패(연결이 바뀌는 중 등): 기억은 그대로 두고 다음 틱에 다시 판정한다(PL_RESTORE_TRIES까지, 안내 없음)
            self.pl_entry = True
        # 정리 쓰기가 실패하면 기록만 지운다 — 다음 집계가 아직 남은 항목을 보고 다시 보낸다
        now = time.monotonic()
        for cid in [cid for cid, (_, sent, _) in self.warn_ops.items() if now - sent > 30]:
            del self.warn_ops[cid]   # 결과가 오지 않은 쓰기(worker 교체 등)는 30초 뒤 잊는다

    def chat_result(self, event):
        """채팅 전송 결과 진단(2026-12-28 '전송 실패' 조사): 결과·사유 코드와 숫자만 남긴다 — 본문·계정·로비는 남기지 않는다.
        reason = worker가 멈춘 곳(sent·steam_false[Steam이 보내기를 거절]·interval[직전 시도 1초 안]·stale[큐 2초 초과]·
        unverified·send_disabled·identity_changed·context_changed·left_lobby·account_changed·game_gone·exception·logged_off),
        own_60s = 최근 1분 동안 Steam이 되돌려 준 내 계정의 로비 채팅 수(게임이 보낸 탭 신호 포함 — Steam의 계정당 전송 한도를
        같이 쓴다), since_ok = 이 worker가 마지막으로 보낸 뒤 지난 초, gap·age = interval·stale일 때의 초, seconds = 요청부터 결과까지.
        같은 로비 P2P 채팅(2026-12-28): via = 전해진 길(lobby·p2p·none), p2p_peers = P2P 채팅을 받는 같은 로비 캣톡 사용자 수,
        p2p_sent = 그중 보내기가 접수된 수, p2p_acks·ack_ms = 로비 채팅이 못 나가 받음을 기다린 글의 받음 수·첫 받음까지 ms."""
        detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
        numbers = {key: detail[key] for key in ("own_60s", "since_ok", "gap", "age", "p2p_peers", "p2p_sent", "p2p_acks", "ack_ms")
                   if type(detail.get(key)) in (int, float)}
        if "via" in detail:
            numbers["via"] = diag_code(detail.get("via"))
        pending = next((p for p in self.service.pending if p["id"] == event.get("id")), None)
        mark("chat_result", status=diag_code(event.get("status")), reason=diag_code(detail.get("reason")), **numbers,
             seconds=round(self.service.clock() - pending["started"], 3) if pending else None)

    def mark_refused(self, args, code):
        """채팅 보내기·다시 보내기가 worker에 닿기 전에 거절된 사유(2026-12-28 진단). 그 행이 '전송 실패'가 되는 건
        storage_failed_before_send뿐이고, 나머지는 입력창에 글이 되돌아오며 안내 문구가 뜬다. ready = 보낼 수 있는 연결
        상태였는지(service.can_send), same = 요청의 연결이 지금 연결과 같은지."""
        if isinstance(args, dict) and args.get("action") in ("send", "resend"):
            mark("chat_refused", action=args["action"], reason=diag_code(code), ready=self.service.can_send(),
                 same=args.get("context") == self.service.context())

    def replace_queues(self):
        for pipe in (self.commands, self.events):
            pipe.cancel_join_thread()
            pipe.close()
        self.commands = self.context.Queue(maxsize=64)
        self.events = self.context.Queue(maxsize=2048)

    def poll(self):
        try:
            for _ in range(200):
                try:
                    event = self.events.get_nowait()
                except queue.Empty:
                    break
                if event.get("type") == "state":
                    # TODO(2c): unsupported_game_build → updates.request 분기
                    if event.get("account"):
                        self.known_accounts.add(event["account"])
                    self.service.update(event)
                    self.update_steam_hidden()
                    self.mark_state(event)
                    self.track_compat(event)
                elif event.get("type") == "message":
                    # Steam 차단한 사람의 메시지는 업스트림이 받아 두지만(앱 차단이 아니므로) 화면에서 숨기니 알림 수에서 뺀다
                    if self.service.receive(event) and event.get("sender") not in self.steam_hidden:
                        self.incoming_count += 1
                elif event.get("type") == "reaction":
                    self.service.receive_reaction(event)
                elif event.get("type") == "default_avatar":
                    uri = event.get("avatar")
                    if png(uri):
                        self.default_avatar = (hashlib.sha1(uri.encode("ascii")).hexdigest()[:16], uri)
                elif event.get("type") == "steam_ignored":
                    self.update_steam_ignored(event)
                elif event.get("type") == "invite_state":
                    self.invite.update(event)   # 친구 목록·받은 초대·응답 대기(2인 실측 베타)
                    self.invite_ops(self.invite.drops(self.service.state, self.invite_hidden()))   # 차단한 사람의 초대는 버린다
                elif event.get("type") == "join_open":
                    ok = self.invite.open_join(event)   # 입장 URL은 main이 연다(사이드카 알림)
                    mark("invite_join_push", ok=ok)
                elif event.get("type") == "join_failed":
                    ok = self.invite.add_join_failed(event)   # 입장 전 확인 실패 → 다음 view에서 렌더러가 안내(사용자 명세 2026-12-07)
                    mark("invite_join_failed", reason=event.get("reason") if ok else "bad", source=event.get("source"))
                elif event.get("type") == "invite_ended":
                    ok = self.invite.add_toast(event)   # 응답 없이 끝난 받은 초대 → 상단 지속 토스트(사용자 명세 2026-12-07)
                    mark("invite_toast_added", kind=event.get("kind") if ok else "bad")
                elif event.get("type") == "result":
                    if str(event.get("id", "")).startswith(CATTALK_ID):
                        self.warn_result(event)   # 경고 멤버 데이터 쓰기 결과(채팅 전송 결과가 아니다)
                    elif str(event.get("id", "")).startswith(INVITE_ID):
                        status = event.get("status")   # 초대·참가·응답 명령 결과(자세한 기록은 worker.log invite_*)
                        mark("invite_result", status=status if isinstance(status, str) and status.isascii() and len(status) <= 40 else "?")
                    else:
                        self.chat_result(event)   # 먼저 남긴다 — 실패하면 service.result가 pending에서 빼 걸린 시간을 못 잰다
                        self.service.result(event["id"], event["status"])
                elif event.get("type") == "steam_released":
                    # worker 교체 요청: 게임이 꺼졌는데 그 프로세스가 Steam에 Bongo Cat으로 잡혀 있다(1.0.9부터 그때만 온다).
                    # worker는 연결 끊김 상태를 먼저 보내고(보내던 메시지는 거기서 '알 수 없음'으로 정리) 그 뒤 Steam을 놓고 요청한다
                    self.retire_worker()
            self.update_warns()
            self.update_playlist()
            self.update_chat_blocks()
            if time.monotonic()-self.last_prune > 60:
                self.service.write(self.store.prune)
                self.last_prune = time.monotonic()
        except (sqlite3.Error, OSError):
            self.service.storage_error = True
        self.tend_worker()   # 저장소 오류(storage_error)와 섞지 않는다

    def mark_state(self, event):
        # worker 상태 전이(연결 단계·오류 코드·재시도)만 남긴다. 계정·로비·이름·멤버는 남기지 않는다
        key = (event.get("state"), event.get("notice"), bool(event.get("lobby_verified")), bool(event.get("send_enabled")),
               event.get("lobby_source", ""), tuple(event.get("degraded") or ()))
        if key != self.diag_state:
            self.diag_state = key
            # lobby_source(1.0.8): presence/registry/callback/friends — 로비를 찾은 경로(값은 경로 이름뿐, ID는 남기지 않는다)
            # degraded(1.0.8): 멈춘 게이트(chat_send·avatars). T0(로비·경고·칭찬·플리)은 여기 없다
            mark("worker_state", state=key[0], notice=key[1], lobby_verified=key[2], send_enabled=key[3],
                 lobby_source=key[4], degraded=list(key[5]), members=len(event.get("members") or []))

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.stop.set()
        if self.worker:
            self.worker.join(3)
            if self.worker.is_alive():
                self.end_worker()   # terminate + 실제 종료 확인(1.0.9). 남으면 이 프로세스가 끝날 때 잡이 끝낸다
            if not self.worker.is_alive():
                self.registry.forget(self.worker.pid)
        self.poll()
        self.service.end("app_closed")
        self.store.close()
        for pipe in (self.commands, self.events):
            pipe.cancel_join_thread()
            pipe.close()

    def publish_avatars(self, result):
        """profiles·participants의 data URI를 id로 바꾼다. 원본은 service 상태라 복사해서 고친다."""
        for group in ("profiles", "participants"):
            published = {}
            for uid, profile in result[group].items():
                profile = dict(profile)
                uri = profile.pop("avatar", None)
                if png(uri):
                    avatar_id = hashlib.sha1(uri.encode("ascii")).hexdigest()[:16]
                    self.avatar_images[avatar_id] = uri
                    self.avatar_images.move_to_end(avatar_id)
                    profile["avatar_id"] = avatar_id
                published[uid] = profile
            result[group] = published
        while len(self.avatar_images) > MAX_AVATARS:
            self.avatar_images.popitem(last=False)
        # 기본 고양이는 LRU 밖에 따로 둔다(밀려나면 플레이스홀더가 다시 이모지가 된다)
        if self.default_avatar:
            result["default_avatar_id"] = self.default_avatar[0]
        result["avatar_stage"] = self.service.state.get("avatar_stage", "disabled")
        result["avatar_error"] = self.service.state.get("avatar_error", "")

    def ui_settings(self):
        """저장값이 깨졌으면 기본값. 읽기 실패 시 None — 렌더러는 현재 값을 유지한다."""
        values = {}
        try:
            for key, (default, valid) in UI_SETTINGS.items():
                value = self.store.setting(key, default=default)
                values[key] = value if valid(value) else default
        except (sqlite3.Error, OSError):
            self.service.storage_error = True
            return None
        return values

    def update_steam_hidden(self):
        """Steam '모든 대화 차단'한 사람(worker가 멤버 프로필에 steam_blocked로 싣는다, D-033 2단계).

        지금 멤버는 플래그대로 넣고 빼고, 나간 사람은 마지막 판정을 유지한다(차단한 채 나가도 이번 실행의 지난 대화는
        계속 숨김). 계정이 바뀌면 비운다. 글루 저장소에도 넘겨 대화 조회에서 앱 차단과 같은 단계로 빼게 한다.
        """
        state = self.service.state
        account = state.get("account", "")
        if account != self.steam_hidden_account:
            self.steam_hidden.clear()
            self.steam_hidden_account = account
        members = set(state.get("members") or [])
        for uid, profile in (state.get("profiles") or {}).items():
            if uid in members and uid != account and isinstance(profile, dict) and "steam_blocked" in profile:
                if profile["steam_blocked"] is True:
                    self.steam_hidden.add(uid)
                else:
                    self.steam_hidden.discard(uid)
        self.store.hidden_senders = frozenset(self.steam_hidden)

    def hide_steam_blocked(self, result):
        """view 결과에서 Steam 차단한 사람을 뺀다. 지난 대화·입퇴장은 이미 대화 조회(VolatileStore.message_page)에서
        빠졌고, 여기서는 저장 못 한 메시지·참여자·프로필·반응·프로필 대상·앱 차단 목록(= 앱 차단 − 스팀 차단)을 정리한다.
        steam_blocked 플래그는 렌더러로 보내지 않는다."""
        hidden = self.steam_hidden
        if hidden:
            gone = {m["id"] for m in result["messages"] if m.get("sender") in hidden}
            result["messages"] = [m for m in result["messages"] if m.get("sender") not in hidden]
            result["volatile_peer_ids"] = [i for i in result.get("volatile_peer_ids", []) if i not in gone]
            result["profile_targets"] = [u for u in result.get("profile_targets", []) if u not in hidden]
            result["blocked_users"] = [u for u in result.get("blocked_users", []) if u.get("steam_id") not in hidden]
            if "reactions" in result:
                result["reactions"] = [r for r in result["reactions"] if r.get("sender") not in hidden]
        for group in ("profiles", "participants"):
            result[group] = {uid: {k: v for k, v in profile.items() if k not in INTERNAL_PROFILE_KEYS}
                             for uid, profile in result[group].items() if uid not in hidden}

    def last_speaker(self, lobby):
        """플로팅 아바타(1.0.10)의 '마지막 발화자': 이 로비 대화 목록에 보이는 마지막 채팅(입퇴장·야옹 제외)의
        {id(메시지), sender, name(그 메시지에 남은 이름), own}. 대화가 없거나 읽지 못하면 None.
        보이는 범위는 upstream ChatService.view와 같다(앱 차단 목록을 읽었으면 그것으로 빼고, 아니면 허용 목록) — Steam 차단은
        저장소(hidden_senders)가 뺀다. 저장 못 한 메시지(volatile) 중 마지막 저장 행보다 뒤인 것(_before_seq 없음)이 있으면 그것이 마지막이다."""
        service = self.service
        account = service.state.get("account", "")
        lobby = lobby or service.state.get("lobby", "")
        if not account or not lobby:
            return None
        blocks = set(service.blocked) if service.verified() and service.blocked is not None else None
        hidden = self.steam_hidden

        def visible(sender):
            return sender == account or blocks is not None and sender not in blocks and sender not in hidden

        tail = [r for r in service.volatile.values() if r["account"] == account and r["lobby"] == lobby
                and "_before_seq" not in r and visible(r["sender"]) and not is_meow_message(r["body"])]
        if tail:
            row = tail[-1]
        else:
            try:
                row = self.store.last_chat(account, lobby, service.allowed(), blocks)
            except (sqlite3.Error, OSError):
                return None
            if row is None:
                return None
        return {"id": row["id"], "sender": row["sender"], "name": row.get("name", ""), "own": bool(row["own"])}

    def update_steam_ignored(self, event):
        """worker가 열거한 Steam '모든 대화 차단' 전체 목록(D-040). ids가 None이면 열거 실패 — 멤버별 판정만 쓴다."""
        account, ids = event.get("account"), event.get("ids")
        if not isinstance(account, str):
            return
        self.steam_ignored_account = account
        self.steam_ignored = (frozenset(i for i in ids if isinstance(i, str) and STEAM_ID64_TEXT.fullmatch(i))
                              if isinstance(ids, list) else None)

    def hidden_ids(self):
        """게임 고양이 숨김 목록(D-033 3단계·D-040): (앱 차단 ∪ Steam 차단) SteamID64, 정렬. 판정이 덜 끝났으면 None.

        Steam 차단 = worker가 열거한 전체 목록(steam_ignored) ∪ 지금 로비 멤버의 멤버별 판정(steam_hidden ∩ 멤버). 전체 목록 덕분에
        아직 만나지 않은 차단자도 입장 전부터 파일에 있어 게임이 처음부터 숨긴다. 나간 멤버의 지난 판정은 보지 않는다 — 계속
        차단이면 전체 목록에 있고, 방 밖에서 풀었으면 빠져야 한다(그래야 '목록이 빔' = 차단이 하나도 없음, 원본 복원 제안 D-038).
        열거에 실패했으면(None) 종전대로 이번 실행의 멤버별 판정 전체(steam_hidden, 나간 멤버 유지)를 쓴다.

        현재 계정의 앱 차단 목록을 읽었고, 이 계정의 전체 목록 응답(성공·실패)이 왔고, 지금 로비 멤버(나 제외) 모두의 멤버별 판정
        (worker가 프로필에 싣는 steam_blocked)이 도착했을 때만 낸다. 그 전에 내면 이미 숨긴 차단자가 목록에서 잠깐 빠져 게임에서
        다시 보인다. 계정이 없거나(게임 꺼짐·연결 대기) 차단 목록을 못 읽었으면 None — 파일을 비우지 않고 그대로 둔다.
        """
        if self.closed:
            return None
        state = self.service.state
        account = state.get("account", "")
        blocked = self.service.blocked
        if (not account or blocked is None or self.service.block_account != account or self.steam_hidden_account != account
                or self.steam_ignored_account != account):
            return None
        profiles = state.get("profiles") or {}
        members = state.get("members") or []
        for uid in members:
            profile = profiles.get(uid)
            if uid != account and not (isinstance(profile, dict) and "steam_blocked" in profile):
                return None
        steam = self.steam_hidden if self.steam_ignored is None else self.steam_ignored | (self.steam_hidden & set(members))
        return sorted(uid for uid in set(blocked) | steam if isinstance(uid, str) and STEAM_ID64_TEXT.fullmatch(uid))

    def track_compat(self, event):
        """판정이 끝난 상태(ready·no_lobby)만 센다. worker를 다시 띄우는 동안의 checking·unavailable로 '모르는 지문 없음'을 알리지 않는다."""
        if event.get("state") in ("ready", "no_lobby"):
            self.compat_status = (event.get("game_build") or "", tuple(event.get("unknown") or ()), tuple(event.get("degraded") or ()))

    def compat_update(self):
        """main에 알릴 새 호환 상태(바뀌었을 때만). 아니면 None. 빌드 번호와 기능 이름뿐이다(계정·로비 없음)."""
        if self.compat_status is None or self.compat_status == self.compat_pushed:
            return None
        self.compat_pushed = self.compat_status
        build, unknown, degraded = self.compat_status
        return {"event": "compat_status", "build": build, "unknown": list(unknown), "degraded": list(degraded)}

    def hidden_update(self):
        """main에 알릴 새 목록. 판정이 끝난 뒤 이번 실행의 첫 목록(앱 실행 때 1회)과, 그 뒤 바뀐 목록만 낸다. 아니면 None."""
        ids = self.hidden_ids()
        if ids is None or ids == self.hidden_pushed:
            return None
        self.hidden_pushed = ids
        return ids

    def nicknames(self, account):
        """현재 계정의 닉네임 덮어쓰기(steam_id → 이름). 계정이 없으면 {}, 깨진 저장값은 버린다."""
        value = self.store.setting(nickname_key(account), default={}) if account else {}
        if not isinstance(value, dict):
            return {}
        return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}

    def request(self, args, size):
        try:
            if size > MAX_REQUEST:
                raise ValueError("request_too_large")
            return self.dispatch(args)
        except (sqlite3.Error, OSError):
            self.service.storage_error = True
            self.mark_refused(args, "storage_failed")
            return {"error": "storage_failed"}
        except (ValueError, TypeError, KeyError, queue.Full) as exc:
            # 네이티브 예외 메시지·경로를 렌더러로 흘리지 않는다.
            code = str(exc)
            if code not in ALLOWED_ERRORS:
                code = "request_failed"
            if not isinstance(exc, queue.Full):   # 큐가 가득 찬 보내기는 chat_result{reason:queue_full}로 이미 남겼다
                self.mark_refused(args, code)
            return {"error": code}

    def dispatch(self, args):
        action = args["action"]
        account = self.service.state.get("account", "")
        if action in NOT_WIRED:
            return {"error": "not_wired"}
        if action == "view":
            lobby = args.get("lobby") if args.get("account", account) == account else None
            query = args.get("query", "")
            before = args.get("before")
            start, seen, limit = args.get("start"), args.get("seen"), args.get("limit", 100)
            if (not isinstance(query, str) or len(query) > 120
                    or any(value is not None and (type(value) is not int or value < 0) for value in (before, start, seen))
                    or before is not None and start is not None
                    or type(limit) is not int or not 1 <= limit <= 1000):
                raise ValueError("invalid_query")
            self.update_steam_hidden()   # 대화 조회 전에 글루 저장소의 숨김 대상을 최신으로
            result = self.service.view(lobby, query, before, start, seen, limit)
            if "reactions" in args:
                result["reactions"] = self.service.take_reactions(result["lobby"],
                    args["reactions"] is True and not query and not self.closed)
            self.hide_steam_blocked(result)   # 아바타 이미지를 싣기 전에 뺀다
            # TODO(2c): update/auto_merge/notification/language 서브시스템 배선
            self.publish_avatars(result)
            result["incoming_count"] = self.incoming_count
            # 플로팅 아바타(1.0.10): 대화 목록에 보이는 마지막 채팅의 발화자(본인 포함). 검색·HISTORY 창과 무관하게 매 view에 싣는다
            result["last_speaker"] = self.last_speaker(lobby)
            # 경고·공개수배(D-052)·칭찬(1.0.8): 대상별 총횟수(보이는 멤버만)와, 검색이 아닐 때 새로 생긴 발동(한 번만 받아 간다)
            visible = set(result["participants"])
            result["warns"] = {uid: n for uid, n in self.warn.counts.items() if uid in visible}
            result["praises"] = {uid: n for uid, n in self.praise.counts.items() if uid in visible}
            if not query:
                result["wanted"] = [w for w in self.warn.events if w["target"] in visible]
                result["praised"] = [w for w in self.praise.events if w["target"] in visible]
                self.warn.events, self.praise.events = [], []
                result["warn_failed"], self.warn.failed = self.warn.failed, 0
                result["praise_failed"], self.praise.failed = self.praise.failed, 0
            # 플리 공유(D-053): 보이는 멤버(차단 제외) 곡의 합집합(등록순)과, 검색이 아닐 때 새 추가 알림·쓰기 실패 코드(한 번만 받아 간다).
            # 알림은 받아 가는 순간에도 그 사람 목록에 남아 있는 곡만(추가하자마자 지운 곡은 띄우지 않는다)
            visible_pl = self.playlist_visible()
            shown_pl = {uid: entries for uid, entries in self.pl_members.items() if uid in visible_pl}
            result["playlist"] = pl_model.merge(shown_pl)
            # 내 곡(내 순서). 합집합은 같은 영상을 가장 먼저 넣은 사람 하나로 묶으므로 /플리 삭제 목록은 이것으로 만든다
            result["playlist_mine"] = [video for video, _ in self.pl_members.get(account, [])] if account in visible_pl else []
            if not query:
                present = {(uid, video) for uid, entries in shown_pl.items() for video, _ in entries}
                result["playlist_added"] = [e for e in self.pl_events if (e["by"], e["video"]) in present]
                self.pl_events = []
                result["playlist_failed"], self.pl_failed = self.pl_failed, []
            settings = self.ui_settings()
            if settings is not None:
                result["ui_settings"] = settings
            # 렌더러는 항상 맵을 받는다(D-032). 읽기 실패 회차는 {} — 표시는 기본 Steam 닉네임으로 돌아간다
            try:
                result["nicknames"] = self.nicknames(account)
            except (sqlite3.Error, OSError):
                self.service.storage_error = True
                result["nicknames"] = {}
            # 친구 목록·받은 초대(feat/lobby-invite 2인 실측 베타). 차단(앱·Steam)한 사람은 빼고, 차단 목록을 못 읽었으면 비운다
            hidden = self.invite_hidden()
            result["friends"] = self.invite.rows(self.service.state, hidden)
            result["invites"] = self.invite.invites(self.service.state, hidden)
            # 초대 UX(사용자 명세 2026-12-07): 끝난 초대 토스트(닫을 때까지)와, 검색이 아닐 때 입장 전 확인 실패(한 번만 받아 간다)
            result["invite_toasts"] = self.invite.toast_rows(hidden)
            if not query:
                result["invite_join_failed"] = self.invite.take_join_failed()
            return result
        if action == "open_steam_profile":
            # 대상 검증과 URI 생성만 한다. 실제로 여는 일은 Electron main이 맡는다.
            return {"uri": self.service.profile_uri(args.get("steam_id"), args.get("context"))}
        if action == "open_steam_trade":
            # Cat-Talk 추가(upstream 없음). 프로필 열기와 같은 대상 검증 후 교환 페이지 URI만 만든다.
            return {"uri": steam_trade_uri(self.service, args.get("steam_id"), args.get("context"))}
        if action == "avatars":
            ids = args["ids"]
            if not isinstance(ids, list) or len(ids) > MAX_AVATAR_REQUEST:
                raise ValueError("invalid_query")
            images = {i: self.avatar_images[i] for i in ids if isinstance(i, str) and i in self.avatar_images}
            if self.default_avatar and self.default_avatar[0] in ids:
                images[self.default_avatar[0]] = self.default_avatar[1]
            return {"images": images}
        if action == "send":
            # 사용자가 명시적으로 보낸 요청만 worker로 넘긴다. 자동 송신 경로는 없다.
            # 경고 명령(@이름 경고!)은 채팅으로 보내지 않는다(D-052 — 렌더러가 warn으로 가로채고, 놓쳐도 여기서 막는다)
            if isinstance(args.get("text"), str) and warn_model.COMMAND.match(args["text"]):
                raise ValueError("warn_command")
            # 칭찬 명령(@이름 칭찬!, 1.0.8)도 같다
            if isinstance(args.get("text"), str) and warn_model.PRAISE_COMMAND.match(args["text"]):
                raise ValueError("praise_command")
            # 플리 명령('/플리 …')도 채팅으로 보내지 않는다(D-053 — 렌더러가 가로채고, 놓쳐도 여기서 막는다)
            if isinstance(args.get("text"), str) and pl_model.COMMAND.match(args["text"]):
                raise ValueError("playlist_command")
            command = self.service.prepare(args["context"], args["text"])
            command["queued"] = time.monotonic()
            try:
                self.commands.put_nowait(command)
            except queue.Full:
                mark("chat_result", status="failed", reason="queue_full", action=args["action"])
                self.service.result(command["id"], "failed")
                raise
            return {"id": command["id"]}
        if action == "resend":
            # Cat-Talk 추가(upstream 없음): 전송 실패(failed)한 내 메시지를 저장된 원문으로 다시 보낸다. send와 같은
            # prepare·큐 경로라 새 uuid의 pending 행이 맨 아래에 생기고, 옛 실패 행은 prepare가 통과한 뒤 지운다(중복 0).
            # unknown(결과 불명)은 실제로 나갔을 수 있어 대상이 아니다. 대상이 아니면 resend_unavailable(→ request_failed).
            # 실패 행은 service.pending에서 이미 빠져 있어 echo 짝짓기에 끼어들지 않는다.
            context, old = args.get("context"), args.get("id")
            if context != self.service.context():
                raise ValueError("connection_changed")
            body = self.store.failed_own_body(old, context["account"], context["lobby"]) if isinstance(old, str) else None
            if body is None:
                raise ValueError("resend_unavailable")
            command = self.service.prepare(context, body)
            self.store.delete_failed_own(old)
            command["queued"] = time.monotonic()
            try:
                self.commands.put_nowait(command)
            except queue.Full:
                mark("chat_result", status="failed", reason="queue_full", action=args["action"])
                self.service.result(command["id"], "failed")
                raise
            return {"id": command["id"]}
        if action == "draft":
            owner = args["account"]
            if not owner or owner not in self.known_accounts | {account} or args["lobby"] not in {r["lobby"] for r in self.store.rooms(owner)}:
                raise ValueError("account_changed")
            self.store.draft(owner, args["lobby"], args["text"])
        elif action == "setting":
            key, value = args["key"], args["value"]
            if key in UI_SETTINGS:
                if not UI_SETTINGS[key][1](value):
                    raise ValueError("invalid_setting")
                self.store.setting(key, value)
                return {"ok": True}
            if key == "language":
                # TODO(2c): language 서브시스템(resolve_language·translations) 배선
                if value not in LANGUAGES:
                    raise ValueError("invalid_setting")
                self.store.setting(key, value)
                return {"ok": True}
            if key == "reactions_enabled":
                self.service.set_reactions_enabled(value)
                return {"ok": True}
            if key in NOTIFICATION_KEYS:
                self.service.set_notification(key, value)
                return {"ok": True}
            if not (key == "theme" and value in ("light", "dark", "system") or key == "collapsed" and type(value) is bool):
                raise ValueError("invalid_setting")
            self.store.setting(key, value)
        elif action == "delete":
            if not account or args["account"] != account:
                raise ValueError("account_changed")
            self.service.forget(account, args.get("lobby"))
        elif action == "refresh":
            try:
                self.service.recover_storage()
            except (sqlite3.Error, OSError):
                self.service.storage_error = True
            if self.worker and self.worker.is_alive():
                self.commands.put_nowait({"type": "refresh"})
        elif action == "set_nickname":
            # Cat-Talk 추가(upstream 없음, D-032): 계정별·Steam ID 기준 표시 이름 덮어쓰기. 빈 값은 초기화.
            if not account or args["account"] != account:
                raise ValueError("account_changed")
            steam_id, name = args.get("steam_id"), args.get("name")
            steam_profile_uri(steam_id)   # 프로필 열기와 같은 정규 uint64 Steam ID 검증만 쓴다(아니면 invalid_steam_id)
            if not isinstance(name, str) or len(name.strip()) > NICKNAME_MAX:
                raise ValueError("invalid_nickname")
            nicknames = self.nicknames(account)
            if name.strip():
                nicknames[steam_id] = name.strip()
            else:
                nicknames.pop(steam_id, None)
            self.store.setting(nickname_key(account), nicknames)
        elif action in ("warn", "praise"):
            # 경고·공개수배(D-052)·칭찬(1.0.8, 경고의 거울): 내 cattalk.warns / cattalk.praise의 대상 +1(로비 멤버 데이터 쓰기, worker가
            # Steam에서 다시 읽어 고친다). 대상은 지금 로비 멤버여야 한다(자기 자신 포함 — 사용자 결정). 결과는 비동기: 실패는 다음 view의
            # warn_failed / praise_failed로 알린다. 멤버 데이터라 채팅 게이트(chat_send)와 무관하다(T0)
            context, target = args.get("context"), args.get("target")
            state = self.service.state
            reason = ("closed" if self.closed else "context" if context != self.service.context()
                      else "unverified" if not state.get("lobby_verified")
                      else "target" if not isinstance(target, str) or target not in (state.get("members") or [])
                      # 칭찬은 자기 자신을 대상으로 할 수 없다(사용자 명세 — Steam ID 비교). 입력창이 먼저 막고 여기서 한 번 더 막는다
                      else "self" if action == "praise" and target == state.get("account")
                      else None)
            if reason is None and not self.queue_cattalk({"op": action, "target": target}, context):
                reason = "queue_full"
            mark(f"{action}_request", ok=reason is None, reason=reason, self_target=target == state.get("account"))   # 진단: 거절 사유 코드만
            if reason:
                raise ValueError("praise_self" if reason == "self" else f"{action}_unavailable")
        elif action in ("playlist_add", "playlist_remove"):
            # 플리 공유(D-053): 내 cattalk.pl에 영상 ID 하나 추가·삭제(로비 멤버 데이터 쓰기, worker가 Steam에서 다시 읽어 고친다).
            # 추가는 보이는 로비 목록(차단 제외)에 이미 있거나 내 목록이 10개면 바로 거절한다. 그 뒤의 실패는 다음 view의 playlist_failed
            context, video = args.get("context"), args.get("id")
            state = self.service.state
            adding = action == "playlist_add"
            reason = ("closed" if self.closed else "context" if context != self.service.context()
                      else "unverified" if not state.get("lobby_verified")
                      else "bad_id" if not pl_model.valid_id(video) else None)
            if reason is None and adding:
                visible = self.playlist_visible()
                if any(v == video for uid, entries in self.pl_members.items() if uid in visible for v, _ in entries):
                    reason = "exists"
                elif len(self.pl_members.get(state.get("account", ""), [])) >= pl_model.MAX_ENTRIES:
                    reason = "full"
            op = {"op": "pl_add" if adding else "pl_remove", "id": video}
            if reason is None and not self.queue_cattalk(op, context):
                reason = "queue_full"
            mark("playlist_request", op=op["op"], ok=reason is None, reason=reason)   # 진단: 거절 사유 코드만(영상 ID는 남기지 않는다)
            if reason:
                raise ValueError({"exists": "playlist_exists", "full": "playlist_full"}.get(
                    reason, "playlist_unavailable" if adding else "playlist_remove_unavailable"))
        elif action in ("wanted_display", "praised_display"):
            # Cat-Talk 추가(진단 전용): 렌더러가 공개수배 전단 / 칭찬 도장(1.0.8)을 어떻게 처리했는지. 대상·로비는 받지도 남기지도 않는다
            result = args.get("result")
            if result not in WANTED_DISPLAY:
                raise ValueError("invalid_query")
            prefix = action.removesuffix("_display")
            if result == "shown":
                mark(f"{prefix}_shown")
            else:
                mark(f"{prefix}_suppressed", reason=result)
        elif action == "block_user":
            # D-033: 업스트림 차단 파이프라인 재활성화(desktop.py Controller와 같은 배선). 계정 일치·자기 자신 제외·
            # bool 검사는 service.set_blocked가 한다(아니면 block_unavailable, 형식이 틀리면 invalid_steam_id).
            # 목록은 VolatileStore가 settings의 'blocked:<account>'에 영속하고, 채팅·입퇴장·반응은 업스트림이 거른다.
            if self.closed:
                raise ValueError("block_unavailable")
            self.service.set_blocked(args.get("steam_id"), args.get("blocked"), args.get("account"))
        elif action in ("friend_invite", "friend_join", "invite_answer", "invite_toast_join"):
            # 친구 목록 [초대]·[참가]와 받은 초대 모달 [참가]·[거절](feat/lobby-invite 2인 실측 베타). 검증 뒤 worker 명령으로 넘긴다.
            # 결과는 비동기다 — 응답 대기·모달은 다음 view에, 자세한 기록은 worker.log invite_*에 남는다
            state = self.service.state
            op, reason = (None, "closed") if self.closed else self.invite.check(action, args, state, self.invite_hidden())
            if op is not None:
                try:
                    self.commands.put_nowait(self.invite.command(op))
                except queue.Full:
                    reason = "queue_full"
            mark("invite_request", action=action, ok=reason is None, reason=reason)
            if reason:
                raise ValueError("invite_unavailable")
        elif action == "invite_seen":
            # 받은 초대 모달이 실제로 1초 넘게 보였다(렌더러 — 패널 펼침·창 보임·가림 없음). 이때만 worker가 '받음'을 보낸다
            # (보안 수정 2026-12-03). 결과는 늘 ok — 보여 줄 수 없는 초대면 조용히 무시한다
            self.invite_ops(self.invite.seen(args.get("nonce"), self.service.state, self.invite_hidden()))
        elif action == "invite_toast_close":
            # 끝난 초대 토스트 닫기(묶음은 id 전부, 사용자 명세 2026-12-07). 결과는 늘 ok — 없는 id는 무시한다
            mark("invite_toast_closed", count=self.invite.close_toasts(args.get("ids")))
        elif action == "invite_dismiss":
            # 받은 초대 모달을 Esc로 닫음 — 응답을 보내지 않는다(보낸 쪽은 만료로 풀린다). worker는 초대를 잊고 세션을 정리한다
            self.invite_ops(self.invite.dismiss(args.get("nonce"), self.service.state))
            mark("invite_dismissed")
        elif action == "reload_compat":
            # 1.0.8 ②: main이 새 유효 계약(원격 매니페스트 반영)을 썼다. worker를 교체해(retire → tend_worker가 새로 띄움)
            # 새 계약으로 다시 판정한다 — 앱·사이드카는 그대로라 대화 기록이 남는다
            mark("compat_reload")
            self.retire_worker()
        else:
            raise ValueError("unknown_action")
        return {"ok": True}


def request_id(line):
    """요청 id를 본 처리와 분리해 먼저 얻는다. 줄 자체가 깨졌으면 None."""
    try:
        req = json.loads(line)
    except ValueError:
        return None, None
    if not isinstance(req, dict):
        return None, None
    return req.get("id"), req


def handle(sidecar, line):
    id, req = request_id(line)
    if req is None:
        return {"id": None, "result": {"error": "malformed_request"}}
    try:
        args = req.get("args")
        size = len(json.dumps(args, ensure_ascii=False, separators=(",", ":")))
        result = sidecar.request(args, size)
    except Exception:
        result = {"error": "sidecar_exception"}
    return {"id": id, "result": result}


def read_stdin(stream, inbox, shutdown):
    # 스토어/서비스에 접근하지 않는다. 줄을 inbox에 넣기만 한다.
    try:
        for line in stream:
            line = line.strip()
            if line:
                inbox.put(line)
    finally:
        shutdown.set()


def main():
    enable_faulthandler("sidecar")
    mark("start", pid=os.getpid(), frozen=bool(getattr(sys, "frozen", False)))
    # 네이티브(Steam/Mono)·자식 프로세스가 C 레벨로 stdout에 쓰면 IPC 스트림이 깨진다.
    # 진짜 stdout은 IPC 전용으로 떼어 두고 fd1은 stderr로 돌린다. worker spawn 전에 해야 한다.
    ipc_fd = os.dup(1)
    os.dup2(2, 1)
    ipc = os.fdopen(ipc_fd, "w", encoding="utf-8", buffering=1)
    # stdin도 IPC 전용 fd로 떼고 fd0은 devnull로 둔다. 리더 스레드가 stdin 파이프에서 동기 읽기로
    # 대기하는 동안 그 핸들을 물려받은 spawn 자식(worker)은 초기화에서 막힌다(Windows 실측:
    # 다음 요청 줄이 들어올 때까지 worker CPU 0.0s, 이벤트 없음).
    ipc_in = os.fdopen(os.dup(0), "r", encoding="utf-8")
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)

    sidecar = Sidecar(data_dir(), offline=os.environ.get("CATTALK_OFFLINE") == "1",
                      read_only=os.environ.get("CATTALK_READONLY") == "1")
    inbox, shutdown = queue.Queue(), threading.Event()
    threading.Thread(target=read_stdin, args=(ipc_in, inbox, shutdown), daemon=True).start()
    try:
        # 메인 스레드만 Store/ChatService를 소유한다.
        while True:
            sidecar.poll()
            while True:
                try:
                    line = inbox.get_nowait()
                except queue.Empty:
                    break
                ipc.write(json.dumps(handle(sidecar, line), ensure_ascii=False) + "\n")
                ipc.flush()
            # 요청 응답이 아닌 알림 줄(D-033 3단계). main만 받아 게임 폴더 숨김 목록 파일에 쓴다(렌더러로 가지 않는다).
            try:
                ids = sidecar.hidden_update()
            except (sqlite3.Error, OSError):
                ids = None
            if ids is not None:
                ipc.write(json.dumps({"event": "hidden_ids", "ids": ids}) + "\n")
                ipc.flush()
            # 호환 상태 알림(1.0.8 ②): 모르는 연결 지문이 생기면 main이 원격 매니페스트를 즉시·백오프로 받는다
            compat = sidecar.compat_update()
            if compat is not None:
                ipc.write(json.dumps(compat) + "\n")
                ipc.flush()
            # 입장 열기 알림(feat/lobby-invite 2인 실측 베타): steam://joinlobby URL. main이 형식을 다시 확인하고 연다
            for push in sidecar.invite.take_pushes():
                ipc.write(json.dumps(push) + "\n")
                ipc.flush()
            if shutdown.is_set() and inbox.empty():
                break
            time.sleep(0.05)
    finally:
        sidecar.close()


if __name__ == "__main__":
    mp.freeze_support()
    if sys.argv[1:2] == ["--selftest"]:   # 번들 점검용. Electron은 이 인자를 넘기지 않는다(selftest.py)
        from selftest import run
        sys.exit(run(sys.argv[2:]))
    main()
