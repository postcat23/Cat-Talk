"""친구 목록·캣톡 초대·입장(feat/lobby-invite 2인 실측 베타) 로직 검증. 실제 Steam·게임은 쓰지 않는다.
가짜 Steam 두 대(호스트·손님)를 가짜 P2P로 잇고, 서버 시각과 monotonic 시계를 직접 움직인다.

보는 것:
- worker 글루(steam_invite.InviteAgent)
  - 친구 스캔(ON·STALE·OFF, 로비 출처)과 캣톡 키 heartbeat·지워짐 뒤 다시 쓰기·종료 때 지우기
  - 초대 → 받음(ack) → 수락 → 입장 사전 점검 → 입장 열기 → 입장 확인 / 거절 / 만료 / 늦은 응답
  - 친구 아님·형식 오류 거절, 보내기 거절 사유
  - 숨김 가드: 내가 숨김·오프라인·봉고캣 '비공개'면 세션을 수락하지 않음(가짜 Steam 폴더의 내부 설정 파일·내 게임 보고),
    못 읽으면 수락(실패 코드는 바뀔 때만 기록)
- 사이드카(invite_view.InviteView와 server 연결): view 행(내 로비·다른 로비·없음, 응답 대기, 차단 제외, 이름순), 받은 초대,
  요청 검증, worker 명령, 입장 열기 알림 형식

사용: py -3.11 tools/invite/test_invite.py
"""
import atexit
import ctypes as C
import hashlib
import hmac
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "sidecar"), str(ROOT / "src")]
import steam_invite as si  # noqa: E402
from invite_view import INVITE_ID, InviteView  # noqa: E402

failed = 0


