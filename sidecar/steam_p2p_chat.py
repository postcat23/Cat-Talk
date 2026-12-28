"""worker 글루(사용자 결정 2026-12-28): 같은 로비의 캣톡 사용자끼리 채팅을 P2P로도 주고받는다.

왜: Steam이 계정당 로비 채팅 송신을 약 10초에 1건(버스트 6~7)으로 제한하고, 게임이 보내는 탭 신호(로비 채팅 채널 2)가 그 몫을
먼저 쓴다(2026-12-28 실측). 그래서 캣톡 글이 '전송 실패'가 되고 서로 보이지 않았다. 같은 로비의 캣톡 사용자에게는
SteamNetworkingMessages로도 보내, 로비 채팅이 막혀도 캣톡끼리는 받게 한다(2인 실측 12-28: P2P 56/56 순서대로, 추가 지연 0.15초 이하).

steam_invite 글루의 P2P(세션 수락 규칙·Steam 중계만 설정) 위에 얹는다 — InviteAgent.chat 고리. 업스트림 worker.run_worker는
send 결과가 None이면 결과 이벤트를 내지 않는 것만 고쳤다(결과는 이 객체가 나중에 낸다).

결정(사용자, 2026-12-28):
- 둘 다 보낸다. 로비 채팅은 지금처럼(게임 말풍선·캣톡이 없는 사람), P2P는 같은 로비에서 캣톡 키가 ON이고 셋째 칸에 KEY_CHAT이 있는
  사람에게. 받는 쪽은 두 길로 온 같은 글을 하나로 합친다(merge).
- '전송됨' = 로비 채팅이 나갔거나, 받은 캣톡 하나라도 ACK_WAIT(3초) 안에 받음(chat_ack)을 보냄. 아니면 지금처럼 '전송 실패'.
- 친구가 아니어도 같은 로비면 받는다(세션 규칙은 steam_invite.callback 1251 — 멤버이고 차단하지 않았으면 숨김 가드 없이 수락).
  초대는 여전히 친구끼리만.
- IP 공유 없음: Steam 중계만(steam_invite.invite_net이 프로세스 전역 ICE를 끈다).
- 차단한 사람(앱 차단 ∪ Steam '모든 대화 차단'): 그 사람의 P2P는 받지 않는다 — 세션을 수락하지 않고, 받음을 보내지 않고, 화면에
  싣지 않는다. 내 글은 그 사람에게도 보낸다. 앱 차단 목록은 사이드카가 'blocks' 명령으로 보내고, 오기 전에는 아무의 글도 받지 않는다.
- 캣톡 사용 판단: 캣톡 키(10초마다 고침, 30초 넘으면 OFF). 친구가 아닌 사람의 리치 프레즌스는 Steam이 저절로 보내 주지 않아
  (Steamworks 문서 FriendRichPresenceUpdate_t) 신선하지 않으면 HEARTBEAT마다 RequestFriendRichPresence로 다시 받는다(같은 문서:
  같은 로비 등 친구가 아닌 사람의 리치 프레즌스를 받는 용도). 실제로 읽히는지는 친구 아닌 계정과의 실측으로 확인한다 — 읽히지
  않으면 로비 멤버 데이터 표식으로 바꾼다(사용자 결정).
- 글 길이는 로비 채팅과 같은 50 UTF-16 단위(protocol.MAX_SEND_UNITS). 스팸 방지: 한 사람의 P2P 글이 RATE_WINDOW(10초) 안에
  RATE_LIMIT(20)건이 넘으면 넘는 것은 버린다(보내는 쪽은 worker의 1초 간격 검사로 1초 1건).

P2P 메시지(채널 CHAT_CHANNEL, Reliable | AutoRestartBrokenSession, JSON 512바이트 이하 — 옛 캣톡은 이 채널을 읽지 않는다):
- chat: {"t":"chat","v":1,"i":<16자리 16진>,"lobby":<로비 SteamID64>,"text":<글>,"l":0|1} — l = 보낸 쪽 로비 채팅이 나갔는가.
  받는 쪽은 l=1일 때만 로비로 온 같은 글(보낸 사람·종류·글이 같고 MERGE_WINDOW 안)과 하나씩 짝지어 먼저 온 하나만 싣는다.
  l=0이면 로비 사본이 오지 않으니 짝짓지 않는다(같은 글을 게임 입력창으로 따로 친 것까지 지우지 않게).
- chat_ack: {"t":"chat_ack","i":...} — 받은 쪽이 받기로 한 글마다(로비 사본과 합쳐 버린 것·같은 번호를 다시 받은 것 포함).

진단(worker.log '[diag] worker invite_chat_*'): 상대는 diag.alias 가명, 글 번호는 내가 만든 것과 형식을 통과한 것만 남긴다.
본문·로비 ID는 남기지 않는다.
"""
import re
import time
from collections import deque
from uuid import uuid4

