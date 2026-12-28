"""worker 글루(feat/lobby-invite, 2인 실측 베타 — 사용자 지시 2026-12-02): 친구 목록·캣톡 초대·입장을 실제 Steam에 연결한다.

upstream steam.py/worker.py는 수정하지 않는다. steam_warns·steam_relationship처럼 모듈 전역 Steam·LiveConnection을
서브클래스로 바꿔 끼운다.

친구 목록 대상은 온라인인 Steam 친구다(사용자 결정 2026-12-02, 게임 친구 목록과 같은 기준 — scan 참고). 초대는 캣톡 ON인
친구에게만 P2P로 보낸다(렌더러·사이드카 규칙).

이 글루는 캣톡의 '수신 대기·자동 송신 없음' 원칙에서 벗어난다. 실측 베타에 한해 사용자가 승인했다(2026-12-02).
- 캣톡 키(KEY)를 내 Steam 리치 프레즌스에 쓴다. Steam 화면에는 보이지 않고, 친구의 캣톡이 읽어 'ON'으로 표시한다.
  - 값은 'v1|서버시각'이다. HEARTBEAT마다 고친다. 예전 셋째 칸(순번)은 캣톡을 켠 시각을 드러내서 뺐다(보안 수정 2026-12-03).
    읽는 쪽(classify)은 둘째 칸까지만 보므로 옛 형식('v1|서버시각|순번')도 그대로 읽는다.
  - 게임이 로비를 나가며 ClearRichPresence로 지우면 곧바로 다시 쓴다(솔로 실측: 250ms 안에 복구).
  - 앱이나 게임이 끝날 때 지운다. 강제 종료로 남은 키는 읽는 쪽이 STALE로 거른다(솔로 실측: Shutdown·강제 종료 뒤에도 키가 남음).
- SteamNetworkingMessages(채널 CHANNEL)로 Steam 친구의 세션만 받는다. 상대 화면에 아무것도 띄우지 않고 응답으로 '캣톡(=봉고캣)
  실행 중'을 알아내는 길을 막는다(보안 수정 2026-12-03, 사용자 지시).
  - 만료·형식 오류 초대, 모르는 메시지, 짝 없는 응답·취소에는 아무 응답 없이 그 세션을 바로 닫는다. 메시지가 오지 않은 세션은
    SESSION_GRACE 뒤 닫는다. 받은 초대는 길어도 INVITE_TTL까지만 둔다.
  - '받음'(ack)은 모달이 실제로 화면에 보인 뒤에만 보낸다 — 창이 보이고(main: 최소화·숨김·화면 잠금 아님) 패널이 펼쳐져 있는
    동안 렌더러가 1초 넘게 띄운 초대만 사이드카가 'shown' 명령으로 알려 준다(사용자 결정 2026-12-03).
  - 차단한 사람의 초대('drop')와 보여 주기 전 Esc('dismiss')는 응답 없이 화면에서만 버리고('유령'), 세션은 그 초대가 만료될
    때까지 두어 무시한 초대와 같은 시각에 닫는다 — 닫히는 시각으로 '차단당함'·'사람이 있음'이 드러나지 않게.
  - 초대가 끝나면(받은 초대: 답함·만료·취소, 보낸 초대: 응답·만료·취소) 그 세션은 SESSION_GRACE 뒤 닫는다(사용자 결정
    2026-12-03 — 바로 닫으면 보내던 응답이 버려진다). 그 사이 그 상대에게 보내면 닫는 시각을 다시 미룬다.
- 초대 UX(사용자 명세 2026-12-07):
  - 초대 만료는 30초(INVITE_TTL), 세션 정리 10초(SESSION_GRACE)는 따로다.
  - 보낸 쪽이 그 로비를 떠나면 응답을 기다리는 초대마다 'cancel'을 보낸다. 받은 쪽은 그 초대자를 빼고, 같은 로비 카드에
    초대자가 남지 않으면 카드를 철회한다. 친구 스캔에서 그 로비에 보이던 초대자가 다른 곳으로 옮기거나 봉고캣을 끈 것도
    같은 이탈로 본다(활동을 숨겨 보인 적이 없는 초대자는 취소 신호로만 안다).
    순단 오취소 방지(사용자 결정 2026-12-07): 두 이탈 판정 모두 떠난 상태가 LEAVE_GRACE 넘게 이어져야 끝낸다. 그 안에 돌아오면
    처음부터 다시 센다. 받은 쪽 판정은 친구 스캔(FRIEND_SCAN 2초) 때만 보므로 실제로는 약 4초 뒤다. 'cancel' 메시지와 앱·게임
    종료 때의 취소는 기다리지 않는다.
  - 받은 초대가 응답 없이 끝나면(만료·철회, 보낸 쪽 '만료' 알림 포함) 그 로비 카드가 함께 끝날 때 사이드카에 invite_ended를
    올린다 — 렌더러의 상단 지속 토스트(만료: [참가]로 늦은 참가, 철회: 펼쳐 있을 때만). 유령 초대는 올리지 않는다.
    토스트가 남으므로 보낸 쪽이 '받음' 직후 '만료'·'취소'를 보내 모달을 닫아도 사용자는 초대를 알게 된다.
  - 같은 로비의 여러 초대는 렌더러가 카드 하나로 묶는다. [참가]·[거절]은 그 카드의 초대 전부에 답하고 입장은 한 번만 한다.
  - 세션을 수락한 사실 자체는 Steam 계층에서 보낸 쪽에 드러나는 것으로 본다(조사 예측 — 사용자 결정으로 측정은 생략, 2026-12-03).
    그래서 내가 Steam에서 숨은 동안(숨김·오프라인·봉고캣 '비공개')에는 세션을 수락하지 않는다 — 숨김 가드(steam_root 위 설명).
    프로필 '게임 세부 정보' 비공개는 흔적이 없어 막지 못한다.
- 같은 로비 P2P 채팅(사용자 결정 2026-12-28, steam_p2p_chat): 이 글루의 P2P 위에 얹는다(chat 고리 — 끼우지 않으면 None).
  - 캣톡 키 셋째 칸 KEY_CHAT = 'P2P 채팅을 받는 캣톡'. 옛 읽는 쪽(classify)은 둘째 칸까지만 보므로 그대로 ON으로 읽는다.
  - 같은 로비 멤버(차단 아님)의 세션 요청은 친구가 아니어도, 숨김 가드 없이 받는다 — 로비에서 이미 서로 보인다. 초대는 여전히
    친구끼리만(on_invite).
  - P2P는 Steam 중계만 쓴다(ICE 끔, 프로세스 전역 — 초대 연결도). IP 주소를 상대와 나누지 않는다. 끄지 못하면 P2P를 쓰지 않는다.
- 입장은 steam://joinlobby/<앱>/<로비>/<친구>로 한다. 이 URL은 Electron main이 연다(사이드카 알림 open_join).
  - worker는 열기 전에 RequestLobbyData로 로비를 다시 확인한다(사용자 명세 2026-12-07 — 일반·늦은 참가 모두). 없거나 닫힘·
    정원 참·강퇴면 열지 않고 join_failed를 올린다(렌더러 안내, 원래 로비 유지). PRECHECK_WAIT 안에 응답이 없어도 열지 않는다
    (사용자 결정). 공개 설정(비공개 방)은 보지 않는다.
- Steam 로비 초대(InviteUserToLobby)는 보내지 않는다(사용자 결정).

실측 기록은 worker.log의 '[diag] worker invite_*' 표식에 남는다.
- 상대·로비는 diag.alias 가명만 남긴다 — 진단 로그 원칙(계정·로비 ID를 남기지 않음)을 되살렸다(사용자 결정 2026-12-03).
- 두 PC의 기록은 Steam 서버 시각(srv)과 초대 nonce로 맞춘다. 두 PC의 log-salt.txt를 같은 내용으로 맞추면 가명도 같아진다.
"""
import ctypes as C
import json
import os
import queue
import re
import time
import winreg
from uuid import uuid4

from bongo_chat import worker as worker_module
from bongo_chat.lobby import is_lobby_id, parse_presence

from diag import alias, mark

APP_ID = 3419430
KEY = "cattalk"            # 내 리치 프레즌스의 캣톡 키. Steam 화면에는 보이지 않는다
KEY_CHAT = "c1"            # 키 셋째 칸: 같은 로비 P2P 채팅을 받는다(2026-12-28). 옛 classify는 둘째 칸까지만 본다
HEARTBEAT = 10             # 사용자 결정(2026-12-02): 키를 고치는 간격(초)
STALE = 30                 # 사용자 결정: 마지막으로 고친 서버 시각에서 이만큼 지나면 OFF
INVITE_TTL = 30            # 사용자 명세(2026-12-07, 전에는 10): 초대 응답 대기(만료) 시간(초, Steam 서버 시각)
LEAVE_GRACE = 3            # 사용자 결정(2026-12-07): 로비 이탈 취소·초대자 이탈 철회 전 기다림(초) — 순단 오취소 방지
SESSION_GRACE = 10         # 사용자 결정(2026-12-03, 12-07 '그대로·별개'): 수락한 세션에 유효한 초대가 이만큼 오지 않으면 닫는다(초).
                           # 끝난 초대의 세션도 이만큼 뒤 닫는다. 연결 직후 첫 메시지까지 최대 약 1.1초(12-02 실측)
