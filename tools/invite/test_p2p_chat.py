"""같은 로비 P2P 채팅(사용자 결정 2026-12-28, sidecar/steam_p2p_chat.py) 로직 검증. 실제 Steam·게임은 쓰지 않는다.
가짜 Steam 여러 대를 가짜 P2P(채널별 받은편지함)로 잇고, 서버 시각과 monotonic 시계를 직접 움직인다.
진짜 InviteAgent(steam_invite)에 진짜 글루(steam_p2p_chat.install — Steam.pump·LiveConnection.send를 감쌈)를 끼워 본다.

보는 것:
- 캣톡 키 셋째 칸(KEY_CHAT): P2P가 준비됐을 때만 쓰고, 옛 읽는 쪽(classify)은 그대로 ON으로 읽는다
- 같은 로비 멤버의 캣톡 키 스캔: 친구는 그대로, 친구 아닌 멤버는 신선하지 않을 때만 HEARTBEAT마다 리치 프레즌스 요청
- 세션 요청(1251): 같은 로비 멤버(차단 아님)는 친구가 아니어도·숨은 동안에도 수락, 차단(앱·Steam)·목록 모름·멤버 아님은 거절
- 보내기: 로비 채팅이 나가면 결과 그대로(+P2P), 못 나가면 받음(3초)을 기다려 accepted(via p2p)/원래 결과, 보내기 전 검사에서 멈춘
  글은 P2P도 없음, 차단한 사람에게도 보냄, 옛 캣톡·캣톡 없음에는 보내지 않음
- 받기: 형식·50자·같은 로비·멤버·차단·연결 바뀐 첫 묶음·같은 번호·10초 20건 상한, 받은 것만 받음(ack)
- 합치기: l=1 P2P와 로비 사본은 먼저 온 하나만(순서 무관, 같은 글 여러 번이면 하나씩), l=0·30초 넘음은 합치지 않음, 야옹도 같게
- 세션 정리: 멤버가 나가거나 내가 로비를 옮기면 닫고, 초대가 쓰는 세션은 초대 쪽에 맡긴다
- invite_net: ICE를 끈 뒤에만 중계망을 열고, 끄지 못하면 P2P를 쓰지 않는다
- 기록에 생 계정·로비 ID·본문이 없다

사용: py -3.11 tools/invite/test_p2p_chat.py
"""
import atexit
import ctypes as C
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "sidecar"), str(ROOT / "src")]
from bongo_chat import worker as worker_module  # noqa: E402
from bongo_chat.lobby import lobby_from_account  # noqa: E402
import steam_invite as si  # noqa: E402
import steam_p2p_chat as p2p  # noqa: E402

failed = 0


def check(name, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'} {name}{'  ' + str(detail) if detail != '' else ''}")


HOST, GUEST, STRANGER, OLDCAT, NOCAT, OUTSIDER, BLOCKED, IGNORED = (
    76561198000000101, 76561198000000102, 76561198000000103, 76561198000000104, 76561198000000105,
    76561198000000106, 76561198000000107, 76561198000000108)
LOBBY = lobby_from_account(0x1DFD4F62)
LOBBY_2 = lobby_from_account(0x0BADCAFE)
TEXTS = ["안녕 P2P", "두 번째 글", "ㅋㅋ", "늦은 사본", "l0 글", "야옹 야옹", "차단 글", "긴 글", "합치기 글", "다시 보낸 글"]


class Clock:
    def __init__(self):
        self.mono, self.srv, self.wall = 5000.0, 1_700_000_000, 1_766_000_000.0

    def monotonic(self):
        return self.mono

    def time(self):
        return self.wall

    def advance(self, seconds):
        self.mono += seconds
        self.wall += seconds
        self.srv += int(seconds)


CLOCK = Clock()
si.time = CLOCK
p2p.time = CLOCK
LOGS = []


def _mark(stage, **fields):
    LOGS.append((stage, fields))


si.mark = _mark


def logged(stage, **match):
    return [f for s, f in LOGS if s == stage and all(f.get(k) == v for k, v in match.items())]


STEAM_ROOT = tempfile.mkdtemp(prefix="cattalk-p2p-")
atexit.register(shutil.rmtree, STEAM_ROOT, ignore_errors=True)
si.steam_root = lambda: STEAM_ROOT   # 숨김 가드는 가짜 Steam 폴더의 내부 설정 파일만 읽는다


def write_localconfig(account, persona=1):
    acct = account & 0xFFFFFFFF
    prefs = json.dumps({"ePersonaState": persona}, separators=(",", ":")).replace('"', '\\"')
    path = Path(STEAM_ROOT) / "userdata" / str(acct) / "config" / "localconfig.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(['"UserLocalConfigStore"', "{", '\t"WebStorage"', "\t{",
                               f'\t\t"PrivateApps_{acct}"\t\t"[]"', f'\t\t"FriendStoreLocalPrefs_{acct}"\t\t"{prefs}"',
                               "\t}", "}"]) + "\n", encoding="utf-8")


class Info:
    def __init__(self, end_reason=0, flags=si.CONN_RELAYED):
        self.end_reason, self.flags = end_reason, flags