def check(name, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'} {name}{'  ' + str(detail) if detail else ''}")


from bongo_chat.lobby import lobby_from_account  # noqa: E402

HOST, GUEST, STRANGER, STALE_F, IDLE_F, AWAY_F = (76561198000000001, 76561198000000002, 76561198000000003,
                                                    76561198000000004, 76561198000000005, 76561198000000006)
OFFLINE_F, HIDDEN_F = 76561198000000007, 76561198000000008
LOBBY_H = lobby_from_account(0x1DFD4F62)   # 호스트 로비(실제 로비 ID 형식)
LOBBY_G = lobby_from_account(0x0BADCAFE)   # 손님이 원래 있던 로비


class Clock:
    def __init__(self):
        self.mono, self.srv = 1000.0, 1_700_000_000

    def monotonic(self):
        return self.mono

    def advance(self, seconds):
        self.mono += seconds
        self.srv += int(seconds)


CLOCK = Clock()
si.time = CLOCK          # 글루의 time.monotonic을 가짜 시계로
LOGS = []
ALL_LOGS = []            # 지우지 않고 모은다 — 끝에서 생 계정·로비 ID가 하나도 없는지 본다


def _mark(stage, **fields):   # 진단 표식을 모은다
    LOGS.append((stage, fields))
    ALL_LOGS.append((stage, fields))


si.mark = _mark


def logged(stage, **match):
    return [f for s, f in LOGS if s == stage and all(f.get(k) == v for k, v in match.items())]


class Info:
    def __init__(self, end_reason=0, flags=si.CONN_RELAYED):   # 2026-12-28: ICE를 끄므로 연결은 늘 중계
        self.end_reason, self.flags = end_reason, flags


class FakeSteam:
    """steam_invite가 부르는 Steam 메서드만 흉내 낸다. rp는 (uid, key) → 값, P2P는 상대 FakeSteam의 inbox로 간다."""
    network = {}

    def __init__(self, me, srv_offset=0):
        self.me, self.offset = me, srv_offset
        self.initialized = True
        self.rp = {}
        self.friends_list = []
        self.games = {}            # uid → (app, gameinfo lobby)
        self.relationships = {}
        self.personas = {}         # uid → EPersonaState(없으면 온라인 1)
        self.names = {}
        self.inbox = []
        self.sent = []
        self.net_ok = True
        self.requested = []
        self.lobby_meta = {}
        self.closed = []           # CloseSessionWithUser로 닫은 상대
        self.accepted = []         # AcceptSessionWithUser로 수락한 상대
        self.my_game = (si.APP_ID, "0")   # GetFriendGamePlayed(나): 온라인이면 실행 중인 게임, 오프라인이면 (0, "0")(실측)
        FakeSteam.network[me] = self

    def invite_srv(self):
        return CLOCK.srv + self.offset

    def invite_rp(self, uid, key):
        return self.rp.get((int(uid), key), "")

    def invite_rp_set(self, key, value):
        if value:
            self.rp[(self.me, key)] = value
        else:
            self.rp.pop((self.me, key), None)
        return True

    def invite_rp_count(self, uid):
        return sum(1 for (u, _) in self.rp if u == uid)

    def invite_request_rp(self, uid):
        return True

    def invite_friend_ids(self):
        return list(self.friends_list)

    def reported_game(self, uid):
        if uid == self.me:
            return self.my_game
        app, lobby = self.games.get(uid, (0, "0"))
        return app, lobby

    def invite_name(self, uid):
        return self.names.get(uid, str(uid))

    def invite_relationship(self, uid):
        return self.relationships.get(uid, 0)

    def invite_persona(self, uid):
        return self.personas.get(uid, 1)

    def invite_net(self):
        return self.net_ok

    def invite_ice(self):
        return si.ICE_DISABLE

    def invite_send(self, uid, payload):
        self.sent.append((uid, payload))
        peer = FakeSteam.network.get(uid)
        if peer is not None:
            peer.inbox.append((self.me, json.dumps(payload).encode()))
        return si.RESULT_OK

    def invite_receive(self):
        received, self.inbox = self.inbox, []
        return received

    def invite_accept(self, uid):
        self.accepted.append(uid)
        return True

    def invite_close(self, uid):
        self.closed.append(uid)
        return True

    def invite_connection(self, uid):
        return 3, Info()

    def invite_identity(self, address):
        return C.cast(address, C.POINTER(C.c_uint64)).contents.value   # 테스트용: 주소에 SteamID64를 바로 둔다

    def invite_request_lobby_data(self, lobby):
        self.requested.append(str(lobby))
        return True

    def invite_lobby_meta(self, lobby, me):
        return dict(self.lobby_meta.get(str(lobby), {"type": "?", "closed": False, "kicked": False, "num_members": 0}))


class Game:
    def __init__(self):
        self.running = True

    def alive(self):
        return self.running


class Stop:
    def __init__(self):
        self.flag = False

    def is_set(self):
        return self.flag


class Events:
    def __init__(self):
        self.items = []

    def put_nowait(self, item):
        self.items.append(item)

    def take(self, kind):
        found = [e for e in self.items if e.get("type") == kind]
        self.items = [e for e in self.items if e.get("type") != kind]
        return found


class Live:
    def __init__(self, steam, account, lobby="", members=()):
        self.steam, self.game = steam, Game()
        self.set(account, lobby, members)

    def set(self, account, lobby, members=()):
        self.state = {"account": str(account), "lobby": lobby, "lobby_verified": bool(lobby),
                      "members": sorted(str(m) for m in members)}


# 숨김 가드가 읽는 Steam 내부 설정 파일(localconfig.vdf)은 가짜 Steam 폴더에 실제와 같은 모양으로 쓴다 — 이 PC의 실제 Steam 설정을
# 읽지 않게(테스트 결과가 지금 내 Steam 상태에 흔들리지 않게)
STEAM_ROOT = tempfile.mkdtemp(prefix="cattalk-steam-")
atexit.register(shutil.rmtree, STEAM_ROOT, ignore_errors=True)   # 도중에 멈춰도 지운다
si.steam_root = lambda: STEAM_ROOT


def vdf_quote(text):
    return text.replace("\\", "\\\\").replace('"', '\\"')


def localconfig_path(account):
    return Path(STEAM_ROOT) / "userdata" / str(account & 0xFFFFFFFF) / "config" / "localconfig.vdf"


def write_localconfig(account, persona=1, private=(), prefs=None, private_raw=None, extra=""):
    """실제 파일과 같은 모양(12-03 확인: UserLocalConfigStore > WebStorage, 탭 들여쓰기, 값 안 따옴표는 \\", LF).
    prefs/private_raw로 값 글자(JSON 문자열)를 그대로 줄 수 있고, False를 주면 그 키를 쓰지 않는다. extra는 앞에 끼울 줄."""
    acct = account & 0xFFFFFFFF
    prefs = json.dumps({"ePersonaState": persona, "strNonFriendsAllowedToMsg": ""}, separators=(",", ":")) if prefs is None else prefs
    private_raw = json.dumps(list(private), separators=(",", ":")) if private_raw is None else private_raw
    lines = ['"UserLocalConfigStore"', "{", '\t"WebStorage"', "\t{", extra,
             f'\t\t"PrivateApps_{acct}"\t\t"{vdf_quote(private_raw)}"' if private_raw is not False else "",
             f'\t\t"FriendStoreLocalPrefs_{acct}"\t\t"{vdf_quote(prefs)}"' if prefs is not False else "",
             "\t}", "}"]
    path = localconfig_path(account)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def make(me, lobby, members, srv_offset=0):
    write_localconfig(me)   # 온라인·비공개 게임 없음
    steam, events, stop = FakeSteam(me, srv_offset), Events(), Stop()
    agent = si.InviteAgent(events, stop)
    agent.attach(steam)
    live = Live(steam, me, lobby, members)
    return steam, agent, live, events, stop


def tick(*pairs):
    for agent, live in pairs:
        agent.tick(live, live.state)


# ── 친구 스캔·키 ──
host_steam, host, host_live, host_events, host_stop = make(HOST, LOBBY_H, [HOST])
guest_steam, guest, guest_live, guest_events, _ = make(GUEST, LOBBY_G, [GUEST])
OTHER_LOBBY = lobby_from_account(0x00C0FFEE)   # 다른 게임(480)의 로비 — 친구 목록에 쓰면 안 된다
for steam, other in ((host_steam, GUEST), (guest_steam, HOST)):
    steam.friends_list = [other, STALE_F, IDLE_F, AWAY_F, OFFLINE_F, HIDDEN_F]
    steam.relationships = {other: 3, STALE_F: 3, IDLE_F: 3, AWAY_F: 3, OFFLINE_F: 3, HIDDEN_F: 3}
    steam.games = {other: (si.APP_ID, "0"), STALE_F: (si.APP_ID, "0"), IDLE_F: (si.APP_ID, LOBBY_G), AWAY_F: (480, OTHER_LOBBY)}
    steam.personas = {OFFLINE_F: 0}   # 나머지는 온라인(1). HIDDEN_F = 온라인인데 게임 정보 없음(활동을 숨김과 같은 모습)
host_steam.rp[(AWAY_F, "steam_player_group")] = "C0FFEE"   # 다른 게임의 Steam 공용 키
host_steam.names = {GUEST: "손님", STALE_F: "오래된", IDLE_F: "캣톡없음", AWAY_F: "다른게임", HIDDEN_F: "숨김"}
guest_steam.names = {HOST: "호스트"}
tick((host, host_live), (guest, guest_live))
check("heartbeat: 처음 틱에 내 캣톡 키를 쓴다(v1|서버시각, 켠 시각을 드러내던 순번은 뺐다)",
      host_steam.rp.get((HOST, si.KEY), "") == f"v1|{CLOCK.srv}", host_steam.rp.get((HOST, si.KEY)))
check("classify: 새 형식(v1|시각)과 옛 형식(v1|시각|순번, beta.7) 모두 읽는다",
      si.classify(f"v1|{CLOCK.srv}", CLOCK.srv) == ("on", 0) and si.classify(f"v1|{CLOCK.srv}|9", CLOCK.srv) == ("on", 0))
# 서로의 키가 친구 쪽에서 보이게(실제로는 Steam이 전한다)
host_steam.rp[(GUEST, si.KEY)] = guest_steam.rp[(GUEST, si.KEY)]
guest_steam.rp[(HOST, si.KEY)] = host_steam.rp[(HOST, si.KEY)]
host_steam.rp[(GUEST, "steam_player_group")] = "%X" % (int(LOBBY_G) & 0xFFFFFFFF)
guest_steam.rp[(HOST, "steam_player_group")] = "%X" % (int(LOBBY_H) & 0xFFFFFFFF)
host_steam.rp[(STALE_F, si.KEY)] = f"v1|{CLOCK.srv - 31}|9"
CLOCK.advance(2.5)
tick((host, host_live), (guest, guest_live))
state = host_events.take("invite_state")[-1]
rows = {r["id"]: r for r in state["friends"]}
check("scan: 온라인 친구 전부(다른 게임·게임 정보 없음 포함), 오프라인 제외",
      set(rows) == {str(GUEST), str(STALE_F), str(IDLE_F), str(AWAY_F), str(HIDDEN_F)}, sorted(rows))
check("scan: 다른 게임 친구의 로비(RP 공용 키·GameInfo)는 쓰지 않는다", rows[str(AWAY_F)]["lobby"] == "" and rows[str(AWAY_F)]["status"] == "off",
      rows[str(AWAY_F)])
check("scan: 게임 정보 없는 친구는 로비 없음·OFF", rows[str(HIDDEN_F)] == {"id": str(HIDDEN_F), "name": "숨김", "status": "off", "lobby": ""},
      rows[str(HIDDEN_F)])
check("scan: 기록에 게임 종류(bongo/other/none)만 남는다", {f["game"] for f in logged("invite_friend_seen")} == {"bongo", "other", "none"}
      and all("app" not in f for f in logged("invite_friend_seen")))
check("scan: 키가 신선하면 on", rows[str(GUEST)]["status"] == "on", rows[str(GUEST)])
check("scan: 마지막 갱신 31초 전이면 stale", rows[str(STALE_F)]["status"] == "stale", rows[str(STALE_F)])
check("scan: 키 없으면 off", rows[str(IDLE_F)]["status"] == "off", rows[str(IDLE_F)])
check("scan: 로비는 RP steam_player_group에서", rows[str(GUEST)]["lobby"] == LOBBY_G, rows[str(GUEST)])
check("scan: RP가 없으면 GameInfo 로비", rows[str(IDLE_F)]["lobby"] == LOBBY_G, rows[str(IDLE_F)])
check("scan: 처음 본 친구 기록(가명)", any(f.get("friend") == si.alias(GUEST) for f in logged("invite_friend_seen")))
# 다른 게임이 Steam '현재 게임'으로 잡혀 있어도 캣톡 키가 보이면 ON(키는 캣톡만 쓴다). 그 RP는 봉고캣 것이라(캣톡 키는 봉고캣 앱으로만 쓴다)
# 로비도 RP에서 읽는다 — 1.1.0 핫픽스(사용자 결정 2026-12-07): 봉고캣과 다른 게임(미니 코지 룸)을 같이 켠 친구에게 [참가]가 안 뜨던 문제.
# GameInfo 로비는 Steam이 알려 준 '현재 게임'(다른 게임)의 것이라 여전히 쓰지 않는다
host_steam.rp[(AWAY_F, si.KEY)] = f"v1|{CLOCK.srv}|3"
host_steam.rp[(AWAY_F, "steam_player_group")] = "%X" % (int(LOBBY_G) & 0xFFFFFFFF)   # 봉고캣 RP(키 4개 = 봉고캣 3 + 캣톡, 실측)
CLOCK.advance(2.5)
tick((host, host_live))
rows = {r["id"]: r for r in host_events.take("invite_state")[-1]["friends"]}
check("scan: 다른 게임 친구도 캣톡 키가 있으면 ON, 로비는 그 RP(steam_player_group)에서", rows[str(AWAY_F)]["status"] == "on"
      and rows[str(AWAY_F)]["lobby"] == LOBBY_G, rows[str(AWAY_F)])
check("scan: 그 로비 변화 기록은 via=key·가명만", logged("invite_friend_lobby", friend=si.alias(AWAY_F), after=si.alias(LOBBY_G), via="key"),
      logged("invite_friend_lobby", friend=si.alias(AWAY_F)))
host_steam.rp.pop((AWAY_F, "steam_player_group"))
CLOCK.advance(2.5)
tick((host, host_live))
rows = {r["id"]: r for r in host_events.take("invite_state")[-1]["friends"]}
check("scan: 캣톡 키가 있어도 RP 로비 키가 없으면 다른 게임의 GameInfo 로비는 쓰지 않는다", rows[str(AWAY_F)]["lobby"] == "",
      rows[str(AWAY_F)])
host_steam.rp[(AWAY_F, "connect")] = "%X" % (int(LOBBY_G) & 0xFFFFFFFF)
CLOCK.advance(2.5)
tick((host, host_live))
rows = {r["id"]: r for r in host_events.take("invite_state")[-1]["friends"]}
check("scan: 캣톡 키 + RP connect만 있어도 로비를 읽는다", rows[str(AWAY_F)]["lobby"] == LOBBY_G, rows[str(AWAY_F)])
host_steam.rp.pop((AWAY_F, "connect"))
host_steam.rp.pop((AWAY_F, si.KEY))
host_steam.rp[(AWAY_F, "steam_player_group")] = "C0FFEE"   # 처음 상태로(다른 게임의 Steam 공용 키)
CLOCK.advance(2.5)
tick((host, host_live))
rows = {r["id"]: r for r in host_events.take("invite_state")[-1]["friends"]}
check("scan: 캣톡 키가 사라지면 다른 게임 친구의 RP 공용 키는 다시 쓰지 않는다", rows[str(AWAY_F)]["lobby"] == ""
      and rows[str(AWAY_F)]["status"] == "off", rows[str(AWAY_F)])
check("scan: Steam이 봉고캣으로 알려 준 친구의 기록은 via=game", any(f.get("via") == "game" for f in logged("invite_friend_seen")))
first_value = host_steam.rp[(HOST, si.KEY)]
CLOCK.advance(10)
tick((host, host_live))
check("heartbeat: 10초 뒤 새 서버 시각으로 고친다", host_steam.rp[(HOST, si.KEY)] != first_value
      and host_steam.rp[(HOST, si.KEY)].split("|")[1] == str(CLOCK.srv), host_steam.rp[(HOST, si.KEY)])
CLOCK.advance(3)        # 마지막 쓰기 3초 뒤
host_steam.rp.clear()   # 게임이 로비를 나가며 ClearRichPresence
tick((host, host_live))
check("wipe: 지워짐을 기록하고 바로 다시 쓴다", logged("invite_rp_wiped") and host_steam.rp.get((HOST, si.KEY), "").startswith("v1|"))
tick((host, host_live))
check("wipe: 다시 보임 기록(reset_after_wipe)", logged("invite_rp_visible", why="reset_after_wipe"))
# 게임이 로비를 옮기며 다 지운 뒤 새 로비 그룹을 먼저 다시 쓴 순간 — 기록에는 로비 원값이 아니라 가명만
CLOCK.advance(3)
host_steam.rp.pop((HOST, si.KEY))
host_steam.rp[(HOST, "steam_player_group")] = "%X" % (int(LOBBY_H) & 0xFFFFFFFF)
tick((host, host_live))
wiped = logged("invite_rp_wiped")
check("wipe: 내 로비 그룹이 남아 있어도 기록은 가명(원값 아님)", wiped and wiped[-1]["game_group"] == si.alias(LOBBY_H), wiped[-1:])
host_steam.rp.pop((HOST, "steam_player_group"))
tick((host, host_live))
check("classify: 숫자처럼 보이지만 ASCII가 아닌 시각('²')은 예외 없이 stale", si.classify("v1|²", CLOCK.srv) == ("stale", None))
host_steam.rp[(GUEST, si.KEY)] = f"v1|{CLOCK.srv}|5"
host_steam.rp[(GUEST, "steam_player_group")] = "%X" % (int(LOBBY_G) & 0xFFFFFFFF)
guest_steam.rp[(HOST, si.KEY)] = host_steam.rp[(HOST, si.KEY)]

# ── 초대 → ack → 수락 → 입장 ──
LOGS.clear()
status = host.command(host_live, {"op": "send", "to": str(GUEST)})
out = logged("invite_out_invite")
check("send: 접수", status == "accepted" and out, status)
nonce = out[0]["nonce"] if out else ""
check("send: 만료 = 서버 시각 + 30초(INVITE_TTL)", out and out[0]["exp"] == CLOCK.srv + si.INVITE_TTL, out)
tick((host, host_live))
check("send: 응답 대기 중이 view 상태에 실린다", host_events.take("invite_state")[-1]["outgoing"] == [{"to": str(GUEST), "nonce": nonce, "seen": False}])
check("send: 대기 중 같은 친구에게 또 보내면 busy", host.command(host_live, {"op": "send", "to": str(GUEST)}) == "busy")
tick((guest, guest_live))
incoming = guest_events.take("invite_state")[-1]["incoming"]
check("guest: 받은 초대가 view 상태에 실린다(이름·인원)", incoming and incoming[0]["nonce"] == nonce and incoming[0]["name"] == "호스트"
      and incoming[0]["members"] == 1, incoming)
check("guest: 렌더러에 실리기 전에는 '받음'을 보내지 않는다", not any(p["t"] == "ack" for _, p in guest_steam.sent), guest_steam.sent)
check("guest: 렌더러에 실렸다(shown) → 그때 '받음'을 보낸다",
      guest.command(guest_live, {"op": "shown", "nonce": nonce}) == "accepted" and guest_steam.sent[-1][1]["t"] == "ack")
check("guest: 같은 초대에 shown이 다시 와도 '받음'은 한 번",
      guest.command(guest_live, {"op": "shown", "nonce": nonce}) == "accepted"
      and sum(1 for _, p in guest_steam.sent if p["t"] == "ack") == 1)
CLOCK.advance(0.4)
tick((host, host_live))
check("host: ack 기록(T1 도착)", logged("invite_out_ack", nonce=nonce))
CLOCK.advance(1)
check("guest: 수락 접수", guest.command(guest_live, {"op": "answer", "nonce": nonce, "answer": "accept"}) == "accepted")
check("guest: 수락하면 사전 점검(RequestLobbyData)부터", guest_steam.requested == [LOBBY_H], guest_steam.requested)
check("guest: 받은 초대 목록에서 빠진다", not guest.incoming)
tick((host, host_live))
check("host: 결과 accept 기록", logged("invite_out_result", nonce=nonce, result="accept"))
check("host: 응답 대기 해제", host_events.take("invite_state")[-1]["outgoing"] == [])
# 505 콜백(사전 점검 응답) — 손님 쪽 worker가 받는다
update = si.LobbyDataUpdate(lobby=int(LOBBY_H), member=int(LOBBY_H), success=1)
guest.callback(guest_steam, 505, C.addressof(update), C.sizeof(update))
guest_steam.lobby_meta[LOBBY_H] = {"type": "private", "closed": False, "kicked": False, "num_members": 1}
tick((guest, guest_live))
check("guest: 사전 점검 기록(성공·타입)", logged("invite_join_precheck", success=1, type="private"))
opened = guest_events.take("join_open")
check("guest: 입장 열기 = steam://joinlobby/앱/로비/호스트", opened == [{"type": "join_open",
      "uri": f"steam://joinlobby/{si.APP_ID}/{LOBBY_H}/{HOST}", "toast": None}], opened)
guest_live.set(GUEST, "", [])
CLOCK.advance(0.5)
tick((guest, guest_live))
check("guest: 지금 로비를 나간 것 기록", logged("invite_join_left_previous"))
guest_live.set(GUEST, LOBBY_H, [HOST, GUEST])
CLOCK.advance(1)
tick((guest, guest_live))
check("guest: 그 로비에 들어감 기록", logged("invite_join_result", entered=True, source="invite"))
host_live.set(HOST, LOBBY_H, [HOST, GUEST])
tick((host, host_live))
check("host: 손님 입장 기록", logged("invite_out_guest_joined", nonce=nonce))

# ── 거절 ──
LOGS.clear()
host.command(host_live, {"op": "send", "to": str(GUEST)})
nonce = logged("invite_out_invite")[0]["nonce"]
tick((guest, guest_live))
guest.command(guest_live, {"op": "answer", "nonce": nonce, "answer": "decline"})
tick((host, host_live))
check("decline: 결과 decline, 입장 시도 없음", logged("invite_out_result", result="decline") and not logged("invite_join_start"))

# ── 만료(응답 없음) ──
LOGS.clear()
host.command(host_live, {"op": "send", "to": str(GUEST)})
nonce = logged("invite_out_invite")[0]["nonce"]
tick((guest, guest_live))
CLOCK.advance(si.INVITE_TTL)
tick((host, host_live))
check("expire: 30초 뒤 만료 기록·만료 알림 보냄", logged("invite_out_expired", nonce=nonce)
      and host_steam.sent[-1][1] == {"t": "expired", "n": nonce})
tick((guest, guest_live))
check("expire: 손님 쪽 초대도 사라진다(모달 닫힘)", not guest.incoming and guest_events.take("invite_state")[-1]["incoming"] == [])

# ── 늦은 응답(손님 서버 시각이 2초 늦음) ──
LOGS.clear()
FakeSteam.network.pop(GUEST)
late_steam, late, late_live, late_events, _ = make(GUEST, "", [], srv_offset=-2)
late_steam.relationships = {HOST: 3}
late_steam.names = {HOST: "호스트"}
host.command(host_live, {"op": "send", "to": str(GUEST)})
nonce = logged("invite_out_invite")[0]["nonce"]
tick((late, late_live))
CLOCK.advance(si.INVITE_TTL)
tick((host, host_live))   # 호스트는 만료
late_steam.inbox.clear()   # 만료 알림이 늦게 도착한다고 본다
status = late.command(late_live, {"op": "answer", "nonce": nonce, "answer": "accept"})
tick((host, host_live))
check("late: 호스트가 늦은 응답을 기록하고 '만료'로 돌려보낸다", logged("invite_out_late", nonce=nonce, answer="accept")
      and host_steam.sent[-1][1] == {"t": "expired", "n": nonce}, status)
FakeSteam.network[GUEST] = guest_steam

# ── 거절·형식 ──
LOGS.clear()
stranger = FakeSteam(STRANGER)
stranger.invite_send(GUEST, {"t": "invite", "v": 1, "n": "abcdef12", "lobby": LOBBY_H, "host": str(STRANGER),
                             "exp": CLOCK.srv + 10, "members": 2})
tick((guest, guest_live))
check("reject: 친구 아닌 사람의 초대는 받지 않는다", logged("invite_in_rejected", reason="not_friend") and not guest.incoming)
host_steam.invite_send(GUEST, {"t": "invite", "v": 1, "n": "abcdef13", "lobby": LOBBY_H, "host": str(STRANGER),
                               "exp": CLOCK.srv + 10, "members": 2})
tick((guest, guest_live))
check("reject: host가 보낸 사람과 다르면 형식 오류", logged("invite_in_invalid") and not guest.incoming)
identity = C.c_uint64(STRANGER)
guest.callback(guest_steam, 1251, C.addressof(identity), 136)
check("reject: 친구 아닌 세션 요청은 수락하지 않는다", logged("invite_session_request", friend=False, accepted=False)
      and STRANGER not in guest.sessions)
identity = C.c_uint64(HOST)
guest.callback(guest_steam, 1251, C.addressof(identity), 136)
check("accept: 친구 세션 요청은 수락", logged("invite_session_request", friend=True, accepted=True))
nolobby_live = Live(host_steam, HOST, "", [HOST])
check("send 거절: 로비 밖", host.command(nolobby_live, {"op": "send", "to": str(GUEST)}) == "no_lobby")
check("send 거절: 친구 아님", host.command(host_live, {"op": "send", "to": str(STRANGER)}) == "not_friend")
host.net = False
check("send 거절: P2P 없음", host.command(host_live, {"op": "send", "to": str(GUEST)}) == "net_unavailable")
host.net = True

# ── 세션 정리(보안 수정 2026-12-03: 화면에 아무것도 뜨지 않는 메시지로 '실행 중'을 알아내는 길 막기) ──
LOGS.clear()
RECV = 76561198000000011
recv_steam, recv, recv_live, recv_events, _ = make(RECV, "", [])
recv_steam.relationships = {HOST: 3}
recv_steam.names = {HOST: "호스트"}
tick((recv, recv_live))   # P2P 준비


def session_request(agent, steam, uid):
    identity = C.c_uint64(uid)
    agent.callback(steam, 1251, C.addressof(identity), 136)


def invite_to_recv(nonce, exp, host=HOST):
    host_steam.invite_send(RECV, {"t": "invite", "v": 1, "n": nonce, "lobby": LOBBY_H, "host": str(host), "exp": exp,
                                  "members": 1})


session_request(recv, recv_steam, HOST)
check("session: 친구 세션은 수락하되 아직 믿지 않는 세션으로 둔다", HOST in recv.sessions)
host_steam.invite_send(RECV, {"t": "ping", "n": "deadbeef"})
tick((recv, recv_live))
check("ping: 아무 응답 없이 바로 세션을 닫는다", recv_steam.sent == [] and recv_steam.closed == [HOST] and HOST not in recv.sessions
      and logged("invite_session_closed", reason="unknown"), (recv_steam.sent, recv_steam.closed))
session_request(recv, recv_steam, HOST)
invite_to_recv("0badc0de", CLOCK.srv)   # 이미 만료된 초대(프로브 invite --ttl 0)
tick((recv, recv_live))
check("만료된 초대: '받음' 없이 닫고 모달에도 올리지 않는다", recv_steam.sent == [] and recv_steam.closed[-1] == HOST
      and logged("invite_in_late") and not recv.incoming and logged("invite_session_closed", reason="late"))
session_request(recv, recv_steam, HOST)
invite_to_recv("0badc0df", CLOCK.srv + 10, host=STRANGER)   # host가 보낸 사람과 다름
tick((recv, recv_live))
check("형식 오류 초대: 응답 없이 닫는다", recv_steam.sent == [] and logged("invite_session_closed", reason="invalid"))
session_request(recv, recv_steam, HOST)
host_steam.invite_send(RECV, {"t": "ack", "n": "12345678"})   # 내가 보낸 적 없는 초대의 응답
tick((recv, recv_live))
check("짝 없는 응답: 응답 없이 닫는다", recv_steam.sent == [] and logged("invite_session_closed", reason="unmatched"))
closed = len(recv_steam.closed)
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a001", CLOCK.srv + 10)
tick((recv, recv_live))
check("유효한 초대: 남겨 두되 '받음'은 아직 보내지 않는다(세션도 둔다)", "5e55a001" in recv.incoming and recv_steam.sent == []
      and HOST in recv.sessions and len(recv_steam.closed) == closed)
check("drop(차단한 사람): 응답 없이 화면에서만 버린다('유령')", recv.command(recv_live, {"op": "drop", "nonce": "5e55a001"}) == "accepted"
      and recv.incoming.get("5e55a001", {}).get("ghost") is True and recv_steam.sent == [] and len(recv_steam.closed) == closed)
check("drop: 유령 초대에는 shown이 와도 '받음'을 보내지 않는다", recv.command(recv_live, {"op": "shown", "nonce": "5e55a001"}) == "gone"
      and recv_steam.sent == [])
recv_events.take("invite_state")
CLOCK.advance(0.5)
tick((recv, recv_live))
published = recv_events.take("invite_state")
check("drop: 유령 초대는 사이드카로 발행하지 않는다(모달에 안 뜸)", published and published[-1]["incoming"] == [], published[-1:])
CLOCK.advance(si.INVITE_TTL)
tick((recv, recv_live))
check("drop: 세션은 무시한 초대와 같은 시각(초대 만료 때)에 같은 경로로 닫힌다 - 닫히는 시각으로 차단이 드러나지 않게",
      len(recv_steam.closed) == closed + 1 and "5e55a001" not in recv.incoming and logged("invite_session_closed", reason="expired")
      and logged("invite_in_ended", nonce="5e55a001", reason="expired", ghost=True))
closed = len(recv_steam.closed)
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a002", CLOCK.srv + 10)
tick((recv, recv_live))
check("shown: '받음'을 보내고 그 세션은 믿는다", recv.command(recv_live, {"op": "shown", "nonce": "5e55a002"}) == "accepted"
      and recv_steam.sent[-1][1] == {"t": "ack", "n": "5e55a002", "st": CLOCK.srv} and HOST not in recv.sessions)
recv_events.take("invite_ended")
host_steam.invite_send(RECV, {"t": "cancel", "n": "5e55a002"})    # '받음' 직후 거두기(12-07부터 캣톡도 보낸다 — 로비를 떠남)
host_steam.invite_send(RECV, {"t": "expired", "n": "5e55a002"})   # 이미 끝난 초대의 만료 알림
tick((recv, recv_live))
ended = recv_events.take("invite_ended")
check("보여 준 초대도 보낸 사람의 취소로 끝내고 철회 토스트를 올린다(모달을 곧바로 닫아도 사용자는 초대를 안다)",
      "5e55a002" not in recv.incoming and [e["kind"] for e in ended] == ["withdrawn"]
      and logged("invite_in_ended", nonce="5e55a002", reason="cancelled", shown=True), ended)
check("보여 준 초대가 끝나도 바로 닫지 않는다(보내던 응답이 버려지지 않게)", len(recv_steam.closed) == closed and HOST in recv.linger)
CLOCK.advance(si.SESSION_GRACE)
tick((recv, recv_live))
check("끝난 초대의 세션은 10초 뒤 닫는다", recv_steam.closed[-1] == HOST and logged("invite_session_closed", reason="finished")
      and HOST not in recv.linger)
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a014", CLOCK.srv + 10)
tick((recv, recv_live))
recv.command(recv_live, {"op": "shown", "nonce": "5e55a014"})
closed = len(recv_steam.closed)
recv_events.take("invite_ended")
CLOCK.advance(10)
tick((recv, recv_live))
ended = recv_events.take("invite_ended")
check("보여 준 초대가 내 시계로 만료되면 만료 토스트를 올리고 바로 닫지는 않는다", [e["kind"] for e in ended] == ["expired"]
      and logged("invite_in_ended", nonce="5e55a014", reason="expired", shown=True) and len(recv_steam.closed) == closed
      and HOST in recv.linger, ended)
CLOCK.advance(si.SESSION_GRACE)
tick((recv, recv_live))
check("그 세션도 10초 뒤 닫는다", len(recv_steam.closed) == closed + 1)
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a004", CLOCK.srv + 10)
tick((recv, recv_live))
recv.command(recv_live, {"op": "shown", "nonce": "5e55a004"})
closed = len(recv_steam.closed)
check("answer: 거절을 보낸다", recv.command(recv_live, {"op": "answer", "nonce": "5e55a004", "answer": "decline"}) == "accepted"
      and recv_steam.sent[-1][1]["t"] == "decline")
CLOCK.advance(si.SESSION_GRACE - 1)
tick((recv, recv_live))
check("answer: 답한 뒤 10초 동안은 닫지 않는다(응답이 전해질 시간)", len(recv_steam.closed) == closed)
CLOCK.advance(1)
tick((recv, recv_live))
check("answer: 10초 뒤 닫는다", recv_steam.closed[-1] == HOST and len(recv_steam.closed) == closed + 1)
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a005", CLOCK.srv + 10)
tick((recv, recv_live))
closed = len(recv_steam.closed)
check("dismiss(보이기 전 Esc): 응답 없이 화면에서만 버린다('유령')", recv.command(recv_live, {"op": "dismiss", "nonce": "5e55a005"}) == "accepted"
      and recv.incoming["5e55a005"]["ghost"] and len(recv_steam.closed) == closed and not any(p.get("n") == "5e55a005" for _, p in recv_steam.sent))
CLOCK.advance(si.INVITE_TTL)
tick((recv, recv_live))
check("dismiss(보이기 전): 세션은 무시한 초대와 같은 시각에 닫힌다 - '사람이 있음'이 드러나지 않게",
      len(recv_steam.closed) == closed + 1 and "5e55a005" not in recv.incoming)
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a006", CLOCK.srv + 10)
tick((recv, recv_live))
recv.command(recv_live, {"op": "shown", "nonce": "5e55a006"})
closed = len(recv_steam.closed)
check("dismiss(보인 뒤 Esc): 잊고 10초 뒤 닫는다", recv.command(recv_live, {"op": "dismiss", "nonce": "5e55a006"}) == "accepted"
      and not recv.incoming and len(recv_steam.closed) == closed and HOST in recv.linger)
CLOCK.advance(si.SESSION_GRACE)
tick((recv, recv_live))
check("dismiss 뒤 10초에 닫힘", len(recv_steam.closed) == closed + 1 and HOST not in recv.linger)
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a007", CLOCK.srv + 10)
tick((recv, recv_live))
recv_steam.relationships[GUEST] = 3
guest_steam.invite_send(RECV, {"t": "expired", "n": "5e55a007"})   # 다른 친구가 남의 초대 nonce로 '만료'를 보냄
tick((recv, recv_live))
check("'만료' 알림: 그 초대를 보낸 사람이 아니면 무시한다", "5e55a007" in recv.incoming)
host_steam.invite_send(RECV, {"t": "expired", "n": "5e55a007"})
tick((recv, recv_live))
check("'만료' 알림: 보이기 전 초대는 보낸 사람의 알림으로 만료로 끝내고 세션을 닫는다", "5e55a007" not in recv.incoming
      and recv_steam.closed[-1] == HOST and logged("invite_session_closed", reason="expired")
      and logged("invite_in_ended", nonce="5e55a007", reason="expired", shown=False))
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a008", CLOCK.srv + 10 ** 9)
tick((recv, recv_live))
check("exp 상한: 먼 미래 초대도 대기 시간(30초)까지만 둔다", recv.incoming.get("5e55a008", {}).get("exp") == CLOCK.srv + si.INVITE_TTL,
      recv.incoming.get("5e55a008"))
recv.command(recv_live, {"op": "drop", "nonce": "5e55a008"})
CLOCK.advance(si.INVITE_TTL)
tick((recv, recv_live))   # 유령이 만료되고 세션이 닫힌다
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a009", CLOCK.srv + 10)
host_steam.invite_send(RECV, {"t": "ack", "n": []})                 # 해시되지 않는 n
host_steam.invite_send(RECV, {"t": "expired", "n": {"x": 1}})
host_steam.invite_send(RECV, {"t": "invite", "v": 1, "n": "5e55a00a", "lobby": "²" * 18, "host": str(HOST),   # isdigit만 참
                              "exp": CLOCK.srv + 10, "members": 1})
recv_events.take("invite_state")
tick((recv, recv_live))
check("이상한 n·lobby('²') 값: 예외 없이 무시하고 그 틱을 끝까지 돈다(발행·정리 계속)",
      not logged("invite_error") and "5e55a009" in recv.incoming and "5e55a00a" not in recv.incoming
      and recv_events.take("invite_state"), LOGS[-4:])
check("유효한 초대가 대기 중이면 같은 사람의 잡음 메시지로는 세션을 닫지 않는다", HOST in recv.sessions)
recv.command(recv_live, {"op": "drop", "nonce": "5e55a009"})
CLOCK.advance(si.INVITE_TTL)
tick((recv, recv_live))
session_request(recv, recv_steam, HOST)
host_steam.invite_send(RECV, {"t": "ack", "n": []})
tick((recv, recv_live))
check("이상한 n만 오면 응답 없이 바로 닫는다", recv_steam.closed[-1] == HOST and logged("invite_session_closed", reason="invalid")
      and HOST not in recv.sessions)
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a003", CLOCK.srv + 1)
tick((recv, recv_live))
CLOCK.advance(1)
check("shown: 그사이 만료됐으면 '받음'을 보내지 않는다", recv.command(recv_live, {"op": "shown", "nonce": "5e55a003"}) == "gone"
      and not any(p.get("n") == "5e55a003" for _, p in recv_steam.sent))
CLOCK.advance(si.SESSION_GRACE)
tick((recv, recv_live))
check("보여 주지 못하고 만료된 초대의 세션은 닫는다", recv_steam.closed[-1] == HOST and HOST not in recv.sessions)
session_request(recv, recv_steam, HOST)
CLOCK.advance(si.SESSION_GRACE - 1)
tick((recv, recv_live))
check("빈 세션(이 채널로 아무것도 안 옴): 10초 전에는 둔다", HOST in recv.sessions)
CLOCK.advance(1)
tick((recv, recv_live))
check("빈 세션: 10초가 지나면 닫는다", HOST not in recv.sessions and logged("invite_session_closed", reason="no_invite"))
# 보이기 전에 답해도(1초 판정 전 클릭) 응답이 전해질 시간을 둔다 — 수락 10초가 아니라 답한 뒤 10초에 닫는다
session_request(recv, recv_steam, HOST)
CLOCK.advance(2)
invite_to_recv("5e55a00e", CLOCK.srv + 10)
tick((recv, recv_live))
CLOCK.advance(7)
recv.command(recv_live, {"op": "answer", "nonce": "5e55a00e", "answer": "decline"})
closed = len(recv_steam.closed)
CLOCK.advance(1)
tick((recv, recv_live))
check("보이기 전에 답함: 수락 10초에는 닫지 않는다(응답이 버려지지 않게)", len(recv_steam.closed) == closed)
CLOCK.advance(si.SESSION_GRACE - 1)
tick((recv, recv_live))
check("보이기 전에 답함: 답하고 10초 뒤 닫는다", len(recv_steam.closed) == closed + 1)
# 거절로 닫을 시각이 잡힌 뒤 같은 친구가 다시 초대 — 새 초대가 끝날 때까지는 그 시각이 지나도 닫지 않는다
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a00b", CLOCK.srv + 10)
tick((recv, recv_live))
recv.command(recv_live, {"op": "shown", "nonce": "5e55a00b"})
recv.command(recv_live, {"op": "answer", "nonce": "5e55a00b", "answer": "decline"})
closed = len(recv_steam.closed)
CLOCK.advance(5)
invite_to_recv("5e55a00c", CLOCK.srv + 10)   # 이미 믿는 세션으로 온 새 초대(1251 없음)
tick((recv, recv_live))
CLOCK.advance(6)
tick((recv, recv_live))
check("다시 온 초대가 남아 있는 동안은 끝난 초대의 닫을 시각이 지나도 닫지 않는다", len(recv_steam.closed) == closed
      and "5e55a00c" in recv.incoming)
CLOCK.advance(5)
tick((recv, recv_live))
check("새 초대도 끝나면(보여 주지 못하고 만료) 닫는다", len(recv_steam.closed) == closed + 1)
# 보여 준 초대를 곧 만료될 새 초대로 바꿔치기 — 끝난 초대로 보고 닫을 시각을 잡는다
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a012", CLOCK.srv + 10)
tick((recv, recv_live))
recv.command(recv_live, {"op": "shown", "nonce": "5e55a012"})
invite_to_recv("5e55a013", CLOCK.srv + 1)
tick((recv, recv_live))
closed = len(recv_steam.closed)
check("보여 준 초대가 새 초대로 바뀌면 닫을 시각을 잡는다", HOST in recv.linger and "5e55a012" not in recv.incoming)
CLOCK.advance(si.SESSION_GRACE)
tick((recv, recv_live))
check("바꿔치기한 새 초대까지 끝나면 10초 뒤 닫힌다(Steam 유휴 3분까지 남지 않게)", len(recv_steam.closed) == closed + 1
      and HOST not in recv.linger)
# 받은 초대로 닫을 시각이 잡힌 친구를 내가 초대 — 응답을 기다리는 동안 닫지 않고, 내 초대가 끝나 '만료'를 보낸 틱에도 닫지 않는다
session_request(recv, recv_steam, HOST)
invite_to_recv("5e55a00d", CLOCK.srv + 10)
tick((recv, recv_live))
recv.command(recv_live, {"op": "shown", "nonce": "5e55a00d"})
recv.command(recv_live, {"op": "answer", "nonce": "5e55a00d", "answer": "decline"})
recv_live.set(RECV, LOBBY_G, [RECV])
closed = len(recv_steam.closed)
CLOCK.advance(3)
recv.command(recv_live, {"op": "send", "to": str(HOST)})
CLOCK.advance(9)
tick((recv, recv_live))
check("내 초대가 응답을 기다리는 동안은 닫을 시각이 지나도 닫지 않는다", len(recv_steam.closed) == closed)
CLOCK.advance(si.INVITE_TTL - 9)
tick((recv, recv_live))
check("내 초대가 끝나 '만료'를 보낸 그 틱에는 닫지 않는다(알림이 버려지지 않게)", len(recv_steam.closed) == closed
      and recv_steam.sent[-1][1]["t"] == "expired")
CLOCK.advance(si.SESSION_GRACE)
tick((recv, recv_live))
check("보낸 초대가 끝나고 10초 뒤 닫는다", len(recv_steam.closed) == closed + 1)
# 이전 세션 없이 내가 초대한 친구 — 내 초대가 끝나면 그 세션도 10초 뒤 닫는다(Steam 유휴 3분까지 남지 않게)
check("새로 초대: 접수(닫을 시각 없음)", recv.command(recv_live, {"op": "send", "to": str(HOST)}) == "accepted" and HOST not in recv.linger)
closed = len(recv_steam.closed)
CLOCK.advance(si.INVITE_TTL)
tick((recv, recv_live))
check("내 초대가 만료되면 그 세션에 닫을 시각을 잡는다", HOST in recv.linger and len(recv_steam.closed) == closed)
CLOCK.advance(si.SESSION_GRACE)
tick((recv, recv_live))
check("그리고 10초 뒤 닫는다", len(recv_steam.closed) == closed + 1)
# 안전망: 닫을 시각이 지났어도 내 초대가 응답을 기다리면 닫지 않는다(keep)
recv.command(recv_live, {"op": "send", "to": str(HOST)})
recv.linger[HOST] = CLOCK.monotonic() - 1
closed = len(recv_steam.closed)
tick((recv, recv_live))
check("keep: 내 초대가 응답을 기다리는 동안은 지난 닫을 시각에도 닫지 않는다", len(recv_steam.closed) == closed)
CLOCK.advance(si.INVITE_TTL)
tick((recv, recv_live))
CLOCK.advance(si.SESSION_GRACE)
tick((recv, recv_live))
recv_live.set(RECV, "", [])
# 예외 격리: 메시지 하나의 처리에서 예외가 나도 다음 메시지는 처리되고, 기록은 한 줄(step), 틱은 끝까지 돈다
session_request(recv, recv_steam, HOST)
original_on_invite = recv.on_invite
boom = {"n": 0}


def failing_on_invite(*args, **kwargs):
    boom["n"] += 1
    if boom["n"] == 1:
        raise RuntimeError("test")
    return original_on_invite(*args, **kwargs)


recv.on_invite = failing_on_invite
invite_to_recv("5e55a010", CLOCK.srv + 10)
invite_to_recv("5e55a011", CLOCK.srv + 10)
recv_events.take("invite_state")
tick((recv, recv_live))
recv.on_invite = original_on_invite
check("예외 격리: 같은 배치의 다음 메시지는 처리되고 invite_error는 한 줄, 발행도 계속",
      "5e55a011" in recv.incoming and len(logged("invite_error", step="message")) == 1 and recv_events.take("invite_state"))
recv.command(recv_live, {"op": "drop", "nonce": "5e55a011"})
CLOCK.advance(si.INVITE_TTL)
tick((recv, recv_live))
real_receive = recv_steam.invite_receive


def failing_receive():
    raise OSError("test")


recv_steam.invite_receive = failing_receive
session_request(recv, recv_steam, HOST)
CLOCK.advance(si.SESSION_GRACE)
tick((recv, recv_live))
recv_steam.invite_receive = real_receive
check("받기 자체가 실패해도 그 틱의 만료·세션 정리는 돈다", HOST not in recv.sessions and logged("invite_error", step="receive"))
# 믿지 않는 세션이 먼저 있었는데 내가 그 사람을 초대 — 내 초대가 응답을 기다리는 동안 닫지 않는다
recv_live.set(RECV, LOBBY_G, [RECV])
session_request(recv, recv_steam, HOST)
check("내가 초대(믿지 않는 세션이 먼저 있었음): 접수하고 그 세션을 믿는다",
      recv.command(recv_live, {"op": "send", "to": str(HOST)}) == "accepted" and HOST not in recv.sessions)
mine = logged("invite_out_invite")[-1]["nonce"]
closed = len(recv_steam.closed)
CLOCK.advance(si.SESSION_GRACE - 1)
tick((recv, recv_live))
check("내 초대가 응답을 기다리는 동안 그 상대 세션은 닫지 않는다", len(recv_steam.closed) == closed)
CLOCK.advance(1)
tick((recv, recv_live))   # 내 초대 만료('만료' 알림 보냄)
sent_before = len(recv_steam.sent)
for _ in range(2):
    host_steam.invite_send(RECV, {"t": "accept", "n": mine, "st": CLOCK.srv})
    tick((recv, recv_live))
late = [p for _, p in recv_steam.sent[sent_before:] if p == {"t": "expired", "n": mine}]
check("끝난 내 초대에 늦은 응답이 거듭 와도 '만료'는 한 번만", len(late) == 1, recv_steam.sent[sent_before:])
# 내가 초대한 상대가 새 세션으로 응답해 오면 정상 대화 — 믿는다(닫으면 그 응답을 잃는다)
check("내가 초대: 접수", recv.command(recv_live, {"op": "send", "to": str(HOST)}) == "accepted")
closed = len(recv_steam.closed)
session_request(recv, recv_steam, HOST)
host_steam.invite_send(RECV, {"t": "hello"})
tick((recv, recv_live))
check("내가 초대한 상대의 세션: 모르는 메시지가 와도 닫지 않는다", HOST not in recv.sessions and len(recv_steam.closed) == closed)
# 나머지 콜백 기록도 가명·코드만 남는지(끝의 '생 ID 없음' 검사가 본다)
info = si.ConnInfo()
C.memmove(C.addressof(info.remote), C.byref(C.c_uint64(HOST)), 8)   # 가짜 invite_identity는 주소의 uint64를 읽는다
recv.callback(recv_steam, 1252, C.addressof(info), C.sizeof(info))
lobby_invite = si.LobbyInvite(user=HOST, lobby=int(LOBBY_H), game=si.APP_ID)
recv.callback(recv_steam, 503, C.addressof(lobby_invite), C.sizeof(lobby_invite))
join_requested = si.JoinRequested(lobby=int(LOBBY_H), friend=HOST)
recv.callback(recv_steam, 333, C.addressof(join_requested), C.sizeof(join_requested))
rp_join = si.RpJoinRequested(friend=HOST, connect=f"+connect_lobby {LOBBY_H}".encode())
recv.callback(recv_steam, 337, C.addressof(rp_join), C.sizeof(rp_join))
lobby_enter = si.LobbyEnter(lobby=int(LOBBY_H), perms=0, locked=False, response=1)
recv.callback(recv_steam, 504, C.addressof(lobby_enter), C.sizeof(lobby_enter))
recv.friends[HOST] = {"id": str(HOST), "name": "", "status": "off", "lobby": ""}
rp_update = si.RpUpdate(friend=HOST, app=si.APP_ID)
recv.callback(recv_steam, 336, C.addressof(rp_update), C.sizeof(rp_update))
check("콜백 기록: 게임은 bongo/other, connect는 길이만", logged("invite_cb_lobby_invite", game="bongo")
      and logged("invite_cb_rp_join_requested", connect_len=len(f"+connect_lobby {LOBBY_H}"))
      and logged("invite_session_failed") and logged("invite_cb_join_requested") and logged("invite_cb_lobby_enter")
      and logged("invite_cb_rp_update"))
host_steam.inbox.clear()
FakeSteam.network.pop(RECV)

# ── 숨김 가드(사용자 결정 2026-12-03: 자동 감지만 — 내부 설정 파일을 못 읽으면 숨김이 아닌 것으로 본다) ──
LOGS.clear()
SHY = 76561198000000012
shy_steam, shy, shy_live, shy_events, _ = make(SHY, "", [])
shy_steam.relationships = {HOST: 3}
tick((shy, shy_live))   # P2P 준비


def asked(uid=HOST):
    """세션 요청 한 번 → 수락했으면 True(가짜 Steam의 AcceptSessionWithUser 기록으로 본다)."""
    before = len(shy_steam.accepted)
    session_request(shy, shy_steam, uid)
    return len(shy_steam.accepted) > before


def guard_of_last():
    return logged("invite_session_request")[-1]["guard"]


def unreadable():
    return [f["reason"] for f in logged("invite_guard_unreadable")]


write_localconfig(SHY, persona=7)
check("guard: 숨김(Invisible, 내부 설정 ePersonaState 7)이면 친구 세션도 수락하지 않고 닫지도 않는다",
      not asked() and guard_of_last() == "invisible" and HOST not in shy.sessions and shy_steam.closed == [])
write_localconfig(SHY, persona=1, private=[480, si.APP_ID])
check("guard: 봉고캣을 게임별 '비공개'로 표시했으면 수락하지 않는다", not asked() and guard_of_last() == "private_app")
write_localconfig(SHY, persona=1, private=[480])
shy_steam.my_game = (0, "0")
check("guard: 오프라인 — 봉고캣이 실행 중인데 Steam이 내 게임을 알려 주지 않으면 수락하지 않는다",
      not asked() and guard_of_last() == "offline")
shy_steam.my_game = (480, "0")   # 다른 Steam 앱이 '플레이 중'으로 보고되는 것은 온라인이다(실측: 이 PC는 다른 앱이 보고됨)
check("guard: 다른 게임이 '플레이 중'으로 보고돼도 온라인이면 수락", asked() and guard_of_last() == "-")
shy_steam.my_game = (si.APP_ID, "0")
write_localconfig(SHY, persona=0)
check("guard: 내부 설정 ePersonaState 0도 오프라인으로 본다", not asked() and guard_of_last() == "offline")
write_localconfig(SHY, persona=3)
check("guard: 자리 비움처럼 친구에게 보이는 상태는 수락", asked() and guard_of_last() == "-")
acct = SHY & 0xFFFFFFFF
decoy = vdf_quote('"FriendStoreLocalPrefs_%d"\t\t"{"ePersonaState":7}" 끝\\' % acct)   # 다른 값 안의 글자 + 끝이 \\
write_localconfig(SHY, persona=1, extra=f'\t\t"FriendStoreLocalPrefs_{acct + 1}"\t\t"{vdf_quote(json.dumps({"ePersonaState": 7}))}"\n'
                                        f'\t\t"Note"\t\t"{decoy}"')
check("guard: 같은 파일의 다른 계정 값·다른 값 안의 글자로 판정하지 않는다(줄 맨 앞 키만)", asked() and guard_of_last() == "-")
write_localconfig(SHY, prefs=json.dumps({"ePersonaState": 7, "strNonFriendsAllowedToMsg": 'a"b\\c'}))
check("guard: 값 안 이스케이프(\\\" \\\\)를 풀어 읽는다", not asked() and guard_of_last() == "invisible")
shy_live.set(SHY, LOBBY_G, [SHY])
check("guard 예외: 내가 초대해 응답을 기다리는 상대의 세션은 숨김이어도 받는다(이미 나를 안다)",
      shy.command(shy_live, {"op": "send", "to": str(HOST)}) == "accepted" and asked() and guard_of_last() == "-")
CLOCK.advance(si.INVITE_TTL)
tick((shy, shy_live))   # 내 초대 만료 — 다시 예외 없음
host_steam.inbox.clear()
check("guard: 내 초대가 끝나면 다시 막는다", not asked() and guard_of_last() == "invisible")
# 못 읽음: 숨김이 아닌 것으로 보고 수락(사용자 결정), 실패 코드는 바뀔 때만 남긴다
LOGS.clear()
localconfig_path(SHY).unlink()
check("guard: 내부 설정 파일이 없으면 수락하고 실패는 한 번만 남긴다", asked() and asked() and unreadable() == ["no_file"])
write_localconfig(SHY, prefs=False)
check("guard: 내 상태 키가 없으면 수락(no_prefs)", asked() and unreadable() == ["no_file", "no_prefs"])
write_localconfig(SHY, prefs='{"ePersonaState":')   # 쓰다 끊긴 값
check("guard: 깨진 값이면 수락(bad_prefs)", asked() and unreadable()[-1] == "bad_prefs")
write_localconfig(SHY, persona=1)
check("guard: 다시 읽히면 실패 기록 없이 정상 판정", asked() and len(unreadable()) == 3 and shy.guard_error is None)
write_localconfig(SHY, prefs=json.dumps({"ePersonaState": "7"}))   # 형식이 바뀜(숫자가 아님)
check("guard: ePersonaState가 정수가 아니면 형식이 바뀐 것으로 보고 수락", asked() and unreadable()[-1] == "bad_prefs" and len(unreadable()) == 4)
write_localconfig(SHY, persona=1, private_raw=False)
check("guard: 비공개 게임 키가 없으면 수락(no_private)", asked() and unreadable()[-1] == "no_private")
write_localconfig(SHY, persona=1, private_raw='{"a":1}')
check("guard: 비공개 게임 값이 배열이 아니면 수락(bad_private)", asked() and unreadable()[-1] == "bad_private")
write_localconfig(SHY, persona=7)
check("guard: 다시 읽히면 숨김을 막는다", not asked() and guard_of_last() == "invisible")
si.steam_root = lambda: None
check("guard: Steam 폴더를 못 찾으면 수락(no_steam_path)", asked() and unreadable()[-1] == "no_steam_path")
shy_steam.my_game = (0, "0")
check("guard: 파일을 못 읽어도 오프라인 간접 신호는 그대로 막는다", not asked() and guard_of_last() == "offline")
si.steam_root = lambda: STEAM_ROOT
shy_steam.my_game = (si.APP_ID, "0")
real_game = shy_steam.reported_game


def broken_game(uid):
    raise OSError("test")


write_localconfig(SHY, persona=1)
shy_steam.reported_game = broken_game
check("guard: 판정 중 예외는 숨김이 아닌 것으로 보고 수락(invite_error step=guard)",
      asked() and guard_of_last() == "-" and logged("invite_error", step="guard"))
shy_steam.reported_game = real_game
stranger_before = len(shy_steam.accepted)
session_request(shy, shy_steam, STRANGER)
check("guard: 친구가 아닌 요청은 가드 판정 전에 거절(기존 그대로)", len(shy_steam.accepted) == stranger_before
      and logged("invite_session_request", friend=False, accepted=False))
FakeSteam.network.pop(SHY)

# ── 초대 UX(사용자 명세 2026-12-07): 보낸 쪽 취소·초대자 이탈·같은 로비 카드·끝난 초대 토스트·입장 전 확인·'봤어요' ──
LOGS.clear()
SND, SND2, RCV2 = 76561198000000021, 76561198000000022, 76561198000000023
LOBBY_X = lobby_from_account(0x0FEDC0BA)   # 다른 로비
snd_steam, snd, snd_live, snd_events, snd_stop = make(SND, LOBBY_H, [SND])
snd2_steam, snd2, snd2_live, snd2_events, _ = make(SND2, LOBBY_H, [SND2])
rcv_steam, rcv, rcv_live, rcv_events, _ = make(RCV2, LOBBY_G, [RCV2])
for steam, others in ((snd_steam, [RCV2]), (snd2_steam, [RCV2]), (rcv_steam, [SND, SND2])):
    steam.relationships = {o: 3 for o in others}
    steam.friends_list = list(others)
rcv_steam.names = {SND: "보낸이", SND2: "둘째"}
tick((snd, snd_live), (snd2, snd2_live), (rcv, rcv_live))


def sent_nonce(agent, live, to=RCV2):
    status = agent.command(live, {"op": "send", "to": str(to)})
    return logged("invite_out_invite")[-1]["nonce"] if status == "accepted" else None


def kinds(events):
    return [e["kind"] for e in events.take("invite_ended")]


n1 = sent_nonce(snd, snd_live)
tick((rcv, rcv_live))
check("ux: 받은 초대 view에 로비 ID가 실린다(렌더러가 같은 로비 초대를 카드로 묶는다)",
      [i["lobby"] for i in rcv_events.take("invite_state")[-1]["incoming"]] == [LOBBY_H])
rcv.command(rcv_live, {"op": "shown", "nonce": n1})
tick((snd, snd_live))
check("ux: 상대가 '받음'을 보내면 응답 대기에 seen(렌더러 '봤어요')",
      snd_events.take("invite_state")[-1]["outgoing"] == [{"to": str(RCV2), "nonce": n1, "seen": True}])
snd_live.set(SND, LOBBY_X, [SND])   # 보낸 쪽이 다른 로비로 옮김
tick((snd, snd_live))
check("ux: 보낸 쪽이 로비를 떠난 직후(LEAVE_GRACE 전)에는 아직 취소하지 않는다(순단 오취소 방지)",
      not logged("invite_out_cancel") and snd.outgoing[n1]["result"] is None and snd.outgoing[n1]["away"] is not None)
CLOCK.advance(2)
snd_live.set(SND, LOBBY_H, [SND])   # 순단: 3초 안에 돌아옴
tick((snd, snd_live))
check("ux: 3초 안에 그 로비로 돌아오면 취소하지 않고 다시 센다", not logged("invite_out_cancel") and snd.outgoing[n1]["away"] is None)
snd_live.set(SND, LOBBY_X, [SND])
tick((snd, snd_live))
CLOCK.advance(2)
tick((snd, snd_live))
check("ux: 다시 떠난 지 3초 전이면(처음 떠난 지는 4초) 아직 취소하지 않는다", not logged("invite_out_cancel"))
CLOCK.advance(si.LEAVE_GRACE - 2)
tick((snd, snd_live))
check("ux: 떠난 상태가 LEAVE_GRACE를 넘기면 'cancel'을 보내고 응답 대기를 푼다", snd_steam.sent[-1][1] == {"t": "cancel", "n": n1}
      and logged("invite_out_cancel", nonce=n1) and logged("invite_out_cancel", nonce=n1)[-1]["away_ms"] >= si.LEAVE_GRACE * 1000
      and snd_events.take("invite_state")[-1]["outgoing"] == [])
kinds(rcv_events)
tick((rcv, rcv_live))
check("ux: 받은 쪽은 그 초대를 철회로 끝내고 토스트(withdrawn)를 올린다", n1 not in rcv.incoming and kinds(rcv_events) == ["withdrawn"]
      and logged("invite_in_ended", nonce=n1, reason="cancelled"))
snd_live.set(SND, LOBBY_H, [SND])
tick((snd, snd_live))
# 같은 로비 초대 둘 — 한 명이 떠나도 카드는 남고(토스트 없음), 마지막 초대가 만료되면 만료 토스트
LOGS.clear()
a = sent_nonce(snd, snd_live)
CLOCK.advance(1)
b = sent_nonce(snd2, snd2_live)
tick((rcv, rcv_live))
check("ux: 같은 로비 초대 두 개가 먼저 온 순서로 실린다", [i["nonce"] for i in rcv_events.take("invite_state")[-1]["incoming"]] == [a, b])
snd_steam.invite_send(RCV2, {"t": "cancel", "n": b})   # 다른 사람의 초대 번호로 취소
tick((rcv, rcv_live))
check("ux: 그 초대를 보낸 사람이 아니면 취소를 무시한다", b in rcv.incoming)
snd2_live.set(SND2, "", [])   # 둘째 초대자가 로비를 나감
tick((snd2, snd2_live))
CLOCK.advance(si.LEAVE_GRACE)
tick((snd2, snd2_live))
kinds(rcv_events)
tick((rcv, rcv_live))
check("ux: 같은 로비 카드에 초대자가 남아 있으면 한 명이 취소해도 토스트를 올리지 않는다", b not in rcv.incoming and a in rcv.incoming
      and kinds(rcv_events) == [])
CLOCK.advance(si.INVITE_TTL)
tick((rcv, rcv_live))
ended = rcv_events.take("invite_ended")
check("ux: 카드의 마지막 초대가 만료되면 만료 토스트(그 초대자·로비·초대자 ID)",
      [(e["kind"], e["from"], e["lobby"], e["host"]) for e in ended] == [("expired", str(SND), LOBBY_H, str(SND))], ended)
check("ux: 활동을 숨겨 그 로비에 보인 적 없는 초대자는 스캔으로 철회하지 않았다(만료까지 남음)", not logged("invite_in_ended", reason="left"))
snd2_live.set(SND2, LOBBY_H, [SND2])
tick((snd, snd_live), (snd2, snd2_live))
# 스캔에서 그 로비에 보이던 초대자가 옮기면 취소 신호가 없어도 철회
rcv_steam.games = {SND: (si.APP_ID, "0")}
rcv_steam.rp[(SND, "steam_player_group")] = "%X" % (int(LOBBY_H) & 0xFFFFFFFF)
LOGS.clear()
c = sent_nonce(snd, snd_live)
CLOCK.advance(si.FRIEND_SCAN)
tick((rcv, rcv_live))
check("ux: 스캔에서 초대자가 그 로비에 보이면 기억한다", rcv.incoming.get(c, {}).get("seen_in") is True)
rcv_steam.rp[(SND, "steam_player_group")] = "%X" % (int(LOBBY_X) & 0xFFFFFFFF)
kinds(rcv_events)
CLOCK.advance(si.FRIEND_SCAN)
tick((rcv, rcv_live))
check("ux: 초대자가 그 로비에 안 보인 첫 스캔에서는 아직 철회하지 않는다(순단 오취소 방지)", c in rcv.incoming
      and rcv.incoming[c]["gone"] is not None and kinds(rcv_events) == [])
rcv_steam.rp[(SND, "steam_player_group")] = "%X" % (int(LOBBY_H) & 0xFFFFFFFF)   # 순단: 다음 스캔에 다시 보임
CLOCK.advance(si.FRIEND_SCAN)
tick((rcv, rcv_live))
check("ux: 3초 안에 그 로비에 다시 보이면 철회하지 않고 다시 센다", c in rcv.incoming and rcv.incoming[c]["gone"] is None)
rcv_steam.rp[(SND, "steam_player_group")] = "%X" % (int(LOBBY_X) & 0xFFFFFFFF)
CLOCK.advance(si.FRIEND_SCAN)
tick((rcv, rcv_live))
CLOCK.advance(si.FRIEND_SCAN)
tick((rcv, rcv_live))
check("ux: 안 보인 지 2초(다음 스캔)에는 아직 남는다", c in rcv.incoming and kinds(rcv_events) == [])
CLOCK.advance(si.FRIEND_SCAN)
tick((rcv, rcv_live))
check("ux: 그 로비에 보이던 초대자가 LEAVE_GRACE 넘게 안 보이면 철회(취소 신호 없이도)", c not in rcv.incoming
      and kinds(rcv_events) == ["withdrawn"] and logged("invite_in_ended", nonce=c, reason="left"))
rcv_steam.games, rcv_steam.rp = {}, {k: v for k, v in rcv_steam.rp.items() if k[0] != SND}
CLOCK.advance(si.INVITE_TTL)
tick((snd, snd_live), (snd2, snd2_live), (rcv, rcv_live))
# 카드 답: 같은 로비 두 초대에 한 번에 [참가] — 둘 다 응답, 입장 확인은 한 번
LOGS.clear()
d = sent_nonce(snd, snd_live)
e = sent_nonce(snd2, snd2_live)
tick((rcv, rcv_live))
rcv_steam.requested.clear()
status = rcv.command(rcv_live, {"op": "answer", "nonces": [d, e], "answer": "accept"})
replies = [p for _, p in rcv_steam.sent[-2:]]
check("ux: 카드 [참가] → 카드의 초대 전부에 accept, 입장 확인은 한 번", status == "accepted" and sorted(p["n"] for p in replies) == sorted([d, e])
      and all(p["t"] == "accept" for p in replies) and rcv_steam.requested == [LOBBY_H] and len(logged("invite_join_start")) == 1, replies)
kinds(rcv_events)
CLOCK.advance(si.INVITE_TTL)
tick((rcv, rcv_live))
check("ux: 답한 초대는 만료 토스트를 올리지 않는다", kinds(rcv_events) == [])
rcv.precheck = None
tick((snd, snd_live), (snd2, snd2_live))
snd2_live.set(SND2, LOBBY_X, [SND2])
tick((snd2, snd2_live))
f = sent_nonce(snd, snd_live)
g = sent_nonce(snd2, snd2_live)
tick((rcv, rcv_live))
check("ux: 다른 로비 초대를 한 번에 답하면 거절(mixed), 둘 다 남는다",
      rcv.command(rcv_live, {"op": "answer", "nonces": [f, g], "answer": "decline"}) == "gone"
      and logged("invite_answer_rejected", reason="mixed") and f in rcv.incoming and g in rcv.incoming)
rcv.command(rcv_live, {"op": "answer", "nonces": [f], "answer": "decline"})
rcv.command(rcv_live, {"op": "answer", "nonces": [g], "answer": "decline"})
# 유령(차단한 사람) 초대는 끝나도 토스트가 없다
tick((snd, snd_live))   # 보낸 쪽이 거절 응답을 받아 응답 대기를 푼다
h = sent_nonce(snd, snd_live)
tick((rcv, rcv_live))
rcv.command(rcv_live, {"op": "drop", "nonce": h})
kinds(rcv_events)
CLOCK.advance(si.INVITE_TTL)
tick((rcv, rcv_live))
check("ux: 유령(차단한 사람) 초대는 만료돼도 토스트를 올리지 않는다", h and h not in rcv.incoming and kinds(rcv_events) == [])
# 입장 전 확인(일반·늦은 참가 공통): 없음·닫힘·강퇴·정원·응답 없음이면 열지 않고 사유를 올린다
LOGS.clear()


def late(meta, success, toast="t0000001"):
    rcv_events.take("join_failed")
    rcv_events.take("join_open")
    rcv_steam.requested.clear()
    status = rcv.command(rcv_live, {"op": "late_join", "lobby": LOBBY_X, "host": str(SND2), "toast": toast})
    rcv_steam.lobby_meta[LOBBY_X] = meta
    if success is not None:
        upd = si.LobbyDataUpdate(lobby=int(LOBBY_X), member=int(LOBBY_X), success=success)
        rcv.callback(rcv_steam, 505, C.addressof(upd), C.sizeof(upd))
    else:
        CLOCK.advance(si.PRECHECK_WAIT)
    tick((rcv, rcv_live))
    return (status, rcv_steam.requested[:], [(x["reason"], x["toast"]) for x in rcv_events.take("join_failed")],
            [x.get("toast") for x in rcv_events.take("join_open")])


ok_meta = {"type": "public", "closed": False, "kicked": False, "num_members": 3, "limit": 4}
check("ux: 늦은 참가 — 로비가 없으면(success 0) 열지 않고 closed",
      late(ok_meta, 0) == ("accepted", [LOBBY_X], [("closed", "t0000001")], []))
check("ux: 닫힌 로비면 closed", late(dict(ok_meta, closed=True), 1)[2] == [("closed", "t0000001")])
check("ux: 강퇴된 로비면 kicked", late(dict(ok_meta, kicked=True), 1)[2] == [("kicked", "t0000001")])
check("ux: 정원이 찼으면 full", late(dict(ok_meta, num_members=4), 1)[2] == [("full", "t0000001")])
check("ux: 1.5초 안에 응답이 없으면 unchecked(열지 않음)", late(ok_meta, None)[2:] == ([("unchecked", "t0000001")], []))
check("ux: 확인되면 연다(토스트 id를 실어 사이드카가 그 토스트를 뺀다)", late(ok_meta, 1)[2:] == ([], ["t0000001"]))
check("ux: 늦은 참가 — 형식이 틀린 로비·초대자는 거절", rcv.command(rcv_live, {"op": "late_join", "lobby": "1", "host": str(SND2)}) == "failed"
      and rcv.command(rcv_live, {"op": "late_join", "lobby": LOBBY_X, "host": "x"}) == "failed")
# 앱·게임 종료(release)는 LEAVE_GRACE를 기다리지 않고 바로 취소한다(곧 Steam을 닫는다)
CLOCK.advance(si.INVITE_TTL)
tick((snd, snd_live), (rcv, rcv_live))
LOGS.clear()
x = sent_nonce(snd, snd_live)
snd_stop.flag = True
snd.release(snd_steam)
check("ux: 앱·게임 종료(release)는 기다리지 않고 바로 'cancel'을 보낸다", x and logged("invite_out_cancel", nonce=x)
      and logged("invite_out_cancel", nonce=x)[-1]["away_ms"] == 0 and snd_steam.sent[-1][1] == {"t": "cancel", "n": x})
for gone in (snd_steam, snd2_steam, rcv_steam):
    FakeSteam.network.pop(gone.me, None)
host_steam.inbox.clear()

# ── 목록에서 [참가](사전 점검 응답 없음) ──
LOGS.clear()
guest_events.take("join_open")
guest_live.set(GUEST, "", [])
guest_steam.rp[(HOST, si.KEY)] = f"v1|{CLOCK.srv}|7"
CLOCK.advance(2.5)
tick((guest, guest_live))
check("join(list): 접수", guest.command(guest_live, {"op": "join", "friend": str(HOST)}) == "accepted")
tick((guest, guest_live))
check("join(list): 응답 기다리는 동안 열지 않는다", not guest_events.take("join_open"))
CLOCK.advance(si.PRECHECK_WAIT)
tick((guest, guest_live))
check("join(list): 1.5초 안에 확인 응답이 없으면 열지 않고 실패(unchecked)를 올린다(사용자 결정 2026-12-07)",
      logged("invite_join_precheck", success=None, result="unchecked") and not guest_events.take("join_open")
      and [e["reason"] for e in guest_events.take("join_failed")] == ["unchecked"], LOGS[-3:])
check("join(list): 다시 누르면 다시 확인한다", guest.command(guest_live, {"op": "join", "friend": str(HOST)}) == "accepted")
update = si.LobbyDataUpdate(lobby=int(LOBBY_H), member=int(LOBBY_H), success=1)
guest.callback(guest_steam, 505, C.addressof(update), C.sizeof(update))
tick((guest, guest_live))
check("join(list): 확인되면 연다", logged("invite_join_precheck", success=1, result="open") and guest_events.take("join_open"))
check("join(list): 로비 밖에서 시작했으면 '이전 로비 나감' 기록 없음", not logged("invite_join_left_previous"))
CLOCK.advance(si.JOIN_WATCH)
tick((guest, guest_live))
check("join(list): 30초 안에 못 들어가면 기록", logged("invite_join_result", entered=False, source="list"))
check("join 거절: 목록에 없는 친구", guest.command(guest_live, {"op": "join", "friend": str(STRANGER)}) == "no_lobby")

# ── 종료 때 키 ──
LOGS.clear()
host.release(host_steam)
check("release: 연결이 흔들려 다시 초기화할 때는 키를 둔다", host_steam.rp.get((HOST, si.KEY)))
host_stop.flag = True
host.release(host_steam)
check("release: 앱 종료면 지운다", not host_steam.rp.get((HOST, si.KEY)) and logged("invite_rp_clear", reason="app_exit"))
guest_live.game.running = False
guest.game = guest_live.game
guest.release(guest_steam)
check("release: 게임 종료면 지운다", not guest_steam.rp.get((GUEST, si.KEY)) and logged("invite_rp_clear", reason="game_exit"))

# ── 사이드카 InviteView ──
ME, F1, F2, F3, F4, BLOCKED = (str(HOST), str(GUEST), str(STALE_F), str(IDLE_F), "76561198000000009", "76561198000000010")
view = InviteView()
view.update({"type": "invite_state", "account": ME,
             "friends": [{"id": F1, "name": "나비", "status": "on", "lobby": LOBBY_H},
                         {"id": F2, "name": "가지", "status": "stale", "lobby": LOBBY_G},
                         {"id": F3, "name": "다람", "status": "off", "lobby": ""},
                         {"id": F4, "name": "라임", "status": "on", "lobby": ""},
                         {"id": BLOCKED, "name": "차단", "status": "on", "lobby": ""}],
             "incoming": [{"nonce": "0a1b2c3d", "from": F1, "name": "나비", "members": 3, "lobby": LOBBY_H},
                          {"nonce": "0a1b2c3e", "from": BLOCKED, "name": "차단", "members": 2, "lobby": LOBBY_H},
                          {"nonce": "0a1b2c40", "from": F2, "name": "가지", "members": 2, "lobby": "1"}],   # 로비 형식 오류 — 버림
             "outgoing": [{"to": F4, "nonce": "1a1b2c3d", "seen": True}]})
in_lobby = {"account": ME, "lobby": LOBBY_H, "lobby_verified": True, "members": [ME, F1]}
rows = view.rows(in_lobby, {BLOCKED})
check("view: 차단 제외 + SteamID순 고정(화면 순서는 렌더러 sortFriends)", [r["name"] for r in rows] == ["나비", "가지", "다람", "라임"],
      [r["name"] for r in rows])
by = {r["id"]: r for r in rows}
check("view: 같은 로비 = mine", by[F1]["lobby"] == "mine" and not by[F1]["joinable"])
check("view: 다른 로비 = other·joinable, stale은 캣톡 OFF", by[F2]["lobby"] == "other" and by[F2]["joinable"] and not by[F2]["cattalk"])
check("view: 로비 없음 = none", by[F3]["lobby"] == "none")
check("view: 응답 대기·상대가 봄(seen → 렌더러 '봤어요')", by[F4]["waiting"] and by[F4]["seen"] and not by[F1]["waiting"] and not by[F1]["seen"])
check("view: 받은 초대에 로비 ID(카드 묶음용), 로비 형식이 틀린 초대는 버린다",
      [(i["nonce"], i["lobby"]) for i in view.invites(in_lobby, {BLOCKED})] == [("0a1b2c3d", LOBBY_H)])
check("view: 차단한 사람의 초대는 숨김", [i["nonce"] for i in view.invites(in_lobby, {BLOCKED})] == ["0a1b2c3d"])
check("view: 차단 목록을 못 읽으면 비운다", view.rows(in_lobby, None) == [] and view.invites(in_lobby, None) == [])
check("decide: 차단 목록을 못 읽으면 drop을 정하지 않는다", view.drops(in_lobby, None) == [])
check("decide: 차단한 사람의 초대 → drop(한 번만)", view.drops(in_lobby, {BLOCKED}) == [{"op": "drop", "nonce": "0a1b2c3e"}]
      and view.drops(in_lobby, {BLOCKED}) == [])
check("seen: 차단 목록을 못 읽었으면 무시", view.seen("0a1b2c3d", in_lobby, None) == [])
check("seen: 모달이 실제로 보였다(렌더러 1초) → shown, 초대마다 한 번",
      view.seen("0a1b2c3d", in_lobby, {BLOCKED}) == [{"op": "shown", "nonce": "0a1b2c3d"}] and view.seen("0a1b2c3d", in_lobby, {BLOCKED}) == [])
check("seen: 차단한 사람의 초대·모르는 nonce·형식 오류는 무시", view.seen("0a1b2c3e", in_lobby, {BLOCKED}) == []
      and view.seen("ffffffff", in_lobby, set()) == [] and view.seen(["0a1b2c3d"], in_lobby, set()) == [])
view.undecide("0a1b2c3d")
check("decide: 명령을 못 보냈으면 다음에 다시 정한다", view.seen("0a1b2c3d", in_lobby, {BLOCKED}) == [{"op": "shown", "nonce": "0a1b2c3d"}])
check("dismiss: Esc → worker dismiss(보인 초대도), 한 번만", view.dismiss("0a1b2c3d", in_lobby) == [{"op": "dismiss", "nonce": "0a1b2c3d"}]
      and view.dismiss("0a1b2c3d", in_lobby) == [] and view.dismiss("ffffffff", in_lobby) == [])
check("view: 다른 계정 상태면 비운다", view.rows(dict(in_lobby, account=F1), set()) == [])
out_lobby = {"account": ME, "lobby": "", "lobby_verified": False, "members": []}
check("view: 내가 로비 밖이면 친구 로비는 other", {r["id"]: r for r in view.rows(out_lobby, set())}[F1]["lobby"] == "other")
op, reason = view.check("friend_invite", {"to": F4}, in_lobby, set())
check("check: 응답 대기 중이면 busy", op is None and reason == "busy")
op, reason = view.check("friend_invite", {"to": F2}, in_lobby, set())
check("check: 캣톡 OFF면 거절", reason == "off")
op, reason = view.check("friend_invite", {"to": F3}, out_lobby, set())
check("check: 로비 밖에서 초대 거절", reason == "no_lobby")
view.outgoing = {}
op, reason = view.check("friend_invite", {"to": F4}, in_lobby, set())
check("check: 초대 → worker 명령 op", op == {"op": "send", "to": F4} and reason is None, (op, reason))
command = view.command(op)
check("check: 명령 형식(send + invite + id 접두)", command["type"] == "send" and command["id"].startswith(INVITE_ID)
      and command["invite"] == op)
check("check: 참가는 다른 로비 친구만", view.check("friend_join", {"friend": F2}, out_lobby, set())[0] == {"op": "join", "friend": F2}
      and view.check("friend_join", {"friend": F3}, out_lobby, set())[1] == "no_lobby")
check("check: 응답은 받은 초대 카드만(nonces 목록), accept·decline만",
      view.check("invite_answer", {"nonces": ["0a1b2c3d"], "answer": "accept"}, in_lobby, set())[0]
      == {"op": "answer", "nonces": ["0a1b2c3d"], "answer": "accept"}
      and view.check("invite_answer", {"nonces": ["ffffffff"], "answer": "accept"}, in_lobby, set())[1] == "gone"
      and view.check("invite_answer", {"nonces": "0a1b2c3d", "answer": "accept"}, in_lobby, set())[1] == "gone"
      and view.check("invite_answer", {"nonces": ["0a1b2c3d", "0a1b2c3d"], "answer": "accept"}, in_lobby, set())[1] == "gone"
      and view.check("invite_answer", {"nonces": ["0a1b2c3d"], "answer": "maybe"}, in_lobby, set())[1] == "bad_answer")
check("check: 차단한 사람의 초대는 카드 답에 넣을 수 없다", view.check("invite_answer", {"nonces": ["0a1b2c3d", "0a1b2c3e"], "answer": "decline"},
      in_lobby, {BLOCKED})[1] == "gone")
view.incoming.append({"nonce": "0a1b2c41", "from": F2, "name": "가지", "members": 1, "lobby": LOBBY_G})
check("check: 다른 로비 초대를 한 카드로 답하면 거절(mixed)", view.check("invite_answer", {"nonces": ["0a1b2c3d", "0a1b2c41"],
      "answer": "decline"}, in_lobby, set())[1] == "mixed")
view.incoming.pop()
# 끝난 초대 토스트·입장 확인 실패(사용자 명세 2026-12-07)
check("toast: 형식이 맞는 끝난 초대만 토스트", view.add_toast({"kind": "expired", "from": F1, "name": "나비", "lobby": LOBBY_G, "host": F1})
      and not view.add_toast({"kind": "weird", "from": F1, "name": "나비", "lobby": LOBBY_G, "host": F1})
      and not view.add_toast({"kind": "expired", "from": F1, "name": "나비", "lobby": "1", "host": F1})
      and view.add_toast({"kind": "withdrawn", "from": BLOCKED, "name": "차단", "lobby": LOBBY_G, "host": BLOCKED}))
toasts = view.toast_rows({BLOCKED})
check("toast: 렌더러에는 id·종류·초대자·이름만, 차단한 사람 것은 빼고", len(toasts) == 1 and set(toasts[0]) == {"id", "kind", "from", "name"}
      and toasts[0]["kind"] == "expired" and view.toast_rows(None) == [], toasts)
op, reason = view.check("invite_toast_join", {"id": toasts[0]["id"]}, in_lobby, {BLOCKED})
check("toast: [참가] → 토스트에 남긴 로비·초대자로 늦은 참가 명령", op == {"op": "late_join", "lobby": LOBBY_G, "host": F1, "toast": toasts[0]["id"]},
      (op, reason))
blocked_toast = next(t["id"] for t in view.toasts if t["from"] == BLOCKED)
check("toast: 모르는 토스트·철회 토스트·차단한 사람 토스트로는 참가하지 않는다",
      view.check("invite_toast_join", {"id": "nope"}, in_lobby, set())[1] == "gone"
      and view.check("invite_toast_join", {"id": blocked_toast}, in_lobby, set())[1] == "gone")
check("toast: 늦은 참가가 열리면 그 토스트를 뺀다", view.open_join({"uri": f"steam://joinlobby/3419430/{LOBBY_G}/{F1}", "toast": toasts[0]["id"]})
      and all(t["id"] != toasts[0]["id"] for t in view.toasts))
view.take_pushes()
check("toast: 닫기(없는 id는 무시)", view.close_toasts([blocked_toast, "nope"]) == 1 and view.toasts == [] and view.close_toasts("x") == 0)
check("join_failed: 아는 사유만 한 번", view.add_join_failed({"reason": "full"}) and not view.add_join_failed({"reason": "boom"})
      and view.take_join_failed() == ["full"] and view.take_join_failed() == [])
for _ in range(60):
    view.add_toast({"kind": "expired", "from": F1, "name": "나비", "lobby": LOBBY_G, "host": F1})
check("toast: 쌓여도 상한(오래된 것부터 버림)", len(view.toasts) == 50)
view.toasts = []
check("open_join: 형식이 맞는 URL만 main 알림", view.open_join({"uri": f"steam://joinlobby/3419430/{LOBBY_H}/{ME}"})
      and not view.open_join({"uri": "steam://run/480"}) and view.take_pushes() == [
          {"event": "open_join", "uri": f"steam://joinlobby/3419430/{LOBBY_H}/{ME}"}])
view.at -= 16
check("view: worker 상태가 15초 넘게 안 오면 비운다", view.rows(in_lobby, set()) == [])
view.update({"type": "invite_state", "account": ME, "friends": [], "incoming": [], "outgoing": []})
check("decide: 사라진 초대의 결정은 지운다", view.decided == {})

# ── 사이드카 연결(오프라인 사이드카에 worker 이벤트를 넣는다) ──
import server  # noqa: E402
import time as real_time  # noqa: E402 (가짜 시계 CLOCK과 따로, 실제로 기다릴 때만)


def poll_until(sidecar, condition, seconds=3.0):
    """worker 이벤트가 사이드카 poll에 닿을 때까지(multiprocessing 큐라 바로 안 올 수 있다) 잠깐씩 쉬며 기다린다."""
    deadline = real_time.monotonic() + seconds
    while real_time.monotonic() < deadline:
        sidecar.poll()
        if condition():
            return True
        real_time.sleep(0.01)
    return False


BLOCK_OPS = []   # 사이드카가 보낸 앱 차단 목록 명령(같은 로비 P2P 채팅, 2026-12-28) — 초대 명령 검사와 따로 본다


def take_command(sidecar, seconds):
    """worker로 가는 초대 명령 하나(앱 차단 목록 'blocks'는 BLOCK_OPS로 빼 둔다). 시간 안에 없으면 None(검사가 FAIL로 남는다 —
    하네스가 예외로 멈추지 않게)."""
    deadline = real_time.monotonic() + seconds
    while True:
        try:
            command = sidecar.commands.get(timeout=max(0.01, deadline - real_time.monotonic()))
        except Exception:
            return None
        if (command.get("invite") or {}).get("op") != "blocks":
            return command
        BLOCK_OPS.append(command)


SIDE_LOGS = []
server.mark = lambda stage, **fields: SIDE_LOGS.append((stage, fields))   # noqa: E731 — 사이드카 표식도 모아 생 ID를 본다
with tempfile.TemporaryDirectory() as tmp:
    sidecar = server.Sidecar(Path(tmp), offline=True)
    try:
        sidecar.service.update({"type": "state", "state": "ready", "notice": "", "account": ME, "lobby": LOBBY_H,
                                "generation": "g1", "connected": True, "lobby_verified": True, "members": [ME, F1],
                                "profiles": {}, "send_enabled": True})
        sidecar.events.put({"type": "invite_state", "account": ME,
                            "friends": [{"id": F4, "name": "라임", "status": "on", "lobby": ""}],
                            "incoming": [{"nonce": "0a1b2c3d", "from": F1, "name": "나비", "members": 3, "lobby": LOBBY_H}], "outgoing": []})
        sidecar.events.put({"type": "join_open", "uri": f"steam://joinlobby/3419430/{LOBBY_G}/{F2}"})
        check("server: worker 이벤트(초대 상태·입장 열기)를 받는다", poll_until(sidecar, lambda: sidecar.invite.at is not None and sidecar.invite.pushes))
        result = sidecar.request({"action": "view"}, 64)
        check("server: view에 friends·invites", [r["id"] for r in result.get("friends", [])] == [F4]
              and [i["nonce"] for i in result.get("invites", [])] == ["0a1b2c3d"], (result.get("friends"), result.get("invites")))
        early = take_command(sidecar, 0.3)
        check("server: view에 실렸다는 것만으로는 '받음'을 보내지 않는다(채팅창 접힘·창 최소화 대비)", early is None, early)
        check("server: invite_seen 응답은 늘 ok", sidecar.request({"action": "invite_seen", "nonce": "0a1b2c3d"}, 64) == {"ok": True})
        queued = take_command(sidecar, 2)
        check("server: 모달이 실제로 보였다(invite_seen) → worker 'shown' 명령(그때 '받음')",
              (queued or {}).get("invite") == {"op": "shown", "nonce": "0a1b2c3d"}, queued)
        sidecar.request({"action": "invite_seen", "nonce": "0a1b2c3d"}, 64)
        sidecar.request({"action": "invite_seen", "nonce": "ffffffff"}, 64)
        again = take_command(sidecar, 0.3)
        check("server: 같은 초대·모르는 초대로는 shown을 보내지 않는다", again is None, again)
        check("server: 입장 열기 알림이 main 줄로 나간다", sidecar.invite.take_pushes() == [
            {"event": "open_join", "uri": f"steam://joinlobby/3419430/{LOBBY_G}/{F2}"}])
        r = sidecar.request({"action": "friend_invite", "to": F4}, 64)
        queued = take_command(sidecar, 2)
        check("server: 초대 요청 → worker 명령", r == {"ok": True} and (queued or {}).get("invite") == {"op": "send", "to": F4}, (r, queued))
        r = sidecar.request({"action": "friend_invite", "to": F2}, 64)
        check("server: 목록에 없는 친구는 거절(request_failed)", r == {"error": "request_failed"}, r)
        r = sidecar.request({"action": "invite_answer", "nonces": ["0a1b2c3d"], "answer": "decline"}, 64)
        queued = take_command(sidecar, 2)
        check("server: 카드 응답 요청 → worker 명령(nonces)", r == {"ok": True} and (queued or {}).get("invite") == {"op": "answer",
              "nonces": ["0a1b2c3d"], "answer": "decline"}, (r, queued))
        sidecar.events.put({"type": "invite_ended", "kind": "expired", "nonce": "0a1b2c3d", "from": F1, "name": "나비",
                            "lobby": LOBBY_G, "host": F1, "members": 3})
        sidecar.events.put({"type": "join_failed", "reason": "full", "source": "late", "toast": None})
        check("server: 끝난 초대 → 토스트, 입장 확인 실패 → 사유", poll_until(sidecar, lambda: sidecar.invite.toasts and sidecar.invite.join_failed))
        result = sidecar.request({"action": "view"}, 64)
        toasts = result.get("invite_toasts", [])
        check("server: view에 토스트(id·종류·초대자·이름 — 로비·초대자 ID는 싣지 않음)", len(toasts) == 1
              and set(toasts[0]) == {"id", "kind", "from", "name"} and toasts[0]["kind"] == "expired", toasts)
        check("server: 입장 확인 실패 사유는 한 번만(검색 응답에는 없음)", result.get("invite_join_failed") == ["full"]
              and sidecar.request({"action": "view"}, 64).get("invite_join_failed") == [])
        r = sidecar.request({"action": "invite_toast_join", "id": toasts[0]["id"] if toasts else ""}, 64)
        queued = take_command(sidecar, 2)
        check("server: 만료 토스트 [참가] → worker 늦은 참가(토스트의 로비·초대자)", r == {"ok": True} and (queued or {}).get("invite")
              == {"op": "late_join", "lobby": LOBBY_G, "host": F1, "toast": toasts[0]["id"] if toasts else ""}, (r, queued))
        check("server: 모르는 토스트 [참가]는 거절", sidecar.request({"action": "invite_toast_join", "id": "nope"}, 64) == {"error": "request_failed"})
        check("server: 토스트 닫기는 늘 ok", sidecar.request({"action": "invite_toast_close", "ids": [toasts[0]["id"] if toasts else "", "nope"]}, 64)
              == {"ok": True} and not sidecar.invite.toasts)
        r = sidecar.request({"action": "invite_dismiss", "nonce": "0a1b2c3d"}, 64)
        queued = take_command(sidecar, 2)
        check("server: Esc 닫기 → worker 'dismiss'(응답 없이 잊기)", r == {"ok": True}
              and (queued or {}).get("invite") == {"op": "dismiss", "nonce": "0a1b2c3d"}, (r, queued))
        sidecar.steam_hidden.add(F2)   # Steam 차단한 사람
        sidecar.events.put({"type": "invite_state", "account": ME, "friends": [], "outgoing": [], "incoming": [
            {"nonce": "0a1b2c3d", "from": F1, "name": "나비", "members": 3, "lobby": LOBBY_H},
            {"nonce": "0a1b2c3f", "from": F2, "name": "가지", "members": 2, "lobby": LOBBY_G}]})
        poll_until(sidecar, lambda: any(row["nonce"] == "0a1b2c3f" for row in sidecar.invite.incoming))
        queued = take_command(sidecar, 2)
        check("server: 차단한 사람의 초대 → worker 'drop' 명령(응답 없이 버림)", (queued or {}).get("invite") == {"op": "drop", "nonce": "0a1b2c3f"},
              queued)
        sidecar.steam_hidden.discard(F2)
        # 같은 로비 P2P 채팅(2026-12-28): 앱 차단 목록을 worker로 — 처음 한 번, 바뀔 때, 새 worker 때만(Steam 차단은 worker가 직접 본다)
        take_command(sidecar, 0.2)   # 남은 blocks 명령을 BLOCK_OPS로 모은다
        ops = [c.get("invite") for c in BLOCK_OPS]
        check("server: 앱 차단 목록을 worker에 한 번 보낸다(계정·SteamID64 목록, Steam 차단 변화로는 다시 보내지 않음)",
              ops == [{"op": "blocks", "account": ME, "ids": []}] and BLOCK_OPS[0]["id"].startswith(INVITE_ID), ops)
        r = sidecar.request({"action": "block_user", "steam_id": F3, "blocked": True, "account": ME}, 64)
        sidecar.poll()
        take_command(sidecar, 0.3)
        check("server: 앱 차단이 바뀌면 새 목록을 보낸다", r == {"ok": True} and BLOCK_OPS[-1]["invite"] == {"op": "blocks", "account": ME, "ids": [F3]},
              (r, [c.get("invite") for c in BLOCK_OPS]))
        count = len(BLOCK_OPS)
        sidecar.poll()
        take_command(sidecar, 0.2)
        check("server: 목록이 그대로면 다시 보내지 않는다", len(BLOCK_OPS) == count, len(BLOCK_OPS))
        sidecar.chat_blocks_sent = None   # spawn_worker가 비운다(새 worker는 목록을 모른다)
        sidecar.poll()
        take_command(sidecar, 0.3)
        check("server: 새 worker에는 같은 목록을 다시 보낸다", len(BLOCK_OPS) == count + 1 and BLOCK_OPS[-1]["invite"]["ids"] == [F3],
              [c.get("invite") for c in BLOCK_OPS[count:]])
        sidecar.request({"action": "block_user", "steam_id": F3, "blocked": False, "account": ME}, 64)
        saved_blocked, sidecar.service.blocked = sidecar.service.blocked, None   # 차단 목록을 못 읽은 회차
        sidecar.chat_blocks_sent = None
        sidecar.poll()
        take_command(sidecar, 0.2)
        check("server: 앱 차단 목록을 못 읽었으면 보내지 않는다(worker는 그동안 같은 로비 P2P를 받지 않는다)", len(BLOCK_OPS) == count + 1,
              len(BLOCK_OPS))
        sidecar.service.blocked = saved_blocked
        chat_marks_before = len(SIDE_LOGS)
        sidecar.chat_result({"id": "x", "status": "accepted", "detail": {"reason": "steam_false", "own_60s": 6, "via": "p2p",
                                                                          "p2p_peers": 2, "p2p_sent": 2, "p2p_acks": 1, "ack_ms": 140}})
        marks = [f for s, f in SIDE_LOGS[chat_marks_before:] if s == "chat_result"]
        check("server: chat_result에 P2P 경로·수(via·p2p_peers·p2p_sent·p2p_acks·ack_ms)를 남긴다",
              marks and {k: marks[-1].get(k) for k in ("via", "p2p_peers", "p2p_sent", "p2p_acks", "ack_ms")}
              == {"via": "p2p", "p2p_peers": 2, "p2p_sent": 2, "p2p_acks": 1, "ack_ms": 140}, marks)
    finally:
        sidecar.close()

# ── 로그 가명(보안 수정 2026-12-03: 진단 로그 원칙 복원 — 생 계정·로비 ID 대신 가명) ──
import diag  # noqa: E402
check("alias: 같은 ID → 같은 소문자 hex 8자리, 다른 ID → 다른 가명",
      si.alias(GUEST) == si.alias(str(GUEST)) and re.fullmatch(r"[0-9a-f]{8}", si.alias(GUEST)) and si.alias(GUEST) != si.alias(HOST))
check("alias: 없음·0 → '-'", si.alias("") == "-" and si.alias(0) == "-" and si.alias(None) == "-" and si.alias("0") == "-")
saved_salt, saved_env = diag._salt, os.environ.get("CATTALK_DATA")
with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
    try:
        os.environ["CATTALK_DATA"] = tmp_a
        diag._salt = None
        first = diag.alias(GUEST)
        created = (Path(tmp_a) / diag.SALT_NAME).read_text(encoding="utf-8").strip()
        diag._salt = None   # 다시 켠 것처럼
        check("salt: 처음 한 번 무작위 솔트 파일을 만들고, 다시 켜도 같은 가명",
              re.fullmatch(r"[0-9a-f]{32}", created) is not None and diag.alias(GUEST) == first, created)
        (Path(tmp_b) / diag.SALT_NAME).write_bytes("﻿shared-salt\r\n".encode("utf-8"))   # 메모장 BOM·줄바꿈 포함
        os.environ["CATTALK_DATA"] = tmp_b
        diag._salt = None
        shared = diag.alias(GUEST)
        expected = hmac.new(b"shared-salt", str(GUEST).encode("ascii"), hashlib.sha256).hexdigest()[:8]
        check("salt: 두 PC의 솔트 파일 내용이 같으면 같은 가명(공유 솔트)", shared == expected and shared != first, (shared, expected))
        (Path(tmp_b) / diag.SALT_NAME).write_bytes("shared-salt".encode("utf-16"))   # 메모장 '유니코드'(UTF-16, BOM 포함) 저장
        diag._salt = None
        check("salt: UTF-16으로 저장한 공유 솔트도 같은 글자로 읽는다", diag.alias(GUEST) == expected)
        os.environ["CATTALK_DATA"] = tmp_a
        (Path(tmp_a) / diag.SALT_NAME).write_bytes(b"")   # 쓰다 끊긴 빈 파일
        diag._salt = None
        fixed = diag.alias(GUEST)
        repaired = (Path(tmp_a) / diag.SALT_NAME).read_text(encoding="utf-8").strip()
        diag._salt = None
        check("salt: 빈 솔트 파일은 새 값으로 고쳐, 다시 켜도 같은 가명", re.fullmatch(r"[0-9a-f]{32}", repaired) is not None
              and diag.alias(GUEST) == fixed and fixed != first, repaired)
        check("salt: 임시 파일이 남지 않는다", sorted(p.name for p in Path(tmp_a).iterdir()) == [diag.SALT_NAME])
    finally:
        diag._salt = saved_salt
        if saved_env is None:
            os.environ.pop("CATTALK_DATA", None)
        else:
            os.environ["CATTALK_DATA"] = saved_env

# ── 기록 전체에 생 ID가 없다 ──
RAW_IDS = [HOST, GUEST, STRANGER, STALE_F, IDLE_F, AWAY_F, OFFLINE_F, HIDDEN_F, RECV, SHY, SND, SND2, RCV2, int(LOBBY_H), int(LOBBY_G),
           int(OTHER_LOBBY), int(LOBBY_X)]


def raw_forms(value):
    """한 ID가 기록에 나올 수 있는 표기: 64비트 10진, 하위 32비트(=계정 ID) 10진·hex(0 채움 포함)·[U:1:N]. 비교는 대소문자 무시."""
    low = value & 0xFFFFFFFF
    return {str(value), str(low), "%x" % low, "%08x" % low, f"[u:1:{low}]"}


RAW = set().union(*(raw_forms(x) for x in RAW_IDS))
leaks = [(stage, key, value) for stage, fields in ALL_LOGS + SIDE_LOGS for key, value in fields.items()
         if any(raw in str(value).lower() for raw in RAW)]
check(f"diag: worker invite_* {len(ALL_LOGS)}줄·사이드카 {len(SIDE_LOGS)}줄 어디에도 생 계정·로비 ID(10진·hex·[U:1:N])가 없다",
      not leaks, leaks[:3])

print(f"\n{'ALL PASS' if not failed else f'{failed} FAIL'}")
sys.exit(1 if failed else 0)
