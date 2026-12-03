"""진단 로그(관측 전용, D-050). 동작을 바꾸지 않는다.

- mark(): 단계 표식 한 줄을 stderr로 쓴다. main이 사이드카(와 상속받은 worker) stderr를 logs/sidecar.log에 남긴다.
  stdout(fd1)은 server.main이 stderr로 돌려 두었으므로 표식은 stderr에만 쓴다.
- enable_faulthandler(): 치명 오류(세그폴트·교착 덤프) 스택을 logs/faulthandler-<역할>.log에 남긴다(CATTALK_LOG_DIR).
- alias(): 계정·로비를 구분해야 하는 표식(친구 목록·초대)에 쓰는 가명. 생 ID 대신 이것만 남긴다.
값은 고정 코드·시간·개수만. 주소·계정·로비 ID·대화·경로는 넣지 않는다(업스트림 worker의 진단 원칙과 같다).
"""
import faulthandler
import hashlib
import hmac
import json
import os
import secrets
import sys
import time

_files = []
MAX_BYTES = 5 * 1024 * 1024   # electron/logger.js와 같은 상한·로테이션(현재 + .1)
SALT_NAME = "log-salt.txt"    # 데이터 폴더(CATTALK_DATA = %LOCALAPPDATA%\CatTalk)에 둔다 — logs 폴더 밖이라 신고 첨부에 실리지 않는다
_salt = None


def _decode_salt(data):
    """솔트 파일 내용 → 키 바이트(앞뒤 공백 제외). 메모장의 UTF-8 BOM·'유니코드'(UTF-16) 저장도 같은 글자로 읽는다. 비었으면 None."""
    for bom, codec in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(bom):
            try:
                data = data[len(bom):].decode(codec).encode("utf-8")
            except UnicodeDecodeError:
                pass
            break
    return data.strip() or None


def _load_salt():
    """가명 솔트(사용자 결정 2026-12-03 — 공유 솔트 파일) → (키, 출처). 데이터 폴더의 log-salt.txt를 읽는다. 없으면 무작위 값으로
    만들고(임시 파일에 쓴 뒤 붙여 빈 파일이 남지 않게, 다른 프로세스가 먼저 만들었으면 그 값), 비어 있으면 새 값으로 고친다.
    설치마다 달라 솔트가 없는 사람은 로그의 가명을 되돌릴 수 없다. 두 PC 로그를 맞춰 볼 때만 한쪽 파일의 32자리 값을 다른 쪽에
    그대로 복사하고(짧은 문구 금지) 캣톡을 다시 켠다. 솔트를 가진 사람은 계정 ID 공간(2^32)을 대입해 되돌릴 수 있으므로, 대조가
    끝나면 두 PC 모두 log-salt.txt를 지운다(다음 실행 때 새 값). 읽지도 만들지도 못하면 이 프로세스에서만 쓰는 무작위 값."""
    directory = os.environ.get("CATTALK_DATA")
    if not directory:
        return secrets.token_bytes(16), "fallback"
    path = os.path.join(directory, SALT_NAME)
    try:
        with open(path, "rb") as handle:
            salt = _decode_salt(handle.read())
        if salt:
            return salt, "file"
        source = "repaired"   # 비어 있거나 공백뿐
    except FileNotFoundError:
        source = "created"
    except OSError:
        return secrets.token_bytes(16), "fallback"
    value = secrets.token_hex(16)
    temp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
        if source == "repaired":
            os.replace(temp, path)
        else:
            try:
                os.rename(temp, path)   # Windows는 대상이 있으면 실패한다 — 다른 프로세스가 먼저 만들었으면 그 값을 쓴다
            except FileExistsError:
                os.remove(temp)
                with open(path, "rb") as handle:
                    salt = _decode_salt(handle.read())
                return (salt, "file") if salt else (secrets.token_bytes(16), "fallback")
    except OSError:
        try:
            os.remove(temp)
        except OSError:
            pass
        return secrets.token_bytes(16), "fallback"
    return value.encode("utf-8"), source


def alias(value):
    """계정·로비 SteamID64 → 가명(소문자 hex 8자리, 사용자 결정 2026-12-03). HMAC-SHA256(솔트, 10진 ID)의 앞 8자리.
    같은 ID는 같은 가명(솔트가 같은 동안 — 설치 동안 유지)이라 친구 구분·같은 친구의 입장·이탈·로비 이동은 이어 볼 수 있다.
    솔트가 없는 사람은 되돌릴 수 없다(솔트를 가진 사람은 대입으로 되돌릴 수 있다 — _load_salt 참고). 없거나 0이면 '-'."""
    global _salt
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "-"
    if not number:
        return "-"
    if _salt is None:
        _salt, source = _load_salt()
        mark("alias_salt", source=source)   # 솔트를 어디서 얻었는지만(file·created·repaired·fallback). 값은 남기지 않는다
    return hmac.new(_salt, str(number).encode("ascii"), hashlib.sha256).hexdigest()[:8]


def _append_worker_log(line):
    # spawn된 worker(pythonw)는 sys.stderr가 None이라 main이 받을 수 없다(2026-11-16 실측). worker 표식은 파일에 직접 쓴다
    directory = os.environ.get("CATTALK_LOG_DIR")
    if not directory:
        return
    path = os.path.join(directory, "worker.log")
    try:
        if os.path.exists(path) and os.path.getsize(path) + len(line.encode("utf-8")) > MAX_BYTES:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as handle:
            now = time.time()   # main.log·sidecar.log와 같은 UTC ISO 표기
            handle.write(time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int(now * 1000) % 1000:03d}Z " + line)
    except OSError:
        pass


def mark(stage, **fields):
    try:
        role = "worker" if os.environ.get("CATTALK_DIAG_ROLE") == "worker" else "sidecar"
        line = f"[diag] {role} {stage}" + (" " + json.dumps(fields, ensure_ascii=False) if fields else "") + "\n"
        if role == "worker":
            _append_worker_log(line)
        elif sys.stderr is not None:
            sys.stderr.write(line)
            sys.stderr.flush()
    except Exception:
        pass


def enable_faulthandler(role):
    directory = os.environ.get("CATTALK_LOG_DIR")
    if not directory:
        return
    try:
        os.makedirs(directory, exist_ok=True)
        handle = open(os.path.join(directory, f"faulthandler-{role}.log"), "a", encoding="utf-8")
        handle.write(f"--- {time.strftime('%Y-%m-%dT%H:%M:%S')} pid {os.getpid()} ---\n")
        handle.flush()
        faulthandler.enable(file=handle, all_threads=True)
        _files.append(handle)   # 핸들이 닫히면 faulthandler가 쓸 곳을 잃는다
    except OSError:
        pass