class FakeSteam:
    """steam_invite·steam_p2p_chat이 부르는 메서드만. 리치 프레즌스: 친구는 상대가 쓴 값이 바로 보이고(Steam이 보내 줌),
    친구가 아니면 요청(invite_request_rp)한 순간의 값만 보인다(rp_answers가 꺼져 있으면 요청해도 안 보임). P2P는 채널별로 상대
    받은편지함에 들어간다(unreachable 상대에게는 가지 않는다). pump는 lobby_inbox(로비 채팅 사본)를 돌려준다."""
    network = {}

    def __init__(self, me):
        self.me, self.initialized = me, True
        self.rp, self.cache, self.static_rp = {}, {}, {}
        self.relationships, self.names, self.games = {}, {}, {}
        self.inbox = {si.CHANNEL: [], p2p.CHAT_CHANNEL: []}
        self.sent, self.requested_rp, self.accepted, self.closed = [], [], [], []
        self.unreachable = set()
        self.net_ok, self.rp_answers = True, True
        self.conn = {}
        self.lobby_inbox = []
        self.my_game = (si.APP_ID, "0")
        FakeSteam.network[me] = self

    # 업스트림 Steam.pump 자리(로비 채팅 콜백에서 나온 이벤트)
    def pump(self, context, members, accept=True):
        got, self.lobby_inbox = self.lobby_inbox, []
        return got if accept else []

    def invite_srv(self):
        return CLOCK.srv

    def invite_rp(self, uid, key):
        uid = int(uid)
        if uid == self.me:
            return self.rp.get((uid, key), "")
        if (uid, key) in self.static_rp:
            return self.static_rp[(uid, key)]
        peer = FakeSteam.network.get(uid)
        if self.relationships.get(uid) == si.RELATIONSHIP_FRIEND and peer is not None:
            return peer.rp.get((uid, key), "")
        return self.cache.get((uid, key), "")

    def invite_rp_set(self, key, value):
        if value:
            self.rp[(self.me, key)] = value
        else:
            self.rp.pop((self.me, key), None)
        return True

    def invite_rp_count(self, uid):
        return 0

    def invite_request_rp(self, uid):
        self.requested_rp.append(int(uid))
        peer = FakeSteam.network.get(int(uid))
        if peer is not None and self.rp_answers:
            self.cache.update({k: v for k, v in peer.rp.items() if k[0] == int(uid)})
        return True

    def invite_friend_ids(self):
        return [uid for uid, rel in self.relationships.items() if rel == si.RELATIONSHIP_FRIEND]

    def reported_game(self, uid):
        return self.my_game if int(uid) == self.me else self.games.get(int(uid), (si.APP_ID, "0"))

    def invite_name(self, uid):
        return self.names.get(int(uid), "이름")

    def invite_relationship(self, uid):
        return self.relationships.get(int(uid), 0)

    def invite_persona(self, uid):
        return 1

    def invite_net(self):
        return self.net_ok

    def invite_ice(self):
        return si.ICE_DISABLE

    def invite_send(self, uid, payload, channel=si.CHANNEL):
        self.sent.append((int(uid), channel, payload))
        peer = FakeSteam.network.get(int(uid))
        if peer is not None and int(uid) not in self.unreachable:
            peer.inbox[channel].append((self.me, json.dumps(payload).encode()))
        return si.RESULT_OK

    def invite_receive(self, channel=si.CHANNEL):
        got, self.inbox[channel] = self.inbox[channel], []
        return got

    def invite_accept(self, uid):
        self.accepted.append(int(uid))
        return True

    def invite_close(self, uid):
        self.closed.append(int(uid))
        return True

    def invite_connection(self, uid):
        state, flags = self.conn.get(int(uid), (3, si.CONN_RELAYED))
        return state, Info(flags=flags)

    def invite_identity(self, address):
        return C.cast(address, C.POINTER(C.c_uint64)).contents.value


class Game:
    def alive(self):
        return True


class Stop:
    def is_set(self):
        return False


class Events:
    def __init__(self):
        self.items = []

    def put_nowait(self, item):
        self.items.append(item)

    def take(self, kind):
        found = [e for e in self.items if e.get("type") == kind]
        self.items = [e for e in self.items if e.get("type") != kind]
        return found


class FakeLive:
    """업스트림 LiveConnection 자리: send는 next(상태, 사유)대로 로비 채팅 결과를 낸다(보낸 글은 lobby_out에 쌓인다)."""

    def __init__(self, steam, me):
        self.steam, self.game, self.me = steam, Game(), me
        self.next = ("accepted", "sent")
        self.send_detail, self.lobby_out = {}, []
        self.set("", ())

    def set(self, lobby, members):
        self.state = {"account": str(self.me), "lobby": lobby, "lobby_verified": bool(lobby),
                      "members": sorted(str(m) for m in members)}

    def send(self, command):
        status, reason = self.next
        self.send_detail = {"own_60s": 0, "reason": reason}
        if status == "accepted":
            self.lobby_out.append(command["text"])
        return status


class Machine:
    def __init__(self, me, blocks=()):
        worker_module.Steam, worker_module.LiveConnection = FakeSteam, FakeLive   # 글루는 그때의 기반 클래스 위에 얹는다
        write_localconfig(me)
        self.me, self.events = me, Events()
        self.agent = si.InviteAgent(self.events, Stop())
        self.chat = p2p.install(self.agent)
        self.steam = worker_module.Steam(me)
        self.live = worker_module.LiveConnection(self.steam, me)
        self.agent.attach(self.steam)
        self.blocks = list(blocks)
        self.generation = "g1"

    def join(self, lobby, members):
        self.live.set(lobby, members)

    def give_blocks(self, ids=None):
        return self.agent.command(self.live, {"op": "blocks", "account": str(self.me), "ids": list(self.blocks if ids is None else ids)})

    def tick(self):
        self.agent.tick(self.live, self.live.state)

    def context(self):
        return {"account": str(self.me), "lobby": self.live.state["lobby"], "generation": self.generation}

    def pump(self, accept=True, members=None):
        members = set(self.live.state["members"]) if members is None else {str(m) for m in members}
        return self.steam.pump(self.context(), members, accept)

    def send(self, text, status="accepted", reason="sent", cid=None):
        self.live.next = (status, reason)
        self.live.send_detail = {}
        command = {"type": "send", "id": cid or f"cmd-{len(self.live.lobby_out)}-{CLOCK.mono}", "text": text,
                   "context": self.context()}
        return command, self.live.send(command)

    def request_session(self, uid):
        buffer = C.c_uint64(uid)
        self.agent.callback(self.steam, 1251, C.addressof(buffer), C.sizeof(buffer))

    def results(self):
        return self.events.take("result")