JOIN_FAILS = ("closed", "full", "kicked", "unchecked")   # 입장 전 확인 실패 사유(렌더러 문구는 chat/messages.ts)
CHANNEL = 7                # 프로브와 같은 P2P 채널
SEND_FLAGS = 8 | 32        # k_nSteamNetworkingSend_Reliable | k_nSteamNetworkingSend_AutoRestartBrokenSession
FRIEND_FLAG_IMMEDIATE = 0x04
RELATIONSHIP_FRIEND = 3
PERSONA_OFFLINE = 0        # k_EPersonaStateOffline. 친구 목록은 이것이 아닌 친구다(게임의 AnyOnline과 같은 기준)
PERSONA_INVISIBLE = 7      # k_EPersonaStateInvisible. Steam API는 내게도 알려 주지 않는다(숨김 가드 참고)
RESULT_OK = 1              # k_EResultOK(보내기 접수. 도착 알림은 없어 ack로 확인한다)
ICE_ENABLE = 104           # k_ESteamNetworkingConfig_P2P_Transport_ICE_Enable — 상대와 나눌 ICE 후보(IP 주소) 종류
ICE_DISABLE = 0            # ..._ICE_Enable_Disable: ICE를 하지 않고 IP 주소를 상대와 나누지 않는다 → Steam 중계(SDR)만(2026-12-28 결정)
CONFIG_GLOBAL, CONFIG_INT32, CONFIG_OK = 1, 1, (1, 2)   # 설정 범위 Global, 자료형 Int32, GetConfigValue OK·OKInherited
CONN_RELAYED = 16          # k_nSteamNetworkConnectionInfoFlags_Relayed — 연결이 중계(SDR·TURN)를 거친다
FRIEND_SCAN = 2.0          # 친구 목록을 다시 읽는 간격(초)
RESET_MIN = 1.0            # 지워진 키를 다시 쓰는 최소 간격(초)
PRECHECK_WAIT = 1.5        # 입장 전 확인(RequestLobbyData) 응답을 기다리는 상한(초). 넘기면 입장하지 않는다(사용자 결정 2026-12-07)
JOIN_WATCH = 30.0          # 입장 URL을 연 뒤 실제로 그 로비에 들어갔는지 지켜보는 시간(초)
GUEST_WATCH = 60.0         # 초대를 수락한 친구가 내 로비에 들어오는지 지켜보는 시간(초)
KEEPALIVE = 5.0            # 바뀐 것이 없어도 사이드카에 상태를 다시 보내는 간격(초)
FINISHED_KEEP = 60.0       # 끝난 초대를 기억하는 시간(늦게 온 응답을 '만료'로 돌려보내기 위해)
MAX_MESSAGE = 512
NONCE = re.compile(r"[0-9a-f]{8}")
LOBBY_DIGITS = re.compile(r"[0-9]{17,20}")   # ASCII 숫자만('²'처럼 isdigit은 참이지만 int가 실패하는 값을 막는다)
KEY_TIME = re.compile(r"[0-9]{1,12}")
LOBBY_TYPES = {0: "private", 1: "friends_only", 2: "public", 3: "invisible"}
CONN_STATES = {0: "none", 1: "connecting", 2: "finding_route", 3: "connected", 4: "closed_by_peer",
               5: "problem_detected_locally", -1: "fin_wait", -2: "linger", -3: "dead"}
END_REASONS = {0: "invalid", 1000: "app_generic", 2000: "app_exception_generic", 3001: "local_offline_mode",
               3002: "local_many_relay_connectivity", 3003: "local_hosted_server_primary_relay",
               3004: "local_network_config", 3005: "local_rights", 3006: "local_p2p_ice_no_public_addresses",
               4001: "remote_timeout", 4002: "remote_bad_crypt", 4003: "remote_bad_cert", 4006: "remote_bad_protocol_version",
               4007: "remote_p2p_ice_no_public_addresses", 5001: "misc_generic", 5002: "misc_internal_error",
               5003: "misc_timeout", 5005: "misc_steam_connectivity", 5006: "misc_no_relay_sessions_to_client",
               5008: "misc_p2p_rendezvous", 5009: "misc_p2p_nat_firewall", 5010: "misc_peer_sent_no_connection"}
NET_EXPORTS = (
    "SteamNetworkingMessages_SteamAPI_v002", "SteamNetworkingUtils_SteamAPI_v004", "ISteamNetworkingUtils_InitRelayNetworkAccess",
    "SteamNetworkingIdentity_SetSteamID64", "SteamNetworkingIdentity_GetSteamID64",
    "ISteamNetworkingMessages_SendMessageToUser", "ISteamNetworkingMessages_ReceiveMessagesOnChannel",
    "ISteamNetworkingMessages_AcceptSessionWithUser", "ISteamNetworkingMessages_GetSessionConnectionInfo",
    "ISteamNetworkingMessages_CloseSessionWithUser",   # 닫지 못하면 몰래 확인을 막을 수 없으니 초대 기능을 끈다
    "SteamNetworkingMessage_t_Release",
    "ISteamNetworkingUtils_SetGlobalConfigValueInt32",   # 중계만(ICE 끔)으로 두지 못하면 P2P를 쓰지 않는다(2026-12-28)
)


# 네이티브 배치는 프로브(2026-12-01 솔로 실측)와 같다
class Identity(C.Structure):          # SteamNetworkingIdentity, pack(1), 136 bytes
    _pack_ = 1
    _fields_ = [("type", C.c_int32), ("size", C.c_int32), ("raw", C.c_uint8 * 128)]


class NetMessage(C.Structure):        # SteamNetworkingMessage_t (m_idxLane까지)
    _fields_ = [("data", C.c_void_p), ("size", C.c_int), ("conn", C.c_uint32), ("peer", Identity),
                ("conn_user_data", C.c_int64), ("time_received", C.c_int64), ("number", C.c_int64),
                ("free_data", C.c_void_p), ("release", C.c_void_p), ("channel", C.c_int), ("flags", C.c_int),
                ("user_data", C.c_int64), ("lane", C.c_uint16), ("pad", C.c_uint16)]


class ConnInfo(C.Structure):          # SteamNetConnectionInfo_t, 696 bytes
    _fields_ = [("remote", Identity), ("user_data", C.c_int64), ("listen_socket", C.c_uint32),
                ("addr", C.c_uint8 * 18), ("pad1", C.c_uint16), ("pop_remote", C.c_uint32), ("pop_relay", C.c_uint32),
                ("state", C.c_int), ("end_reason", C.c_int), ("end_debug", C.c_char * 128),
                ("description", C.c_char * 128), ("flags", C.c_int), ("reserved", C.c_uint32 * 63)]


class LobbyInvite(C.Structure):       # 503 LobbyInvite_t
    _fields_ = [("user", C.c_uint64), ("lobby", C.c_uint64), ("game", C.c_uint64)]


class LobbyEnter(C.Structure):        # 504 LobbyEnter_t
    _fields_ = [("lobby", C.c_uint64), ("perms", C.c_uint32), ("locked", C.c_bool), ("response", C.c_uint32)]


class LobbyDataUpdate(C.Structure):   # 505 LobbyDataUpdate_t
    _fields_ = [("lobby", C.c_uint64), ("member", C.c_uint64), ("success", C.c_uint8)]


class JoinRequested(C.Structure):     # 333 GameLobbyJoinRequested_t
    _fields_ = [("lobby", C.c_uint64), ("friend", C.c_uint64)]


class RpJoinRequested(C.Structure):   # 337 GameRichPresenceJoinRequested_t
    _fields_ = [("friend", C.c_uint64), ("connect", C.c_char * 256)]


class RpUpdate(C.Structure):          # 336 FriendRichPresenceUpdate_t
    _fields_ = [("friend", C.c_uint64), ("app", C.c_uint32)]


assert C.sizeof(Identity) == 136 and C.sizeof(ConnInfo) == 696 and NetMessage.channel.offset == 192
assert NetMessage.peer.offset == 16 and ConnInfo.state.offset == 176 and C.sizeof(LobbyEnter) == 24


def classify(value, srv):
    """친구 캣톡 키 → ('on' | 'stale' | 'off', 나이 초 또는 None)."""
    if not value:
        return "off", None
    parts = value.split("|")
    if len(parts) >= 2 and parts[0] == "v1" and KEY_TIME.fullmatch(parts[1]):
        age = srv - int(parts[1])
        return ("on" if age <= STALE else "stale"), age
    return "stale", None   # 모르는 형식은 살아 있는 캣톡으로 보지 않는다


def key_chat(value):
    """캣톡 키 셋째 칸 이후에 KEY_CHAT이 있는가 = 같은 로비 P2P 채팅을 받는 캣톡(2026-12-28). 살아 있는지는 classify가 본다."""
    return bool(value) and KEY_CHAT in value.split("|")[2:]


def parse_message(raw):
    if not raw or len(raw) > MAX_MESSAGE:
        return None
    try:
        message = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return message if isinstance(message, dict) else None


def steam_id(value):
    """렌더러·메시지에서 온 SteamID64 문자열 → int. 형식이 틀리면 0."""
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{16,19}", value):
        return int(value)
    return 0