from bongo_chat import worker as worker_module
from bongo_chat.protocol import InvalidMessage, is_meow_message, validate_text

from diag import alias
from steam_invite import (CONN_RELAYED, CONN_STATES, FRIEND_SCAN, HEARTBEAT, KEY, RELATIONSHIP_FRIEND, RESULT_OK, classify,
                          key_chat, parse_message)

CHAT_CHANNEL = 8           # 초대(채널 7)와 가른다. 옛 캣톡(≤1.2.0)은 이 채널을 읽지 않는다
ACK_WAIT = 3.0             # 사용자 결정(2026-12-28 ④): 로비 채팅이 못 나갔을 때 받음(chat_ack)을 기다리는 시간(초)
RATE_LIMIT = 20            # 사용자 결정(③): 한 사람의 P2P 글을 RATE_WINDOW 안에 이만큼까지만 받는다
RATE_WINDOW = 10.0
MERGE_WINDOW = 30.0        # 두 길로 온 같은 글을 짝짓는 시간(초). 내 글의 로비 echo 짝 맞추기(bongo_chat.service.ECHO_WINDOW)와 같다
MERGE_KEEP = 256           # 짝을 기다리는 사본 기록 상한(30초 안의 로비 채팅은 Steam 송신 한도 때문에 이보다 훨씬 적다)
DROP_LOG = 10.0            # 버린 P2P 메시지는 사람·사유별 수로 모아 이 간격마다 남긴다(상대가 기록을 넘치게 하지 못하게)
STEAM_IGNORED = 5          # k_EFriendRelationshipIgnored — Steam '모든 대화 차단'(steam_relationship과 같은 판정)
SEND_REASONS = ("sent", "steam_false", "exception")   # 보내기 전 검사를 통과해 로비 채팅을 시도한 결과(worker send_detail)
CHAT_ID = re.compile(r"[0-9a-f]{16}")
STEAM_ID64 = re.compile(r"[1-9][0-9]{16,19}")


def copy_key(event):
    """두 길로 온 같은 글을 짝짓는 열쇠: (보낸 사람, 종류, 글). 채팅과 야옹만 — 이모트는 P2P로 보내지 않는다."""
    if event.get("type") == "message":
        return event.get("sender"), "message", event.get("text")
    if event.get("type") == "reaction" and event.get("kind") == "meow":
        return event.get("sender"), "meow", event.get("text")
    return None


