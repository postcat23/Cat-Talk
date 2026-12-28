"""채팅 전송 결과 진단(2026-12-28 '전송 실패' 조사) 검증. 실제 게임·Steam은 쓰지 않는다. 사용: py -3.11 tools/worker/test_send_diag.py

1. worker LiveConnection.send: 멈춘 곳마다 고정 사유 코드(read_only·interval·stale·unverified·send_disabled·identity_changed·
   context_changed·left_lobby·account_changed·game_gone·steam_false·exception·sent)와 숫자(own_60s·since_ok·gap·age)만 남기고,
   결과 상태와 Steam 보내기 호출 여부는 전과 같다.
2. Steam.pump: 내 계정의 로비 채팅이 되돌아온 시각만 센다(다른 로비·accept=False 때도 — 계정 단위 한도라서, 남의 글·채팅이 아닌
   항목·다른 콜백은 빼고). 받은 메시지 처리 결과는 그대로.
3. reject_commands(로그오프 중): failed + 사유 logged_off.
4. 사이드카: chat_result 표식 = 상태·사유·숫자·걸린 시간만(본문·ID·모르는 키 없음, 이상한 코드는 '?'), 큐가 가득 차면
   queue_full, worker에 닿기 전 거절은 chat_refused{action, reason, ready, same}. 경고·초대 결과는 chat_result로 남기지 않는다.
"""
from collections import deque
import ctypes as C
import json
from pathlib import Path
import queue
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "sidecar"), str(ROOT / "src")]

from bongo_chat import steam as S  # noqa: E402
from bongo_chat import worker as W  # noqa: E402
import server  # noqa: E402

ME, PEER, OTHER = "76561198000000001", "76561198000000002", "76561198000000003"
LOBBY, LOBBY2 = "109775240000000001", "109775240000000002"
TEXT = "비밀 본문 secret"
ALLOWED_DETAIL = {"reason", "own_60s", "since_ok", "gap", "age"}
failed = 0


