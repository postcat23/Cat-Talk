"""사이드카 쪽 친구 목록·초대(feat/lobby-invite 2인 실측 베타, 사용자 지시 2026-12-02).

worker 글루(steam_invite)가 보낸 invite_state를 받아 view에 싣는다. 렌더러 요청(초대·참가·응답)은 검증한 뒤 worker 명령으로
만든다. 입장 URL은 main에 알린다(open_join). URL을 여는 일은 main이 형식을 다시 확인한 뒤 한다.

목록 대상은 온라인인 Steam 친구다(사용자 결정 2026-12-02 — 게임 친구 목록과 같은 기준). 화면 순서(캣톡 ON 먼저 → 가나다순)는
렌더러가 정한다.

렌더러 행 형식은 renderer/src/chat/friends.ts의 Friend와 같다.
- lobby: mine = 내가 있는 로비, other = 다른 로비, none = 로비 없음.
- joinable: 다른 로비에 있고 그 로비 ID를 안다. 공개 설정은 따지지 않는다 — 비공개 방 입장이 측정 대상이다.
- waiting: 내가 보낸 초대에 응답을 기다리는 중. seen: 그 초대에 상대가 '받음'을 보냄(렌더러 '봤어요').

초대 UX(사용자 명세 2026-12-07):
- 받은 초대(invites)에는 로비 ID를 싣는다 — 렌더러가 같은 로비 초대를 카드 하나로 묶고, 다른 로비 카드는 먼저 온 순서로 쌓는다.
- 응답 없이 끝난 초대(worker invite_ended — 만료·철회)는 상단 지속 토스트로 남긴다(invite_toasts). 사용자가 닫을 때까지 둔다.
  만료 토스트의 [참가]는 늦은 참가 — 토스트에 남겨 둔 로비·초대자로 worker가 로비를 다시 확인한 뒤 연다. 열리면 그 토스트를 뺀다.
- 입장 전 확인 실패(worker join_failed)는 사유 코드로 한 번만 싣는다(invite_join_failed, 렌더러 안내).
"""
import re
import time
from uuid import uuid4

INVITE_ID = "invite-"     # worker 명령 id 접두(채팅 send·cattalk 쓰기 결과와 가른다)
STATE_STALE = 15.0        # worker가 이만큼 invite_state를 보내지 않으면(교체·중단·게임 종료) 목록을 비운다. worker는 5초마다 보낸다
JOIN_URI = re.compile(r"steam://joinlobby/3419430/[0-9]{17,20}/[0-9]{17,20}")
STEAM_ID = re.compile(r"[1-9][0-9]{16,19}")
LOBBY_ID = re.compile(r"[1-9][0-9]{16,19}")
NONCE = re.compile(r"[0-9a-f]{8}")
ANSWERS = ("accept", "decline")
TOAST_KINDS = ("expired", "withdrawn")
JOIN_FAILS = ("closed", "full", "kicked", "unchecked")
TOAST_MAX = 50            # 닫지 않고 쌓인 토스트 상한(오래된 것부터 버린다 — 메모리 보호)


def _text(value, limit=64):
    return value[:limit] if isinstance(value, str) else ""