def lobby_event(machine, sender, text, kind="message"):
    event = {"type": "message", "text": text} if kind == "message" else {"type": "reaction", "kind": "meow", "text": text.strip()}
    event.update(id=f"lobby-{len(LOGS)}-{CLOCK.mono}", context=machine.context(), sender=str(sender), received=CLOCK.wall,
                 observed=CLOCK.mono)
    return event


def chat_payloads(machine, to=None):
    return [(uid, p) for uid, ch, p in machine.steam.sent if ch == p2p.CHAT_CHANNEL and p.get("t") == "chat" and (to is None or uid == to)]


def acks(machine, to=None):
    return [(uid, p) for uid, ch, p in machine.steam.sent if ch == p2p.CHAT_CHANNEL and p.get("t") == "chat_ack" and (to is None or uid == to)]


def texts(events):
    return [(e["type"], e.get("text")) for e in events]


def settle():
    """실제처럼 모두가 키를 고치고 A가 멤버 키를 다시 읽게 한다(친구 아닌 멤버는 요청한 다음 스캔에 보인다). 오래 건너뛴 시계 뒤에."""
    for _ in range(2):
        CLOCK.advance(si.HEARTBEAT)
        for m in (B, Cm, A):
            m.tick()
    A.results()


# ── 준비: 같은 로비 A(HOST)·B(GUEST)·C(STRANGER) + 옛 캣톡(OLDCAT)·캣톡 없음(NOCAT) ──
A, B, Cm = Machine(HOST), Machine(GUEST), Machine(STRANGER)
MEMBERS = [HOST, GUEST, STRANGER, OLDCAT, NOCAT]
A.steam.relationships = {GUEST: 3, OLDCAT: 3}
B.steam.relationships = {HOST: 3}
for m in (A, B, Cm):
    m.join(LOBBY, MEMBERS)
A.steam.static_rp[(OLDCAT, si.KEY)] = f"v1|{CLOCK.srv}"   # 옛 캣톡(≤1.2.0): 셋째 칸 없음
for m in (B, Cm, A):   # A가 마지막: A가 처음 요청할 때 C의 키가 이미 있다(가짜 Steam은 요청 순간의 값을 준다)
    m.tick()

# ── 캣톡 키 ──
check("key: P2P가 준비되면 셋째 칸에 KEY_CHAT을 쓴다", A.steam.rp.get((HOST, si.KEY)) == f"v1|{CLOCK.srv}|{si.KEY_CHAT}",
      A.steam.rp.get((HOST, si.KEY)))
check("key: 옛 읽는 쪽(classify)은 새 형식도 ON으로 읽는다", si.classify(f"v1|{CLOCK.srv}|{si.KEY_CHAT}", CLOCK.srv) == ("on", 0))
check("key: key_chat은 셋째 칸 이후의 KEY_CHAT만 본다(옛 형식·순번·다른 칸은 아님)",
      si.key_chat(f"v1|1|{si.KEY_CHAT}") and si.key_chat(f"v1|1|x|{si.KEY_CHAT}") and not si.key_chat("v1|1") and not si.key_chat("v1|1|9")
      and not si.key_chat(f"{si.KEY_CHAT}|1") and not si.key_chat(""))
check("net: 처음 틱에 P2P를 열고 ICE 설정(0 = 끔)을 남긴다", logged("invite_net", ready=True, ice=si.ICE_DISABLE) != [], logged("invite_net"))
N = Machine(76561198000000199)
N.steam.net_ok = False
N.join(LOBBY, MEMBERS)
N.tick()
check("key: P2P를 쓸 수 없으면 셋째 칸을 쓰지 않는다(받지 못하는 캣톡에 보내지 않게)", N.steam.rp.get((N.me, si.KEY)) == f"v1|{CLOCK.srv}",
      N.steam.rp.get((N.me, si.KEY)))
del FakeSteam.network[N.me]

# ── 멤버 캣톡 키 스캔 ──
check("scan: 친구 아닌 멤버는 처음에 리치 프레즌스를 요청한다", STRANGER in A.steam.requested_rp and NOCAT in A.steam.requested_rp,
      A.steam.requested_rp)
CLOCK.advance(p2p.FRIEND_SCAN)
for m in (A, B, Cm):
    m.tick()
peers = {uid: (row["status"], row["ready"]) for uid, row in A.chat.peers.items()}
check("scan: 친구(바로 보임)·친구 아님(요청 뒤 보임) 모두 ready, 옛 캣톡은 on이지만 ready 아님, 캣톡 없음은 off",
      peers == {GUEST: ("on", True), STRANGER: ("on", True), OLDCAT: ("on", False), NOCAT: ("off", False)}, peers)
