"""내 글 에코 짝짓기 검증(사용자 신고·결정 2026-12-08).

로비에서 되돌아온 내 글이 늦게 오면(실측 5.15초·5.53초) 보낸 줄과 합치지 못해 같은 글이 라벨 없이 한 줄 더 보였다.
합치는 기한을 30초로 늘린 뒤에도, 같은 글('ㅋ')을 일부러 여러 번 보내면 보낸 만큼 따로 남는지 확인한다.
실제 ChatService + VolatileStore(메모리)에 가짜 시계로 보내기·결과·에코 순서를 재현한다(Steam·worker 없음).
사용: py -3.11 -X utf8 tools/chat/test-echo.py
"""
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "src"), str(REPO / "sidecar")]

from bongo_chat import service as service_module  # noqa: E402
from bongo_chat.service import ChatService  # noqa: E402
from volatile_store import VolatileStore  # noqa: E402

ME, PEER, LOBBY = "76561198000000001", "76561198000000002", "109775240000000001"
TMP = Path(tempfile.mkdtemp(prefix="cattalk-echo-"))
failed = 0


def check(name, ok, detail=""):
    global failed
    if not ok:
        failed += 1
    print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if detail != "" else ""))


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Sim:
    """worker가 0.5초마다 상태를 보내는 것처럼 시계를 돌리며 사이드카(ChatService)에 사건을 넣는다."""

    def __init__(self, name):
        self.clock = Clock()
        self.service = ChatService(VolatileStore(TMP / f"{name}.sqlite3"), clock=self.clock)
        self.state = {"type": "state", "account": ME, "lobby": LOBBY, "generation": "g1", "connected": True,
                      "lobby_verified": True, "members": [ME, PEER], "send_enabled": True, "state": "ready",
                      "profiles": {ME: {"name": "나"}, PEER: {"name": "리버"}}, "name": "방", "notice": ""}
        self.service.update(self.state)
        self.start = self.clock.t
        self.sent = {}

    def at(self, t):
        """시작 뒤 t초가 될 때까지 0.5초 간격 상태 갱신(신선도 유지)"""
        end = self.start + t
        while self.clock.t < end:
            self.clock.t = min(end, self.clock.t + 0.5)
            self.service.update(self.state)

    def send(self, t, key, text):
        self.at(t)
        self.sent[key] = self.service.prepare(self.service.context(), text)["id"]

    def result(self, t, key, status="accepted"):
        self.at(t)
        self.service.result(self.sent[key], status)

    def echo(self, t, text, sender=ME):
        self.at(t)
        self.service.receive({"type": "message", "id": str(uuid4()), "context": self.service.context(), "sender": sender,
                              "text": text, "received": time.time(), "observed": self.clock.t})

    def rows(self):
        return [m for m in self.service.view()["messages"] if m.get("kind", "chat") == "chat"]


def own(rows):
    return [(m["status"], m["echo"]) for m in rows if m["own"]]


def run(name, steps):
    sim = Sim(name)
    for kind, *args in sorted(steps, key=lambda s: s[1]):
        getattr(sim, kind)(*args)
    return sim.rows()


def repeated(n, gap, echo_delay, text="ㅋ", fail=()):
    """같은 글을 gap초 간격으로 n번 보내고, 결과는 0.2초 뒤, 에코는 echo_delay초 뒤(실패한 것은 에코 없음)"""
    steps = []
    for i in range(n):
        t = i * gap
        steps.append(("send", t, i, text))
        steps.append(("result", t + 0.2, i, "failed" if i in fail else "accepted"))
        if i not in fail:
            steps.append(("echo", t + echo_delay, text))
    return steps


window = getattr(service_module, "ECHO_WINDOW", 5)
print(f"ECHO_WINDOW = {window}s\n")

# ── 신고 재현: 에코가 실측만큼 늦게 옴 ──
for delay in (5.15, 5.53):
    rows = run(f"late{delay}", [("send", 0, "a", "ㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋ"), ("result", 0.2, "a"),
                                ("echo", delay, "ㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋ")])
    check(f"에코가 {delay}초 늦게 와도 한 줄(전송됨·에코 짝)", own(rows) == [("accepted", 1)], own(rows))

# ── 같은 글을 일부러 여러 번: 보낸 만큼 따로 ──
rows = run("rep-fast", repeated(5, 1.3, 0.3))
check("'ㅋ' 5번(1.3초 간격, 에코 0.3초): 5줄 모두 전송됨·에코 짝, 더 생긴 줄 없음",
      own(rows) == [("accepted", 1)] * 5 and len(rows) == 5, own(rows))
rows = run("rep-slow", repeated(5, 1.3, 5.5))
check("'ㅋ' 5번(에코가 5.5초씩 늦어 다음 전송과 엇갈림): 5줄 모두 전송됨·에코 짝",
      own(rows) == [("accepted", 1)] * 5 and len(rows) == 5, own(rows))
rows = run("rep-mixed", [s for i in range(6) for s in (
    ("send", i * 1.3, i, "ㅋ"), ("result", i * 1.3 + 0.2, i, "accepted"), ("echo", i * 1.3 + (6.0 if i % 2 else 0.4), "ㅋ"))])
check("'ㅋ' 6번(에코가 0.4초·6초 번갈아): 6줄 모두 전송됨·에코 짝",
      own(rows) == [("accepted", 1)] * 6 and len(rows) == 6, own(rows))
rows = run("rep-fail", repeated(3, 1.3, 0.3, fail={1}))
check("'ㅋ' 3번 중 1번 전송 실패: 전송됨·전송 실패·전송됨 3줄, 더 생긴 줄 없음",
      own(rows) == [("accepted", 1), ("failed", 0), ("accepted", 1)] and len(rows) == 3, own(rows))
rows = run("rep-peer", repeated(3, 1.3, 0.3) + [("echo", 1.0, "ㅋ", PEER), ("echo", 2.0, "ㅋ", PEER)])
check("내가 'ㅋ' 3번 + 다른 사람 'ㅋ' 2번: 내 줄 3(에코 짝) + 남의 줄 2",
      own(rows) == [("accepted", 1)] * 3 and sum(1 for m in rows if not m["own"]) == 2, own(rows))
rows = run("pair", [("send", 0, "a", "ㅋ"), ("result", 0.2, "a"), ("send", 1.3, "b", "ㅋㅋ"), ("result", 1.5, "b"),
                    ("echo", 5.6, "ㅋ"), ("echo", 6.9, "ㅋㅋ")])
check("다른 글 두 개가 둘 다 늦게 돌아와도 각자 짝", own(rows) == [("accepted", 1), ("accepted", 1)] and len(rows) == 2, own(rows))

# ── 경계·보내지 않은 글 ──
rows = run("over", [("send", 0, "a", "ㅋ"), ("result", 0.2, "a"), ("echo", window + 1, "ㅋ")])
check(f"기한({window}초)을 넘긴 에코는 따로 한 줄(기한 경계)", own(rows) == [("accepted", 0), ("received", 0)], own(rows))
rows = run("game", [("echo", 1.0, "ㅋ")])
check("이 앱이 보내지 않은 내 글(예: 게임에서 직접)은 지금처럼 따로 한 줄", own(rows) == [("received", 0)], own(rows))

print("\n" + (f"{failed} FAIL" if failed else "ALL PASS"))
sys.exit(1 if failed else 0)