def check(name, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'} {name}{'  ' + str(detail) if detail != '' else ''}", flush=True)


# ── 1. LiveConnection.send ──────────────────────────────────────────────────────────────────────────────────────
class Game:
    pid, created = 4242, 1.0

    def __init__(self):
        self.plan = []   # alive() 호출마다 꺼낼 값(비면 True)

    def alive(self):
        return self.plan.pop(0) if self.plan else True


class FakeSteam:
    def __init__(self):
        self.accounts = []   # account() 호출마다 꺼낼 값(비면 ME)
        self.reply = True    # send()가 돌려줄 값. 예외면 던진다
        self.sent = 0
        self.own_chat = deque()

    def account(self):
        return self.accounts.pop(0) if self.accounts else ME

    def send(self, lobby, text):
        self.sent += 1
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class Locator:
    source = "presence"

    def __init__(self, steam):
        self.lobby, self.ok = LOBBY, True

    def locate(self, account):
        return self.lobby, "presence", {ME, PEER}

    def still(self, account, lobby):
        return self.ok


W.LobbyLocator = Locator


def connection():
    game, steam = Game(), FakeSteam()
    conn = W.LiveConnection(game, steam)
    conn.identity, conn.generation = (game.pid, game.created, ME, LOBBY, True), "g1"
    conn.state = {"send_enabled": True}
    return conn


def command(**extra):
    base = {"type": "send", "id": "c1", "text": TEXT, "context": {"account": ME, "lobby": LOBBY, "generation": "g1"},
            "queued": time.monotonic()}
    return {**base, **extra}


def clean(detail):
    """사유·숫자만 있고 본문·계정·로비가 없는지."""
    dumped = json.dumps(detail, ensure_ascii=False)
    return (set(detail) <= ALLOWED_DETAIL and isinstance(detail.get("reason"), str)
            and all(type(v) in (int, float) for k, v in detail.items() if k != "reason")
            and not any(secret in dumped for secret in (TEXT, ME, PEER, LOBBY, "g1")))


def case(name, setup, status, reason, sends):
    conn = connection()
    cmd = command()
    setup(conn, cmd)
    before = conn.steam.sent
    got = conn.send(cmd)
    detail = conn.send_detail
    check(f"1 {name} → {status}·{reason}", got == status and detail.get("reason") == reason and conn.steam.sent - before == sends
          and clean(detail), (got, detail, conn.steam.sent - before))
    return conn, detail


def send_tests():
    conn, detail = case("처음 보내기", lambda c, m: None, "accepted", "sent", 1)
    check("1 처음 보내기: since_ok 없음·own_60s 0·마지막 성공 시각 기록", "since_ok" not in detail and detail["own_60s"] == 0
          and conn.last_accepted is not None, detail)
    again = conn.send(command())
    check("1 1초 안 다시 보내기 → failed·interval(gap 숫자), Steam 호출 없음",
          again == "failed" and conn.send_detail.get("reason") == "interval" and 0 <= conn.send_detail.get("gap", -1) < 1
          and conn.steam.sent == 1, conn.send_detail)

    def later_false(c, m):
        now = time.monotonic()
        c.last_send, c.last_accepted, c.steam.reply = now - 5, now - 12.3, False
    _, detail = case("Steam이 거절(false)", later_false, "failed", "steam_false", 1)
    check("1 steam_false: since_ok = 마지막 성공 뒤 초(12.3)", abs(detail.get("since_ok", 0) - 12.3) < 0.2, detail)
    conn, _ = case("Steam 호출 예외", lambda c, m: setattr(c.steam, "reply", OSError("boom")), "unknown", "exception", 1)
    check("1 예외(unknown)면 마지막 성공 시각을 바꾸지 않음", conn.last_accepted is None)
    _, detail = case("큐에서 2초 넘게 기다림", lambda c, m: m.update(queued=time.monotonic() - 3), "failed", "stale", 0)
    check("1 stale: age = 기다린 초", 2.9 < detail.get("age", 0) < 3.5, detail)
    case("읽기 전용", lambda c, m: setattr(c, "read_only", True), "failed", "read_only", 0)
    case("로비 확인 안 됨", lambda c, m: setattr(c.locator, "lobby", "0"), "failed", "unverified", 0)
    case("보내기 게이트 꺼짐", lambda c, m: c.state.update(send_enabled=False), "failed", "send_disabled", 0)
    case("연결 정체가 바뀜", lambda c, m: setattr(c, "identity", ("old",)), "failed", "identity_changed", 0)
    case("명령의 연결이 다름", lambda c, m: m.update(context={"account": ME, "lobby": LOBBY, "generation": "g0"}),
         "failed", "context_changed", 0)
    case("로비를 떠남", lambda c, m: setattr(c.locator, "ok", False), "failed", "left_lobby", 0)
    # destination이 account()를 두 번 부른 뒤 send의 확인이 세 번째 — 그때 다른 계정
    case("계정이 바뀜", lambda c, m: c.steam.accounts.extend([ME, ME, OTHER]), "failed", "account_changed", 0)
    # destination이 alive()를 두 번 부른 뒤 send의 확인이 세 번째 — 그때 게임이 꺼짐
    case("게임이 꺼짐", lambda c, m: c.game.plan.extend([True, True, False]), "failed", "game_gone", 0)

    def own(c, m):
        now = time.monotonic()
        c.steam.own_chat.extend([now - 70, now - 30, now - 1])
    _, detail = case("최근 1분 내 계정 송신 2건(70초 전 1건은 뺌)", own, "accepted", "sent", 1)
    check("1 own_60s = 최근 60초 안 되돌아온 내 계정 로비 채팅 수", detail.get("own_60s") == 2, detail)
    conn = connection()
    del conn.steam.own_chat
    status = conn.send(command())
    check("1 Steam에 own_chat이 없어도(가짜·이전 객체) 보내기는 그대로, own_60s 0",
          status == "accepted" and conn.send_detail.get("own_60s") == 0, conn.send_detail)
    conn = connection()
    calls = iter([ME])   # destination의 첫 account()만 답하고 두 번째부터 로그오프

    def account():
        try:
            return next(calls)
        except StopIteration:
            raise RuntimeError("steam_unavailable") from None
    conn.steam.account = account
    try:
        conn.send(command())
        raised = False
    except RuntimeError as exc:
        raised = str(exc) == "steam_unavailable"
    check("1 send 중 로그오프(steam_unavailable)는 전처럼 예외로 올라감(run_worker가 logged_off로 남김)", raised)


# ── 2. Steam.pump 내 계정 송신 집계 ──────────────────────────────────────────────────────────────────────────────
def pump_tests():
    steam = S.Steam.__new__(S.Steam)
    steam.observed, steam.rejected, steam.own_chat = {}, 0, deque(maxlen=S.OWN_CHAT_KEEP)
    steam.pipe, steam.matchmaking = 1, 2
    pending, alive_structs, entries = [], [], {}

    def header(lobby, sender, chat_id, entry_type=1):
        return S.ChatHeader(int(lobby), int(sender), entry_type, chat_id)

    def next_callback(pipe, ref):
        if not pending:
            return False
        kind, struct = pending.pop(0)
        alive_structs.append(struct)
        cb = ref._obj
        cb.kind, cb.size, cb.data = kind, C.sizeof(struct), C.addressof(struct)
        return True

    def read_entry(matchmaking, lobby, chat_id, sender_ref, buffer, size, type_ref):
        sender, raw = entries[chat_id]
        sender_ref._obj.value, type_ref._obj.value = int(sender), 1
        C.memmove(buffer, raw, len(raw))
        return len(raw)

    steam.run_frame = lambda pipe: None
    steam.free_callback = lambda pipe: None
    steam.next_callback, steam.read_entry = next_callback, read_entry
    entries.update({
        1: (ME, json.dumps({"Channel": 2, "Message": "3"}).encode()),         # 게임의 탭 신호(내 계정)
        2: (PEER, json.dumps({"Channel": 3, "Message": "hi"}).encode()),      # 상대 채팅
        3: (ME, json.dumps({"Channel": 3, "Message": "me"}).encode()),        # 내 채팅 에코
    })
    pending.extend([
        (507, header(LOBBY, ME, 1)),
        (507, header(LOBBY, PEER, 2)),
        (507, header(LOBBY, ME, 3)),
        (507, header(LOBBY2, ME, 9)),               # 다른 로비의 내 글(계정 한도는 같이 쓴다)
        (507, header(LOBBY, ME, 8, entry_type=2)),  # 채팅이 아닌 항목
        (506, header(LOBBY, ME, 7)),                # 다른 콜백(LobbyChatUpdate_t)
    ])
    context = {"account": ME, "lobby": LOBBY, "generation": "g1"}
    events = steam.pump(context, {ME, PEER})
    check("2 받은 메시지 처리는 그대로(상대 채팅·내 채팅 에코, 탭 신호는 메시지 아님)",
          [(e["sender"], e["text"]) for e in events] == [(PEER, "hi"), (ME, "me")], events)
    check("2 내 계정 로비 채팅만 셈(탭·내 채팅·다른 로비 = 3, 남의 글·비채팅·다른 콜백 제외)", len(steam.own_chat) == 3,
          len(steam.own_chat))
    pending.append((507, header(LOBBY, ME, 1)))
    events = steam.pump(context, {ME, PEER}, accept=False)
    check("2 accept=False(전환 중·로그오프 중)에도 세되 메시지는 받지 않음", len(steam.own_chat) == 4 and events == [],
          (len(steam.own_chat), events))
    check("2 남기는 건 시각뿐(숫자)", all(type(t) is float for t in steam.own_chat))


# ── 3. reject_commands ─────────────────────────────────────────────────────────────────────────────────────────
def reject_tests():
    commands, out = queue.Queue(), []
    commands.put(command(id="r1"))
    commands.put({"type": "refresh"})
    W.reject_commands(commands, out.append)
    check("3 로그오프 중 쌓인 보내기 → failed + 사유 logged_off(refresh는 결과 없음)",
          out == [{"type": "result", "id": "r1", "status": "failed", "detail": {"reason": "logged_off"}}], out)


# ── 4. 사이드카 표식 ─────────────────────────────────────────────────────────────────────────────────────────────
LOGS = []
server.mark = lambda stage, **fields: LOGS.append((stage, fields))   # noqa: E731


def poll_until(sidecar, condition, seconds=3.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        sidecar.poll()
        if condition():
            return True
        time.sleep(0.01)
    return False


def marks(stage):
    return [fields for name, fields in LOGS if name == stage]


def ready_state():
    return {"type": "state", "state": "ready", "notice": "", "account": ME, "lobby": LOBBY, "generation": "g1",
            "connected": True, "lobby_verified": True, "members": [ME, PEER], "profiles": {}, "send_enabled": True}


def sidecar_tests(tmp):
    sidecar = server.Sidecar(Path(tmp), offline=True)
    try:
        sidecar.service.update(ready_state())
        context = sidecar.service.context()
        sent = sidecar.request({"action": "send", "context": context, "text": TEXT}, 64)
        queued = sidecar.commands.get(timeout=2)
        check("4 보내기 요청이 worker 큐로", "id" in sent and queued.get("id") == sent["id"], (sent, queued))
        LOGS.clear()
        sidecar.events.put({"type": "result", "id": sent["id"], "status": "failed",
                            "detail": {"reason": "steam_false", "own_60s": 9, "since_ok": 3.4, "text": TEXT,
                                       "lobby": LOBBY, "gap": "1"}})
        check("4 worker 결과를 받는다", poll_until(sidecar, lambda: marks("chat_result")))
        got = (marks("chat_result") or [{}])[0]
        dumped = json.dumps(got, ensure_ascii=False)
        check("4 chat_result = 상태·사유·숫자·걸린 시간만(본문·로비·숫자 아닌 값 제외)",
              got.get("status") == "failed" and got.get("reason") == "steam_false" and got.get("own_60s") == 9
              and got.get("since_ok") == 3.4 and isinstance(got.get("seconds"), float) and "gap" not in got
              and not any(secret in dumped for secret in (TEXT, LOBBY, ME)), got)
        row = next((m for m in sidecar.service.view(None, "", None, None, None, 100)["messages"] if m["id"] == sent["id"]), {})
        check("4 결과 반영은 그대로(행이 failed)", row.get("status") == "failed", row.get("status"))

        sidecar.service.update(ready_state())
        sent = sidecar.request({"action": "send", "context": context, "text": TEXT}, 64)
        sidecar.commands.get(timeout=2)
        LOGS.clear()
        sidecar.events.put({"type": "result", "id": sent["id"], "status": "accepted",
                            "detail": {"reason": "보낸 글 '" + TEXT + "'", "own_60s": True}})
        poll_until(sidecar, lambda: marks("chat_result"))
        got = (marks("chat_result") or [{}])[0]
        check("4 이상한 사유는 '?', 숫자 아닌 값(True)은 뺌", got.get("reason") == "?" and "own_60s" not in got
              and got.get("status") == "accepted", got)

        LOGS.clear()
        sidecar.events.put({"type": "result", "id": server.CATTALK_ID + "x", "status": "failed", "detail": {}})
        sidecar.events.put({"type": "result", "id": server.INVITE_ID + "y", "status": "failed", "detail": {}})
        poll_until(sidecar, lambda: marks("warn_result") and marks("invite_result"))
        check("4 경고·초대 명령 결과는 chat_result로 남기지 않음", not marks("chat_result") and marks("warn_result")
              and marks("invite_result"), LOGS)

        LOGS.clear()
        sidecar.service.update(ready_state())
        stale = dict(context, generation="old")
        refused = sidecar.request({"action": "send", "context": stale, "text": TEXT}, 64)
        got = (marks("chat_refused") or [{}])[0]
        check("4 worker에 닿기 전 거절 → chat_refused{action, reason, ready, same}(본문 없음)",
              refused == {"error": "connection_changed"} and got == {"action": "send", "reason": "connection_changed",
                                                                    "ready": True, "same": False}, (refused, got))
        LOGS.clear()
        sidecar.request({"action": "view"}, 64)
        check("4 보내기가 아닌 요청은 chat_refused 없음", not marks("chat_refused"), LOGS)

        LOGS.clear()
        sidecar.service.update(ready_state())

        class Full:
            def put_nowait(self, item):
                raise queue.Full

        real, sidecar.commands = sidecar.commands, Full()
        try:
            result = sidecar.request({"action": "send", "context": context, "text": TEXT}, 64)
        finally:
            sidecar.commands = real
        check("4 큐가 가득 차면 chat_result{failed, queue_full, action}만(같은 일로 chat_refused를 또 남기지 않음)",
              result == {"error": "request_failed"} and marks("chat_result") == [{"status": "failed", "reason": "queue_full",
                                                                                  "action": "send"}]
              and not marks("chat_refused"), (result, LOGS))
    finally:
        sidecar.close()


def main():
    send_tests()
    pump_tests()
    reject_tests()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        sidecar_tests(tmp)
    print(f"\n{failed} FAILED" if failed else "\nALL PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