check("scan: ready 변화 기록(가명·친구 여부·상태)", logged("invite_chat_peer", peer=si.alias(STRANGER), friend=False, ready=True) != [])
asked = len(A.steam.requested_rp)
CLOCK.advance(p2p.FRIEND_SCAN)
A.tick()
check("scan: 키가 신선하면(HEARTBEAT 안) 다시 요청하지 않는다", A.steam.requested_rp.count(STRANGER) == 1, A.steam.requested_rp)
check("scan: 키 없는 멤버는 HEARTBEAT마다만 다시 요청한다(스캔마다가 아니라)", A.steam.requested_rp.count(NOCAT) == 1, A.steam.requested_rp)
CLOCK.advance(si.HEARTBEAT)
for m in (A, B, Cm):
    m.tick()   # 각자 키를 고친다
CLOCK.advance(p2p.FRIEND_SCAN)
A.tick()
check("scan: 받아 둔 키가 HEARTBEAT보다 오래되면 다시 요청한다(친구 아닌 사람의 리치 프레즌스는 Steam이 보내 주지 않는다)",
      A.steam.requested_rp.count(STRANGER) == 2 and A.steam.requested_rp.count(NOCAT) == 2, A.steam.requested_rp[asked:])
check("scan: 친구 멤버는 같은 로비 스캔이 요청하지 않는다(친구 스캔이 처음 볼 때 한 번 — Steam이 보내 준다)",
      A.steam.requested_rp.count(GUEST) == 1 and A.steam.requested_rp.count(OLDCAT) == 1, A.steam.requested_rp)
rp_update = si.RpUpdate(STRANGER, si.APP_ID)   # 콜백이 읽는 동안 살아 있게 이름에 붙든다
A.agent.callback(A.steam, 336, C.addressof(rp_update), C.sizeof(rp_update))
A.agent.callback(A.steam, 336, C.addressof(rp_update), C.sizeof(rp_update))
check("cb: 친구 아닌 멤버의 리치 프레즌스 응답은 첫 번째만 기록", len(logged("invite_chat_rp_answer", peer=si.alias(STRANGER))) == 1,
      logged("invite_chat_rp_answer"))

# ── 세션 요청(1251) ──
B.request_session(STRANGER)
check("session: 앱 차단 목록이 아직 없으면 같은 로비 멤버라도 수락하지 않는다", STRANGER not in B.steam.accepted,
      logged("invite_session_request", peer=si.alias(STRANGER)))
for m in (A, B, Cm):
    m.give_blocks()
B.request_session(STRANGER)
check("session: 같은 로비의 친구 아닌 멤버(차단 아님)는 수락하고, 믿지 않는 초대 세션으로 두지 않는다",
      STRANGER in B.steam.accepted and STRANGER in B.chat.sessions and STRANGER not in B.agent.sessions,
      (B.steam.accepted, B.chat.sessions, B.agent.sessions))
check("session: 기록에 member=True·친구 아님", logged("invite_session_request", peer=si.alias(STRANGER), accepted=True, member=True, friend=False) != [])
B.request_session(OUTSIDER)
check("session: 로비 밖 친구 아닌 사람은 수락하지 않는다(초대는 친구만)", OUTSIDER not in B.steam.accepted)
write_localconfig(GUEST, persona=si.PERSONA_INVISIBLE)   # B가 Steam에서 숨음
B.request_session(HOST)
check("session: 숨은 동안에도 같은 로비 친구는 수락한다(로비에서 이미 보인다 — 숨김 가드 안 봄)",
      HOST in B.steam.accepted and logged("invite_session_request", peer=si.alias(HOST), member=True, guard="-") != [])
B.steam.relationships[OUTSIDER] = 3
B.request_session(OUTSIDER)
check("session: 숨은 동안 로비 밖 친구는 그대로 거절(숨김 가드)", OUTSIDER not in B.steam.accepted
      and logged("invite_session_request", peer=si.alias(OUTSIDER), guard="invisible", member=False) != [])
del B.steam.relationships[OUTSIDER]
write_localconfig(GUEST)
B.blocks = [str(STRANGER)]
B.give_blocks()
before = B.steam.accepted.count(STRANGER)
B.request_session(STRANGER)
check("session: 앱 차단한 멤버는 수락하지 않는다", B.steam.accepted.count(STRANGER) == before)
B.blocks = []
B.give_blocks()
B.steam.relationships[STRANGER] = p2p.STEAM_IGNORED
B.request_session(STRANGER)
check("session: Steam '모든 대화 차단'한 멤버는 수락하지 않는다", B.steam.accepted.count(STRANGER) == before)
del B.steam.relationships[STRANGER]
check("blocks: 형식이 틀린 명령은 failed, 틀린 항목은 뺀다",
      B.agent.command(B.live, {"op": "blocks", "account": "x", "ids": []}) == "failed"
      and B.agent.command(B.live, {"op": "blocks", "account": str(GUEST), "ids": ["1", 5, str(BLOCKED)]}) == "accepted"
      and B.chat.blocks == (str(GUEST), frozenset({str(BLOCKED)})), B.chat.blocks)
B.give_blocks([])

# ── 보내기: 로비 채팅이 나감 ──
A.blocks = [str(STRANGER)]   # 내가 차단한 사람에게도 내 글은 보낸다(사용자 결정)
A.give_blocks()
A.steam.sent.clear()
command, status = A.send(TEXTS[0])
payloads = chat_payloads(A)
check("send: 로비 채팅이 나가면 결과를 바로 돌려준다(accepted, via lobby)", status == "accepted" and A.live.send_detail.get("via") == "lobby",
      (status, A.live.send_detail))
check("send: P2P는 ready인 멤버에게만(옛 캣톡·캣톡 없음 제외), 내가 차단한 멤버에게도 보낸다",
      sorted(uid for uid, _ in payloads) == [GUEST, STRANGER], [uid for uid, _ in payloads])