# ── 숨김 가드(사용자 결정 2026-12-03 — 자동 감지만, 못 읽으면 숨김이 아닌 것으로 본다) ──
# 내가 Steam에서 숨은 동안에는 친구의 세션 요청을 수락하지 않는다. 수락이 보낸 쪽에 '봉고캣 실행 중'을 알리기 때문이다.
# 거절(닫기)도 하지 않는다 — 거절도 신호다. 응답 없이 두면 보낸 쪽은 시간이 지나 끝난다.
# 공식 API로는 어느 숨김도 읽히지 않는다(12-03 1인 실측: GetPersonaState·GetFriendPersonaState(나)는 숨김·오프라인에도 '온라인').
# - 숨김(Invisible)·게임별 '비공개': Steam이 친구 목록 상태와 비공개 게임을 저장하는 내부 설정 파일(userdata/<계정>/config/
#   localconfig.vdf의 WebStorage > FriendStoreLocalPrefs_<계정>(JSON ePersonaState)·PrivateApps_<계정>(앱 ID JSON 배열))이
#   1~수 초 안에 바뀐다(실측). 공식 형식이 아니라 Steam 업데이트로 바뀔 수 있다 — 못 읽으면 숨김이 아닌 것으로 보고, 진단 로그에
#   읽기 실패만 남긴다.
# - 오프라인(친구 네트워크에서 로그아웃): 그 파일은 그대로다(실측). 대신 봉고캣이 실행 중인데도 Steam이 내 게임을 알려 주지
#   않는다(GetFriendGamePlayed(나)가 빈다. 온라인이면 실행 중인 게임이 나온다 — 실측).
# - 프로필 '게임 세부 정보' 비공개: API·이 파일·레지스트리 어디에도 흔적이 없어(실측) 막지 못한다.
def steam_root():
    """Steam 설치 폴더(HKCU\\Software\\Valve\\Steam의 SteamPath). 없으면 None. 테스트는 이 함수를 바꿔 낀다."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            value, _kind = winreg.QueryValueEx(key, "SteamPath")
    except OSError:
        return None
    return value if isinstance(value, str) and value else None


def vdf_string(text, key):
    """VDF 줄 `"key"  "value"`의 value(\\" \\\\ \\n \\t 이스케이프를 푼 글자). 줄 맨 앞의 키만 본다 — 다른 값 안의 글자로 잘못 잡지 않게.
    없으면 None."""
    found = re.search(r'^[ \t]*"' + re.escape(key) + r'"[ \t]+"((?:[^"\\\n]|\\.)*)"', text, re.MULTILINE)
    if found is None:
        return None
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), found.group(1))


def local_privacy(root, account32):
    """Steam 내부 설정 파일로 본 내 숨김 → (사유 'invisible'·'offline'·'private_app' | None, 읽기 실패 코드 | None)."""
    if not root:
        return None, "no_steam_path"
    try:
        with open(os.path.join(root, "userdata", str(account32), "config", "localconfig.vdf"), "rb") as handle:
            text = handle.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return None, "no_file"
    except OSError:
        return None, "read_error"
    raw = vdf_string(text, f"FriendStoreLocalPrefs_{account32}")
    if raw is None:
        return None, "no_prefs"
    try:
        state = json.loads(raw).get("ePersonaState")
    except (ValueError, AttributeError):
        return None, "bad_prefs"
    if type(state) is not int:
        return None, "bad_prefs"
    if state == PERSONA_INVISIBLE:
        return "invisible", None
    if state == PERSONA_OFFLINE:
        return "offline", None
    raw = vdf_string(text, f"PrivateApps_{account32}")
    if raw is None:
        return None, "no_private"
    try:
        apps = json.loads(raw)
    except ValueError:
        return None, "bad_private"
    if not isinstance(apps, list):
        return None, "bad_private"
    return ("private_app" if APP_ID in apps else None), None


class InviteAgent:
    """초대·친구·키 상태. worker는 연결이 흔들리면 같은 프로세스에서 Steam을 다시 초기화하므로(upstream), 상태는 Steam
    인스턴스가 아니라 이 객체(프로세스당 하나)에 둔다. Steam을 부르는 일은 그 틱의 Steam 인스턴스로 한다."""

    def __init__(self, events, stop):
        self.events, self.stop = events, stop
        self.steam = None
        self.game = None
        self.account = ""
        self.net = None              # 이 Steam 세션의 P2P: None = 아직 안 해 봄, False = 쓸 수 없음, True = 준비됨
        self.rp_last_set = float("-inf")
        self.rp_present = None
        self.rp_since = time.monotonic()
        self.rp_why = "initial"
        self.friends = {}            # uid → 마지막 스캔 행
        self.scan_at = float("-inf")
        self.outgoing = {}           # nonce → 내가 보낸 초대
        self.incoming = {}           # nonce → 받은 초대(아직 답하지 않음)
        self.sessions = {}           # uid → 수락했지만 아직 믿지 않는 세션(보여 준 초대가 없음)의 수락 시각
        self.linger = {}             # uid → 닫을 시각: 끝난 초대(답함·만료·Esc)의 세션. 응답이 전해질 시간을 두고 닫는다
        self.precheck = None         # 입장 사전 점검 중인 로비
        self.join_watch = None       # 입장 URL을 연 뒤 지켜보는 로비
        self.guests = {}             # 수락한 친구 uid → 내 로비 입장 감시
        self.outbox = []             # 꼭 보내야 하는 이벤트(입장 열기). 큐가 차면 다음 틱에 다시
        self.sent = None
        self.sent_at = float("-inf")
        self.failures = {}
        self.guard_error = None      # 숨김 가드가 내부 설정 파일을 마지막으로 읽을 때의 실패 코드(바뀔 때만 기록)
        self.chat = None             # 같은 로비 P2P 채팅(steam_p2p_chat.LobbyChat, 2026-12-28). 끼우지 않으면 None

    # ── 기록 ──
    def srv(self):
        try:
            return self.steam.invite_srv() if self.steam is not None and self.steam.initialized else 0
        except Exception:
            return 0

    def log(self, stage, **fields):
        mark("invite_" + stage, srv=self.srv(), **fields)

    def fail(self, stage, exc):
        now = time.monotonic()
        if now - self.failures.get(stage, float("-inf")) >= 10:
            self.failures[stage] = now
            # mark(stage, **fields)의 첫 인자 이름과 겹치지 않게 step으로 넘긴다(전에는 stage=로 넘겨 여기서 TypeError가 났다)
            mark("invite_error", step=stage, error=type(exc).__name__)

    def emit(self, event):
        try:
            self.events.put_nowait(event)
            return True
        except queue.Full:
            return False

    # ── Steam 세션 ──
    def attach(self, steam):
        self.steam, self.net = steam, None
        if self.chat is not None:
            self.chat.attach()   # 세션은 Steam 인스턴스마다 새로 연다

    def reset(self, account):
        if self.account:
            self.log("account_changed")
        self.account = account
        self.friends, self.outgoing, self.incoming, self.guests, self.sessions, self.linger = {}, {}, {}, {}, {}, {}
        self.precheck = self.join_watch = self.guard_error = None
        self.sent, self.scan_at = None, float("-inf")
        self.rp_present, self.rp_last_set, self.rp_why = None, float("-inf"), "initial"
        if self.chat is not None:
            self.chat.reset()

    def release(self, steam):
        """Steam.close 직전. 앱·게임 종료로 끝나는 세션이면 내 키를 지운다. 연결이 흔들려 다시 초기화하는 중이면 두어서
        친구 화면에 OFF가 깜빡이지 않게 한다(지우지 않은 Shutdown에도 키가 남는 것은 솔로 실측)."""
        final = self.stop.is_set() or (self.game is not None and not self.game.alive())
        if final and self.net:
            try:   # 앱·게임이 끝나면 그 로비를 떠나는 것이다 — 응답을 기다리는 내 초대를 취소한다(곧 Steam을 닫아 못 갈 수도 있다)
                self.cancel_left(steam, "", time.monotonic(), grace=0)
            except Exception as exc:
                self.fail("cancel", exc)
        if not final or self.rp_present is None:
            return
        try:
            ok = steam.invite_rp_set(KEY, "")
            self.log("rp_clear", returned=ok, reason="app_exit" if self.stop.is_set() else "game_exit")
        except Exception as exc:
            self.fail("rp_clear", exc)
        self.rp_present = None

    # ── 틱(스냅숏마다, 로비 밖 포함) ──
    def tick(self, live, state):
        steam = live.steam
        self.steam, self.game = steam, live.game
        account = state.get("account") or ""
        if not account:
            return
        if account != self.account:
            self.reset(account)
        now, srv = time.monotonic(), steam.invite_srv()
        lobby = state.get("lobby") if state.get("lobby_verified") else ""
        if self.net is None:   # 키보다 먼저: 키 셋째 칸(KEY_CHAT)은 P2P가 준비됐을 때만 쓴다
            try:
                self.net = steam.invite_net()
            except Exception as exc:
                self.fail("net", exc)
                self.net = False
            # ice = 지금 프로세스 전역 ICE 설정(0 = 끔, Steam 중계만). 읽지 못하면 None
            self.log("net", ready=self.net, ice=steam.invite_ice() if self.net else None)
        self.heartbeat(steam, int(account), srv, now)
        if self.net:
            try:
                self.receive(steam, srv, now)
            except Exception as exc:
                self.fail("receive", exc)   # 받기가 실패해도 아래 만료·세션 정리는 돈다
        self.expire(steam, srv, now)
        if self.net:
            self.cancel_left(steam, state.get("lobby") or "", now)
            self.sweep_sessions(steam, now)
            self.watch_connections(steam)
        if self.chat is not None:
            try:
                self.chat.tick(steam, state, srv, now)
            except Exception as exc:
                self.fail("chat_tick", exc)   # 같은 로비 P2P 채팅 쪽 오류가 초대·친구 목록을 멈추지 않게
        self.step_precheck(steam, int(account), now)
        self.step_join(lobby, now)
        self.step_guests(state, lobby, now)
        if now - self.scan_at >= FRIEND_SCAN:
            self.scan_at = now
            self.scan(steam, srv, now)
        self.publish(now)

    def heartbeat(self, steam, me, srv, now):
        value = steam.invite_rp(me, KEY)
        if value:
            if self.rp_present is not True:
                self.log("rp_visible", why=self.rp_why, after_ms=int((now - self.rp_since) * 1000))
            self.rp_present = True
            if now - self.rp_last_set >= HEARTBEAT:
                self.write_key(steam, srv, now)
        else:
            if self.rp_present:
                # 게임이 로비를 나가며 ClearRichPresence로 전부 지움(실측) 등. 곧바로 다시 쓴다
                self.log("rp_wiped", game_group=alias(parse_presence(steam.invite_rp(me, "steam_player_group"))))
                self.rp_since, self.rp_why = now, "reset_after_wipe"
            self.rp_present = False
            if now - self.rp_last_set >= RESET_MIN:
                ok = self.write_key(steam, srv, now)
                if self.rp_why != "initial":
                    self.log("rp_set", returned=ok)

    def write_key(self, steam, srv, now):
        self.rp_last_set = now
        chat = self.chat is not None and self.net   # 같은 로비 P2P 채팅을 받을 수 있을 때만 알린다(2026-12-28)
        return steam.invite_rp_set(KEY, f"v1|{srv}|{KEY_CHAT}" if chat else f"v1|{srv}")

    # ── 친구 목록(T3) ──
    def scan(self, steam, srv, now):
        """목록 대상 = 온라인인 Steam 친구(사용자 결정 2026-12-02). 기준은 게임 친구 목록(Heathen SteamFriendsListUI filter
        AnyOnline: 페르소나가 오프라인이 아님)과 같다. 그래서 Steam에서 게임 활동을 숨긴 친구도 들어간다(그 친구의 캣톡 키는 보이지
        않아 OFF로 나온다).
        - 캣톡 키: 모든 행에서 읽는다. 캣톡만 쓰는 키라 다른 게임 값과 섞이지 않는다.
        - 로비(RP steam_player_group → connect): Steam이 봉고캣 실행 중으로 알려 준 친구, 또는 캣톡 키가 보이는 친구에서 읽는다.
          봉고캣을 다른 게임(예: 미니 코지 룸)과 같이 켜 두면 Steam은 다른 게임을 '현재 게임'으로 알려 주지만, 그 친구의 RP에 캣톡 키가
          있으면 그 RP는 봉고캣 것이다(캣톡 키는 봉고캣 앱으로만 쓴다 — 실측: 키 4개 = 봉고캣 3개 + 캣톡). 사용자 결정 2026-12-07(1.1.0 핫픽스).
          키가 안 보이는 다른 게임 친구는 읽지 않는다(steam_player_group은 여러 게임이 쓰는 Steam 공용 키다).
        - GameInfo 로비: Steam이 봉고캣으로 알려 준 친구에서만(Steam이 알려 준 '현재 게임'의 로비라 다른 게임 것일 수 있다).
        - [참가]는 입장 전 확인(로비 데이터 요청 — 닫힘·정원·강퇴)을 거치므로 값이 틀려도 엉뚱한 곳으로 옮기지 않는다."""
        seen = {}
        for uid in steam.invite_friend_ids():
            app, game_lobby = steam.reported_game(uid)
            playing = app == APP_ID
            persona = steam.invite_persona(uid)
            if not playing and persona == PERSONA_OFFLINE:
                continue
            value = steam.invite_rp(uid, KEY)
            status, age = classify(value, srv)
            lobby, via = "0", "-"
            if playing or value:
                lobby = parse_presence(steam.invite_rp(uid, "steam_player_group"))
                if lobby == "0":
                    lobby = parse_presence(steam.invite_rp(uid, "connect"))
                if lobby == "0" and playing and game_lobby.isdigit() and is_lobby_id(int(game_lobby)):
                    lobby = game_lobby
                if lobby != "0":
                    via = "game" if playing else "key"   # key = 다른 게임이 잡혀 있지만 캣톡 키로 봉고캣 RP임을 안 경우
            row = {"id": str(uid), "name": steam.invite_name(uid), "status": status, "lobby": lobby if lobby != "0" else ""}
            seen[uid] = row
            before = self.friends.get(uid)
            if before is None:
                requested = steam.invite_request_rp(uid)
                # game: bongo = Steam이 봉고캣 실행 중으로 알려 줌, other = 다른 게임(게임 이름·ID는 남기지 않는다), none = 게임 정보 없음
                # (게임을 안 하거나 활동을 숨김 — API로는 구분되지 않는다)
                self.log("friend_seen", friend=alias(uid), status=status, age_s=age, lobby=alias(row["lobby"]), via=via,
                         game="bongo" if playing else "other" if app else "none", persona=persona,
                         gameinfo_lobby=alias(game_lobby) if playing else "-", rp_keys=steam.invite_rp_count(uid),
                         rp_requested=requested)
            else:
                if before["status"] != status:
                    self.log("friend_status", friend=alias(uid), before=before["status"], after=status, age_s=age,
                             persona=steam.invite_persona(uid))
                # 캣톡 키가 켜지며 로비도 같이 보이게 되는 경우(via=key)가 있어 상태 변화와 따로 남긴다(1.1.0 핫픽스)
                if before["lobby"] != row["lobby"]:
                    self.log("friend_lobby", friend=alias(uid), before=alias(before["lobby"]), after=alias(row["lobby"]), via=via)
        for uid in set(self.friends) - set(seen):
            self.log("friend_gone", friend=alias(uid), before=self.friends[uid]["status"], persona=steam.invite_persona(uid))
        self.friends = seen
        # 초대자 이탈(사용자 명세 2026-12-07): 그 로비에 있는 것이 보였던 초대자가 이제 그 로비에 보이지 않으면(다른 로비로 옮김·
        # 로비를 나감·봉고캣을 끔·목록에서 빠짐) 그 초대를 철회로 끝낸다. 한 번도 보인 적이 없으면(게임 활동을 숨김) 취소 신호로만 안다
        for nonce, entry in list(self.incoming.items()):
            row = seen.get(entry["from"])
            if row is not None and row["lobby"] == entry["lobby"]:
                entry["seen_in"], entry["gone"] = True, None   # 보인다(순단 뒤 돌아온 것이면 다시 센다)
            elif entry["seen_in"]:
                if entry["gone"] is None:
                    entry["gone"] = now
                elif now - entry["gone"] >= LEAVE_GRACE:
                    self.end_incoming(steam, nonce, "left", now)

    # ── P2P ──
    def reply(self, steam, uid, payload):
        if uid in self.linger:   # 닫을 시각이 정해진 세션으로 보내면 이 메시지가 전해질 시간을 다시 둔다(닫기는 보내던 것을 버린다)
            self.linger[uid] = max(self.linger[uid], time.monotonic() + SESSION_GRACE)
        try:
            return steam.invite_send(uid, payload)
        except Exception as exc:
            self.fail("send", exc)
            return None

    def receive(self, steam, srv, now):
        for sender, raw in steam.invite_receive():
            try:
                self.on_message(steam, sender, parse_message(raw), srv, now)
            except Exception as exc:   # 상대가 보낸 값 하나가 틱 전체(만료·세션 정리·발행)를 멈추지 않게
                self.fail("message", exc)
                self.distrust(steam, sender, "error")

    def on_message(self, steam, sender, message, srv, now):
        kind = message.get("t") if message else None
        nonce = message.get("n") if message else None
        if kind in ("invite", "ack", "accept", "decline", "expired", "cancel") and not (isinstance(nonce, str) and NONCE.fullmatch(nonce)):
            self.log("in_invalid", peer=alias(sender))
            self.distrust(steam, sender, "invalid")
        elif kind == "invite":
            self.on_invite(steam, sender, message, srv, now)
        elif kind in ("ack", "accept", "decline"):
            if not self.on_reply(steam, sender, message, now):
                self.distrust(steam, sender, "unmatched")
        elif kind in ("expired", "cancel"):
            self.on_host_notice(steam, sender, nonce, kind, now)
        else:
            self.log("msg_unknown", peer=alias(sender))   # 크기 등 상대가 고른 값은 남기지 않는다(로그에 표지를 심지 못하게)
            self.distrust(steam, sender, "unknown")

    def on_host_notice(self, steam, sender, nonce, kind, now):
        """보낸 쪽의 '만료'·'취소'(그 로비를 떠남, 사용자 명세 2026-12-07). 그 사람이 보낸 초대면 응답 없이 끝낸다 — 만료는 만료,
        취소는 철회로. 보여 준 초대도 끝낸다: 렌더러가 상단 지속 토스트로 남겨(철회는 펼쳐 있을 때만) '받음' 직후 알림으로 모달을
        닫아도 사용자는 초대를 알게 된다. 짝이 없으면 다른 모르는 메시지와 같이 세션을 닫는다."""
        entry = self.incoming.get(nonce)
        if entry is None or entry["from"] != sender:
            # nonce는 남기지 않는다(상대가 고른 값이라 로그에 표지를 심는 데 쓰일 수 있다)
            self.log("in_closed_by_host", peer=alias(sender), nonce="-", kind=kind, pending=False)
            self.distrust(steam, sender, "closed_by_host")
            return
        self.log("in_closed_by_host", peer=alias(sender), nonce=nonce, kind=kind, pending=True)
        self.end_incoming(steam, nonce, "expired" if kind == "expired" else "cancelled", now)

    def end_incoming(self, steam, nonce, reason, now):
        """받은 초대가 응답 없이 끝났다(reason: expired = 내 시계·보낸 쪽 알림, cancelled = 보낸 쪽 취소, left = 스캔에서 이탈).
        보여 준 초대의 세션은 SESSION_GRACE 뒤, 아니면 믿지 않는 세션이니 바로 닫는다(초대가 남지 않았을 때). 같은 로비에 다른 초대가
        남아 있지 않으면 그 카드가 끝난 것이라 사이드카에 invite_ended를 올린다(렌더러 토스트). 유령 초대는 올리지 않는다."""
        entry = self.incoming.pop(nonce, None)
        if entry is None:
            return
        self.log("in_ended", peer=alias(entry["from"]), nonce=nonce, reason=reason, shown=entry["shown"], ghost=entry["ghost"])
        if entry["shown"]:
            self.finish_session(entry["from"], now)
        else:
            self.distrust(steam, entry["from"], reason)
        if entry["ghost"] or any(e["lobby"] == entry["lobby"] and not e["ghost"] for e in self.incoming.values()):
            return
        self.outbox.append({"type": "invite_ended", "kind": "expired" if reason == "expired" else "withdrawn",
                            "nonce": nonce, "from": str(entry["from"]), "name": entry["name"], "lobby": entry["lobby"],
                            "host": entry["host"], "members": entry["members"]})

    def on_invite(self, steam, sender, message, srv, now):
        """받은 초대. 형식·관계·만료를 먼저 따지고, 통과하지 못하면 아무 응답 없이 세션을 닫는다(보안 수정 2026-12-03 — 전에는
        만료 검사보다 '받음'을 먼저 보내, 화면에 뜨지 않는 초대로도 실행 여부가 드러났다). 통과한 초대에도 '받음'은 아직 보내지
        않는다 — 렌더러에 실린 뒤 사이드카의 'shown' 명령(on_shown)으로 보낸다."""
        nonce, lobby, host = message.get("n"), str(message.get("lobby", "")), str(message.get("host", ""))
        exp, members = message.get("exp"), message.get("members")
        if not (isinstance(nonce, str) and NONCE.fullmatch(nonce) and LOBBY_DIGITS.fullmatch(lobby) and is_lobby_id(int(lobby))
                and host == str(sender) and type(exp) is int and type(members) is int and 0 <= members <= 1000):
            self.log("in_invalid", peer=alias(sender))
            self.distrust(steam, sender, "invalid")
            return
        if steam.invite_relationship(sender) != RELATIONSHIP_FRIEND:
            self.log("in_rejected", peer=alias(sender), reason="not_friend")
            self.distrust(steam, sender, "not_friend")
            return
        if nonce in self.incoming:
            return
        if exp <= srv:
            self.log("in_late", peer=alias(sender))   # 버린 초대의 nonce는 남기지 않는다(상대가 고른 값)
            self.distrust(steam, sender, "late")
            return
        exp = min(exp, srv + INVITE_TTL)   # 길어도 사용자 결정 대기 시간까지만 — 먼 미래 exp로 초대·세션을 붙잡지 못하게
        left = exp - srv
        for old in [n for n, e in self.incoming.items() if e["from"] == sender]:
            replaced = self.incoming.pop(old)   # 같은 친구의 새 초대가 옛 초대를 대신한다
            self.log("in_replaced", peer=alias(sender), nonce=old)
            if replaced["shown"]:
                self.finish_session(sender, now)   # 보여 준 초대가 끝났다 — 새 초대가 끝날 때까지는 keep()이 붙잡는다
        self.incoming[nonce] = {"from": sender, "lobby": lobby, "host": host, "members": members, "exp": exp, "at": now,
                                "name": steam.invite_name(sender), "shown": False, "ghost": False,
                                "seen_in": False,   # 친구 스캔에서 초대자가 그 로비에 있는 것이 보였는가(이탈 판정, scan)
                                "gone": None}       # 보이던 초대자가 처음 안 보인 시각(LEAVE_GRACE)
        self.log("in_invite", peer=alias(sender), lobby=alias(lobby), nonce=nonce, members=members, left_s=left)

    def on_reply(self, steam, sender, message, now):
        """내가 보낸 초대의 응답. 짝이 맞으면 True — 내가 초대한 상대와의 정상 대화라 그 세션은 믿는다."""
        nonce, kind = message.get("n"), message.get("t")
        entry = self.outgoing.get(nonce)
        if entry is None or entry["to"] != sender:
            self.log("out_unmatched", peer=alias(sender), kind=kind)
            return False
        self.sessions.pop(sender, None)
        after = int((now - entry["t0"]) * 1000)
        if kind == "ack":
            if entry["ack_ms"] is None:
                entry["ack_ms"] = after
                self.log("out_ack", peer=alias(sender), nonce=nonce, ack_ms=after)   # T1: 상대 렌더러에 초대가 실림
            return True
        if entry["result"] is not None:
            rc = None
            if not entry.get("late_sent"):   # 늦은 응답에 '만료'는 초대마다 한 번만(반복 응답으로 실행 여부를 계속 묻지 못하게)
                entry["late_sent"] = True
                self.finish_session(sender, now)   # 이 '만료'가 전해질 시간을 두고 닫는다
                rc = self.reply(steam, sender, {"t": "expired", "n": nonce})
            self.log("out_late", peer=alias(sender), nonce=nonce, answer=kind, after_ms=after, finished=entry["result"],
                     send_result=rc)
            return True
        entry["result"], entry["done"] = kind, now
        self.finish_session(sender, now)   # 내 초대가 끝났다 — 그 세션도 SESSION_GRACE 뒤 닫는다(사용자 결정: 끝난 초대 세션 10초)
        self.log("out_result", peer=alias(sender), nonce=nonce, result=kind, after_ms=after, ack_ms=entry["ack_ms"])
        if kind == "accept":
            self.guests[sender] = {"lobby": entry["lobby"], "t0": entry["t0"], "until": now + GUEST_WATCH, "nonce": nonce}
        return True

    def expire(self, steam, srv, now):
        for nonce, entry in self.outgoing.items():
            if entry["result"] is None and srv >= entry["exp"]:
                entry["result"], entry["done"] = "expired", now
                self.finish_session(entry["to"], now)   # 이 '만료' 알림이 전해질 시간을 두고 닫는다(바로 닫으면 버려진다)
                rc = self.reply(steam, entry["to"], {"t": "expired", "n": nonce}) if self.net else None
                self.log("out_expired", peer=alias(entry["to"]), nonce=nonce, ack_ms=entry["ack_ms"], send_result=rc)
        for nonce in [n for n, e in self.outgoing.items() if e["result"] is not None and now - e["done"] > FINISHED_KEEP]:
            del self.outgoing[nonce]
        for nonce in [n for n, e in self.incoming.items() if srv >= e["exp"]]:
            self.end_incoming(steam, nonce, "expired", now)

    def cancel_left(self, steam, here, now, grace=LEAVE_GRACE):
        """보낸 쪽(사용자 명세 2026-12-07): 응답을 기다리는 내 초대의 로비를 내가 떠났으면(다른 로비·로비 없음) 'cancel'을 보내고
        그 초대를 끝낸다. here = 지금 로비(worker가 찾은 로비, 없으면 ''). 떠난 상태가 grace 넘게 이어질 때만(순단 오취소 방지,
        사용자 결정 2026-12-07 — 그 안에 돌아오면 다시 센다). 앱·게임 종료(release)는 grace=0으로 바로 보낸다."""
        for nonce, entry in self.outgoing.items():
            if entry["result"] is not None:
                continue
            if here == entry["lobby"]:
                entry["away"] = None
                continue
            if entry["away"] is None:
                entry["away"] = now
            if now - entry["away"] < grace:
                continue
            entry["result"], entry["done"] = "cancelled", now
            self.finish_session(entry["to"], now)   # 이 '취소'가 전해질 시간을 두고 닫는다
            rc = self.reply(steam, entry["to"], {"t": "cancel", "n": nonce})
            self.log("out_cancel", peer=alias(entry["to"]), nonce=nonce, ack_ms=entry["ack_ms"], away_ms=int((now - entry["away"]) * 1000),
                     send_result=rc)

    # ── 숨김 가드(사용자 결정 2026-12-03, steam_root 위 설명) ──
    def hidden(self, steam):
        """내가 Steam에서 숨은 상태인가 → 사유('invisible'·'offline'·'private_app') | None. 1251 세션 요청 때 본다.
        내부 설정 파일을 못 읽으면 그 부분은 숨김이 아닌 것으로 보고(사용자 결정), 실패 코드는 바뀔 때만 남긴다."""
        me = int(self.account) if self.account else 0
        if not me:
            return None
        reason, error = local_privacy(steam_root(), me & 0xFFFFFFFF)
        if error != self.guard_error:
            self.guard_error = error
            if error:
                self.log("guard_unreadable", reason=error)
        if reason:
            return reason
        app, _lobby = steam.reported_game(me)
        return None if app else "offline"   # 봉고캣이 실행 중인데 내 게임이 비면 친구 네트워크에서 로그아웃한 상태(실측)

    # ── 세션 정리(보안 수정 2026-12-03) ──
    # 수락한 세션(1251)은 그 사람의 초대가 화면에 보이기 전까지 믿지 않는다. 보여 줄 초대 없이 끝나면 응답 없이 바로 닫는다.
    # 보여 준 초대의 세션은 초대가 끝난 뒤 SESSION_GRACE를 두고 닫는다 — 닫기는 보내던 메시지를 버리기 때문이다(GNS
    # CloseSessionWithUser는 linger 없이 닫음). 내가 초대한 상대와의 세션은 그 초대가 응답을 기다리는 동안 닫지 않는다.
    def keep(self, uid):
        """이 사람과의 세션을 지금 닫지 않을 이유: 초대(keep_invite), 또는 같은 로비 멤버라 P2P 채팅에 쓴다(2026-12-28 — 로비에서
        이미 서로 보여 세션으로 드러날 것이 없다. 나가면 chat이 닫는다)."""
        return self.keep_invite(uid) or (self.chat is not None and self.chat.keep(uid))

    def keep_invite(self, uid):
        """초대 쪽 이유: 받은 초대가 남아 있다(보여 주기 전이면 결정을 기다림 — 차단·빠른 Esc로 버린 '유령'
        초대도 그 만료까지 남겨, 닫히는 시각이 무시했을 때와 같게 한다), 또는 내 초대가 응답을 기다린다."""
        return (any(e["from"] == uid for e in self.incoming.values())
                or any(e["to"] == uid and e["result"] is None for e in self.outgoing.values()))

    def finish_session(self, uid, now):
        """보여 준 초대가 끝났다(답함·만료·Esc). 그 세션은 SESSION_GRACE 뒤 닫는다."""
        self.sessions.pop(uid, None)
        self.linger[uid] = now + SESSION_GRACE

    def distrust(self, steam, uid, reason):
        """보여 줄 초대 없이 온 메시지. 아직 믿지 않는 세션이고 닫지 않을 이유도 없으면 바로 닫는다."""
        if uid in self.sessions and not self.keep(uid):
            self.close_session(steam, uid, reason)

    def sweep_sessions(self, steam, now):
        """수락하고 SESSION_GRACE가 지나도 유효한 초대가 없는 세션(이 채널로 아무것도 오지 않은 세션 포함)과, 끝난 초대의
        세션 중 닫을 시각이 된 것을 닫는다."""
        for uid, at in list(self.sessions.items()):
            if now - at >= SESSION_GRACE and not self.keep(uid):
                self.close_session(steam, uid, "no_invite")
        for uid, until in list(self.linger.items()):
            if now >= until and not self.keep(uid):
                self.close_session(steam, uid, "finished")

    def close_session(self, steam, uid, reason):
        self.sessions.pop(uid, None)
        self.linger.pop(uid, None)
        try:
            ok = steam.invite_close(uid)
        except Exception as exc:
            self.fail("close", exc)
            ok = None
        self.log("session_closed", peer=alias(uid), reason=reason, result=ok)

    def watch_connections(self, steam):
        for nonce, entry in self.outgoing.items():
            if entry["result"] is not None:
                continue
            state, info = steam.invite_connection(entry["to"])
            key = (state, info.end_reason, bool(info.flags & CONN_RELAYED))
            if key != entry["conn"]:
                entry["conn"] = key
                # relayed = Steam 중계를 거침(2026-12-28 — ICE를 껐으니 연결되면 늘 True여야 한다. 주소·중계 위치는 남기지 않는다)
                self.log("out_conn", peer=alias(entry["to"]), nonce=nonce, state=CONN_STATES.get(state, state),
                         end_reason=info.end_reason, reason=END_REASONS.get(info.end_reason, "-"), relayed=key[2])

    # ── 명령(사이드카 → worker) ──
    def command(self, live, op):
        kind = op.get("op") if isinstance(op, dict) else None
        steam, state = live.steam, live.state
        self.steam, self.game = steam, live.game
        now, srv = time.monotonic(), steam.invite_srv()
        if kind == "send":
            return self.send_invite(steam, state, steam_id(op.get("to")), srv, now)
        if kind == "answer":
            return self.answer(steam, state, op.get("nonces", op.get("nonce")), op.get("answer"), srv, now)
        if kind == "join":
            return self.join_friend(steam, state, steam_id(op.get("friend")), now)
        if kind == "late_join":
            return self.late_join(steam, state, op.get("lobby"), op.get("host"), op.get("toast"), now)
        if kind == "shown":
            return self.on_shown(steam, op.get("nonce"), srv, now)
        if kind == "drop":
            return self.on_drop(steam, op.get("nonce"))
        if kind == "dismiss":
            return self.on_dismiss(steam, op.get("nonce"), now)
        if kind == "blocks" and self.chat is not None:
            return self.chat.set_blocks(op.get("account"), op.get("ids"))   # 앱 차단 목록(같은 로비 P2P 채팅, 2026-12-28)
        self.log("command_rejected", reason="bad_op")
        return "failed"

    def on_shown(self, steam, nonce, srv, now):
        """사이드카: 이 초대의 모달이 실제로 화면에 보였다(렌더러가 1초 넘게 띄움). 이제야 '받음'을 보내고 그 세션을 믿는다.
        그사이 만료됐으면 보내지 않는다."""
        entry = self.incoming.get(nonce) if isinstance(nonce, str) else None
        if entry is None or entry["ghost"] or srv >= entry["exp"]:
            self.log("in_shown_gone", expired=entry is not None and not entry["ghost"])
            return "gone"
        if entry["shown"]:
            return "accepted"
        entry["shown"] = True
        self.sessions.pop(entry["from"], None)
        rc = self.reply(steam, entry["from"], {"t": "ack", "n": nonce, "st": srv})
        self.log("in_shown", peer=alias(entry["from"]), nonce=nonce, ack_result=rc, after_ms=int((now - entry["at"]) * 1000))
        return "accepted"

    def on_drop(self, steam, nonce):
        """사이드카: 차단한 사람의 초대라 보여 주지 않는다. 응답 없이 화면에서만 버린다('유령'). 세션은 그 초대가 만료될 때까지
        두어, 무시한 초대와 같은 시각에 닫힌다 — 바로 닫으면 닫히는 시각으로 '차단당함'이 드러난다(보안 수정 2026-12-03)."""
        entry = self.incoming.get(nonce) if isinstance(nonce, str) else None
        if entry is None or entry["ghost"]:
            return "gone"
        entry["ghost"] = True
        self.log("in_dropped", peer=alias(entry["from"]), nonce=nonce, reason="blocked")
        return "accepted"

    def on_dismiss(self, steam, nonce, now):
        """사이드카: 사용자가 모달을 Esc로 닫았다(응답 없음 — 보낸 쪽은 만료로 풀린다). 보여 준 초대였으면 잊고 그 세션은
        SESSION_GRACE 뒤 닫는다(사용자 결정). 보여 주기 전(1초 안)이었으면 차단과 같이 '유령'으로 두어 무시한 초대와 같은 시각에
        닫는다 — 바로 닫으면 닫히는 시각으로 '사람이 화면 앞에 있음'이 드러난다."""
        entry = self.incoming.get(nonce) if isinstance(nonce, str) else None
        if entry is None or entry["ghost"]:
            return "gone"
        self.log("in_dismissed", peer=alias(entry["from"]), nonce=nonce, shown=entry["shown"])
        if entry["shown"]:
            del self.incoming[nonce]
            self.finish_session(entry["from"], now)
        else:
            entry["ghost"] = True
        return "accepted"

    def send_invite(self, steam, state, uid, srv, now):
        reason = ("net_unavailable" if not self.net else "no_lobby" if not state.get("lobby_verified")
                  else "bad_target" if not uid else "not_friend" if steam.invite_relationship(uid) != RELATIONSHIP_FRIEND
                  else "busy" if any(e["to"] == uid and e["result"] is None for e in self.outgoing.values()) else None)
        if reason:
            self.log("out_rejected", peer=alias(uid), reason=reason)
            return reason
        lobby, nonce, exp = state["lobby"], uuid4().hex[:8], srv + INVITE_TTL
        members = len(state.get("members") or [])
        self.sessions.pop(uid, None)   # 내가 먼저 말을 건 상대 — 정상 대화다(그 사람의 믿지 않는 세션이 있었어도)
        rc = self.reply(steam, uid, {"t": "invite", "v": 1, "n": nonce, "lobby": lobby, "host": state["account"],
                                     "exp": exp, "members": members})
        friend = self.friends.get(uid) or {}
        self.outgoing[nonce] = {"to": uid, "exp": exp, "t0": now, "ack_ms": None, "result": None, "done": None,
                                "lobby": lobby, "conn": None, "away": None}   # away = 내가 그 로비를 처음 떠난 시각(LEAVE_GRACE)
        self.log("out_invite", peer=alias(uid), lobby=alias(lobby), nonce=nonce, exp=exp, members=members, send_result=rc,
                 peer_status=friend.get("status", "-"))
        if rc != RESULT_OK:
            self.outgoing[nonce].update(result="send_failed", done=now)   # 보내지 못함: 바로 풀린다(응답 대기 없음)
        return "accepted"

    def answer(self, steam, state, nonces, answer, srv, now):
        """받은 초대 카드에 답한다. 같은 로비 초대를 묶은 카드(사용자 명세 2026-12-07)는 그 초대 전부에 답하고, [참가]여도 입장은
        한 번만 한다. nonces = 한 로비의 초대 번호 목록(문자열 하나도 받는다)."""
        nonces = [nonces] if isinstance(nonces, str) else nonces if isinstance(nonces, list) else []
        entries = [(n, self.incoming.get(n) if isinstance(n, str) else None) for n in nonces]
        reason = ("gone" if not entries or any(e is None or e["ghost"] for _, e in entries)
                  else "bad_answer" if answer not in ("accept", "decline")
                  else "mixed" if len({e["lobby"] for _, e in entries}) != 1 else None)
        if reason:
            self.log("answer_rejected", reason=reason)
            return "gone"
        join = None
        for nonce, entry in entries:
            del self.incoming[nonce]
            late = srv >= entry["exp"]
            self.finish_session(entry["from"], now)   # 사용자가 답했다 — 이 응답이 전해질 시간을 두고 닫는다(바로 닫으면 버려진다)
            rc = self.reply(steam, entry["from"], {"t": answer, "n": nonce, "st": srv})
            self.log("answer", peer=alias(entry["from"]), nonce=nonce, answer=answer, late=late, send_result=rc,
                     after_ms=int((now - entry["at"]) * 1000))
            if answer == "accept" and not late and join is None:
                join = entry
        if join is not None:
            self.start_join(steam, state, join["lobby"], join["host"], "invite", now)
        return "accepted"

    def late_join(self, steam, state, lobby, host, toast, now):
        """만료 토스트의 [참가](사용자 명세 2026-12-07 — 늦은 참가). 보낸 쪽에는 응답하지 않고(이미 만료) 로비만 다시 확인해 들어간다.
        로비·초대자는 사이드카가 그 토스트에 남겨 둔 값이다."""
        lobby = lobby if isinstance(lobby, str) else ""
        host_id = steam_id(host)
        if not (LOBBY_DIGITS.fullmatch(lobby) and is_lobby_id(int(lobby)) and host_id):
            self.log("join_rejected", reason="bad_target", source="late")
            return "failed"
        self.start_join(steam, state, lobby, str(host_id), "late", now, toast if isinstance(toast, str) else None)
        return "accepted"

    def join_friend(self, steam, state, uid, now):
        row = self.friends.get(uid)
        if not row or not row["lobby"]:
            self.log("join_rejected", friend=alias(uid), reason="no_lobby" if row else "not_listed")
            return "no_lobby"
        self.start_join(steam, state, row["lobby"], str(uid), "list", now)
        return "accepted"

    # ── 입장(T4) ──
    def start_join(self, steam, state, lobby, host, source, now, toast=None):
        sent = steam.invite_request_lobby_data(int(lobby))
        current = state.get("lobby") if state.get("lobby_verified") else ""
        self.precheck = {"lobby": lobby, "host": host, "source": source, "t0": now, "deadline": now + PRECHECK_WAIT,
                         "success": None, "dt_ms": None, "from": current, "toast": toast}
        self.log("join_start", source=source, lobby=alias(lobby), host=alias(host), current=alias(current), request_sent=sent)

    def step_precheck(self, steam, me, now):
        """입장 전 확인(사용자 명세 2026-12-07): 로비가 살아 있고(RequestLobbyData 성공·닫힘 표시 없음) 정원이 남고 내가 강퇴
        목록에 없을 때만 연다. PRECHECK_WAIT 안에 응답이 없어도 열지 않는다(사용자 결정). 실패는 join_failed로 올려 렌더러가
        안내한다 — 게임은 지금 로비에 그대로 있다."""
        check = self.precheck
        if check is None or (check["success"] is None and now < check["deadline"]):
            return
        self.precheck = None
        meta = steam.invite_lobby_meta(int(check["lobby"]), me)
        limit = meta.get("limit") or 0
        reason = ("unchecked" if check["success"] is None else "closed" if check["success"] != 1 or meta["closed"]
                  else "kicked" if meta["kicked"] else "full" if limit > 0 and meta["num_members"] >= limit else None)
        self.log("join_precheck", lobby=alias(check["lobby"]), success=check["success"], dt_ms=check["dt_ms"],
                 result=reason or "open", **meta)
        if reason:
            self.outbox.append({"type": "join_failed", "reason": reason, "source": check["source"], "toast": check["toast"]})
            return
        self.outbox.append({"type": "join_open", "uri": f"steam://joinlobby/{APP_ID}/{check['lobby']}/{check['host']}",
                            "toast": check["toast"]})
        self.log("join_open", lobby=alias(check["lobby"]), source=check["source"])
        # left: 입장을 시작할 때 다른 로비에 있었으면, 게임이 그 로비를 나간 순간을 한 번 기록한다(로비 밖에서 시작했으면 기록할 것 없음)
        self.join_watch = {"lobby": check["lobby"], "t0": now, "until": now + JOIN_WATCH, "source": check["source"],
                           "left": not check["from"]}

    def step_join(self, lobby, now):
        watch = self.join_watch
        if watch is None:
            return
        after = round(now - watch["t0"], 2)
        if lobby == watch["lobby"]:
            self.log("join_result", entered=True, after_s=after, lobby=alias(lobby), source=watch["source"])
            self.join_watch = None
        elif now >= watch["until"]:
            self.log("join_result", entered=False, after_s=after, lobby=alias(watch["lobby"]), now_lobby=alias(lobby),
                     source=watch["source"])
            self.join_watch = None
        elif not lobby and not watch["left"]:
            watch["left"] = True
            self.log("join_left_previous", after_s=after)

    def step_guests(self, state, lobby, now):
        members = set(state.get("members") or [])
        for uid, guest in list(self.guests.items()):
            after = int((now - guest["t0"]) * 1000)
            if lobby != guest["lobby"]:
                self.log("out_guest_watch_end", peer=alias(uid), reason="my_lobby_changed")
            elif str(uid) in members:
                self.log("out_guest_joined", peer=alias(uid), nonce=guest["nonce"], after_ms=after)
            elif now >= guest["until"]:
                self.log("out_guest_not_joined", peer=alias(uid), nonce=guest["nonce"], after_ms=after)
            else:
                continue
            del self.guests[uid]

    # ── 콜백(ManualDispatch, pump 안) ──
    def callback(self, steam, kind, data, size):
        if not data:
            return
        if kind == 1251:   # SteamNetworkingMessagesSessionRequest_t
            uid = steam.invite_identity(data)
            friend = steam.invite_relationship(uid) == RELATIONSHIP_FRIEND
            # 내 초대가 응답을 기다리는 상대의 세션은 정상 대화다(끝난 초대의 늦은 응답은 on_reply가 짝을 확인한 뒤 믿는다)
            awaiting = any(e["to"] == uid and e["result"] is None for e in self.outgoing.values())
            # 같은 로비 P2P 채팅(사용자 결정 2026-12-28): 지금 내 로비 멤버이고 차단(앱·Steam)하지 않은 사람이면 친구가 아니어도 받는다.
            # 로비에서 이미 서로 보이므로 숨김 가드도 보지 않는다. 초대는 여전히 친구만(on_invite)
            member = bool(self.net) and self.chat is not None and self.chat.accepts(steam, uid)
            # 숨김 가드: 내가 숨은 동안에는 수락하지 않는다(닫지도 않는다). 내가 먼저 초대한 상대는 이미 나를 알아 예외다
            guard = None
            if friend and self.net and not awaiting and not member:
                try:
                    guard = self.hidden(steam)
                except Exception as exc:   # 판정하지 못하면 숨김이 아닌 것으로 본다(사용자 결정: 못 읽으면 수락)
                    self.fail("guard", exc)
            accepted = steam.invite_accept(uid) if self.net and (member or (friend and not guard)) else False
            if accepted and member:
                self.chat.opened(uid)   # 같은 로비 세션: 멤버인 동안 두고, 나가면 chat이 닫는다
            elif accepted and not awaiting:
                self.sessions[uid] = time.monotonic()   # 그 밖에는 그 사람의 초대가 화면에 보일 때까지 믿지 않는다
            self.log("session_request", peer=alias(uid), friend=friend, accepted=accepted, guard=guard or "-", member=member)
        elif kind == 1252:   # SteamNetworkingMessagesSessionFailed_t
            info = C.cast(data, C.POINTER(ConnInfo)).contents
            self.log("session_failed", peer=alias(steam.invite_identity(C.addressof(info.remote))),
                     state=CONN_STATES.get(info.state, info.state), end_reason=info.end_reason,
                     reason=END_REASONS.get(info.end_reason, "-"))
        elif kind == 503 and size >= C.sizeof(LobbyInvite):   # T8: 누가 Steam·게임으로 나를 초대 — 이 worker가 받았는지
            value = C.cast(data, C.POINTER(LobbyInvite)).contents
            self.log("cb_lobby_invite", inviter=alias(value.user), lobby=alias(value.lobby),
                     game="bongo" if (value.game & 0xFFFFFF) == APP_ID else "other")   # 다른 게임 ID는 남기지 않는다
        elif kind == 333 and size >= C.sizeof(JoinRequested):
            value = C.cast(data, C.POINTER(JoinRequested)).contents
            self.log("cb_join_requested", lobby=alias(value.lobby), friend=alias(value.friend))
        elif kind == 337 and size >= C.sizeof(RpJoinRequested):
            value = C.cast(data, C.POINTER(RpJoinRequested)).contents
            # connect 문자열에는 로비 ID가 들어 있을 수 있어 길이만 남긴다
            self.log("cb_rp_join_requested", friend=alias(value.friend), connect_len=len(value.connect))
        elif kind == 504 and size >= C.sizeof(LobbyEnter):
            value = C.cast(data, C.POINTER(LobbyEnter)).contents
            self.log("cb_lobby_enter", lobby=alias(value.lobby), response=value.response)
        elif kind == 505 and size >= C.sizeof(LobbyDataUpdate):
            value = C.cast(data, C.POINTER(LobbyDataUpdate)).contents
            check = self.precheck
            if check and value.lobby == int(check["lobby"]) and value.member == value.lobby and check["success"] is None:
                check["success"], check["dt_ms"] = value.success, int((time.monotonic() - check["t0"]) * 1000)
        elif kind == 336 and size >= C.sizeof(RpUpdate):
            value = C.cast(data, C.POINTER(RpUpdate)).contents
            if value.friend in self.friends:
                self.log("cb_rp_update", friend=alias(value.friend))
            elif self.chat is not None:
                self.chat.rp_updated(value.friend)   # 친구 아닌 로비 멤버: RequestFriendRichPresence의 응답(2026-12-28)

    # ── 사이드카로 ──
    def publish(self, now):
        while self.outbox and self.emit(self.outbox[0]):
            self.outbox.pop(0)
        friends = sorted(self.friends.values(), key=lambda row: row["id"])
        incoming = [{"nonce": n, "from": str(e["from"]), "name": e["name"], "members": e["members"], "exp": e["exp"],
                     "lobby": e["lobby"]}
                    for n, e in sorted(self.incoming.items(), key=lambda item: item[1]["at"]) if not e["ghost"]]
        # seen = 상대가 '받음'을 보냄(모달이 1초 넘게 보임) — 렌더러가 그 친구 행에 '봤어요'를 띄운다(사용자 명세 2026-12-07)
        outgoing = [{"to": str(e["to"]), "nonce": n, "seen": e["ack_ms"] is not None}
                    for n, e in self.outgoing.items() if e["result"] is None]
        snapshot = {"friends": friends, "incoming": incoming, "outgoing": outgoing}
        if snapshot == self.sent and now - self.sent_at < KEEPALIVE:
            return
        if self.emit({"type": "invite_state", "account": self.account, **snapshot}):
            self.sent, self.sent_at = snapshot, now


def install(events, stop):
    """worker 시작 때 한 번(run_worker_with_default). 다른 글루 뒤에 끼워 그 위에 얹는다."""
    agent = InviteAgent(events, stop)
    base_steam = worker_module.Steam

    class SteamInviteAware(base_steam):
        def _start(self):
            super()._start()
            agent.attach(self)
            raw_next = self.next_callback

            def next_callback(pipe, ref):
                ok = raw_next(pipe, ref)
                if ok:
                    callback = ref._obj   # upstream pump이 넘긴 byref(Callback)의 원래 구조체. 해제(FreeLastCallback) 전이다
                    try:
                        agent.callback(self, callback.kind, callback.data, callback.size)
                    except Exception as exc:
                        agent.fail(f"callback_{callback.kind}", exc)
                return ok
            self.next_callback = next_callback

        def _fn(self, name, result, *arguments):
            cache = self.__dict__.setdefault("_invite_fn", {})   # Steam 인스턴스(= DLL 로드)마다 한 번 묶는다
            fn = cache.get(name)
            if fn is None:
                fn = cache[name] = self.bind(name, result, *arguments)
            return fn

        def _has(self, name):
            return hasattr(self.dll, "SteamAPI_" + name)

        def invite_srv(self):
            return int(self._fn("ISteamUtils_GetServerRealTime", C.c_uint32, C.c_void_p)(self.utils))

        def invite_rp(self, uid, key):
            value = self._fn("ISteamFriends_GetFriendRichPresence", C.c_char_p, C.c_void_p, C.c_uint64, C.c_char_p)(
                self.friends, int(uid), key.encode())
            return (value or b"").decode("utf-8", "replace")[:256]

        def invite_rp_count(self, uid):
            if not self._has("ISteamFriends_GetFriendRichPresenceKeyCount"):
                return -1
            return int(self._fn("ISteamFriends_GetFriendRichPresenceKeyCount", C.c_int, C.c_void_p, C.c_uint64)(
                self.friends, int(uid)))

        def invite_rp_set(self, key, value):
            return bool(self._fn("ISteamFriends_SetRichPresence", C.c_bool, C.c_void_p, C.c_char_p, C.c_char_p)(
                self.friends, key.encode(), value.encode()))

        def invite_request_rp(self, uid):
            if not self._has("ISteamFriends_RequestFriendRichPresence"):
                return False
            self._fn("ISteamFriends_RequestFriendRichPresence", None, C.c_void_p, C.c_uint64)(self.friends, int(uid))
            return True

        def invite_friend_ids(self):
            count = int(self._fn("ISteamFriends_GetFriendCount", C.c_int, C.c_void_p, C.c_int)(self.friends, FRIEND_FLAG_IMMEDIATE))
            at = self._fn("ISteamFriends_GetFriendByIndex", C.c_uint64, C.c_void_p, C.c_int, C.c_int)
            return [int(at(self.friends, i, FRIEND_FLAG_IMMEDIATE)) for i in range(max(0, min(count, 2000)))]

        def invite_name(self, uid):
            nickname = self._fn("ISteamFriends_GetPlayerNickname", C.c_char_p, C.c_void_p, C.c_uint64)(self.friends, int(uid))
            persona = self._fn("ISteamFriends_GetFriendPersonaName", C.c_char_p, C.c_void_p, C.c_uint64)(self.friends, int(uid))
            return self.text(nickname or persona)

        def invite_relationship(self, uid):
            return int(self._fn("ISteamFriends_GetFriendRelationship", C.c_int, C.c_void_p, C.c_uint64)(self.friends, int(uid)))

        def invite_persona(self, uid):
            if not self._has("ISteamFriends_GetFriendPersonaState"):
                return -1
            return int(self._fn("ISteamFriends_GetFriendPersonaState", C.c_int, C.c_void_p, C.c_uint64)(self.friends, int(uid)))

        def invite_request_lobby_data(self, lobby):
            if not self._has("ISteamMatchmaking_RequestLobbyData"):
                return False
            return bool(self._fn("ISteamMatchmaking_RequestLobbyData", C.c_bool, C.c_void_p, C.c_uint64)(self.matchmaking, lobby))

        def invite_lobby_meta(self, lobby, me):
            get = lambda key: self.text(self.lobby_data(self.matchmaking, lobby, key.encode()))   # noqa: E731
            kind, kick = get("PRIVATE_LOBBY"), get("z_heathenKick")
            # 로비 주인이 정하는 문자열이라 표준값이 아니면 원문 대신 'other'로만 남긴다
            meta = {"type": LOBBY_TYPES.get(int(kind), "other") if re.fullmatch(r"-?[0-9]{1,3}", kind) else ("other" if kind else "?"),
                    "closed": bool(get("LobbyClosed")), "kicked": f"[{me}]" in kick,
                    "num_members": int(self.member_count(self.matchmaking, lobby))}
            if self._has("ISteamMatchmaking_GetLobbyMemberLimit"):
                meta["limit"] = int(self._fn("ISteamMatchmaking_GetLobbyMemberLimit", C.c_int, C.c_void_p, C.c_uint64)(
                    self.matchmaking, lobby))
            if self._has("ISteamMatchmaking_GetLobbyOwner"):
                meta["owner"] = alias(self._fn("ISteamMatchmaking_GetLobbyOwner", C.c_uint64, C.c_void_p, C.c_uint64)(
                    self.matchmaking, lobby))
            return meta

        # P2P(SteamNetworkingMessages). 이 Steam 세션에서 처음 쓸 때 연다. export가 없으면 False(초대만 꺼지고 나머지는 돈다)
        def invite_net(self):
            if any(not self._has(name) for name in NET_EXPORTS):
                return False
            self._msgs = self._fn("SteamNetworkingMessages_SteamAPI_v002", C.c_void_p)()
            self._utils = utils = self._fn("SteamNetworkingUtils_SteamAPI_v004", C.c_void_p)()
            if not self._msgs or not utils:
                return False
            # Steam 중계만(사용자 결정 2026-12-28): 세션을 만들기 전에 ICE를 끈다 — IP 주소를 상대와 나누지 않는다(GNS
            # steamnetworkingtypes.h: ICE_Enable_Disable). 이 프로세스 전역이라 초대 연결도 중계만 쓴다. 끄지 못하면 P2P를 쓰지 않는다
            if not self._fn("ISteamNetworkingUtils_SetGlobalConfigValueInt32", C.c_bool, C.c_void_p, C.c_int, C.c_int32)(
                    utils, ICE_ENABLE, ICE_DISABLE):
                return False
            self._fn("ISteamNetworkingUtils_InitRelayNetworkAccess", None, C.c_void_p)(utils)
            return True

        def invite_ice(self):
            """지금 프로세스 전역 ICE 설정값(진단 — 0이면 끔). 읽지 못하면 None."""
            if not getattr(self, "_utils", None) or not self._has("ISteamNetworkingUtils_GetConfigValue"):
                return None
            kind, value, size = C.c_int(CONFIG_INT32), C.c_int32(), C.c_size_t(C.sizeof(C.c_int32))
            result = self._fn("ISteamNetworkingUtils_GetConfigValue", C.c_int, C.c_void_p, C.c_int, C.c_int, C.c_ssize_t,
                              C.POINTER(C.c_int), C.c_void_p, C.POINTER(C.c_size_t))(
                self._utils, ICE_ENABLE, CONFIG_GLOBAL, 0, C.byref(kind), C.byref(value), C.byref(size))
            return int(value.value) if result in CONFIG_OK and kind.value == CONFIG_INT32 else None

        def _identity(self, uid):
            identity = Identity()
            self._fn("SteamNetworkingIdentity_SetSteamID64", None, C.POINTER(Identity), C.c_uint64)(C.byref(identity), int(uid))
            return identity

        def invite_identity(self, address):
            return int(self._fn("SteamNetworkingIdentity_GetSteamID64", C.c_uint64, C.POINTER(Identity))(
                C.cast(address, C.POINTER(Identity))))

        # channel: 초대는 CHANNEL, 같은 로비 P2P 채팅은 steam_p2p_chat.CHAT_CHANNEL(2026-12-28 — 옛 캣톡은 그 채널을 읽지 않는다)
        def invite_send(self, uid, payload, channel=CHANNEL):
            raw = json.dumps(payload, separators=(",", ":")).encode()
            buffer = C.create_string_buffer(raw, len(raw))
            return int(self._fn("ISteamNetworkingMessages_SendMessageToUser", C.c_int, C.c_void_p, C.POINTER(Identity),
                                C.c_void_p, C.c_uint32, C.c_int, C.c_int)(
                self._msgs, C.byref(self._identity(uid)), buffer, len(raw), SEND_FLAGS, channel))

        def invite_receive(self, channel=CHANNEL):
            received = []
            messages = (C.POINTER(NetMessage) * 32)()
            count = self._fn("ISteamNetworkingMessages_ReceiveMessagesOnChannel", C.c_int, C.c_void_p, C.c_int,
                             C.POINTER(C.POINTER(NetMessage)), C.c_int)(self._msgs, channel, messages, 32)
            release = self._fn("SteamNetworkingMessage_t_Release", None, C.POINTER(NetMessage))
            for i in range(max(0, count)):
                message = messages[i].contents
                try:
                    sender = self.invite_identity(C.addressof(message.peer))
                    received.append((sender, C.string_at(message.data, min(message.size, MAX_MESSAGE + 1))))
                finally:
                    release(messages[i])
            return received

        def invite_accept(self, uid):
            return bool(self._fn("ISteamNetworkingMessages_AcceptSessionWithUser", C.c_bool, C.c_void_p, C.POINTER(Identity))(
                self._msgs, C.byref(self._identity(uid))))

        def invite_close(self, uid):
            return bool(self._fn("ISteamNetworkingMessages_CloseSessionWithUser", C.c_bool, C.c_void_p, C.POINTER(Identity))(
                self._msgs, C.byref(self._identity(uid))))

        def invite_connection(self, uid):
            info = ConnInfo()
            state = self._fn("ISteamNetworkingMessages_GetSessionConnectionInfo", C.c_int, C.c_void_p, C.POINTER(Identity),
                             C.POINTER(ConnInfo), C.c_void_p)(self._msgs, C.byref(self._identity(uid)), C.byref(info), None)
            return int(state), info

        def close(self):
            if self.initialized:
                agent.release(self)
            super().close()

    worker_module.Steam = SteamInviteAware

    base_live = worker_module.LiveConnection

    class LiveInviteAware(base_live):
        def snapshot(self):
            result = super().snapshot()
            try:
                agent.tick(self, result[0])
            except Exception as exc:
                agent.fail("tick", exc)   # 초대·친구 쪽 오류가 채팅 연결을 흔들지 않는다
            return result

        def send(self, command):
            op = command.get("invite")
            if op is None:
                return super().send(command)
            try:
                return agent.command(self, op)
            except Exception as exc:
                agent.fail("command", exc)
                return "failed"

    worker_module.LiveConnection = LiveInviteAware
    return agent