class LobbyChat:
    """InviteAgent(프로세스당 하나)에 붙는다. Steam을 부르는 일은 그 틱·pump의 Steam 인스턴스로 한다."""

    def __init__(self, agent):
        self.agent = agent
        self.blocks = None     # (계정, frozenset(앱 차단 SteamID64 문자열)) — 사이드카 'blocks' 명령. None = 아직 모름
        self.results = []      # 아직 사이드카에 못 낸 지연 결과(result 이벤트). 큐가 차면 다음 틱·pump에 다시
        self.sent = {}         # 글 번호 → 내가 보낸 P2P 글(받음을 ACK_WAIT 동안 센다)
        self.reset()

    def log(self, stage, **fields):
        self.agent.log(stage, **fields)

    # ── 상태 ──
    def reset(self):
        """계정이 바뀜(InviteAgent.reset)·처음. 응답을 기다리던 내 글은 원래 결과로 끝낸다. 앱 차단 목록은 계정을 같이 들고 있어
        두어도 된다(맞는 계정의 목록만 쓴다 — blocked)."""
        for cid in list(self.sent):
            self.finish(cid, time.monotonic(), timeout=True)
        self.lobby, self.members = "", frozenset()
        self.peers = {}        # 멤버 uid → {"status", "ready", "friend"}: 캣톡 키(FRIEND_SCAN마다)
        self.scan_at = float("-inf")
        self.asked = {}        # 친구 아닌 멤버 uid → 마지막 RequestFriendRichPresence 시각
        self.answered = set()  # 요청 뒤 리치 프레즌스 응답(콜백 336)을 한 번이라도 본 멤버(첫 응답만 기록)
        self.sessions = set()  # 같은 로비 P2P 세션이 열린 멤버(내가 보냈거나 요청을 수락함)
        self.conn = {}         # uid → 마지막으로 남긴 (연결 상태, 중계 여부)
        self.clear_lobby_state()
        self.drops, self.drops_at = {}, time.monotonic()

    def clear_lobby_state(self):
        self.seen = {}         # (보낸 사람, 글 번호) → 받은 시각(같은 번호를 다시 받으면 싣지 않는다)
        self.rate = {}         # 보낸 사람 → 받은 P2P 글 시각들(RATE_WINDOW)
        self.p2p_copies = deque(maxlen=MERGE_KEEP)     # [열쇠, 시각, 짝지음]: P2P로 먼저 실은 l=1 글 — 로비 사본을 기다린다
        self.lobby_copies = deque(maxlen=MERGE_KEEP)   # 로비로 먼저 실은 글 — l=1 P2P 사본이 올 수 있다

    def attach(self):
        """새 Steam 인스턴스(InviteAgent.attach): 옛 세션은 Steam과 함께 없어졌다. 받음을 기다리던 글은 ACK_WAIT로 끝난다."""
        self.sessions, self.conn = set(), {}

    def set_blocks(self, account, ids):
        """사이드카 'blocks' 명령: 그 계정의 앱 차단 목록(SteamID64 문자열). 형식이 틀린 항목은 뺀다."""
        if not (isinstance(account, str) and STEAM_ID64.fullmatch(account) and isinstance(ids, list)):
            self.log("chat_blocks", ok=False)
            return "failed"
        value = (account, frozenset(i for i in ids if isinstance(i, str) and STEAM_ID64.fullmatch(i)))
        if value != self.blocks:
            self.blocks = value
            self.log("chat_blocks", ok=True, count=len(value[1]), current=account == self.agent.account)
        return "accepted"

    def blocked(self, steam, uid):
        """받지 않을 사람: 앱 차단 ∪ Steam '모든 대화 차단'(관계값 5). 지금 계정의 앱 차단 목록을 아직 모르면 모두 받지 않는다."""
        blocks = self.blocks
        if blocks is None or blocks[0] != self.agent.account or str(uid) in blocks[1]:
            return True
        try:
            return steam.invite_relationship(uid) == STEAM_IGNORED
        except Exception:
            return False   # 읽지 못하면 Steam 차단이 아닌 것으로 본다(steam_relationship과 같다 — 앱 차단은 그대로 적용)

    # ── 세션(steam_invite 고리) ──
    def accepts(self, steam, uid):
        """세션 요청(1251)을 같은 로비 채팅으로 받을까: 지금 확인된 내 로비의 멤버이고 차단하지 않은 사람."""
        return bool(self.lobby) and uid in self.members and not self.blocked(steam, uid)

    def opened(self, uid):
        self.sessions.add(uid)

    def keep(self, uid):
        """같은 로비 멤버와의 세션은 멤버인 동안 닫지 않는다(로비에서 이미 서로 보인다). 나가면 tick이 닫는다."""
        return uid in self.members

    def close_sessions(self, steam, uids, reason):
        for uid in list(uids):
            self.sessions.discard(uid)
            self.conn.pop(uid, None)
            if not self.agent.keep_invite(uid):   # 그 사람과의 초대가 아직 이 세션을 쓰면 초대 쪽이 닫는다
                self.agent.close_session(steam, uid, reason)

    def rp_updated(self, uid):
        """친구 아닌 사람의 리치 프레즌스 응답(콜백 336). 같은 로비 멤버에 대한 첫 응답만 남긴다(요청이 통하는지 실측용)."""
        if uid in self.asked and uid in self.members and uid not in self.answered:
            self.answered.add(uid)
            self.log("chat_rp_answer", peer=alias(uid), after_ms=int((time.monotonic() - self.asked[uid]) * 1000))

    # ── 틱(스냅숏마다) ──
    def tick(self, steam, state, srv, now):
        self.flush()
        self.expire(now)
        account = state.get("account") or ""
        lobby = state.get("lobby") if state.get("lobby_verified") else ""
        members = frozenset(int(m) for m in state.get("members") or () if STEAM_ID64.fullmatch(str(m)))
        members -= {int(account)} if STEAM_ID64.fullmatch(account) else set()
        if lobby != self.lobby:
            self.close_sessions(steam, self.sessions, "chat_lobby_changed")
            self.lobby, self.peers, self.asked, self.answered = lobby, {}, {}, set()
            self.clear_lobby_state()
        self.members = members if lobby else frozenset()
        self.close_sessions(steam, self.sessions - self.members, "chat_left")
        self.log_drops(now)
        if self.agent.net and lobby and now - self.scan_at >= FRIEND_SCAN:
            self.scan_at = now
            self.scan(steam, srv, now)
            self.watch(steam)

    def scan(self, steam, srv, now):
        """멤버마다 캣톡 키를 읽어 P2P 채팅을 받는지(ready) 본다. 친구 아닌 멤버는 키가 신선하지 않으면 HEARTBEAT마다 다시 요청한다."""
        for uid in self.members:
            value = steam.invite_rp(uid, KEY)
            status, age = classify(value, srv)
            ready = status == "on" and key_chat(value)
            friend = steam.invite_relationship(uid) == RELATIONSHIP_FRIEND
            before = self.peers.get(uid)
            if before is None or (before["status"], before["ready"]) != (status, ready):
                self.log("chat_peer", peer=alias(uid), friend=friend, status=status, ready=ready, age_s=age)
            self.peers[uid] = {"status": status, "ready": ready, "friend": friend}
            fresh = status == "on" and age is not None and age <= HEARTBEAT
            if not friend and not fresh and now - self.asked.get(uid, float("-inf")) >= HEARTBEAT:
                self.asked[uid] = now
                steam.invite_request_rp(uid)
        for uid in set(self.peers) - self.members:
            del self.peers[uid]
        for uid in set(self.asked) - self.members:
            del self.asked[uid]

    def watch(self, steam):
        """열린 세션의 연결 상태·중계 여부가 바뀌면 남긴다(ICE를 껐으니 연결되면 늘 relayed여야 한다 — 주소·중계 위치는 남기지 않는다)."""
        for uid in self.sessions:
            state, info = steam.invite_connection(uid)
            key = (state, bool(info.flags & CONN_RELAYED))
            if self.conn.get(uid) != key:
                self.conn[uid] = key
                self.log("chat_conn", peer=alias(uid), state=CONN_STATES.get(state, state), relayed=key[1],
                         end_reason=info.end_reason)

    def log_drops(self, now):
        if now - self.drops_at < DROP_LOG:
            return
        for (uid, reason), count in sorted(self.drops.items(), key=lambda item: (item[0][1], item[0][0])):
            self.log("chat_dropped", peer=alias(uid), reason=reason, count=count)
        self.drops, self.drops_at = {}, now

    def drop(self, uid, reason):
        self.drops[(uid, reason)] = self.drops.get((uid, reason), 0) + 1
        return None

    # ── 보내기 ──
    def after_send(self, live, command, status):
        """로비 채팅을 보낸 뒤(status = LiveConnection.send의 결과). 같은 로비에서 P2P 채팅을 받는 캣톡 사용자에게도 보낸다
        (차단한 사람 포함 — 사용자 결정). 로비 채팅이 나갔으면 그 결과를 그대로 돌려준다. 못 나갔는데 P2P를 하나라도 보냈으면
        None — 결과는 받음이 오거나 ACK_WAIT가 지나면 이 객체가 낸다. 보내기 전 검사(1초 간격·연결 확인 등)에서 멈춘 글은 P2P로도
        보내지 않는다."""
        detail, lobby_ok = live.send_detail, status == "accepted"
        detail["via"] = "lobby" if lobby_ok else "none"
        lobby, text = live.state.get("lobby"), command.get("text")
        if detail.get("reason") not in SEND_REASONS or not self.agent.net or not self.lobby or lobby != self.lobby:
            return status
        try:
            validate_text(text, sending=True)
        except InvalidMessage:
            return status
        peers = sorted(uid for uid, peer in self.peers.items() if peer["ready"] and uid in self.members)
        detail["p2p_peers"] = len(peers)
        if not peers:
            return status
        cid = uuid4().hex[:16]
        payload = {"t": "chat", "v": 1, "i": cid, "lobby": lobby, "text": text, "l": int(lobby_ok)}
        ok = 0
        for uid in peers:
            rc = self.reply(live.steam, uid, payload)
            if rc == RESULT_OK:
                ok += 1
                self.sessions.add(uid)
        detail["p2p_sent"] = ok
        waiting = not lobby_ok and ok > 0
        self.log("chat_out", cid=cid, lobby_ok=lobby_ok, peers=len(peers), sent=ok)
        self.sent[cid] = {"id": command.get("id"), "t0": time.monotonic(), "peers": set(peers), "acked": set(),
                          "first_ms": None, "waiting": waiting, "status": status, "detail": dict(detail),
                          "lobby_ok": lobby_ok, "ok": ok}
        return None if waiting else status

    def reply(self, steam, uid, payload):
        try:
            return steam.invite_send(uid, payload, CHAT_CHANNEL)
        except Exception as exc:
            self.agent.fail("chat_send", exc)
            return None

    def on_ack(self, sender, cid, now):
        entry = self.sent.get(cid) if isinstance(cid, str) and CHAT_ID.fullmatch(cid) else None
        if entry is None or sender not in entry["peers"]:
            return self.drop(sender, "ack_unmatched")   # 늦은 받음(ACK_WAIT 뒤) 포함
        if sender in entry["acked"]:
            return None
        entry["acked"].add(sender)
        if entry["first_ms"] is None:
            entry["first_ms"] = int((now - entry["t0"]) * 1000)
        if entry["waiting"]:
            self.finish(cid, now)   # 사용자 결정 ④: 받은 캣톡 하나라도 받음을 보내면 '전송됨'
        return None

    def expire(self, now):
        for cid in [c for c, e in self.sent.items() if now - e["t0"] >= ACK_WAIT]:
            self.finish(cid, now, timeout=True)

    def finish(self, cid, now, timeout=False):
        """받음 대기가 끝났다. 지연 결과(로비 채팅이 못 나간 글)면 사이드카에 결과를 낸다 — 받음이 왔으면 accepted(via p2p),
        아니면 로비 채팅의 원래 결과(failed·unknown). ACK_WAIT가 지나면 기록 한 줄을 남기고 잊는다."""
        entry = self.sent.get(cid)
        if entry is None:
            return
        if entry["waiting"]:
            entry["waiting"] = False
            acked = bool(entry["acked"])
            detail = dict(entry["detail"], via="p2p" if acked else "none", p2p_acks=len(entry["acked"]))
            if entry["first_ms"] is not None:
                detail["ack_ms"] = entry["first_ms"]
            self.results.append({"type": "result", "id": entry["id"], "status": "accepted" if acked else entry["status"],
                                 "detail": detail})
            self.flush()
        if timeout:
            del self.sent[cid]
            self.log("chat_out_done", cid=cid, lobby_ok=entry["lobby_ok"], peers=len(entry["peers"]), sent=entry["ok"],
                     acks=len(entry["acked"]), first_ms=entry["first_ms"])

    def flush(self):
        while self.results and self.agent.emit(self.results[0]):
            self.results.pop(0)

    # ── 받기(업스트림 pump 바로 뒤) ──
    def pump(self, steam, context, members, accept, result):
        """P2P 채널을 비우고(글·받음), 두 길로 온 같은 글을 합쳐 돌려준다. members·accept는 업스트림이 로비 채팅에 쓴 것과 같다
        (지금·직전 스냅숏 모두의 멤버만 받고, 연결이 바뀐 첫 묶음은 버린다). 받음 처리는 accept와 상관없이 한다."""
        now = time.monotonic()
        self.flush()
        self.expire(now)
        if not self.agent.net:
            return result
        incoming = []
        for sender, raw in steam.invite_receive(CHAT_CHANNEL):
            try:
                item = self.on_message(steam, sender, parse_message(raw), context, members, accept, now)
            except Exception as exc:   # 상대가 보낸 값 하나가 로비 채팅 전달을 멈추지 않게
                self.agent.fail("chat_message", exc)
                item = self.drop(sender, "error")
            if item is not None:
                incoming.append(item)
        return self.merge(result, incoming, context.get("account") or "", now)

    def on_message(self, steam, sender, message, context, members, accept, now):
        kind = message.get("t") if message else None
        if kind == "chat_ack":
            return self.on_ack(sender, message.get("i"), now)
        if kind != "chat":
            return self.drop(sender, "unknown")
        cid, text, room, sent_lobby = message.get("i"), message.get("text"), message.get("lobby"), message.get("l")
        if not (message.get("v") == 1 and isinstance(cid, str) and CHAT_ID.fullmatch(cid) and isinstance(room, str)
                and type(sent_lobby) is int and sent_lobby in (0, 1)):
            return self.drop(sender, "invalid")
        try:
            validate_text(text, sending=True)   # 로비 채팅과 같은 50 UTF-16 단위, 제어 문자 없음(사용자 결정 ②)
        except InvalidMessage:
            return self.drop(sender, "invalid")
        if not accept:
            return self.drop(sender, "not_ready")   # 연결이 바뀐 첫 묶음(업스트림 로비 채팅과 같다) — 받음도 보내지 않는다
        if room != context.get("lobby") or str(sender) not in members:
            return self.drop(sender, "not_member")
        if self.blocked(steam, sender):
            return self.drop(sender, "blocked")      # 받지 않는다 — 받음도 보내지 않는다(사용자 결정)
        times = self.rate.setdefault(sender, deque())
        while times and now - times[0] >= RATE_WINDOW:
            times.popleft()
        if len(times) >= RATE_LIMIT:
            return self.drop(sender, "rate")         # 사용자 결정 ③: 10초 안 20건 넘는 것은 버린다(받음도 없음)
        times.append(now)
        self.reply(steam, sender, {"t": "chat_ack", "i": cid})
        if (sender, cid) in self.seen:
            return self.drop(sender, "duplicate")    # 받았다는 것은 다시 알리되 두 번 싣지 않는다
        self.seen[(sender, cid)] = now
        if is_meow_message(text):
            event = {"type": "reaction", "kind": "meow", "text": text.strip()}   # 로비 채팅의 야옹과 같은 모양(protocol.decode_event)
        else:
            event = {"type": "message", "text": text}
        event.update(id=str(uuid4()), context=dict(context), sender=str(sender), received=time.time(), observed=time.monotonic())
        self.log("chat_in", peer=alias(sender), cid=cid, lobby_sent=sent_lobby)
        return event, bool(sent_lobby)

    def merge(self, lobby_events, incoming, me, now):
        """두 길로 온 같은 글은 먼저 온 하나만 싣는다. 로비 사본은 l=1 P2P 사본과만 하나씩 짝짓는다."""
        self.trim(now)
        out = []
        for event in lobby_events:
            key = copy_key(event)
            if key is not None and key[0] != me:
                twin = self.take(self.p2p_copies, key)
                if twin is not None:
                    self.log("chat_merged", peer=alias(key[0]), first="p2p", after_ms=int((now - twin) * 1000))
                    continue
                self.lobby_copies.append([key, now, False])
            out.append(event)
        for event, sent_lobby in incoming:
            key = copy_key(event)
            if sent_lobby:
                twin = self.take(self.lobby_copies, key)
                if twin is not None:
                    self.log("chat_merged", peer=alias(key[0]), first="lobby", after_ms=int((now - twin) * 1000))
                    continue
                self.p2p_copies.append([key, now, False])
            out.append(event)
        return out

    @staticmethod
    def take(records, key):
        for record in records:
            if not record[2] and record[0] == key:
                record[2] = True
                return record[1]
        return None

    def trim(self, now):
        for records in (self.p2p_copies, self.lobby_copies):
            while records and now - records[0][1] > MERGE_WINDOW:
                records.popleft()
        for item in [k for k, at in self.seen.items() if now - at > MERGE_WINDOW]:
            del self.seen[item]
        for uid in [u for u, times in self.rate.items() if not times or now - times[-1] >= RATE_WINDOW]:
            del self.rate[uid]


def install(agent):
    """worker 시작 때 한 번(run_worker_with_default), steam_invite 글루 바로 위에. agent = steam_invite.install의 InviteAgent."""
    chat = LobbyChat(agent)
    agent.chat = chat
    base_steam = worker_module.Steam

    class SteamChatAware(base_steam):
        def pump(self, context, members, accept=True):
            result = super().pump(context, members, accept)
            try:
                return chat.pump(self, context, members, accept, result)
            except Exception as exc:
                agent.fail("chat_pump", exc)   # P2P 쪽 오류가 로비 채팅 전달을 막지 않는다
                return result

    worker_module.Steam = SteamChatAware

    base_live = worker_module.LiveConnection

    class LiveChatAware(base_live):
        def send(self, command):
            if command.get("invite") is not None or command.get("cattalk") is not None:
                return super().send(command)
            status = super().send(command)   # 로비 채팅(업스트림). 로그오프 등은 그대로 올려 보낸다
            try:
                return chat.after_send(self, command, status)
            except Exception as exc:
                agent.fail("chat_send", exc)
                return status

    worker_module.LiveConnection = LiveChatAware
    return chat