class InviteView:
    def __init__(self):
        self.account = ""
        self.friends, self.incoming = [], []
        self.outgoing = {}  # 응답을 기다리는 내 초대의 상대 → 상대가 '받음'을 보냈는가
        self.at = None
        self.pushes = []
        self.decided = {}   # 받은 초대 nonce → worker에 알린 결정('shown' | 'drop' | 'dismiss', 보안 수정 2026-12-03)
        self.toasts = []    # 응답 없이 끝난 받은 초대(만료·철회) — 상단 지속 토스트(사용자 명세 2026-12-07)
        self.join_failed = []   # 입장 전 확인 실패 사유(다음 view에 한 번만)

    def update(self, event):
        account = event.get("account") if isinstance(event.get("account"), str) else ""
        if account != self.account:
            self.toasts = []   # 다른 계정의 토스트는 보이지 않는다
        self.account = account
        self.friends = [
            {"id": row["id"], "name": _text(row.get("name")), "status": row.get("status"), "lobby": _text(row.get("lobby"), 20)}
            for row in event.get("friends") or [] if isinstance(row, dict) and STEAM_ID.fullmatch(str(row.get("id", "")))]
        self.incoming = [
            {"nonce": row["nonce"], "from": row["from"], "name": _text(row.get("name")),
             "members": row["members"] if type(row.get("members")) is int else 0, "lobby": row["lobby"]}
            for row in event.get("incoming") or [] if isinstance(row, dict) and NONCE.fullmatch(str(row.get("nonce", "")))
            and STEAM_ID.fullmatch(str(row.get("from", ""))) and LOBBY_ID.fullmatch(str(row.get("lobby", "")))]
        self.outgoing = {row["to"]: row.get("seen") is True for row in event.get("outgoing") or [] if isinstance(row, dict)
                         and STEAM_ID.fullmatch(str(row.get("to", "")))}
        live = {row["nonce"] for row in self.incoming}
        self.decided = {nonce: op for nonce, op in self.decided.items() if nonce in live}
        self.at = time.monotonic()

    # ── 끝난 초대 토스트·입장 실패(사용자 명세 2026-12-07) ──
    def add_toast(self, event):
        """worker invite_ended → 토스트 하나. 형식이 맞는 것만(렌더러에는 id·종류·초대자·이름만 간다, 로비·초대자 ID는 늦은 참가용)."""
        kind, sender, lobby, host = event.get("kind"), str(event.get("from", "")), str(event.get("lobby", "")), str(event.get("host", ""))
        if kind not in TOAST_KINDS or not (STEAM_ID.fullmatch(sender) and LOBBY_ID.fullmatch(lobby) and STEAM_ID.fullmatch(host)):
            return False
        self.toasts.append({"id": uuid4().hex[:8], "kind": kind, "from": sender, "name": _text(event.get("name")) or sender,
                            "lobby": lobby, "host": host})
        del self.toasts[:-TOAST_MAX]
        return True

    def toast_rows(self, hidden):
        """view 'invite_toasts'(오래된 것부터). 차단(앱·Steam)한 사람의 토스트는 싣지 않는다. 차단 목록을 못 읽었으면 비운다."""
        if hidden is None:
            return []
        return [{"id": t["id"], "kind": t["kind"], "from": t["from"], "name": t["name"]} for t in self.toasts if t["from"] not in hidden]

    def close_toasts(self, ids):
        """렌더러: 토스트 닫기(묶음은 그 id 전부). 닫은 수."""
        ids = {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()
        before = len(self.toasts)
        self.toasts = [t for t in self.toasts if t["id"] not in ids]
        return before - len(self.toasts)

    def add_join_failed(self, event):
        reason = event.get("reason")
        if reason in JOIN_FAILS:
            self.join_failed.append(reason)
            return True
        return False

    def take_join_failed(self):
        failed, self.join_failed = self.join_failed, []
        return failed

    def fresh(self, account):
        return bool(account) and account == self.account and self.at is not None and time.monotonic() - self.at <= STATE_STALE

    def rows(self, state, hidden):
        """view 'friends'. hidden = 앱 차단 ∪ Steam 차단(사용자 명세 — 차단 사용자 제외)."""
        if hidden is None or not self.fresh(state.get("account", "")):
            return []
        mine = state.get("lobby") if state.get("lobby_verified") else ""
        members = set(state.get("members") or [])
        rows = []
        for row in self.friends:
            uid = row["id"]
            if uid in hidden:
                continue
            where = ("mine" if mine and (row["lobby"] == mine or uid in members)
                     else "other" if row["lobby"] else "none")
            rows.append({"id": uid, "name": row["name"] or uid, "cattalk": row["status"] == "on", "lobby": where,
                         "joinable": where == "other", "waiting": uid in self.outgoing, "seen": self.outgoing.get(uid) is True})
        # 보이는 순서(캣톡 ON 먼저 → 로비 목록처럼 가나다순, 사용자 결정 2026-12-02)는 렌더러가 정한다(앱 닉네임·한국어 로캘 비교가
        # 거기 있다 — chat/friends.ts sortFriends). 여기서는 view가 폴링마다 같은 모양이 되게 SteamID순으로만 고정한다
        rows.sort(key=lambda r: r["id"])
        return rows

    def invites(self, state, hidden):
        """view 'invites': 답하지 않은 받은 초대(먼저 온 것부터). 차단한 사람의 초대는 보이지 않는다."""
        if hidden is None or not self.fresh(state.get("account", "")):
            return []
        return [dict(row, name=row["name"] or row["from"]) for row in self.incoming if row["from"] not in hidden]

    # ── 받은 초대 결정(보안 수정 2026-12-03, 사용자 지시) ──
    # worker는 받은 초대에 바로 '받음'을 보내지 않는다. 상대 화면에 아무것도 뜨지 않는 초대로 '캣톡 실행 중'이 드러나지 않게,
    # 모달이 실제로 화면에 보인 초대만 'shown'으로 알려 그때 '받음'을 보내게 한다. 렌더러(InviteModal)는 패널이 펼쳐져 있고 창이
    # 보이고 다른 창에 가려지지 않은 채 1초 넘게 띄웠을 때만 invite_seen을 보낸다(사용자 결정). 접힘·최소화·트레이·페이지 넘김
    # view에는 '받음'이 나가지 않는다. 차단한 사람의 초대는 'drop', 모달 Esc는 'dismiss' — 둘 다 응답 없이 버린다.
    def seen(self, nonce, state, hidden):
        """렌더러: 이 초대의 모달이 1초 넘게 실제로 보였다 → worker 'shown' 명령 op. 지금 보여 줄 수 있는 초대(차단 제외·worker
        상태 신선)일 때만, 초대마다 한 번."""
        if not (isinstance(nonce, str) and NONCE.fullmatch(nonce)) or nonce in self.decided:
            return []
        if nonce not in {row["nonce"] for row in self.invites(state, hidden)}:
            return []
        self.decided[nonce] = "shown"
        return [{"op": "shown", "nonce": nonce}]

    def dismiss(self, nonce, state):
        """렌더러: 모달 Esc(응답 없이 닫기) → worker 'dismiss' 명령 op(초대를 잊고 세션을 정리한다)."""
        if not (isinstance(nonce, str) and NONCE.fullmatch(nonce)) or not self.fresh(state.get("account", "")):
            return []
        if self.decided.get(nonce) in ("drop", "dismiss") or nonce not in {row["nonce"] for row in self.incoming}:
            return []
        self.decided[nonce] = "dismiss"
        return [{"op": "dismiss", "nonce": nonce}]

    def drops(self, state, hidden):
        """차단(앱·Steam)한 사람의 받은 초대 → worker 'drop' 명령 op. 차단 목록을 아직 못 읽었으면 정하지 않는다(그사이 만료되면
        worker가 세션을 닫는다)."""
        if hidden is None or not self.fresh(state.get("account", "")):
            return []
        ops = []
        for row in self.incoming:
            if row["from"] in hidden and row["nonce"] not in self.decided:
                self.decided[row["nonce"]] = "drop"
                ops.append({"op": "drop", "nonce": row["nonce"]})
        return ops

    def undecide(self, nonce):
        """명령을 보내지 못했을 때 — 다음 기회에 다시 정한다."""
        self.decided.pop(nonce, None)

    def check(self, action, args, state, hidden):
        """렌더러 요청 → (worker 명령 op, 거절 사유). 사유가 있으면 op는 None."""
        if action == "friend_invite":
            to = args.get("to")
            row = next((r for r in self.rows(state, hidden) if r["id"] == to), None)
            reason = ("no_lobby" if not state.get("lobby_verified") else "target" if row is None
                      else "off" if not row["cattalk"] else "busy" if row["waiting"] else None)
            return (None, reason) if reason else ({"op": "send", "to": to}, None)
        if action == "friend_join":
            friend = args.get("friend")
            row = next((r for r in self.rows(state, hidden) if r["id"] == friend), None)
            reason = "target" if row is None else "no_lobby" if not row["joinable"] else None
            return (None, reason) if reason else ({"op": "join", "friend": friend}, None)
        if action == "invite_answer":
            # 카드 하나 = 같은 로비 초대 묶음(사용자 명세 2026-12-07). 그 초대 전부가 지금 보이는 초대이고 로비가 같아야 한다
            nonces, answer = args.get("nonces"), args.get("answer")
            shown = {row["nonce"]: row["lobby"] for row in self.invites(state, hidden)}
            valid = (isinstance(nonces, list) and 0 < len(nonces) <= 64 and len(set(nonces)) == len(nonces)
                     and all(isinstance(n, str) and n in shown for n in nonces))
            reason = ("gone" if not valid else "mixed" if len({shown[n] for n in nonces}) != 1
                      else "bad_answer" if answer not in ANSWERS else None)
            return (None, reason) if reason else ({"op": "answer", "nonces": list(nonces), "answer": answer}, None)
        if action == "invite_toast_join":
            # 만료 토스트의 [참가](늦은 참가). 로비·초대자는 토스트에 남겨 둔 값만 쓴다(렌더러가 고른 로비로 들어가지 않게)
            toast = next((t for t in self.toasts if t["id"] == args.get("id") and t["kind"] == "expired"
                          and (hidden is None or t["from"] not in hidden)), None)
            if toast is None:
                return None, "gone"
            return {"op": "late_join", "lobby": toast["lobby"], "host": toast["host"], "toast": toast["id"]}, None
        return None, "bad_action"

    @staticmethod
    def command(op):
        return {"type": "send", "id": INVITE_ID + uuid4().hex, "invite": op, "queued": time.monotonic()}

    def open_join(self, event):
        """worker의 입장 열기 요청 → main 알림. 형식이 맞는 URL만(main이 한 번 더 확인한다). 넣었으면 True."""
        uri = event.get("uri")
        if isinstance(uri, str) and JOIN_URI.fullmatch(uri):
            self.pushes.append({"event": "open_join", "uri": uri})
            if isinstance(event.get("toast"), str):   # 늦은 참가가 열렸다 — 그 만료 토스트는 할 일을 다 했다
                self.close_toasts([event["toast"]])
            return True
        return False

    def take_pushes(self):
        pushes, self.pushes = self.pushes, []
        return pushes