p = payloads[0][1] if payloads else {}
check("send: 메시지 = t·v·i(16자리 16진)·lobby·text·l(로비 나감 1)", set(p) == {"t", "v", "i", "lobby", "text", "l"} and p["v"] == 1
      and re.fullmatch(r"[0-9a-f]{16}", p["i"]) and p["lobby"] == LOBBY and p["text"] == TEXTS[0] and p["l"] == 1, p)
check("send: 결과에 P2P 수(p2p_peers·p2p_sent)", A.live.send_detail.get("p2p_peers") == 2 and A.live.send_detail.get("p2p_sent") == 2,
      A.live.send_detail)
check("send: 보낸 P2P는 채팅 채널(8)로만 — 초대 채널(7) 아님", all(ch == p2p.CHAT_CHANNEL for _, ch, _ in A.steam.sent), A.steam.sent)
A.blocks = []
A.give_blocks()

# ── 받기·합치기 ──
got = B.pump()
check("recv: P2P 글을 싣는다(업스트림과 같은 이벤트 모양)", texts(got) == [("message", TEXTS[0])] and got[0]["sender"] == str(HOST)
      and got[0]["context"] == B.context() and set(got[0]) >= {"id", "received", "observed"}, got)
check("recv: 받은 글에 받음(chat_ack, 같은 번호)을 보낸다", [q["i"] for _, q in acks(B, HOST)] == [p.get("i")], acks(B))
B.steam.lobby_inbox = [lobby_event(B, HOST, TEXTS[0])]
check("merge: 뒤에 온 로비 사본(l=1)은 싣지 않는다", B.pump() == [])
check("merge: 합친 기록(first=p2p, 가명)", logged("invite_chat_merged", peer=si.alias(HOST), first="p2p") != [])
A.pump()   # 받음 처리
CLOCK.advance(1.1)
B.steam.lobby_inbox = [lobby_event(B, HOST, TEXTS[1])]
check("merge: 로비 사본이 먼저 오면 그것을 싣는다", texts(B.pump()) == [("message", TEXTS[1])])
A.send(TEXTS[1])
acked_before = len(acks(B, HOST))
check("merge: 뒤에 온 P2P(l=1)는 싣지 않지만 받음은 보낸다", B.pump() == [] and len(acks(B, HOST)) == acked_before + 1)
check("merge: 합친 기록(first=lobby)", logged("invite_chat_merged", peer=si.alias(HOST), first="lobby") != [])
CLOCK.advance(1.1)
A.send(TEXTS[2])
CLOCK.advance(1.1)
A.send(TEXTS[2])
B.steam.lobby_inbox = [lobby_event(B, HOST, TEXTS[2]), lobby_event(B, HOST, TEXTS[2])]
check("merge: 같은 글을 두 번 보내면 두 길 합쳐 두 개(하나씩 짝짓기)", texts(B.pump()) == [("message", TEXTS[2])] * 2)
CLOCK.advance(1.1)
A.send(TEXTS[4], status="failed", reason="steam_false")
B.steam.lobby_inbox = [lobby_event(B, HOST, TEXTS[4])]   # 게임 입력창으로 같은 글을 따로 친 경우
check("merge: l=0(로비 못 나감) P2P는 짝짓지 않는다 — 같은 글의 로비 메시지도 따로 싣는다",
      sorted(texts(B.pump())) == [("message", TEXTS[4])] * 2)
CLOCK.advance(1.1)
B.steam.lobby_inbox = [lobby_event(B, HOST, TEXTS[3])]
B.pump()
CLOCK.advance(p2p.MERGE_WINDOW + 1)
A.send(TEXTS[3])
check("merge: MERGE_WINDOW(30초)가 지난 사본과는 짝짓지 않는다", texts(B.pump()) == [("message", TEXTS[3])])
CLOCK.advance(1.1)
B.steam.lobby_inbox = [lobby_event(B, GUEST, TEXTS[8])]   # 내 글의 로비 echo
mine = B.pump()
check("merge: 내 글(echo)은 건드리지 않고 기록하지도 않는다", texts(mine) == [("message", TEXTS[8])]
      and all(r[0][0] != str(GUEST) for r in B.chat.lobby_copies))
emote = dict(lobby_event(B, HOST, ""), type="reaction", kind="emote", item=7)
emote.pop("text")
B.steam.lobby_inbox = [emote]
check("merge: 이모트는 그대로 지나간다", B.pump() == [emote])
A.send(TEXTS[5])
meow = B.pump()
check("recv: 야옹 글은 로비 채팅과 같은 야옹 반응으로", [(e["type"], e.get("kind"), e.get("text")) for e in meow] == [("reaction", "meow", "야옹 야옹")],
      meow)
B.steam.lobby_inbox = [lobby_event(B, HOST, TEXTS[5], kind="meow")]
check("merge: 야옹도 두 길 사본을 합친다", B.pump() == [])
A.pump()
A.results()

# ── 보내기: 로비 채팅이 못 나감 → 받음 대기 ──
CLOCK.advance(p2p.ACK_WAIT + 0.1)
A.pump()   # 앞의 받음 대기 정리
A.events.take("result")
command, status = A.send(TEXTS[9], status="failed", reason="steam_false", cid="wait-1")
check("defer: 로비 채팅이 못 나가고 P2P를 보냈으면 결과를 미룬다(None)", status is None, status)
check("defer: 그 P2P는 l=0", chat_payloads(A)[-1][1].get("l") == 0)
CLOCK.advance(0.2)
B.pump()
Cm.pump()
CLOCK.advance(0.05)
A.pump()
results = A.results()
check("defer: 받음이 하나라도 오면 accepted(via p2p, 받음 수·첫 받음 ms, 원래 사유 steam_false 유지) — 한 번만",
      len(results) == 1 and results[0]["id"] == "wait-1" and results[0]["status"] == "accepted"
      and results[0]["detail"].get("via") == "p2p" and results[0]["detail"].get("p2p_acks") == 1
      and 240 <= results[0]["detail"].get("ack_ms", -1) <= 260 and results[0]["detail"].get("reason") == "steam_false", results)
CLOCK.advance(0.1)
A.pump()
check("defer: 두 번째 받음으로 결과를 다시 내지 않는다", A.results() == [])
CLOCK.advance(p2p.ACK_WAIT)
A.tick()
check("defer: ACK_WAIT 뒤 요약 한 줄(로비 못 나감·보낸 수·받음 수)", logged("invite_chat_out_done", lobby_ok=False, peers=2, sent=2, acks=2) != [],
      logged("invite_chat_out_done")[-1:])
settle()
check("settle: 키를 다시 읽으면 두 멤버 모두 ready", sorted(u for u, r in A.chat.peers.items() if r["ready"]) == [GUEST, STRANGER],
      A.chat.peers)
A.steam.unreachable = {GUEST, STRANGER}
command, status = A.send("못 가는 글", status="failed", reason="steam_false", cid="wait-2")
CLOCK.advance(p2p.ACK_WAIT - 0.1)
A.tick()
check("defer: ACK_WAIT 전에는 결과를 내지 않는다", status is None and A.results() == [])
CLOCK.advance(0.2)
A.tick()
results = A.results()
check("defer: 받음 없이 ACK_WAIT가 지나면 원래 결과(failed, via none, 받음 0)", len(results) == 1 and results[0]["status"] == "failed"
      and results[0]["detail"].get("via") == "none" and results[0]["detail"].get("p2p_acks") == 0, results)
A.steam.unreachable = set()
CLOCK.advance(1.1)
command, status = A.send("예외 글", status="unknown", reason="exception", cid="wait-3")
CLOCK.advance(p2p.ACK_WAIT + 0.1)
B.pump()
Cm.pump()
A.tick()
A.pump()
results = A.results()
check("defer: 로비 보내기가 예외(unknown)였고 받음이 늦으면(ACK_WAIT 뒤) unknown 그대로, 늦은 받음은 버린다",
      [r["status"] for r in results] == ["unknown"] and status is None, results)
CLOCK.advance(1.1)
A.steam.sent.clear()
_, status = A.send("간격 글", status="failed", reason="interval")
check("send: 보내기 전 검사(1초 간격 등)에서 멈춘 글은 P2P로도 보내지 않는다", status == "failed" and chat_payloads(A) == [], A.steam.sent)
saved_peers = A.chat.peers
A.chat.peers = {uid: dict(row, ready=False) for uid, row in saved_peers.items()}
_, status = A.send("받을 사람 없음", status="failed", reason="steam_false")
check("send: P2P 받는 사람이 없으면 바로 failed(via none, p2p_peers 0)", status == "failed" and A.live.send_detail.get("via") == "none"
      and A.live.send_detail.get("p2p_peers") == 0, A.live.send_detail)
A.chat.peers = saved_peers
CLOCK.advance(1.1)
A.steam.sent.clear()
_, status = A.send("가" * 51, status="unknown", reason="exception")
check("send: 50 UTF-16 단위가 넘는 글은 P2P로 보내지 않는다", status == "unknown" and chat_payloads(A) == [])
B.pump()
Cm.pump()

# ── 받기: 거르기 ──
def deliver(target, sender, payload):
    target.steam.inbox[p2p.CHAT_CHANNEL].append((sender, json.dumps(payload).encode()))


CIDS = iter(range(0x100, 0x10000))


def chat(text, lobby=LOBBY, l=1, cid=None, **extra):
    return dict({"t": "chat", "v": 1, "i": cid or "%016x" % next(CIDS), "lobby": lobby, "text": text, "l": l}, **extra)


B.steam.sent.clear()
deliver(B, OUTSIDER, chat("밖에서 온 글"))
deliver(B, STRANGER, chat("다른 로비", lobby=LOBBY_2))
check("filter: 멤버가 아니거나 다른 로비를 적은 글은 싣지 않고 받음도 없다", B.pump() == [] and acks(B) == [])
B.blocks = [str(STRANGER)]
B.give_blocks()
deliver(B, STRANGER, chat(TEXTS[6]))
check("filter: 앱 차단한 멤버의 글은 싣지 않고 받음도 보내지 않는다", B.pump() == [] and acks(B) == [])
B.blocks = []
B.give_blocks()
B.steam.relationships[STRANGER] = p2p.STEAM_IGNORED
deliver(B, STRANGER, chat(TEXTS[6]))
check("filter: Steam '모든 대화 차단'한 멤버도 마찬가지", B.pump() == [] and acks(B) == [])
del B.steam.relationships[STRANGER]
saved_blocks, B.chat.blocks = B.chat.blocks, None
deliver(B, STRANGER, chat("목록 모름"))
check("filter: 앱 차단 목록을 아직 모르면 아무의 글도 받지 않는다", B.pump() == [] and acks(B) == [])
B.chat.blocks = saved_blocks
deliver(B, STRANGER, chat("가" * 50))
deliver(B, STRANGER, chat("😀" * 25))
deliver(B, STRANGER, chat("가" * 51))
deliver(B, STRANGER, chat("😀" * 26))
deliver(B, STRANGER, chat("제어\x07문자"))
got = B.pump()
check("filter: 50 UTF-16 단위까지만(이모지는 2단위), 제어 문자 거절 — 받은 둘에만 받음", [len(e["text"]) for e in got] == [50, 25]
      and len(acks(B, STRANGER)) == 2, [len(e["text"]) for e in got])
deliver(B, STRANGER, chat("v 틀림", v=2))
deliver(B, STRANGER, chat("l 참거짓", l=True))
deliver(B, STRANGER, chat("번호 틀림", cid="XYZ"))
deliver(B, STRANGER, {"t": "hello"})
B.steam.inbox[p2p.CHAT_CHANNEL].append((STRANGER, b"\xff not json"))
check("filter: 형식이 틀린 메시지(v·l·번호)·모르는 종류·JSON 아님은 버린다", B.pump() == [] and len(acks(B, STRANGER)) == 2)
deliver(B, STRANGER, chat("첫 묶음"))
check("filter: 연결이 바뀐 첫 묶음(accept=False)은 버리고 받음도 없다", B.pump(accept=False) == [] and len(acks(B, STRANGER)) == 2)
deliver(B, STRANGER, chat("새 멤버", cid="00000000000000aa"))
check("filter: 지금·직전 스냅숏 모두의 멤버가 아니면(pump members) 버린다", B.pump(members=[HOST, GUEST]) == [])
same = chat("같은 번호", cid="00000000000000bb")
deliver(B, STRANGER, same)
deliver(B, STRANGER, same)
got = B.pump()
check("filter: 같은 번호를 다시 받으면 받음은 다시 보내고 싣지는 않는다", texts(got) == [("message", "같은 번호")]
      and [q["i"] for _, q in acks(B, STRANGER)][-2:] == ["00000000000000bb"] * 2, got)
CLOCK.advance(p2p.RATE_WINDOW)
B.pump()
start = len(acks(B, STRANGER))
for i in range(p2p.RATE_LIMIT + 1):
    deliver(B, STRANGER, chat(f"도배 {i}", cid="%016x" % (0xd00 + i)))
got = B.pump()
check("rate: 10초 안 20건까지만 싣고 넘는 것은 버린다(받음도 없음)", len(got) == p2p.RATE_LIMIT
      and len(acks(B, STRANGER)) - start == p2p.RATE_LIMIT, len(got))
CLOCK.advance(p2p.RATE_WINDOW)
deliver(B, STRANGER, chat("창이 지난 뒤", cid="%016x" % 0xe00))
check("rate: RATE_WINDOW가 지나면 다시 받는다", texts(B.pump()) == [("message", "창이 지난 뒤")])
B.tick()
dropped = {(f["reason"], f["count"]) for f in logged("invite_chat_dropped", peer=si.alias(STRANGER))}
# blocked 3 = 앱 차단·Steam 차단·목록 모름, invalid 6 = 51자·이모지 26·제어 문자·v·l·번호, unknown 2 = 모르는 종류·JSON 아님
check("log: 버린 메시지는 사람·사유별 수로 모아 남긴다", {("rate", 1), ("blocked", 3), ("invalid", 6), ("unknown", 2), ("not_ready", 1),
                                                     ("not_member", 2), ("duplicate", 1)} <= dropped, sorted(dropped))

# ── 세션 정리 ──
B.chat.opened(STRANGER)
B.join(LOBBY, [HOST, GUEST, OLDCAT, NOCAT])   # STRANGER가 나감
B.tick()
check("session: 멤버가 나가면 그 같은 로비 세션을 닫는다", STRANGER in B.steam.closed and STRANGER not in B.chat.sessions
      and logged("invite_session_closed", peer=si.alias(STRANGER), reason="chat_left") != [])
B.join(LOBBY, MEMBERS)
B.tick()
B.chat.sessions.discard(HOST)         # 같은 로비 세션이 아니라
B.agent.sessions[HOST] = CLOCK.mono   # 친구 멤버의 믿지 않는 초대 세션(초대 없이 수락)만 있는 경우
CLOCK.advance(si.SESSION_GRACE + 1)
B.tick()
check("session: 같은 로비 멤버의 세션은 SESSION_GRACE가 지나도 닫지 않는다(keep)", HOST not in B.steam.closed)
B.join(LOBBY, [GUEST, STRANGER, OLDCAT, NOCAT])
B.tick()
B.tick()
check("session: 그 멤버가 나가면 초대 쪽 정리(no_invite)로 닫힌다", HOST in B.steam.closed
      and logged("invite_session_closed", peer=si.alias(HOST), reason="no_invite") != [])
B.join(LOBBY, MEMBERS)
B.tick()
B.chat.opened(STRANGER)
B.chat.opened(HOST)
B.agent.incoming["0a1b2c3d"] = {"from": HOST, "lobby": LOBBY_2, "host": str(HOST), "members": 2, "exp": CLOCK.srv + 30, "at": CLOCK.mono,
                                "name": "호스트", "shown": False, "ghost": False, "seen_in": False, "gone": None}
closed = len(B.steam.closed)
B.join(LOBBY_2, [GUEST, HOST])
B.tick()
check("session: 내가 로비를 옮기면 같은 로비 세션을 닫는다 — 초대가 쓰는 세션은 초대 쪽에 맡긴다",
      B.steam.closed[closed:] == [STRANGER] and B.chat.sessions == set()
      and logged("invite_session_closed", peer=si.alias(STRANGER), reason="chat_lobby_changed") != [], B.steam.closed[closed:])
check("session: 로비를 옮기면 합치기 기록·번호 기억도 비운다", not B.chat.lobby_copies and not B.chat.p2p_copies and not B.chat.seen)
B.agent.incoming.clear()
B.join(LOBBY, MEMBERS)
B.tick()

# ── 연결 상태 기록 ──
A.chat.opened(GUEST)
A.steam.conn[GUEST] = (1, 0)
CLOCK.advance(p2p.FRIEND_SCAN)
A.tick()
A.steam.conn[GUEST] = (3, si.CONN_RELAYED)
CLOCK.advance(p2p.FRIEND_SCAN)
A.tick()
check("conn: 세션 상태·중계 여부가 바뀔 때만 남긴다(connecting → connected·relayed)",
      [(f["state"], f["relayed"]) for f in logged("invite_chat_conn", peer=si.alias(GUEST))][-2:] == [("connecting", False), ("connected", True)],
      logged("invite_chat_conn", peer=si.alias(GUEST)))

# ── 글루: run_worker에 결과를 미룬다는 뜻(None), 다른 명령은 그대로 ──
A.live.next = ("accepted", "sent")
A.steam.sent.clear()
check("glue: 초대·경고 명령은 P2P 채팅을 거치지 않는다", A.live.send({"invite": {"op": "x"}, "text": "-"}) == "accepted"
      and A.live.send({"cattalk": {"op": "warn"}, "text": "-"}) == "accepted" and A.steam.sent == [], A.steam.sent)


# ── invite_net: ICE를 끈 뒤에만 중계망을 연다 ──
class FakeDll:
    def __init__(self, names):
        for name in names:
            setattr(self, "SteamAPI_" + name, True)


def net_steam(set_ok=True, missing=()):
    calls = []

    class Base:
        def __init__(self):
            self.dll = FakeDll([n for n in si.NET_EXPORTS + ("ISteamNetworkingUtils_GetConfigValue",) if n not in missing])
            self.initialized = True

        def bind(self, name, result, *arguments):
            def fn(*args):
                calls.append((name,) + tuple(a for a in args if isinstance(a, int)))
                if name == "SteamNetworkingMessages_SteamAPI_v002":
                    return 111
                if name == "SteamNetworkingUtils_SteamAPI_v004":
                    return 222
                if name == "ISteamNetworkingUtils_SetGlobalConfigValueInt32":
                    return set_ok
                if name == "ISteamNetworkingUtils_GetConfigValue":
                    args[4]._obj.value, args[5]._obj.value = si.CONFIG_INT32, si.ICE_DISABLE
                    return 1
                return None
            return fn

    worker_module.Steam = Base
    si.install(Events(), Stop())
    return worker_module.Steam(), calls


steam, calls = net_steam()
names = [c[0] for c in calls]
check("net: ICE를 끈 뒤(SetGlobalConfigValueInt32(104, 0)) 중계망을 연다", steam.invite_net() is True
      and ("ISteamNetworkingUtils_SetGlobalConfigValueInt32", 222, si.ICE_ENABLE, si.ICE_DISABLE) in calls
      and [c[0] for c in calls].index("ISteamNetworkingUtils_SetGlobalConfigValueInt32")
      < [c[0] for c in calls].index("ISteamNetworkingUtils_InitRelayNetworkAccess"), calls)
check("net: invite_ice는 전역 ICE 설정값을 읽는다", steam.invite_ice() == si.ICE_DISABLE)
steam, calls = net_steam(set_ok=False)
check("net: ICE를 끄지 못하면 P2P를 쓰지 않는다(중계망도 열지 않음)", steam.invite_net() is False
      and "ISteamNetworkingUtils_InitRelayNetworkAccess" not in [c[0] for c in calls], calls)
steam, calls = net_steam(missing=("ISteamNetworkingUtils_SetGlobalConfigValueInt32",))
check("net: ICE 설정 함수가 없으면 P2P를 쓰지 않는다", steam.invite_net() is False and calls == [], calls)
steam, calls = net_steam(missing=("ISteamNetworkingUtils_GetConfigValue",))
check("net: 설정값을 읽을 함수가 없으면 invite_ice는 None", steam.invite_net() is True and steam.invite_ice() is None)

# ── 기록 전체에 생 계정·로비 ID·본문이 없다 ──
RAW_IDS = [HOST, GUEST, STRANGER, OLDCAT, NOCAT, OUTSIDER, BLOCKED, IGNORED, int(LOBBY), int(LOBBY_2)]


def raw_forms(value):
    low = value & 0xFFFFFFFF
    return {str(value), str(low), "%x" % low, "%08x" % low, f"[u:1:{low}]"}


RAW = set().union(*(raw_forms(x) for x in RAW_IDS))
BODIES = set(TEXTS) | {"못 가는 글", "예외 글", "간격 글", "받을 사람 없음", "밖에서 온 글", "다른 로비", "같은 번호", "창이 지난 뒤"}
leaks = [(stage, key, value) for stage, fields in LOGS for key, value in fields.items()
         if any(raw in str(value).lower() for raw in RAW) or any(body in str(value) for body in BODIES)]
check(f"diag: invite_* {len(LOGS)}줄 어디에도 생 계정·로비 ID·대화 본문이 없다", not leaks, leaks[:3])
check("diag: 같은 로비 P2P 채팅 기록이 실제로 남았다(chat_out·chat_in·chat_merged·chat_out_done·chat_dropped·chat_peer·chat_conn)",
      all(logged(f"invite_chat_{k}") for k in ("out", "in", "merged", "out_done", "dropped", "peer", "conn")))

print(f"\n{'ALL PASS' if not failed else f'{failed} FAIL'}")
sys.exit(1 if failed else 0)
