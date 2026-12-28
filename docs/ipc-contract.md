# Cat-Talk IPC 계약서

마이그레이션 기준 문서. upstream `misosiruda/bongo-cat-chat` **dev21 / `981dd43`** (2026-11-02) 소스 실측 기반. Qt WebEngine + QWebChannel 구조를 **Electron(main) + React(renderer) + Python 사이드카**로 옮길 때의 경계·메시지·데이터 계약을 정의한다.

> 이 문서는 upstream 코드에서 **실제로 오가는 것**을 기록한다. upstream이 갱신되면 해당 변경분을 이 문서에 반영한 뒤 포팅한다.

---

## 1. 아키텍처 — IPC는 2개 층이다

원본은 단일 프로세스가 아니라 **두 개의 IPC 경계**를 가진다. 포팅은 이 둘을 분리해 매핑해야 한다.

```
[A] renderer ↔ controller           [B] controller ↔ worker(별도 프로세스)
 QWebChannel bridge.request()         multiprocessing Queue (spawn)
 요청/응답(JSON), 렌더러가 600ms 폴링    commands(maxsize 64) / events(maxsize 2048) / stop(Event)
```

- **[A] renderer↔controller**: 렌더러가 `bridge.request(JSON)` 호출 → `Controller.dispatch` 처리 → JSON 반환. 렌더러는 상태를 **push로 받지 않고 `view`를 600ms 간격으로 폴링**해 최신 상태를 통째로 가져온다(`setInterval(()=>refresh(),600)`).
- **[B] controller↔worker**: 네이티브(Steam FFI·Mono 메모리 읽기)는 `run_worker`가 도는 **spawn 자식 프로세스**에 격리. 큐로만 통신하며 이벤트는 `state`/`message`/`reaction`/`result`.

### Electron 매핑

| 원본 | Electron 전환 |
|---|---|
| Controller + worker + service + store + merger (Qt 제외 Python 전부) | **Python 사이드카** 프로세스 |
| QWebChannel `bridge.request` | Electron main ↔ 사이드카 IPC(stdio JSON 라인/로컬 소켓), main ↔ renderer는 `ipcRenderer`/`contextBridge`. 요청 응답이 아닌 사이드카 → main 알림 줄은 셋이다(`hidden_ids` §9, `compat_status` 1.0.8 ②, `open_join` §10 친구 초대 — 모두 main 전용, 렌더러로 가지 않는다) |
| 렌더러 600ms `view` 폴링 | 그대로 폴링 유지 가능. (선택) 사이드카 push로 바꿀 수 있으나 **계약 보존 원칙상 1차는 폴링 유지 권장** |
| worker spawn + Queue | 사이드카 내부에 그대로 유지(파이썬 multiprocessing). Electron은 사이드카 1개만 관리 |

**핵심 불변식:** 렌더러는 `view` 응답 하나로 전체 UI 상태를 재구성한다. 그래서 `view`가 계약의 중심이고, 나머지 액션은 명령형(상태를 바꾸고 다음 `view`에서 반영됨)이다.

---

## 2. 요청 액션 계약 (renderer → controller)

호출 형식: `bridge.request(JSON.stringify({action, ...args}))` → `{...}` 또는 `{error:"<code>"}`.
문자열 SteamID는 **항상 string**(JS number 정밀도 금지). 원본 `rpc()` 래퍼는 `{error}`를 reject로 변환한다.

| action | 인자 | 반환(성공) | 주요 에러 | 비고 |
|---|---|---|---|---|
| `view` | `lobby?,account?,query?,before?,start?,seen?,limit?=100,reactions?,language?` | 아래 §3 전체 상태 객체 | `invalid_query` | 600ms 폴링. 검색·페이징·읽음 집계 |
| `avatars` | `ids[]`(최대 64) | `{images:{id:dataUri}}` | — | Cat-Talk 추가. `view`의 `avatar_id`로 PNG data URI를 받는다. 모르는 id는 응답에서 빠진다 |
| `send` | `context,text` | `{id}` | `connection_changed`·`development_limit_50`·`control_character`·`storage_failed_before_send` | 워커 commands 큐로 전달. 워커(업스트림)는 직전 전송 시도 후 1.0초 안의 전송과 큐에서 2.0초 넘게 기다린 전송을 Steam에 보내지 않고 `failed`로 돌린다. Cat-Talk 렌더러는 전송·재전송을 낸 순간부터 쿨다운 동안 다음 전송을 막는다(D-049) |
| `resend` | `context,id` | `{id}`(새 메시지 id) | `connection_changed`·`storage_failed_before_send` | Cat-Talk 추가(upstream 없음, D-049). `id`가 현재 계정·로비의 내 메시지이고 status `failed`인 저장된 행이어야 한다(`unknown`은 실제로 나갔을 수 있어 제외). 아니면 `resend_unavailable`(→ `request_failed`). 저장된 원문으로 `send`와 같은 `prepare`·큐 경로를 타 새 uuid의 `pending` 행이 맨 아래에 생기고, `prepare`가 통과하면 옛 실패 행을 지운다(`VolatileStore.delete_failed_own`) — 결과가 다시 `failed`면 맨 아래에 남는다 |
| `draft` | `account,lobby,text` | `{ok:true}` | `account_changed` | 세션 한정(아래 §5) |
| `setting` | `key,value` | `{ok:true}` | `invalid_setting` | key: `theme`/`collapsed`/`language`/`reactions_enabled`/`notification_flash`/`notification_toast`. Cat-Talk 추가: `chat_opacity`(정수 20~100)/`presence_notices`/`clear_cats`/`auto_open_chest`/`play_warn`/`play_praise`/`play_event`(bool) |
| `delete` | `account,lobby?` | `{ok:true}` | `account_changed` | 현재 계정 기록 삭제 |
| `refresh` | — | `{ok:true}` | — | 언어 재로드 + 저장소 복구 + 워커 refresh |
| `block_user` | `steam_id,blocked,account` | `{ok:true}` | `block_unavailable`·`invalid_steam_id` | 앱 차단(D-033, D-009의 미구현을 대체). 원본 Controller와 같은 배선 — 업스트림 `service.set_blocked`가 계정 일치·`blocked` bool·자기 자신 제외를 검사하고(아니면 `block_unavailable`), 차단한 사람의 채팅·입퇴장·반응·지난 기록을 거른다. 목록은 `VolatileStore`가 `settings`의 `blocked:<account>` 키(`{steam_id: name}` JSON)에 영속한다(계정별, 재실행·로비 이동 유지). 앱 종료 중이면 `block_unavailable` |
| `open_steam_profile` | `steam_id,context` | `{ok:true}` | `invalid_steam_id`·`steam_profile_unavailable`·`steam_profile_failed` | 네이티브 `QDesktopServices.openUrl` → Electron `shell.openExternal`. 사이드카는 검증 후 `{uri}`를 main에 주고, main이 열어 렌더러에는 `{ok:true}`만 돌려준다 |
| `open_steam_trade` | `steam_id,context` | `{ok:true}` | `invalid_steam_id`·`steam_profile_unavailable`·`steam_trade_failed` | Cat-Talk 추가(upstream 없음). 사이드카가 `open_steam_profile`과 같은 순서로 검증(형식·64비트·기준값 `76561197960265728` 미만 → `invalid_steam_id`, context 변경·현재 참여자 아님 → `steam_profile_unavailable`)한 뒤 `steam://openurl/https://steamcommunity.com/tradeoffer/new/?partner=<steamID64 − 기준값>`을 `{uri}`로 main에 준다(교환은 전용 딥링크가 없어 https 페이지를 `steam://openurl/`로 감싼다). main은 형식을 재확인해 `shell.openExternal`로 Steam 클라이언트에서 열고 렌더러에는 `{ok:true}`만 돌려준다 |
| `set_nickname` | `account,steam_id,name` | `{ok:true}` | `account_changed`·`invalid_steam_id`·`invalid_nickname` | Cat-Talk 추가(upstream 없음, D-032). 참여자 표시 이름 덮어쓰기를 업스트림 범용 KV `settings`의 `nicknames:<account>` 키에 `{steam_id: name}` JSON으로 영속한다(계정별, 재실행·로비 이동 유지). `account`가 현재 계정이 아니면 `account_changed`, `steam_id`는 `open_steam_profile`과 같은 정규 uint64 검증, `name`은 문자열이고 앞뒤 공백 제거 후 15자(코드 포인트) 이하가 아니면 `invalid_nickname`. 빈 값이면 그 항목을 지워 기본 Steam 닉네임으로 돌아간다 |
| `warn` | `context,target` | `{ok:true}` | `warn_unavailable` | Cat-Talk 추가(D-052 경고·공개수배). 내 로비 멤버 데이터 `cattalk.warns`의 대상 +1 쓰기를 worker로 보낸다(채팅이 아니다 — 1초 제한·echo 없음). `context`가 현재 연결과 다르거나, 로비 확인 전이거나, `target`이 지금 로비 멤버가 아니면(자기 자신은 허용) `warn_unavailable`. 결과는 비동기: 쓰기가 실패하면 다음 view의 `warn_failed`로 알린다. `send`에 `@이름 경고!` 모양이 오면 채팅으로 보내지 않고 `warn_command`로 거절한다(렌더러가 먼저 `warn`으로 가로챈다). 드로어 '플레이 > 경고'(`play_warn`)가 꺼져 있으면 렌더러가 보내지 않는다 |
| `praise` | `context,target` | `{ok:true}` | `praise_unavailable`·`praise_self` | Cat-Talk 추가(1.0.9 칭찬, `warn`의 거울). 내 로비 멤버 데이터 `cattalk.praise`의 대상 +1 쓰기를 worker로 보낸다(채팅이 아니다). `context`가 현재 연결과 다르거나, 로비 확인 전이거나, `target`이 지금 로비 멤버가 아니면 `praise_unavailable`. 경고와 달리 `target`이 나 자신(Steam ID 비교)이면 `praise_self`로 거절한다(렌더러가 먼저 막고, worker 글루도 한 번 더 막는다). 결과는 비동기: 쓰기가 실패하면 다음 view의 `praise_failed`로 알린다. `send`에 `@이름 칭찬!` 모양이 오면 채팅으로 보내지 않고 `praise_command`로 거절한다(렌더러가 먼저 `praise`로 가로챈다). 드로어 '플레이 > 칭찬'(`play_praise`)이 꺼져 있으면 렌더러가 보내지 않는다 |
| `playlist_add`·`playlist_remove` | `context,id` | `{ok:true}` | `playlist_unavailable`·`playlist_remove_unavailable`·`playlist_exists`·`playlist_full` | Cat-Talk 추가(D-053 플리 공유, `/플리`). 내 로비 멤버 데이터 `cattalk.pl`에 유튜브 영상 ID(11자) 하나를 더하거나 빼는 쓰기를 worker로 보낸다(채팅이 아니다). `context`가 현재 연결과 다르거나, 로비 확인 전이거나, `id`가 영상 ID 모양이 아니면 각각 `playlist_unavailable`(추가)·`playlist_remove_unavailable`(삭제). 추가는 보이는 로비 목록(앱·Steam 차단한 사람 제외)에 이미 있으면 `playlist_exists`, 내 곡이 10개면 `playlist_full`. 결과는 비동기: worker가 거절하면 다음 view의 `playlist_failed`로 같은 코드를 알린다. `send`에 `/플리`로 시작하는 글이 오면 채팅으로 보내지 않고 `playlist_command`로 거절한다(렌더러가 먼저 가로챈다) |
| `wanted_display`·`praised_display` | `result` | `{ok:true}` | `invalid_query`(→ `request_failed`) | Cat-Talk 추가(진단 전용). 렌더러가 공개수배 전단을 어떻게 처리했는지 사이드카 진단 로그에 남긴다 — `shown`(끝까지 재생) → `wanted_shown`, `coalesce`(같은 대상 전단이 재생·대기 중이거나 끝난 지 10초 안이라 생략)·`off`(플레이 > 경고 꺼짐)·`expired`(화면이 가려진 채 1분 지남)·`absent`(대상이 목록에 없음) → `wanted_suppressed{reason}`. 칭찬 도장(1.0.9)은 `praised_display`로 같은 규칙을 따라 `praised_shown`·`praised_suppressed{reason}`을 남긴다(`off` = 플레이 > 칭찬 꺼짐, 공개수배 전단이 재생·대기 중이면 끝날 때까지 기다린다). 대상·로비는 보내지 않는다 |
| `friend_invite` | `to` | `{ok:true}` | `request_failed` | Cat-Talk 추가(친구 초대, §10). 드로어 친구 목록 [초대]. 사이드카가 지금 view의 `friends`로 검증한다 — 내 로비 확인 전(`no_lobby`), 목록에 없는 대상(`target` — 앱·Steam 차단 포함), 친구 캣톡 OFF(`off`), 이미 응답 대기(`busy`), 종료 중(`closed`), 명령 큐 가득(`queue_full`)이면 거절한다. 사유는 진단 로그 `invite_request{action,ok,reason}`에만 남고 렌더러에는 `request_failed`로 접힌다(`invite_unavailable`은 허용 목록 밖, §8). 통과하면 worker 명령 `invite:{op:'send',to}`(§6). 결과는 비동기 — 다음 view의 `friends[].waiting`(응답·30초 만료·취소까지 true)·`seen`(상대가 봄). 렌더러는 누른 행을 30초 동안 로컬로 잠근다(응답 대기가 실렸다 내려가면 바로 풂, 2026-12-07) |
| `friend_join` | `friend` | `{ok:true}` | `request_failed` | Cat-Talk 추가(친구 초대). 드로어 친구 목록 [참가]. 대상이 목록에 있고(`target`) 다른 로비에 있어 그 로비 ID를 알 때(`joinable`, 아니면 `no_lobby`)만. worker 명령 `invite:{op:'join',friend}` → 입장 전 로비 확인(§10)을 통과하면 사이드카가 main에 `open_join`을 보내고, 실패하면 다음 view의 `invite_join_failed` |
| `invite_answer` | `nonces,answer` | `{ok:true}` | `request_failed` | Cat-Talk 추가(친구 초대, 2026-12-07 카드 답). 받은 초대 카드 [참가]·[거절] — 카드 = 같은 로비 초대 묶음. `nonces`(1~64개, 중복 없음)가 전부 지금 view의 `invites`에 있어야 하고(`gone`) 로비가 같아야 하며(`mixed`) `answer`는 `accept`/`decline`(`bad_answer`). worker 명령 `invite:{op:'answer',nonces,answer}` → 그 초대 전부에 응답하고, 만료 전 `accept`면 입장 전 로비 확인 뒤 한 번만 입장한다 |
| `invite_dismiss` | `nonce` | `{ok:true}`(항상) | — | Cat-Talk 추가(친구 초대). 응답 없이 닫기 — 2026-12-07부터 렌더러는 보내지 않는다(모달 Esc를 없앰, 카드는 참가·거절 전까지 남는다). 사이드카·worker 처리는 남아 있다: 보여 준 초대면 잊고 세션을 10초 뒤 닫고, 보여 주기 전이면 유령으로 두어 만료 때 닫는다(§10) |
| `invite_seen` | `nonce` | `{ok:true}`(항상) | — | Cat-Talk 추가(친구 초대, 2026-12-03 보안 수정). 받은 초대의 가운데 카드가 실제로 1초 넘게 보였다(렌더러 `InviteModal` — 창 보임 `window:shown`·채팅 펼침·드로어/참여자/플리/신고/닉네임 창 없음·이벤트 효과 없음, 가려지면 1초를 처음부터 다시 잰다). 카드의 초대마다 보낸다(아래에 쌓인 카드는 가운데로 올라왔을 때). main이 먼저 창 상태를 보고 안 보이면 사이드카로 넘기지 않는다(§10). 사이드카는 지금 보여 줄 수 있는 초대(차단 제외·worker 상태 신선)면 초대마다 한 번 worker 명령 `invite:{op:'shown',nonce}` → 그때 worker가 보낸 쪽에 '받음'(`ack`)을 보낸다(만료·유령이면 보내지 않음) |
| `invite_toast_join` | `id` | `{ok:true}` | `request_failed` | Cat-Talk 추가(2026-12-07 늦은 참가). 만료 토스트 [참가]. `id`가 지금 있는 만료 토스트여야 한다(`gone` — 철회 토스트·차단한 사람 것 제외). worker 명령 `invite:{op:'late_join',lobby,host,toast}` — 로비·초대자는 사이드카가 토스트에 남겨 둔 값만 쓴다. 보낸 쪽에는 응답하지 않는다. 입장 전 로비 확인을 통과해 열리면 그 토스트를 뺀다 |
| `invite_toast_close` | `ids` | `{ok:true}`(항상) | — | Cat-Talk 추가(2026-12-07). 끝난 초대 토스트 닫기 — 묶음은 그 id 전부. 없는 id는 무시한다 |
| `check_updates` | — | `{ok:true}` | — | |
| `restart_update` | — | `{ok:true}` / `{ok:false,reason}` | — | reason: `auto_merge`·`unavailable`·`storage`·`sending` |
| `update_permission` | `allowed` | `{ok:true}` / `{error:update_permission_failed}` | — | |
| `legal` | `document` | `{ok:true}` | `invalid_document`·`legal_unavailable` | document: `privacy`/`licenses`/`chromium`/`sources`. 네이티브 `QDialog` → Electron 재설계 |
| `merge_connect` | — | `{ok:bool}` | — | 합성 연결(게임 프로세스 모듈 로드). §4 |
| `merge_start` | `limit` | `{ok,auto_merge}` | `invalid_merge_limit` | 사용자 명시 시작. limit 1..2^53-1 |
| `merge_stop` | — | `{ok,auto_merge}` | — | |
| `merge_acknowledge` | — | `{ok,auto_merge}` | — | `unknown` 상태 사용자 확인 |
| `merge_maximum` | — | `{ok,limit,auto_merge}` | — | 가능 최대치 조회. 입력 안 보냄 |
| `merge_group` | `group` | `{ok,auto_merge}` | — | group: `cosmetics`/`emotes` |

**전역 에러 처리(`Controller.request`):** 위 화이트리스트 외 `ValueError/TypeError/KeyError/queue.Full` → `request_failed`. SQLite/OS 오류 → `storage_failed`. 요청 원문 32KB 초과 → `request_too_large`. 네이티브 예외 메시지·경로는 렌더러로 넘기지 않는다.

---

## 3. `view` 응답 객체

`service.view()` 반환 + `Controller.dispatch('view')` 추가분. 렌더러 UI 전체가 이것으로 재구성된다.

**연결·컨텍스트**
- `context` `{account,lobby,generation}`, `state`(checking/…/ready), `notice`, `game_build`
- `connected`, `lobby_verified`, `can_send`
- Cat-Talk 1.0.8(우아한 저하): `degraded[]` = 멈춘 게이트(`chat_send` — T1 채팅 프로토콜 지문을 모름, 받기는 계속 / `avatars` — T2 프로필 지문을 모름, 이름+기본 고양이). 렌더러는 소프트 배너로 알리고 연결은 유지한다. `can_command` = 로비 확인됨 — Cat Talk 명령(경고·칭찬·플리, T0)은 `can_send`가 false여도 된다(입력창은 이것으로 연다). 로비는 Steam에서 찾는다(worker 상태 `lobby_source`: presence/registry/callback/friends — 진단 로그에만). worker는 더 이상 `unsupported_game_build`로 연결을 멈추지 않는다(지문은 기능별 판정, `sidecar/compat/contract.json` schema 2). 연결을 멈추는 경우는 게임의 `steam_api64.dll`에 필요한 함수가 없을 때(`steam_api_unsupported`)뿐이다
- Cat-Talk 1.0.8(② 원격 호환성 데이터, [compat-manifest.md](compat-manifest.md)): worker 상태의 `unknown[]`(계약에 없는 기능)을 사이드카가 main에 `{"event":"compat_status","build":"<빌드>","unknown":[…],"degraded":[…]}`로 알린다(판정이 끝난 ready·no_lobby 상태만, 바뀔 때만 — 계정·로비 없음). main은 `unknown`이 있으면 서명된 원격 매니페스트를 즉시·백오프로 받고, 유효 계약이 바뀌면 사이드카에 `{action:"reload_compat"}` → `{ok:true}`를 보내 worker만 교체한다(재설치·앱 재시작 없음, 대화 기록 유지). T1·T2 소프트 배너는 '곧 자동으로 복구됩니다', T3 배너만 Cat Talk 업데이트를 안내한다

**메시지·방**
- `messages[]`: `{seq,id,session,account,lobby,sender,name,body,received,own,status,echo,kind?,unsaved?}` — `kind`는 `chat`/`member_joined`/`member_left`(프레즌스), `unsaved:true`는 아직 미저장(휘발 버퍼)
- `has_more,has_newer,latest_seq,unseen,unseen_seq`, `lobby`
- `rooms[]`: `{lobby,started,name,segments}` — 사이드바 로비 목록(§5에서 세션 한정으로 축소)
- `draft`, `volatile_peer_ids[]`
- `last_speaker{id,sender,name,own}` 또는 `null` — Cat-Talk 추가(1.0.10 플로팅 아바타). 이 로비 대화 목록에 보이는 마지막 채팅(입퇴장·야옹 제외)의 메시지 id·발화자·그 메시지에 남은 이름·내 메시지 여부. 범위는 `message_page`와 같다(보관 기한, 앱 차단 목록을 읽었으면 그것으로 빼고 아니면 허용 목록, Steam 차단도 뺌 — `VolatileStore.last_chat`). 저장 못 한 메시지(`volatile`) 중 마지막 저장 행보다 뒤인 것이 있으면 그것. 검색어·`limit`·`before`/`start`와 무관하게 매 응답에 싣는다(검색 중에도 갱신). 대화가 없거나 계정·로비가 없으면 `null`

**프로필·참여자·차단**
- `profiles{uid:{name,avatar_id,…}}`(허용된 발신자+본인), `participants{uid:{…,blocked}}` — Cat-Talk은 data URI 대신 `avatar_id`를 싣는다(폴링 크기). 아바타가 없으면 키가 없다
- `avatar_stage`(`disabled`/`loading`/`ready`/`unavailable`), `avatar_error` — Cat-Talk 추가
- `default_avatar_id` — Cat-Talk 추가. 게임 기본 고양이(장착 해제 스킨 `Cat`, 모자 없음)를 worker가 1회 렌더한 이미지의 id. `avatars`로 받는다. 렌더러는 아바타 미해결·스킨 변경 중 플레이스홀더로 쓴다. 렌더 전·실패 시 키가 없다
- `profile_targets[]`(Steam 프로필 열기 허용 대상)
- `blocks_ready`, `blocked_users[{steam_id,name}]` — Cat-Talk은 앱 차단 목록(D-033). 렌더러는 `participants`의 `blocked` 멤버를 목록·참여자 수에서 숨기고, 드로어 '차단 목록'에 `blocked_users`(이름은 닉네임 반영)를 보여 준다. `blocks_ready`가 false면(목록 읽기 실패) 업스트림이 상대 대화를 보류한다
- Cat-Talk Steam 차단(D-033 2단계): worker 글루(`sidecar/steam_relationship.py`)가 멤버 프로필 행에 `steam_blocked`(ISteamFriends `GetFriendRelationship` == 5 `Ignored` — 비친구를 '모든 대화 차단'한 경우, 실측. 1 `Blocked`(deprecated, 친구 요청 무시 직후의 일시 값일 수 있음)와 6 `IgnoredFriend`(친구 차단 — 친구는 앱 차단으로 처리)는 제외)를 붙이고, 사이드카가 그 멤버를 view 전체에서 뺀다 — 지난 대화·입퇴장은 `VolatileStore.message_page`가 앱 차단과 같은 조회 단계에서(`latest_seq`·`has_more`·`has_newer`·`unseen`도 맞음), 나머지는 view 후처리에서 `participants`·`profiles`·`reactions`·`profile_targets`·`volatile_peer_ids`, 그리고 `blocked_users`(= 앱 차단 − 스팀 차단). `service.blocked`(앱 차단)에는 넣지 않으므로 앱에서 풀 수 없고, Steam에서 풀면 다음 프로필 갱신(약 1초)에 돌아온다. 나간 멤버는 마지막 판정을 유지(이번 실행), 계정이 바뀌면 초기화. `incoming_count`에서도 뺀다. `steam_blocked`는 렌더러로 보내지 않는다. 글루는 '모든 대화 차단' 전체 목록도 열거해(`GetFriendCount(k_EFriendFlagIgnored)`·`GetFriendByIndex`, 위와 같게 관계값 5만, 연결돼 있는 동안 1초마다) worker 이벤트 `steam_ignored`로 보낸다 — 게임 고양이 숨김 목록(§9)에만 쓰고, 앱 화면 숨김은 위 멤버별 판정 그대로다(D-040)

**친구·초대(Cat-Talk 추가, 친구 초대 §10)**
- `friends[{id,name,cattalk,lobby,joinable,waiting,seen}]` — 온라인인 Steam 친구(페르소나가 오프라인이 아니거나 Steam이 봉고캣 실행 중으로 알림, 게임 친구 목록과 같은 기준) 중 앱·Steam 차단을 뺀 사람. `name` = Steam 닉네임 우선(앱 닉네임은 렌더러가 입힌다). `cattalk` = 친구 리치 프레즌스 `cattalk` 키가 30초 안에 갱신됨. `lobby` = `mine`(내 로비가 확인됐고 그 친구가 같은 로비이거나 내 멤버 목록에 있음)·`other`·`none`. `joinable` = `other`(로비 ID를 앎 — 공개 설정은 보지 않는다). `waiting` = 내 초대가 응답·만료를 기다림. `seen` = 그 초대에 상대가 '받음'을 보냄(렌더러 '봤어요', 2026-12-07). SteamID순으로 고정해 싣고 보이는 순서(캣톡 ON 먼저 → 표시 이름 가나다)는 렌더러가 정한다. 앱 차단 목록을 못 읽은 회차·worker 상태(`invite_state`)가 15초 넘게 안 온 회차는 빈 목록
- `invites[{nonce,from,name,members,lobby}]` — 답하지 않은 받은 초대(먼저 온 것부터). 차단한 사람의 초대(유령)는 빠진다. 길어도 30초(보낸 쪽 만료 시각과 내 서버 시각+30초 중 이른 쪽)만 실린다. `lobby`(초대한 로비 SteamID64)로 렌더러가 같은 로비 초대를 카드 하나로 묶고 다른 로비 카드는 먼저 온 순서로 쌓는다(2026-12-07)
- `invite_toasts[{id,kind,from,name}]` — Cat-Talk 추가(2026-12-07). 응답 없이 끝난 받은 초대의 상단 지속 토스트(오래된 것부터, 닫을 때까지). `kind` = `expired`(만료 — 렌더러 [참가]로 늦은 참가) / `withdrawn`(초대자 전원 이탈·취소 — 렌더러는 펼쳐 있을 때만 일반 알림 토스트와 같은 4초 동안 보인 뒤 닫고, 접혀 있으면 바로 닫는다). 로비·초대자 ID는 싣지 않는다(사이드카가 늦은 참가용으로만 들고 있다). 차단한 사람 것은 빼고, 차단 목록을 못 읽은 회차는 빈 목록. 계정이 바뀌면 비운다. 사이드카 메모리에만 있고 50개를 넘으면 오래된 것부터 버린다
- `invite_join_failed[code]` — Cat-Talk 추가(2026-12-07). 입장 전 로비 확인 실패 사유(`closed`·`full`·`kicked`·`unchecked`, §10). 검색이 아닐 때 한 번만(받아 가면 비운다)

**설정·상태**
- `theme`,`collapsed`,`language`,`language_preference`,`notifications{notification_flash,notification_toast}`,`reactions_enabled`
- `storage_error`,`revision`(변경 감지용 단조 증가)
- `ui_settings{chat_opacity,presence_notices,clear_cats,auto_open_chest,play_warn,play_praise,play_event}` — Cat-Talk 추가. 읽기 실패 회차에는 키가 없다. `play_warn`(기본 true)은 렌더러만 쓴다 — 꺼지면 내 화면의 옐로카드·공개수배 전단과 내 경고 입력만 멈추고 사이드카 집계·발동·처형 정리는 그대로다. `play_praise`(기본 true, 1.0.9)도 같다 — 꺼지면 내 화면의 칭찬 별 표시·칭찬 도장과 내 칭찬 입력만 멈추고, 경고와는 따로 켜고 끈다('@' 자동완성은 목록 시점에 경고·칭찬을 가를 수 없어 둘 다 꺼졌을 때만 닫는다). `play_event`(기본 true, 1.0.10)도 렌더러만 쓴다 — 꺼지면 대화에 트리거 문구(크리스마스 등 기념일 이벤트)가 와도 내 화면에 이벤트 효과를 띄우지 않는다(효과는 원래 로컬 발동이라 사이드카·다른 사용자와 무관)
- `nicknames{steam_id: name}` — Cat-Talk 추가(D-032). 현재 계정의 표시 이름 덮어쓰기(`set_nickname`). 항상 있다 — 계정이 없거나 비었으면 `{}`, 읽기 실패 회차는 `{}` + `storage_error`. 렌더러는 참여자 목록·채팅 작성자·입퇴장 문구·반응 카드의 이름을 이 값으로 바꾸고, 없으면 Steam 이름을 쓴다
- `warns{steam_id: n}`, `wanted[{id,target}]`, `warn_failed` — Cat-Talk 추가(D-052). `warns` = 대상별 경고 총횟수(로비 전원의 `cattalk.warns` 중 처형 시각 이후 항목의 합, 보이는 멤버만, 0 제외). `wanted` = 총횟수가 3에 닿아 새로 생긴 공개수배(`id` = `로비:대상:처형 시각`, 같은 처형은 한 번, 받아 가면 비운다, 검색 응답에는 없다). `warn_failed` = 지난 view 뒤 실패한 `warn` 쓰기 수(받아 가면 0). 멤버 프로필의 `cattalk_warns`·`cattalk_wanted` 원문은 렌더러로 보내지 않는다
- `praises{steam_id: n}`, `praised[{id,target}]`, `praise_failed` — Cat-Talk 추가(1.0.9 칭찬, `warns`·`wanted`·`warn_failed`의 거울). `praises` = 대상별 칭찬 총횟수(로비 전원의 `cattalk.praise` 중 마지막 도장 발동 시각 이후 항목의 합, 보이는 멤버만, 0 제외). `praised` = 총횟수가 3에 닿아 새로 생긴 칭찬 도장(`id` = `praise:로비:대상:발동 시각` — 공개수배 id와 섞이지 않게 접두를 붙인다, 같은 발동은 한 번, 받아 가면 비운다, 검색 응답에는 없다). `praise_failed` = 지난 view 뒤 실패한 `praise` 쓰기 수(받아 가면 0). 멤버 프로필의 `cattalk_praise`·`cattalk_praised` 원문은 렌더러로 보내지 않는다
- `playlist[{id,by,t}]`, `playlist_mine[id]`, `playlist_added[{id,video,by}]`, `playlist_failed[code]` — Cat-Talk 추가(D-053). `playlist` = 보이는 멤버(지금 로비 멤버 − 앱 차단 − Steam 차단, 앱 차단 목록을 못 읽었으면 나만)의 `cattalk.pl` 합집합(같은 영상은 가장 먼저 넣은 하나, 추가 시각순 = 등록순). `playlist_mine` = 내 곡(내가 넣은 순). `playlist_added` = 이미 본 멤버의 목록에 새로 생긴 곡(`id` = `로비:멤버:영상:시각`, 켤 때·로비를 옮길 때·멤버를 처음 볼 때 이미 있던 곡은 기준으로만 삼아 알리지 않는다, 받아 가는 순간 그 사람 목록에 남은 곡만, 받아 가면 비운다, 검색 응답에는 없다). `playlist_failed` = 지난 view 뒤 worker가 거절한 플리 쓰기의 오류 코드(받아 가면 비운다). 멤버 프로필의 `cattalk_pl` 원문은 렌더러로 보내지 않는다
- `translations`(요청 `language`가 현재와 다를 때만, `en`이면 사전)

**추가분(dispatch)**
- `reactions[]`(요청에 `reactions`가 있을 때): `{id,sender,kind,avatar,text,image,expires_in_ms}` — TTL 기반 1회성, 가져가면 비워짐
- `update{…,can_restart,merge_deferred}` — 업데이트 스냅샷
- `auto_merge{…§4 스냅샷…, connection?{state,error,can_connect}}`
- `notification_status{…}`

---

## 4. 자동 합성(auto_merge) 계약

게임 프로세스에 모듈을 로드해 **게임의 원본 중복선택·Merge 함수를 호출**한다(디스크 파일 무수정). 선택 알고리즘·교환 호출은 어댑터가 담당하고, `AutoMerge`는 세션 한정 상태 머신이다.

**스냅샷 필드(`auto_merge`)**
`state,reason,active,can_change_group,available_exchanges,exchange_group,can_start,can_stop,unresolved,completed,limit,pending,category,favorites_allowed,events_excluded,revision`

**상태(state)**: 활성 `arming→preparing→selecting→merging→waiting→stopping` / 종결 `completed·stopped·failed·unknown` / 그 외 `idle·blocked`.
**연결 스냅샷(`auto_merge.connection`)**: `{state,error,can_connect}`.

**중요 불변식**
- `blocks_restart = active || unresolved` → 합성 진행·미해결 중엔 앱 업데이트 재시작을 막는다(`restart_update`가 `reason:'auto_merge'` 반환).
- `limit`은 정수 그대로 전송(2^53-1 상한, QWebChannel/JS 정확 정수).
- `unknown`(결과 미확인)은 자동 재시도하지 않는다. 사용자가 `merge_acknowledge`로만 종결.
- 읽기 전용/오프라인이면 `UnavailableGameUI`로 대체되어 입력을 거부한다.

> **상자 자동 오픈(인앱, A) 경계**: 자동 합성은 위처럼 **사이드카 내부**(인-프로세스)다. 상자 자동 오픈은 게임 디스크를 패치하므로 이 사이드카 계약에 들어오지 않고, **Electron main**이 앱 내 기능으로 맡는다. 패처(`tools/auto_chest/`) 실행·게임 종료/재실행·백업/복원·플래그 파일을 main이 처리하고, 렌더러와는 `chest:*` IPC로 통신한다(§9). 사이드카와 공유하는 것은 설정 `auto_open_chest`뿐이다. Cat-Talk의 연결 판정은 패치된 게임도 허용한다(실측: 패치 상태에서 정상 연결).

---

## 5. store — 휘발/영속 분할 (Cat-Talk 확정 모델)

원본은 단일 `history.sqlite3`에 7개 테이블 + `timeline` TEMP 뷰. Cat-Talk은 **채팅 휘발 / 설정만 영속**으로 분할하고(decisions D-003), 차단 목록은 settings 안에 계정별 키로 영속한다(D-033 — D-009의 무력화를 대체).

| 테이블 | 내용 | Cat-Talk 처분 |
|---|---|---|
| `sessions` | 세션 경계 | **휘발** |
| `messages` | 채팅 | **휘발** |
| `receipts` | 자기-에코 중복제거(→messages CASCADE) | **휘발** |
| `drafts` | 로비별 초안 | **휘발**(종료 시 삭제 확정) |
| `presence_events` | 입·퇴장(→sessions CASCADE) | **휘발** |
| `settings` | theme/collapsed/language/reactions_enabled/알림 + Cat-Talk 드로어 설정(`chat_opacity`·`presence_notices`·`clear_cats`·`auto_open_chest`) | **영속(디스크, `settings.sqlite3`)** |
| `blocked_users` | 계정별 채팅 차단 목록 | **테이블은 안 씀** — `blocked_users()`·`set_blocked()`를 `settings`의 `blocked:<account>` 키(`{steam_id: name}`)로 돌려 **영속**(D-033). 같은 settings에 닉네임 `nicknames:<account>`(D-032)도 있다 |

**설정 저장 역할 분리:** 앱 설정은 `settings.sqlite3`(사이드카), 창 배치(도크·높이·작업표시줄 숨김·모니터 번호, 1.0.10부터 플로팅 아바타 켜짐 `floating`·위치 `floatingPos{display,rx,ry}`)는 `window-state.json`(Electron main)에 둔다. 플로팅 위치는 드래그로 옮겼을 때만 저장하며, 원형이 있는 디스플레이 번호와 작업영역 안 비율(0~1, 원형이 움직일 수 있는 범위 기준)이다. 그 번호 디스플레이가 없으면 기본 위치(메인창 디스플레이의 반대편 하단, 작업영역 끝에서 24 DIP 안쪽). 모니터 번호는 `screen.getAllDisplays()`를 `bounds.x`(같으면 `bounds.y`) 오름차순으로 센 순번(1부터, `electron/displays.js`)이고 드로어 '디스플레이 선택' 버튼·[식별] 오버레이 번호와 같다. 저장하는 번호는 사용자가 고른 모니터뿐이다 — 드로어 버튼, 창을 직접 옮긴 경우(Win+Shift+방향키 등), 옛 파일 이어받기. 창 위치로 다시 판정하는 재도크(디스플레이 추가/제거/배치 변경, 채팅 위치·높이 변경, 창이 있던 모니터 제거 뒤 주 모니터 이동)는 저장값을 바꾸지 않는다. 다음 실행 때 그 번호 모니터가 없으면 주 모니터로 폴백하되 저장값은 그대로 두고, 번호가 없는 옛 파일(≤1.0.5의 `display{id,bounds}`)은 첫 실행 1회만 그 값으로 찾는다. 창 배치는 창 생성 전에 필요해 사이드카를 기다릴 수 없고, 두 저장소가 같은 키를 갖지 않는다. **폴더(D-041):** 둘 다 데이터 폴더 `%LOCALAPPDATA%\CatTalk`에 있다(패처 백업 `auto_chest\`·토스트 아이콘도 같은 곳). main이 폴더를 정해 사이드카 실행 환경 `CATTALK_DATA`로 넘기고, 사이드카는 그 값이 없을 때(단독 실행)만 같은 기본값을 쓴다. Electron 사용자 폴더는 `%APPDATA%\Cat Talk`(productName)로 고정해 dev와 설치본이 단일 실행 잠금을 공유한다. 옛 폴더(`CatTalk-dev`·`cat-talk`)는 옮기지 않는다. 렌더러는 시작 시 첫 `view`로 앱 설정을 1회 받고, 이후 변경은 `setting`으로 저장만 한다.

**구현: `sidecar/volatile_store.py`의 `VolatileStore(Store)` 글루.** upstream `Store`를 상속해 부모 연결을 `:memory:`로 연다 — 7개 테이블과 `timeline` 뷰가 전부 메모리 DB에 생기고(빈 `blocked_users` 포함), FK(messages→sessions, receipts→messages, presence_events→sessions)도 그 안에서 성립한다. `setting()`만 별도 디스크 연결(`settings.sqlite3`)로 돌리고, 차단 목록 두 메서드도 그 settings를 쓴다(D-033). `message_page()`는 사이드카가 채우는 `hidden_senders`(Steam 차단, D-033 2단계)를 앱 차단(`blocked`)에 합쳐 조회한다(`blocked`가 None이면 그대로). `store.py`는 수정하지 않는다(D-009) — upstream 스키마·메서드가 바뀌면 이 글루를 함께 점검한다.

**무의미해지는 것(코드는 upstream 그대로 둠)**
- `RETENTION_SECONDS`·`prune()`·60초 주기 프루닝: 매 실행 빈 메모리 DB라 지울 것이 사실상 없다.
- 시작 시 `pending→unknown`, 열린 세션 `app_interrupted` 복구: 재시작 간 이어붙일 기록이 없다.
- `view`의 검색·`rooms`(사이드바 로비 목록)은 **이번 실행 세션 한정**으로 축소(의도된 동작).

**프라이버시:** 채팅·초안이 디스크에 안 닿는다. 렌더러는 원본처럼 **off-the-record**(localStorage/캐시 비영속)를 Electron에서도 유지 — `webPreferences`에서 채팅 영속 경로를 만들지 않는다.

---

## 6. 워커 이벤트 (controller ↔ worker, 내부 사이드카)

렌더러는 이걸 직접 받지 않는다. 워커가 큐로 올리면 controller가 service에 반영하고, 렌더러는 다음 `view`에서 본다.

| event.type | 처리 | 페이로드(관찰된 키) |
|---|---|---|
| `state` | `service.update` | `account,lobby,generation,connected,lobby_verified,send_enabled,members[],profiles{},name,notice,game_build,build_fingerprint` |
| `message` | `service.receive` → 알림 | `id,context{account,lobby,generation},sender,text,received` |
| `reaction` | `service.receive_reaction` | `id,sender,kind('meow'/'emote'),avatar,text,image,observed,context` |
| `result` | `service.result`, 채팅이면 사이드카 진단 `chat_result` | `id,status('accepted'/'failed'/'unknown')`, `detail`(진단 전용, 2026-12-28 — 채팅 보내기만 채우고 경고·초대 명령은 빈 값): `reason`(worker가 멈춘 곳: `sent`·`steam_false`(SendLobbyChatMsg가 false)·`interval`(직전 시도 1초 안)·`stale`(큐에서 2초 초과)·`read_only`·`unverified`·`send_disabled`·`identity_changed`·`context_changed`·`left_lobby`·`account_changed`·`game_gone`·`exception`(→ unknown)·`logged_off`), `own_60s`(최근 60초 동안 Steam이 되돌려 준 내 계정의 로비 채팅 수 — 게임의 탭 신호 등 다른 프로세스가 보낸 것 포함, Steam의 계정당 송신 한도를 함께 쓴다), `since_ok`(이 worker가 마지막으로 보낸 뒤 초), `gap`·`age`(interval·stale의 초). 같은 로비 P2P 채팅(2026-12-28, §10): `via`(전해진 길 `lobby`·`p2p`·`none`), `p2p_peers`(P2P 채팅을 받는 같은 로비 캣톡 사용자 수), `p2p_sent`(그중 보내기가 접수된 수), `p2p_acks`·`ack_ms`(받음을 기다린 글의 받음 수·첫 받음까지 ms). 로비 채팅이 못 나가고 P2P를 보낸 글은 worker 루프가 결과를 내지 않고(글루의 `send`가 `None`) 글루가 받음이 오거나 3초가 지난 뒤 같은 모양으로 낸다. 본문·계정·로비는 싣지 않는다 |
| `default_avatar` | 사이드카 보관(LRU 밖) → `view.default_avatar_id` | `avatar`(PNG data URI) — Cat-Talk 글루(`sidecar/default_avatar.py`)가 보낸다 |
| `steam_ignored` | 사이드카 보관 → 게임 고양이 숨김 목록(§9, D-040) | `account`, `ids`(Steam '모든 대화 차단' 전체 SteamID64 정렬, 열거 실패면 `null`) — Cat-Talk 글루(`sidecar/steam_relationship.py`)가 Steam 세션의 첫 열거와 목록이 바뀔 때 보낸다 |
| `steam_released` | 사이드카가 그 worker를 끝내고 새 worker를 띄운다(아래) | 없음 — 교체 요청. worker(`bongo_chat/worker.py`, 1.0.9)가 Steam을 초기화한 적이 있는 프로세스에서 게임이 꺼졌을 때만 Steam을 닫은 뒤 보낸다 |
| `invite_state` | 사이드카 보관(`sidecar/invite_view.py` `InviteView`) → `view.friends`·`invites` | `account`, `friends[{id,name,status('on'/'stale'/'off'),lobby}]`, `incoming[{nonce,from,name,members,exp,lobby}]`(화면에서 버린 유령 제외), `outgoing[{to,nonce,seen}]`(응답 대기만) — Cat-Talk 글루(`sidecar/steam_invite.py`, §10)가 바뀔 때와 5초마다 보낸다 |
| `join_open` | 사이드카 → main `open_join` 알림(§10), `toast`가 있으면 그 토스트를 뺀다 | `uri`(`steam://joinlobby/3419430/<로비>/<친구>`), `toast`(늦은 참가면 토스트 id, 아니면 `null`) — 글루가 입장 전 로비 확인을 통과한 뒤 보낸다 |
| `join_failed` | 사이드카 보관 → `view.invite_join_failed`(한 번) | `reason`(`closed`·`full`·`kicked`·`unchecked`), `source`(`invite`·`list`·`late`), `toast` — 입장 전 로비 확인 실패(2026-12-07) |
| `invite_ended` | 사이드카 보관 → `view.invite_toasts` | `kind`(`expired`·`withdrawn`), `nonce`, `from`, `name`, `lobby`, `host`, `members` — 응답 없이 끝난 받은 초대로 그 로비 카드가 끝났을 때(같은 로비에 다른 초대가 남으면 올리지 않음, 유령은 올리지 않음, 2026-12-07) |

**commands(controller→worker)**: `{type:'send',id,text,context}`, `{type:'refresh'}`.
Cat-Talk 경고(D-052): `{type:'send', id:'cattalk-…', cattalk:{op:'warn',target} | {op:'consume',target,when}, context, queued}` — worker 글루(`sidecar/steam_warns.py`)가 `LiveConnection.send`를 감싸 `cattalk` 필드가 있는 명령만 가로채 내 멤버 데이터를 쓴다(쓰기 직전 Steam에서 내 현재 값을 다시 읽어 고친다, 연결 대상이 명령과 다르거나 대상이 멤버가 아니면 `failed`). 결과는 같은 `result` 이벤트로 오고 사이드카가 id 접두로 채팅 결과와 가른다. 같은 글루가 멤버 프로필에 `cattalk_warns`·`cattalk_wanted` 원문(`GetLobbyMemberData`)을 싣는다. Cat-Talk 칭찬(1.0.9)도 같은 길이다: `cattalk:{op:'praise',target} | {op:'praise_consume',target,when}` — 경고와 쓰는 키만 다르고(`cattalk.praise`·`cattalk.praised`), 대상이 나 자신이면 `failed`로 거절하며, 프로필에 `cattalk_praise`·`cattalk_praised` 원문을 싣는다. Cat-Talk 플리(D-053)도 같은 길이다: `cattalk:{op:'pl_add'|'pl_remove', id}` — 내 `cattalk.pl`을 다시 읽어 고친다(로비 전체 중복은 차단을 아는 사이드카가 미리 보고, 글루는 내 목록의 10개 상한·중복만 본다). 결과 상태는 `accepted`·`failed`·`pl_full`·`pl_exists`이고, 프로필에 `cattalk_pl` 원문을 싣는다. **재입장 복원**: 사이드카가 `계정:로비 ID`별로 내 곡을 앱 실행 중 메모리에만 기억하고(디스크에 쓰지 않음, 지운 곡은 기억에서도 빠짐), 같은 로비에 다시 들어왔는데 Steam이 내 `cattalk.pl`을 빈 값으로 주면 `cattalk:{op:'pl_restore', entries:[[영상, 원래 시각], …]}`을 보낸다. 글루는 지금 내 값이 비었을 때만 그대로 쓴다(아니면 `accepted`로 건너뜀). 다른 로비 ID에서는 복원하지 않고, 복원이 늦거나 실패해도 기억은 다음 재입장까지 남는다(입장마다 최대 3번 시도). 추가 알림은 멤버가 로비에 (다시) 보인 뒤 10초 안에 생긴 곡이면 띄우지 않는다(복원으로 다시 올라온 곡 — 내 화면·남의 화면 모두). **플리 멤버 데이터**: `cattalk.pl` = `[["<영상 ID 11자>", 추가한 Steam 서버 시각(초)], …]`(최대 10개, URL·제목 없음 — 남이 쓴 값은 영상 ID 모양만 받고 여는 URL은 main이 ID로 다시 만든다). 제목은 main이 oEmbed → 영상 페이지 `og:title`로 조회해 이번 실행 동안 메모리에만 두고(`playlist:title`), 재생은 main이 외부 브라우저로 연다(`playlist:open` — 1개 = `watch?v=ID`, 여러 개 = `watch_videos` 임시 재생목록 — YouTube가 50개까지만 받아 50곡 이하면 전체 등록순, 넘으면 누를 때마다 랜덤 50곡을 무작위 순서로, 임시 재생목록으로 넘기지 않으면 첫 곡 단일). 링크는 영상 ID가 있으면(`v=`·youtu.be 경로·`/shorts/`) `list=` 등 부가 파라미터를 무시하고 받고, 순수 재생목록·앨범(`v=` 없는 `list=`, `/playlist`, `/browse/…`)만 거절한다.

**경고 멤버 데이터(D-052)**: `cattalk.warns` = `{"<대상 SteamID64>": [내 경고 수, 마지막 경고의 Steam 서버 시각(초, ISteamUtils::GetServerRealTime)]}`, `cattalk.wanted` = `{"<대상>": 처형 시각}`(최근 64개). 각자 자기 데이터만 쓴다(SetLobbyMemberData). 처형 시각 = 로비 전원 `wanted[대상]`의 최댓값, 그보다 오래된 경고는 모두가 셈에서 뺀다. 총횟수가 3에 닿으면 처형 시각 T = 유효 경고의 최신 시각(데이터만으로 정해져 클라이언트마다 같다) — 기여자는 자기 항목을 지우고 `wanted[대상]=T`를 남긴다. 그때 Cat Talk을 꺼 둔 기여자의 항목은 T 이전이라 무시되고, 그 사람이 다시 켜면 자기 옛 항목을 정리한다. 바닐라 게임은 이 키를 읽지 않는다(멤버 데이터가 바뀌면 그 멤버 고양이 외형만 다시 적용 — `CatCosmeticsMultiplayer.OnLobbyDataUpdate`).
**칭찬 멤버 데이터(1.0.9)**: `cattalk.praise` = `{"<대상 SteamID64>": [내 칭찬 수, 마지막 칭찬의 Steam 서버 시각(초)]}`, `cattalk.praised` = `{"<대상>": 도장 발동 시각}`(최근 64개). 경고 멤버 데이터와 같은 규칙이다(같은 해석·쓰기 함수, 집계는 `sidecar/play_tally.py`의 `PlayTally`를 경고와 함께 쓴다) — 총횟수가 3에 닿으면 발동 시각 T = 유효 칭찬의 최신 시각, 기여자는 자기 항목을 지우고 `praised[대상]=T`를 남기며, 늦게 본 클라이언트도 이 표식으로 도장을 띄운다. 경고와 달리 자기 자신에게는 쓰지 않는다.
**친구 초대 명령(Cat-Talk 추가, §10)**: `{type:'send', id:'invite-…', invite:{op:'send',to} | {op:'join',friend} | {op:'answer',nonces,answer} | {op:'late_join',lobby,host,toast} | {op:'shown',nonce} | {op:'drop',nonce} | {op:'dismiss',nonce}, queued}` — 글루가 `LiveConnection.send`를 감싸 `invite` 필드가 있는 명령만 가로챈다(채팅·`cattalk` 쓰기와 같은 큐). `send`·`join`·`answer`·`late_join`은 렌더러 요청(§2 — `late_join`은 `invite_toast_join`)을, `shown`·`dismiss`는 `invite_seen`·`invite_dismiss`를 사이드카가 검증해 만들고, `drop`은 앱·Steam 차단한 사람의 받은 초대에 사이드카가 스스로 보낸다. 명령을 큐에 넣지 못하면 그 결정을 잊고 다음 기회에 다시 정한다. 같은 길로 `invite:{op:'blocks', account, ids}`(2026-12-28 — 같은 로비 P2P 채팅이 차단한 사람의 글을 받지 않게, §10): 사이드카가 지금 계정의 앱 차단 목록(SteamID64 정렬)을 그 목록이 바뀔 때와 새 worker를 띄운 뒤에만 보낸다(목록을 못 읽었으면 보내지 않고, 큐가 차면 다음 poll에). Steam 차단은 worker가 직접 본다.
**큐 사양**: commands `maxsize=64`, events `maxsize=2048`, `stop`은 Event(worker마다 새로). spawn 컨텍스트.

**worker 교체·재시작(Cat-Talk)**: Steam은 앱(3419430)을 프로세스 단위로 추적해, worker가 SteamAPI_Shutdown을 불러도 그 프로세스가 살아 있는 한 Bongo Cat을 '실행 중'(`HKCU\Software\Valve\Steam\Apps\3419430\Running=1`)으로 유지한다 — 게임을 꺼도 Steam에서 다시 실행하면 '이미 실행 중'으로 막혔다(D-019 실측). 그래서 Steam을 초기화한 적이 있는 worker는 게임이 꺼지면 연결 끊김 `state`를 보내고(보내던 메시지는 거기서 `unknown`으로 정리) Steam을 닫은 뒤 `steam_released`로 교체를 요청하고, 사이드카는 그 worker의 `stop`을 걸어 끝내고(5초 안에 안 끝나면 terminate → 실제 종료 확인, 남으면 기다림을 늘려 최대 3번 → 큐 교체) 새 worker를 띄운다. 새 worker는 게임을 찾기 전에는 Steam을 초기화하지 않아, 게임이 꺼져 있는 동안 Steam 등록이 없다. 사이드카·store는 그대로라 대화 기록이 남는다. 교체가 아닌 worker 종료(크래시·강제 종료)는 지금처럼 `worker_stopped`를 알리고 3초 뒤 새 worker를 띄운다(업스트림은 앱 재시작이 필요했다).

**worker 생명주기(1.0.9, D-057)**: ① Steam이 서버와 끊겨 로그오프된 동안(`BLoggedOn` 거짓 — 알림 `steam_unavailable`)은 교체하지 않는다. 같은 프로세스·Steam 세션으로 1초마다 로그온 여부만 확인하고(새 프로세스·FeatureProbe·Steam 재초기화 없음, 쌓인 보내기 명령은 `failed`), 다시 로그온하면 새 generation으로 이어 간다. 1.0.3~1.0.8은 이때 0.5초마다 worker를 갈아 2026-11-18 21분 장애 동안 2,255개를 띄웠다. Steam 클라이언트 프로세스 자체가 끝나면(재시작) 그 세션만 같은 프로세스에서 다시 초기화하고, 게임이 켜진 채 난 그 밖의 오류도 같은 프로세스에서 3초 뒤 다시 시도한다. ② 안전망: 60초 안에 이미 3번 다시 띄웠으면 다음은 5→10→20→40→60초(최대 60초) 뒤에 띄우고, worker가 60초 살아 있으면 처음으로 돌린다. ③ 고아 방지: 사이드카가 worker를 띄운 직후 자기 Job Object(KILL_ON_JOB_CLOSE)에 넣어, 사이드카가 어떻게 끝나든(Electron 비정상 종료 때 libuv 잡이 사이드카를 즉시 끝내는 경우 포함) OS가 worker도 끝낸다. worker는 사이드카 프로세스 핸들을 기다리다 사라지면 2초 뒤 스스로 끝나고, 이벤트 큐는 `cancel_join_thread`로 종료 때 멈추지 않는다(전에는 읽는 쪽이 없으면 큐가 찬 뒤 종료 단계에서 영구히 멈췄다). ④ 시작 때 정리: worker PID·시작 시각을 데이터 폴더 `workers.json`에 적고, 다음 시작 때 주인 사이드카가 없는 기록의 프로세스만 끝낸다. 설치본은 1.0.8 이하가 남긴 고아도 시그니처(같은 실행 파일 + `--multiprocessing-fork` + 부모 없음)로 끝낸다. 개발 실행은 기록으로만. ⑤ 설치 프로그램(`scripts/installer.nsh` customInit → `scripts/installer/reap-orphan-workers.ps1`)도 파일을 풀기 전에 같은 시그니처의 고아만 끝낸다(자동 업데이트 포함 — electron-builder 기본 검사는 부모가 앱이면 건너뛴다).

---

## 7. Electron 전환 시 재설계 지점 (네이티브 의존)

원본이 Qt/Win 네이티브에 직접 붙은 부분. 포팅에서 각각 대체 필요.

| 원본 | 대체 |
|---|---|
| `QDesktopServices.openUrl`(Steam 프로필) | `shell.openExternal(steamUri)` |
| `QDialog`+`QTextBrowser`(legal 문서) | 렌더러 모달 또는 별도 BrowserWindow |
| `QLockFile`(단일 인스턴스) | `app.requestSingleInstanceLock()` |
| OTR `QWebEngineProfile`(채팅 비영속) | `webPreferences`로 채팅 영속 금지 + 파일 접근 화이트리스트 |
| `WindowsToast`(WinRT, 고정 AUMID) | Electron `Notification` + AUMID(`CatTalk.Desktop`, 표시 이름·아이콘은 시작 시 `HKCU\Software\Classes\AppUserModelId`에 등록). 렌더러가 `view.incoming_count`(Cat-Talk 추가 필드) 증가로 안 읽은 수를 세어 `alert:unread`로 main에 넘기고, 다시 보면 0을 보낸다. 작업표시줄은 `setOverlayIcon` 숫자 배지, 아이콘 숨김이면 트레이 빨간 점 |
| `QWebEngineUrlRequestInterceptor`(file/qrc 화이트리스트) | Electron `webRequest`/CSP로 로컬 자원만 허용 |
| `QTimer`(100ms poll, 600ms view) | main 루프/렌더러 `setInterval` |

---

## 8. 에러 코드 목록

렌더러로 통과되는 코드: `connection_changed`, `development_limit_50`, `control_character`, `storage_failed_before_send`, `legal_unavailable`, `invalid_steam_id`, `steam_profile_unavailable`, `steam_profile_failed`, `block_unavailable`.
`invalid_query`, `invalid_setting`, `account_changed`, `invalid_merge_limit`, `request_too_large`, `invalid_nickname`(Cat-Talk), `resend_unavailable`(Cat-Talk), `invite_unavailable`(Cat-Talk 친구 초대 — 거절 사유는 진단 로그 `invite_request`에만) → `request_failed`로 접힘(내부에선 발생하지만 렌더러로 나가지 않음).
그 외 전부 → `request_failed`. SQLite/OS → `storage_failed`. `update_permission` 실패 → `{error:update_permission_failed}`.
Cat-Talk 전송 계층 추가 코드: `not_wired`(사이드카 미배선 액션), `bridge_down`(main↔사이드카 전송 실패).
Cat-Talk main 추가 코드: `steam_trade_failed`(교환 요청 URI 형식 재확인 또는 `shell.openExternal` 실패. 사이드카 허용 목록과 무관하게 main이 만든다).

---

## 9. 상자 자동 오픈 IPC (Cat-Talk 추가, 사이드카 밖)

렌더러 ↔ Electron main. 패처 실행·게임 종료/재실행·백업/복원·플래그는 main이 맡는다(`electron/auto-chest.js`, 패처 `tools/auto_chest/`).

| 채널 | 방향 | 내용 |
|---|---|---|
| `chest:status(wanted)` | invoke | `{state, reason?, transparent?, restorable?}`. 판정만 한다(쓰기 없음). `wanted`는 설정이 켜진 기능이 있는지. `restorable`은 원본 복원 제안 대상(D-038) |
| `chest:enable()` | invoke | 설치돼 있으면 플래그만 생성. 아니면 사전 점검 → 카운트다운 → 설치. `{ok, reason?, rolledBack?}` |
| `chest:disable()` | invoke | 플래그 삭제 |
| `chest:reapply()` | invoke | 재적용 토스트의 [재시작]. 사전 점검을 통과하면 카운트다운 없이 바로 설치 흐름. 재적용이 필요한 상태가 아니면 아무것도 하지 않는다. 토스트 [X]는 `chest:disable` + 설정 끄기 |
| `chest:restore()` | invoke | 원본 복원 토스트의 [원본 복원](D-038). 패치본이고 패치를 쓰는 기능이 없을 때만. 버전 확인(백업 SHA + verify) → 게임이 켜져 있으면 카운트다운 → 종료 → 복원 → 재실행, 꺼져 있으면 복원만. `{ok, reason?, restored?}` |
| `chest:cancel` | send | 카운트다운 취소(설치·복원·게임 재시작 공통) |
| `chest:progress` | main → 렌더러 | `{phase, seconds?, reason?, rolledBack?, restored?, action?}`. `action`이 `'restore'`면 원본 복원, `'restart'`·`'launch'`면 게임 재시작·실행 진행 |
| `chest:changed` | main → 렌더러 | 숨김 목록이 바뀌었음(원본 복원 제안 판정이 바뀔 수 있음). 렌더러는 `chest:status`를 다시 부른다 |
| `game:status()` | invoke | `{found, running}` — 드로어 게임 버튼 문구('게임 재시작'·'게임 실행'). 드로어가 열려 있는 동안 3초마다 묻는다 |
| `game:restart()` | invoke | 누른 순간 게임이 켜져 있으면 재시작: 카운트다운(취소 가능) → 일반 종료 → Steam 해제 대기 → `steam://rungameid` → 기동 확인. 꺼져 있으면 실행: Steam 해제 대기 → 실행 → 기동 확인. 사이드카(worker)는 건드리지 않는다(위 §6 worker 교체가 Steam을 푼다). 설치·복원과 겹치면 `busy`. `{ok, reason?}` |

- `state`: `not_installed`·`on`·`off`·`incompatible`·`needs_reapply`·`installing`·`restoring`·`no_game`·`error`·`patcher_mismatch`.
  - 원본 복원 제안(D-038): `restorable` = 패치본(이전 세트·경로가 바뀐 것 포함) + 설정 OFF + 기능 플래그 없음 + 게임 고양이 숨김 목록(사이드카 알림)이 빔. 목록에 Steam 차단 전체가 들어가므로 '빔' = 앱 차단도 Steam 차단도 하나도 없음이다(D-040. 전체 목록 열거에 실패한 실행에서는 이번 실행에서 만난 Steam 차단만 반영된다). 목록을 이번 실행에서 아직 모르면 `false`. 복원 때 백업이 지금 DLL의 원본이 아니면(게임 업데이트 등) 덮어쓰지 않고 `failed`(`version_mismatch`) — 렌더러가 Steam 무결성 확인을 안내한다. 성공하면 기능 플래그와 `CatTalkHidden.ids`를 지운다.
  - `patcher_mismatch`(D-029): 패처가 없거나(`reason: missing`) 앱이 기대하는 규약과 다름(`reason: mismatch`, `version` 명령 없음·값 다름·의존 DLL 누락 포함). 재적용으로는 못 고쳐 켜기·재적용을 막는다(끄기는 허용). prod는 앱 재설치, dev는 `tools/auto_chest/build.ps1`. 렌더러는 설정이 켜져 있으면 '앱 재설치가 필요합니다' 토스트를 띄운다([X] = 이번 실행 동안 숨김).
- `phase`: `checking`·`countdown`·`cancelled`·`stopping_worker`·`closing_game`·`waiting_steam`(게임 재시작·실행만)·`patching`·`restoring`·`launching`·`verifying`·`done`·`failed`.
- 게임 재시작·실행 실패 `reason`: `game_close_failed`(게임이 안 꺼짐 — 게임은 그대로), `steam_still_running`(15초 안에 Steam이 안 풀림 — 재시작이면 켜져 있던 게임을 한 번 다시 실행해 본다, 실행이면 실행하지 않는다), `game_start_failed`(60초 안에 게임 프로세스가 안 뜸).
- 설치 순서: 구조 판정(패처 규약 포함) → 사전 점검(별도 파일에 패치·verify, 재적용이면 원본 백업 SHA도, Cat Talk 연결 호환성 지문이 원본과 같은지) → 카운트다운(켜기만) → 사이드카(worker) 종료 → 게임 종료 → Steam 해제 대기 → 백업(clean일 때만) → 패치·verify → 교체·재검증 → Steam 재실행 → 기동 확인 → 플래그 생성 → 사이드카 재시작. 사전 점검에 실패하면 worker·게임을 건드리지 않고 `failed`(`incompatible`·`preflight_failed`)로 끝난다. 교체 후 실패하면 백업으로 복원한다.
- 설정 저장은 기존 `setting` 액션(`auto_open_chest`)을 그대로 쓴다. 렌더러가 결과가 `ok`일 때만 저장한다.
- 패치 세트 버전(패처 `inspect`의 `patchVersion`, 앱 기대값 `PATCH_VERSION`): 1 = 상자 자동 오픈, 2 = + 투명화(D-028), 3 = + 차단 멤버 고양이 숨김(D-033 3단계), 4 = + 투명화 중 내 고양이 획득 팝업 숨김(D-046), 5 = + 투명화 루트 후크(D-047), 6 = + 투명화 고양이 밖 레이어(화면 효과 레이어 D-059, 로비 고양이 컨테이너·눈덩이 조준 해제 D-060). 세트는 누적이고, 앱 기대값보다 낮은 설치본은 `needs_reapply`(`reason: outdated`)다 — 재적용 한 번(게임 재시작)으로 올라간다. 인자 규약(`cli`)은 2 그대로다.

### 투명화 중 획득 팝업 숨김 (D-046, 패치 세트 4)

- **배경**: 투명화는 고양이마다 하나인 `TranslucentOnHover`의 CanvasGroup 알파를 0으로 만든다. 내 고양이의 획득 팝업(`MainCat/NewItemPopup`)은 그 CanvasGroup(`MainCat/DraggableFrame`) 밖의 형제라 투명화 중에도 보였다(씬 실측). 다른 참여자 고양이의 팝업(`Cat_Multiplayer/NewItemPopup`)은 그 고양이 CanvasGroup 아래라 이미 함께 숨는다(정적 분석 — 실게임 확인 전).
- **게임 훅**: `NewItemPopup.ShowPopup`에서 멀티플레이 전송(`SteamMultiplayer.SendReceivedItem`, 로비 채널 5) 다음, 표시(큐에 넣기·켜기) 앞에 `if (CatTalkTransparent) return;`(2명령, 투명화 세트의 켜짐 상태 필드를 읽는다). 전송 분기도 게이트를 지난다.
- **동작**: 투명화 플래그(`CatTalkTransparent.on`)를 그대로 쓴다 — 별도 파일·설정 없음. 내 고양이의 획득 팝업 전부(상자·교환·프로모·PawPass 등)가 숨고, 다른 참여자 화면의 내 획득 팝업은 그대로다(전송은 게이트 앞). 투명화 중 받은 아이템은 큐에 넣지 않아 끈 뒤 몰아 뜨지 않는다. 켜는 순간 이미 떠 있던 팝업은 끝까지(약 3초) 보인다.
- **연결 호환성 지문**: `ShowPopup`·`SendReceivedItem`은 지문 범위 밖이다(업스트림 `FeatureProbe` 대상 메서드 실측). 전송·수신 경로(`SteamMultiplayer.SendMessageToLobby`, 로비 메시지 버스)는 chat·reactions 지문 범위라 건드리지 않는다.

### 투명화 루트 후크 (D-047, 패치 세트 5)

- **배경**: 내 고양이 투명화 알파는 게임 호버 반투명의 그룹(`MainCat/DraggableFrame`)에만 걸려, 그 형제(잠수 Zzz·하트·선물 이모트 파티클, 오류 창, 키 후킹 경고, `CatPopUps`, 튜토리얼, 이미 뜬 말풍선, 열린 게임 메뉴)가 보였다(씬 전수 실측). 로비 고양이는 그룹이 루트(`Cat_Multiplayer`)라 전부 숨는다.
- **게임 훅**:
  - `TranslucentOnHover.Start`(투명화 블록 앞): `_alpha`가 자기 오브젝트가 아니면(= 내 고양이) 루트(`MainCat`)에 CanvasGroup을 하나 붙인다(`CatTalkRoot`, 직렬화하지 않는 private 필드).
  - `SetTranslucentSmooth`(투명화 블록 다음): 루트 알파 = 목표 알파가 0이면 0, 아니면 1. 게임 목표는 상수(0.1·1)라 0은 투명화 블록만 만든다 — 게임 호버 반투명은 루트에 영향이 없다. 0이면 `EmoteDonut.CatTalkCloseMenu()`로 열린 게임 메뉴(`MenuNew`)를 게임 닫기 버튼과 같은 `ToggleGameObject.SetActive(false)` 경로로 닫는다(메뉴는 클릭 예외라 루트 알파만 내리면 안 보이는데 클릭되는 영역이 된다).
- **그대로 두는 것**: 도넛·말풍선 게이트와 호버 두 곳(커서 거리·Enter 입력으로 보이지 않는 UI가 열리는 것을 막는다), 획득 팝업 게이트(투명화 중 받은 아이템의 큐 적체 방지). 클릭 통과는 종전 레이어 경로다(런타임에 `CanvasGroup.blocksRaycasts`·`interactable` setter가 스트리핑돼 없다).
- **범위 밖**: `MainCat` 밖의 창(이벤트 달력 등 메뉴에서 직접 여는 창).
- **연결 호환성 지문**: `TranslucentOnHover`·`EmoteDonut`·`ToggleGameObject`는 지문 범위 밖이다(업스트림 `FeatureProbe` 대상 메서드 실측). 더하는 것은 `TranslucentOnHover` 인스턴스 필드 하나, `EmoteDonut` 정적 메서드 하나다.

### 투명화 화면 효과 레이어 (D-059, 패치 세트 6)

- **배경**: 게임 빌드 27118265(2026-12-07)부터 이모트가 화면에 남기는 효과 — 로켓(아이템 903, 폭죽) 폭발 `FrameAnimation`과 눈덩이(아이템 1850) 화면 착탄 자국 `Image` — 를 고양이 밖 최상위 레이어 `ScreenEffectsCanvas/ScreenEffects`(`BongoCat.Emotes.ScreenEffects.Instance`)에 만든다. 그전 빌드(27063069까지)는 각각 고양이 안(`EmoteSpawner`, `MainCat/EmoteDonut/SnowballAimer`)이라 루트 그룹을 따라 숨었다. 이 레이어는 로비 고양이 루트 그룹에도 내 고양이 루트 그룹(세트 5)에도 들지 않아 투명화 중에도 보였다. 레이어 오브젝트에는 다른 자식·클릭 판정(GraphicRaycaster)이 없다(씬 실측).
- **게임 훅**:
  - `ScreenEffects.CatTalkScreen(목표)`(더한 internal static 메서드): `Instance`가 있으면 레이어 오브젝트에 `ScreenEffects.CatTalkLayer(오브젝트, 목표)`(더한 메서드 — CanvasGroup이 없으면 처음 부를 때 붙이고, 알파 = 목표가 0이면 0, 아니면 1)를 부른다. 같은 메서드가 D-060의 컨테이너·조준 해제도 맡는다(아래 절).
  - `SetTranslucentSmooth`(루트 블록 바로 다음, 그 블록의 분기도 이리로): `ScreenEffects.CatTalkScreen(목표)` — 내 고양이·로비 고양이 모든 경로가 지난다. 목표 0은 투명화 블록만 만든다(세트 5와 같은 판정, 구조 검사 `root_smooth_targets`).
- **동작**: 투명화를 켜면(플래그 확인 0.5초 주기) 레이어 아래 효과 전부가 즉시 안 보인다 — 효과별 훅이 없어 게임이 이 레이어에 새 효과를 더해도 같이 숨는다. 효과는 그대로 재생·정리되고 보이지만 않는다(끄는 순간 남아 있던 효과가 다시 보인다). 투명화 끈 상태에서는 알파 1(그대로).
- **연결 호환성 지문**: `ScreenEffects`는 지문 범위 밖이다. 새 외부 참조는 `GameObject.GetComponent<CanvasGroup>()`(세트 5의 `AddComponent<CanvasGroup>()`와 같은 런타임 CoreModule, 해석 검증 통과).
- **범위 밖(실측)**: 배틀로얄 탈락 효과(`BattleRoyale.KillCat` → `OtherCats/OtherCats`)는 이 빌드에서 컴포넌트가 꺼져 있고 켜는 코드가 없어 나타나지 않는다(켜지더라도 D-060 컨테이너 아래라 함께 숨는다). 눈덩이 조준의 클릭 수집판(`MainCanvas/Aim`)은 알파 0 이미지라 보이지 않는다(투명화를 켜면 D-060이 조준을 끝내 꺼진다).

### 투명화 로비 고양이 컨테이너·눈덩이 조준 해제 (D-060, 패치 세트 6에 합침)

- **배경(입장 구름)**: 다른 참여자가 들어올 때 고양이 자리에 생기는 구름은 로비 고양이 프리팹의 `Cat_Multiplayer/Visuals/BobTransform/Popup`(`FrameAnimation`, 스프라이트 `Explosion_0~6`, 30fps 7프레임)이다. `Cat.Start`가 고양이 그림을 끄고 재생하며 인덱스 4(다섯 번째) 프레임에서 그림을 켠다. 재생이 끝나도 `Popup`은 꺼지지 않는다(마지막 프레임으로 남음, 고양이 그룹 안). `Popup`은 고양이 루트 그룹(`Cat_Multiplayer`의 CanvasGroup) 안이고 기본 UI 머티리얼이라 알파 0을 따른다. 그런데 게임은 입장 고양이를 `LobbyMemberInstance.Start`(→ `IsHidden` setter → `AnimatedSetActive.SetActive(true)`)에서 켜고, 그 고양이 컴포넌트의 `Start`(투명화 알파 0인 세트 2 블록, 구름 재생)는 그 뒤에 돈다. 그 사이에 한 번 그려지면 프리팹 그대로(알파 1, `Popup` 켜짐·첫 프레임 `Explosion_0`)가 보인다. 이것이 투명화를 벗어난 경로로 판단한다(정적 분석 + Unity 실행 순서 추정 — 실게임 확인 전).
- **배경(퇴장)**: 이 빌드 게임 코드에는 퇴장 때 재생하는 효과가 없다. 나간 멤버의 고양이는 `LobbyMemberInstance.OnDestroy`가 바로 `Destroy`한다(배틀로얄 경로만 탈락 효과를 내는데 꺼져 있다). 씬·프리팹 전체의 `FrameAnimation`은 셋(입장 구름, 로켓 폭발, 배틀로얄 탈락)뿐이다.
- **게임 훅**(D-059의 `CatTalkScreen` 안):
  - 로비 고양이 컨테이너: `SteamMultiplayer.Instance.Root`(씬 `OtherCats/OtherCats`)에 `CatTalkLayer(Root 오브젝트, 목표)`. 게임은 `SteamMultiplayer.Awake`에서 `Instance`를 걸고, 입장 고양이를 `LobbyMemberInstance.Start`에서 켠 직후 같은 메서드 안에서 이 컨테이너 아래로 옮긴다(패처가 두 구조를 확인한다: `multiplayer_awake_shape`·`multiplayer_root_shape`). 투명화 중에는 컨테이너가 이미 알파 0이라 고양이가 켜지는 순간부터 가려진다 — 고양이별 훅 없음.
  - 눈덩이 조준 해제: 목표가 0이면 `SnowballAimer.CatTalkEndAim()`(더한 internal static 메서드, `EndAim`이 private이라 그 타입 안): 조준 중(`IsAiming`)이면 게임 조준 취소(우클릭·Esc)와 같은 `EndAim(); IsThrowing = false;`. 패처가 게임 취소 경로가 이 모양인지 확인한다(`aimer_cancel_shape`).
- **동작**: 투명화 중 다른 참여자의 입장·숨김 해제 등 전환 중에도 로비 고양이와 그 안의 효과가 보이지 않는다. 켤 때 로비 고양이는 내 고양이(세트 5 루트 그룹)처럼 즉시 사라진다(전에는 고양이 그룹이 0.25초에 걸쳐 흐려졌다). 끄면 컨테이너가 알파 1로 돌아오고 고양이마다 게임 그대로 0.25초에 걸쳐 나타난다. 슬롯 미리보기(`OtherCats/EmptyCats`)는 컨테이너 밖이라 그대로다. 조준 해제는 눈덩이를 소모하지 않는다(소모는 `Fire`에서만). 투명화 중에는 도넛이 막혀 조준을 새로 시작할 수 없다.
- **더하는 것(세트 6 전체)**: `ScreenEffects` 정적 메서드 둘(`CatTalkScreen`·`CatTalkLayer`), `SnowballAimer` 정적 메서드 하나(`CatTalkEndAim`), `SetTranslucentSmooth` 호출 블록 하나(2명령). 게임 메서드 본문은 `SetTranslucentSmooth` 말고는 그대로다(읽기만: `SteamMultiplayer.Instance`·`Root`, `SnowballAimer.Instance`·`IsAiming`·`EndAim`·`IsThrowing`).
- **연결 호환성 지문**: 패치 결과(원본에서 바로, v1·v2·v5에서 올려서)의 지문이 원본과 같다(업스트림 `FeatureProbe`, `test-copy.ps1` 18b·18c). 새 외부 참조는 없다(세트 5·D-059와 같은 CanvasGroup 참조).
- **1.2.1-beta.1과의 관계**: beta.1의 세트 6은 `CatTalkScreen`만 있는 모양이라, 이 패처는 그 DLL을 `screen_partial`(호환 안 됨)로 거부한다. beta.1으로 게임 패치를 적용한 PC는 Steam '게임 파일 무결성 확인'으로 원본을 되돌린 뒤 재적용해야 한다(앱은 호환 안 됨 상태에서 원본 복원을 제안하지 않는다). 정식 배포된 세트는 5까지라 1.2.0 이하 사용자는 해당 없다.

### 차단 멤버 고양이 숨김 목록 (D-033 3단계·D-040)

- **파일**: 게임 폴더(플래그 옆) `CatTalkHidden.ids`. 한 줄에 SteamID64 하나(십진, 줄마다 LF), 정렬·중복 없음. 없거나 비면 아무도 숨기지 않는다. 앱을 꺼도 남는다(결정 B).
- **게임(패치 세트 3 이상)**: 게임 숨김(`LobbyMemberInstance.IsHidden`: 고양이 오브젝트를 끄고 자리를 비운다. 게임 빌드 26754239부터는 setter가 `AnimatedSetActive`로 축소 애니메이션 뒤에 끈다 — 패처는 두 모양을 모두 받고 삽입 내용은 같다)을 쓴다. 숨김 setter·getter·`PlayerDataCache`·`LobbyMemberVisibility.SetVisibility`와 그 호출 대상은 Cat Talk 연결 호환성 지문(업스트림 `feature-contract.json`의 `privacy`) 범위라 고치지 않고, 그 밖의 세 곳에만 훅을 건다.
  - 입장·재입장(`LobbyMemberInstance.Start`의 숨김 호출 직전): 목록에 있으면 처음부터 숨김.
  - 자동 숨김 토글·참여자 목록 행 생성(`HandleAutoHideUpdated`의 `SetVisibility` 호출 직전): 목록에 있으면 '숨김'으로(게임 버튼 상태도 맞음).
  - `CatSpawnManager.Update`가 0.5초마다 파일을 읽어(`File.Exists`·`ReadAllText`) 전 멤버에 적용: 목록에 있는데 보이는 멤버는 숨기고, 목록에서 빠진 멤버는 게임 '자동 숨김' 설정값으로 되돌린다(결정 A. 차단 전 수동 숨김은 기억하지 않는다). 그 밖의 멤버는 건드리지 않는다. 게임 참여자 목록의 '보이기'를 직접 누르면(지문 범위라 훅 불가) 최대 0.5초 보였다가 다시 숨는다.
  - 투명화(알파 0)와 독립이다.
- **연결 호환성 지문 보증**: 패치 결과의 업스트림 `FeatureProbe` 지문이 원본과 같아야 한다 — 설치 사전 점검이 원본·패치 결과를 비교해 다르면 게임을 건드리기 전에 `failed`(`incompatible`)로, 지문을 내지 못하면 `preflight_failed`로 끝낸다. 패처 사본 검증(`test-copy.ps1`)도 같은 비교를 한다. (2026-11-10: 숨김 setter 입구 훅 시험본이 `privacy` 지문을 바꿔 Cat Talk가 '지원하지 않는 게임 빌드'로 연결을 멈췄다 — 패처는 그 모양을 `hidden_setter_hook`으로 거부한다.) 1.0.8: 계약은 번들 `sidecar/compat/contract.json`(schema 2)에 서명된 원격 매니페스트(②)를 합친 유효 계약(`%LOCALAPPDATA%\CatTalk\compat\contract.json`, main이 사이드카와 같은 파일을 `CATTALK_CONTRACT`로 넘긴다)이고, FeatureProbe가 기능별로 격리해 계산하지 못한 기능만 `unavailable`로 낸다 — 사전 점검은 기능마다 패치 전후가 같으면 통과다. **T3 제한 방향**: 계약 `patch.deny_sha256`에 든 순정 DLL(패치본은 원본 백업의 기록 해시)이면 새 설치·재적용을 `incompatible`(`denied`)로 막는다(이미 설치된 패치는 그대로). 원격 데이터(1.0.8 ②)는 이 목록을 늘려 막을 수만 있고 패처 규칙을 넓힐 수 없다. 패치 기능을 켜 둔 상태에서 `incompatible`이면 렌더러가 소프트 배너로 앱 업데이트를 안내한다.
- **사이드카 → main 알림 줄**: `{"event":"hidden_ids","ids":["<SteamID64>", …]}`(요청 응답이 아니라 `id`가 없다). main만 받고 렌더러로 보내지 않는다(Steam 차단 여부를 렌더러에 보내지 않는 2단계 원칙 유지). 목록 = 현재 계정의 앱 차단(`service.blocked`) ∪ Steam 차단. Steam 차단 = worker가 열거한 '모든 대화 차단' 전체(`steam_ignored`, D-040) ∪ 지금 로비 멤버의 멤버별 판정(`steam_hidden` ∩ 멤버) — 아직 만나지 않은 차단자도 입장 전부터 목록에 있다. 나간 멤버의 지난 판정은 쓰지 않는다(계속 차단이면 전체 목록에 있고, 방 밖에서 풀었으면 빠져야 한다). 전체 목록 열거에 실패하면(`ids: null`) 종전대로 이번 실행의 멤버별 판정 전체(`steam_hidden`, 나간 멤버 유지). 계정이 있고, 그 계정의 앱 차단 목록을 읽었고, 그 계정의 전체 목록 응답(성공·실패)이 왔고, 지금 로비 멤버(나 제외) 모두의 `steam_blocked` 판정이 도착했을 때만 낸다 — 그 전에 내면 이미 숨긴 차단자가 목록에서 잠깐 빠져 다시 보이기 때문이다. 이번 실행에서 판정이 끝난 첫 목록 1회(앱 실행 때) + 그 뒤 바뀔 때마다 낸다. 계정이 없으면(게임 꺼짐·연결 대기) 내지 않아 파일은 그대로다.
- **main 쓰기**(`electron/auto-chest.js` `setHidden`): 알림을 받을 때마다, 그리고 설치·재적용이 끝날 때 마지막 목록을, 설치 판정 후 **현재 세트(`PATCH_VERSION`) 설치 상태에서만** 통째로 쓴다(임시 파일 `CatTalkHidden.ids.cattalk-new`에 쓰고 교체). 미설치·이전 세트(`needs_reapply`)·호환 안 됨·패처 불일치·설치 중·게임 없음이면 쓰지 않는다. 교체가 실패하면(게임이 마침 읽는 중 등) 같은 목록으로 `POLL_MS`(0.5초) 뒤 다시 쓴다. 형식이 틀린 항목(SteamID64 숫자 모양 아님)은 사이드카와 main 양쪽에서 뺀다.
- **알려진 한계**: 이미 Steam에서 차단해 둔 사람은 입장 전부터 목록에 있어 처음부터 숨는다(D-040 — 종전엔 이번 실행에서 처음 만난 Steam 차단 멤버가 판정·쓰기·게임 확인까지 잠깐 보였다). 남는 경우는 Steam에서 막 차단한 사람이 다음 열거(1초) 전에 들어오거나 방 안에서 차단했을 때다 — 판정(약 1초)·쓰기·게임 확인(0.5초)까지 고양이가 잠깐 보일 수 있다. 전체 목록 열거에 실패한 실행은 종전 한계로 돌아간다. 앱 차단은 설정에 영속돼 목록에서 빠지지 않는다. 미패치 기기는 1·2단계(앱 화면 숨김)까지만 된다.

---

## 10. 친구 목록·캣톡 초대 IPC (Cat-Talk 추가, 친구 초대)

worker 글루 `sidecar/steam_invite.py`(업스트림 `Steam`·`LiveConnection` 서브클래스, 읽기 전용 실행에서는 끼우지 않음), 사이드카 `sidecar/invite_view.py`·`server.py`, main `electron/main.js`, 렌더러 `FriendList`·`InviteModal`·`hooks/useWindowShown.ts`. 시험은 `tools/invite/test_invite.py`(가짜 Steam 두 대). 렌더러 요청은 §2, view 필드는 §3, worker 이벤트·명령은 §6.

- **캣톡 키(내 리치 프레즌스)**: `cattalk` = `v1|<Steam 서버 시각(초)>`, P2P가 준비됐으면(같은 로비 P2P 채팅을 받을 수 있으면, 2026-12-28) `v1|<서버 시각>|c1`. 같은 로비 P2P 채팅은 셋째 칸 이후에 `c1`이 있는 사람에게만 보낸다(`key_chat`) — 옛 캣톡(≤1.2.0)은 채팅 채널을 읽지 않는다. 10초마다 고치고(`HEARTBEAT`), 게임이 로비를 나가며 `ClearRichPresence`로 지우면 곧바로 다시 쓴다(쓰기 간격 최소 1초). 앱·게임 종료 때 지우고, 연결이 흔들려 같은 프로세스에서 Steam을 다시 초기화할 때는 둔다. 강제 종료로 남은 값은 읽는 쪽이 걸러 낸다. 읽는 쪽(`classify`)은 둘째 칸까지만 본다 — 서버 시각과 30초(`STALE`) 안이면 `on`, 넘었거나 모르는 형식이면 `stale`, 없으면 `off`. 셋째 칸(순번)이 있는 beta.7 형식도 읽는다(순번은 캣톡을 켠 시각을 드러내 2026-12-03에 뺐다).
- **친구 스캔**: 2초마다 `GetFriendCount(k_EFriendFlagImmediate)` 친구 중 페르소나가 오프라인이 아니거나 봉고캣 실행 중인 친구만. 캣톡 키는 모든 행에서 읽고, 로비(`steam_player_group` → `connect`)는 Steam이 봉고캣 실행 중으로 알려 준 친구 또는 캣톡 키가 보이는 친구에서 읽는다 — 봉고캣을 다른 게임과 같이 켜 두면 Steam은 다른 게임을 현재 게임으로 알려 주지만, 캣톡 키는 봉고캣 앱으로만 쓰므로 그 리치 프레즌스는 봉고캣 것이다(1.1.0 핫픽스, 2026-12-07). 키가 안 보이는 다른 게임 친구는 읽지 않는다(`steam_player_group`은 Steam 공용 키라 다른 게임 값일 수 있다). GameInfo 로비는 Steam이 봉고캣으로 알려 준 친구에서만 쓴다. 기록 `invite_friend_seen`·`invite_friend_lobby`의 `via` = `game`(Steam이 봉고캣으로 알림)·`key`(캣톡 키로 앎)·`-`(로비 없음). Steam에서 게임 활동을 숨긴 친구는 목록에 나오지만 캣톡 키가 보이지 않아 `off`다.
- **P2P 메시지**(`SteamNetworkingMessages`, 채널 7, Reliable | AutoRestartBrokenSession, JSON 512바이트 이하):

  | `t` | 필드 | 보내는 때 |
  |---|---|---|
  | `invite` | `v:1, n, lobby, host, exp, members` | 친구 목록 [초대]. `n` = 무작위 8자리 16진(초대 번호), `lobby` = 내 로비 SteamID64 문자열, `host` = 내 SteamID64 문자열, `exp` = 서버 시각 + 30초(`INVITE_TTL`, 2026-12-07 — 전에는 10초), `members` = 내 로비 인원 |
  | `ack` | `n, st` | 받은 쪽 — 사이드카 `shown` 명령(§6) 뒤에만. 그사이 만료됐으면 보내지 않는다. 보낸 쪽은 그 행에 '봤어요' |
  | `accept`·`decline` | `n, st` | 받은 쪽 — 카드 [참가]·[거절](카드의 초대마다 하나) |
  | `expired` | `n` | 보낸 쪽 — 내 초대가 만료될 때 1번, 끝난 초대에 늦은 응답이 오면 초대마다 1번 |
  | `cancel` | `n` | 보낸 쪽(2026-12-07) — 응답을 기다리는 내 초대의 로비를 떠난 상태가 3초(`LEAVE_GRACE`) 넘게 이어질 때(다른 로비·로비 없음. 그 안에 돌아오면 다시 센다 — 순단 오취소 방지, 2026-12-07). 앱·게임 종료 때는 기다리지 않고 시도한다. 받은 쪽은 그 초대자를 카드에서 뺀다 |

- **세션 규칙(받는 쪽, 2026-12-03 보안 수정 — 화면에 아무것도 띄우지 않는 메시지로 '캣톡 실행 중'을 알아내지 못하게)**:
  - 세션 요청(콜백 1251)은 Steam 친구(관계 3)이고 아래 숨김 가드를 통과할 때만 수락한다. 수락하지 않을 때는 닫지도 않는다(거절도 신호다). 내 초대가 응답을 기다리는 상대는 예외로 받는다(이미 내가 연락했다).
  - 수락한 세션은 그 사람의 초대가 화면에 보이기 전까지 믿지 않는다. 형식 오류(`n`·`lobby`·`host`(보낸 사람과 같아야 함)·`exp`·`members`), 친구 아님, 만료(`exp` ≤ 내 서버 시각), 모르는 메시지, 짝 없는 응답·`expired`·`cancel`에는 응답 없이 그 세션을 바로 닫는다(`CloseSessionWithUser`). 메시지가 오지 않은 세션은 10초(`SESSION_GRACE`, 초대 만료와 별개) 뒤 닫는다. 받은 초대의 `exp`는 내 서버 시각 + 30초로 자른다.
  - 차단한 사람의 초대(`drop`)는 응답 없이 화면에서만 버리고('유령'), 세션은 그 초대가 만료될 때 닫는다 — 무시한 초대와 같은 시각이라 닫히는 시각으로 차단이 드러나지 않는다. 유령은 토스트도 남기지 않는다.
  - 받은 초대가 응답 없이 끝나는 길(2026-12-07): 내 시계로 만료, 보낸 사람의 `expired`(만료), 보낸 사람의 `cancel`(철회), 친구 스캔에서 그 로비에 보이던 초대자가 이제 그 로비에 안 보이고 그 상태가 3초(`LEAVE_GRACE`) 넘게 이어짐(철회 — 다른 로비로 옮김·로비를 나감·봉고캣을 끔. 스캔이 2초 간격이라 실제로는 약 4초 뒤, 그 안에 다시 보이면 다시 센다. 활동을 숨겨 한 번도 보인 적 없는 초대자는 `cancel`로만 안다). 보여 준 초대도 끝낸다 — 그 로비 카드에 초대가 남지 않으면 사이드카에 `invite_ended`를 올려 렌더러가 상단 지속 토스트로 남기므로, '받음' 직후 알림으로 모달을 닫아도 사용자는 초대를 알게 된다.
  - 답한 초대, 보여 준 뒤 끝난 초대, 내 초대의 응답·만료·취소의 세션은 10초 뒤 닫고(보이기 전에 응답 없이 끝난 초대는 위처럼 바로), 그사이 그 상대에게 보내면 닫는 시각을 다시 미룬다 — `CloseSessionWithUser`는 보내던 메시지를 버리기 때문이다(GNS, linger 없음).
  - 같은 로비 멤버(2026-12-28 — 지금 확인된 내 로비의 멤버이고, 사이드카가 보낸 앱 차단 목록에도 Steam '모든 대화 차단'(관계 5)에도 없는 사람. 앱 차단 목록을 아직 받지 못했으면 아무도 아님)의 세션 요청은 친구가 아니어도, 내가 숨은 동안에도 수락한다 — 로비에서 이미 서로 보여 세션으로 드러날 것이 없다. 이 세션은 믿지 않는 초대 세션으로 두지 않고, 그 사람이 멤버인 동안은 초대 세션 정리(10초)로도 닫지 않는다. 멤버가 나가거나 내가 로비를 옮기면 닫는다(초대가 아직 그 세션을 쓰면 초대 쪽이 닫는다). 초대(`invite`)는 여전히 친구에게서만 받는다.
- **연결 경로(2026-12-28)**: P2P는 Steam 중계만 쓴다. P2P를 처음 열 때 세션을 만들기 전에 `SetGlobalConfigValueInt32(k_ESteamNetworkingConfig_P2P_Transport_ICE_Enable = 104, 0)`(ICE를 하지 않고 IP 주소를 상대와 나누지 않음 — GNS `steamnetworkingtypes.h`)으로 끈다. 프로세스 전역이라 초대·같은 로비 채팅 모두 해당하고, 게임 프로세스에는 영향이 없다. 이 함수가 없거나 실패하면 P2P를 쓰지 않는다(초대·같은 로비 채팅 꺼짐). 기록 `invite_net{ready,ice}`(지금 전역 값, 0 = 끔), `invite_out_conn`·`invite_chat_conn`의 `relayed`(연결 정보 `k_nSteamNetworkConnectionInfoFlags_Relayed` — 주소·중계 위치는 남기지 않는다).
- **같은 로비 P2P 채팅(2026-12-28, 사용자 결정)**: worker 글루 `sidecar/steam_p2p_chat.py`(초대 글루 위에 얹어 `Steam.pump`·`LiveConnection.send`를 감쌈), 시험 `tools/invite/test_p2p_chat.py`. Steam이 계정당 로비 채팅 송신을 약 10초 1건(버스트 6~7)으로 제한하고 게임의 탭 신호가 그 몫을 같이 써(2026-12-28 실측) 같은 로비의 캣톡 사용자에게는 P2P로도 보낸다.
  - **받을 사람**: 지금 확인된 내 로비의 멤버 중 캣톡 키가 `on`(30초 안)이고 `c1`이 있는 사람 — 친구가 아니어도, 내가 차단한 사람도(내 글은 간다, 사용자 결정). 2초(`FRIEND_SCAN`)마다 멤버 키를 읽는다. 친구가 아닌 멤버의 리치 프레즌스는 Steam이 보내 주지 않으므로(Steamworks `FriendRichPresenceUpdate_t`) 키가 10초보다 오래됐거나 없으면 10초(`HEARTBEAT`)마다 `RequestFriendRichPresence`로 다시 받는다. 친구가 아닌 사람의 키가 실제로 읽히는지는 실측 대기 — 읽히지 않으면 로비 멤버 데이터 표식으로 바꾼다(사용자 결정).
  - **보내기**: 로비 채팅(지금과 같음)을 먼저 보내고, 보내기 전 검사(1초 간격·큐 2초·연결 확인 등)를 통과했으면(`sent`·`steam_false`·`exception`) 받을 사람마다 P2P로도 보낸다. 로비 채팅이 나갔으면 결과는 그대로 `accepted`. 못 나갔는데 P2P를 하나라도 보냈으면 3초(`ACK_WAIT`) 안에 받음이 하나라도 오면 `accepted`(via `p2p`), 아니면 로비 채팅의 원래 결과(`failed`·`unknown`).
  - **메시지**(채널 8 `CHAT_CHANNEL`, Reliable | AutoRestartBrokenSession, JSON 512바이트 이하):

    | `t` | 필드 | 보내는 때 |
    |---|---|---|
    | `chat` | `v:1, i, lobby, text, l` | 글을 보낼 때. `i` = 무작위 16자리 16진(글 번호), `lobby` = 내 로비 SteamID64 문자열, `text` = 글(로비 채팅과 같은 50 UTF-16 단위·제어 문자 없음), `l` = 로비 채팅이 나갔으면 1, 아니면 0 |
    | `chat_ack` | `i` | 받은 쪽 — 받기로 한 글마다(아래 합치기로 버린 사본, 같은 번호를 다시 받은 것 포함) |

  - **받기**: 글을 버리는 경우(받음도 보내지 않음) — 형식 오류(`v`·`i`·`lobby`·`l`·`text`), 연결이 바뀐 첫 묶음(업스트림 로비 채팅과 같은 `accept`), `lobby`가 지금 내 로비가 아님, 지금·직전 스냅숏 모두의 멤버가 아님, 앱·Steam 차단(앱 차단 목록을 아직 모르면 모두), 한 사람이 10초(`RATE_WINDOW`) 안에 20건(`RATE_LIMIT`) 넘게 보냄. 받은 글은 업스트림 로비 채팅과 같은 이벤트(`message`, 야옹이면 `reaction` meow)로 올린다.
  - **합치기**: `l=1` P2P 글과 로비로 온 같은 글(보낸 사람·종류·글이 같고 30초 `MERGE_WINDOW` 안)은 하나씩 짝지어 먼저 온 하나만 올린다(순서 무관 — 같은 글을 여러 번 보내면 보낸 만큼). `l=0`은 로비 사본이 오지 않으므로 짝짓지 않는다(같은 글을 게임 입력창으로 따로 친 것까지 지우지 않게). 내 글의 로비 echo·이모트는 건드리지 않는다. 로비를 옮기면 짝 기록을 비운다.
- **숨김 가드(2026-12-03)**: 세션 요청이 올 때만 본다. `HKCU\Software\Valve\Steam`의 `SteamPath` → `userdata\<내 계정 ID(SteamID 하위 32비트)>\config\localconfig.vdf`에서 `WebStorage` 아래 줄 맨 앞 키 `FriendStoreLocalPrefs_<계정 ID>`(JSON `ePersonaState`: 7 = 숨김, 0 = 오프라인)와 `PrivateApps_<계정 ID>`(앱 ID JSON 배열에 3419430 = 봉고캣 '비공개')를 읽고, 둘 다 아니면 `GetFriendGamePlayed(나)`가 비었는지 본다(친구 네트워크 오프라인 — 봉고캣이 실행 중인데도 Steam이 내 게임을 알려 주지 않는다). 공식 API(`GetPersonaState`·`GetFriendPersonaState(나)`)는 숨김·오프라인에도 1(온라인)을 돌려줘 쓰지 않는다(2026-12-03 실측). 파일을 못 읽으면(`no_steam_path`·`no_file`·`read_error`·`no_prefs`·`bad_prefs`·`no_private`·`bad_private`) 숨김이 아닌 것으로 보고 수락하며, 실패 코드가 바뀔 때만 `invite_guard_unreadable{reason}`을 남긴다. 판정 중 예외도 수락한다(`invite_error{step:'guard'}`). 프로필 '게임 세부 정보' 비공개는 API·파일·레지스트리에 흔적이 없어 감지하지 못한다. 공식 형식이 아니라 Steam 업데이트로 바뀌면 숨김·비공개 감지가 멈춘다(오프라인 판정은 그대로).
- **입장 전 로비 확인(2026-12-07, 일반·목록·늦은 참가 공통)**: worker가 `RequestLobbyData`를 보내고 1.5초(`PRECHECK_WAIT`)까지 기다린다. 응답이 없으면 `unchecked`, `success`가 1이 아니거나 로비 데이터 `LobbyClosed`가 있으면 `closed`, `z_heathenKick`에 내가 있으면 `kicked`, `GetLobbyMemberLimit` > 0이고 인원이 그 이상이면 `full` — 이때는 열지 않고 `join_failed`를 올린다(렌더러 안내 '로비가 닫혔어요'·'로비가 가득 찼어요'·'이 로비에는 들어갈 수 없어요'·'로비를 확인하지 못했어요', 게임은 지금 로비에 그대로). 공개 설정(비공개 방)은 보지 않는다.
- **사이드카 → main `open_join`**: `{"event":"open_join","uri":"steam://joinlobby/3419430/<로비>/<친구>"}`(요청 응답이 아니라 `id`가 없다). worker가 입장 전 로비 확인을 통과한 뒤 `join_open` 이벤트로 올리면 사이드카가 형식을 확인해 보낸다(늦은 참가면 그 토스트를 뺀다). main은 `^steam://joinlobby/3419430/[0-9]{17,20}/[0-9]{17,20}$`만 `shell.openExternal`로 열고(진단 `join_open{ok,reason}`), 게임은 지금 로비를 나가 그 로비로 옮긴다. Steam 로비 초대(`InviteUserToLobby`)는 보내지 않는다.
- **main ↔ 렌더러 `window:shown`**: main이 창이 실제로 보이는지 계산한다 — `isVisible() && !isMinimized()`, 화면 잠금이 아님(`powerMonitor` `lock-screen`·`unlock-screen`), `isAlwaysOnTop() || isFocused()`. `show`·`hide`·`minimize`·`restore`·`focus`·`blur`·`always-on-top-changed`·잠금·해제 때 `window:shown`(bool)을 보내고 `invoke('window:shown')`은 지금 값을 돌려준다(preload `catTalk.windowShown.get`·`onChange`). 이 창은 `backgroundThrottling:false`라 최소화·숨김에도 `document.visibilityState`가 `visible`이어서 렌더러 혼자는 알 수 없다. `bridge-request`는 창이 안 보일 때 온 `invite_seen`을 사이드카로 넘기지 않고 `{ok:true}`만 돌려준다(렌더러 판정 뒤의 마지막 관문). 모니터 꺼짐·다른 가상 데스크톱은 알 수 없다.
- **렌더러(2026-12-07)**: 보낸 쪽 행은 [초대]를 누르면 30초 동안 로컬로 잠그고(응답 대기가 실렸다 내려가면 바로 풂), `seen`이면 '봤어요'. 받은 초대는 같은 로비를 카드 하나로 묶어('○○님 외 N명이 초대를 보냈어요') 먼저 온 카드를 가운데에, 나머지를 그 아래로 쌓는다(스크롤). 카드는 참가·거절 전까지 남고(Esc 없음), 모달이 보이기 시작한 직후·카드가 새로 생기거나 가운데로 올라온 직후 300ms의 클릭은 무시한다. 끝난 초대는 상단 토스트(`InviteToasts`) — 같은 종류는 가장 최근 것 + '외 N건'으로 묶고 [참가]는 가장 최근 만료 초대, 닫기는 묶음 전부. 만료 묶음은 닫을 때까지 남고, 철회 묶음은 `TOAST_MS`(4초, 일반 알림 토스트와 같음 — `NoticeCard`) 뒤 저절로 닫힌다(새 철회가 더해지면 다시 잰다, 2026-12-07).
- **진단 로그**: worker.log `invite_*`(상대·로비는 `diag.alias` 가명 — HMAC-SHA256(솔트, 10진 ID)의 앞 8자리, 솔트는 데이터 폴더 `log-salt.txt`, 상대가 고른 값(버린 초대의 번호·메시지 크기)은 남기지 않음 — 같은 로비 P2P 채팅(2026-12-28)은 `invite_chat_peer{peer,friend,status,ready,age_s}`(멤버 키 변화)·`invite_chat_rp_answer{peer,after_ms}`(친구 아닌 멤버의 첫 리치 프레즌스 응답)·`invite_chat_out{cid,lobby_ok,peers,sent}`·`invite_chat_out_done{cid,lobby_ok,peers,sent,acks,first_ms}`(3초 뒤 요약)·`invite_chat_in{peer,cid,lobby_sent}`·`invite_chat_merged{peer,first,after_ms}`·`invite_chat_dropped{peer,reason,count}`(10초마다 사람·사유별 수)·`invite_chat_conn{peer,state,relayed,end_reason}`·`invite_chat_blocks{ok,count,current}`, 세션 요청 기록에 `member` — 본문·로비 ID는 남기지 않고, 글 번호는 내가 만든 것과 형식을 통과한 것만), 사이드카 `invite_request{action,ok,reason}`·`invite_join_push{ok}`·`invite_join_failed{reason,source}`·`invite_toast_added{kind}`·`invite_toast_closed{count}`·`invite_dismissed`, main `join_open{ok,reason}`.

---

## 11. 채팅 내보내기 IPC (Cat-Talk 추가, 1.2.0 예정, 사이드카 밖)

사용자 명세·결정 2026-12-07. 사이드카·worker는 관여하지 않는다 — 렌더러가 고른 메시지로 글·그림을 만들고 main이 파일·클립보드에 쓴다.

- **선택(렌더러, `chat/exportChat.ts`·`hooks/useChatExport.ts`)**: 메시지 우클릭 메뉴 '내보내기' = 시작, 끝 메시지 우클릭 또는 클릭 = 끝(두 끝 포함·순서 무관, 다시 누르면 끝을 바꿈). 범위는 지금 불러온 메시지 안이고, 시작·끝이 목록에서 빠지면 취소(검색을 열어도 취소). 선택 중에는 입력창 자리에 막대(`ExportBar` — 시작만이면 안내 + [취소], 범위가 정해지면 'N개 선택' + [캡처][텍스트 저장][복사][취소], Esc = 취소). 성공하면 선택을 닫고 토스트로 알린다.
- **포함 규칙**: 사람 채팅만 — 입퇴장 알림 제외(야옹·경고·칭찬·공개수배·이벤트 효과는 대화 목록에 없고 차단한 사람 글은 view에서 이미 빠진다). 아직 로비에 나가지 않은 내 글(`failed`·`pending`·미저장)도 뺀다(`ChatMessage.undelivered`). 결과 불명(`unknown`)은 넣는다.
- **텍스트**: 메시지마다 `닉네임: 내용 (HH:MM)`(채팅창 표시 이름·24시간, 날짜 구분줄 없음), 줄 끝 CRLF. 글 안 줄바꿈은 원문 그대로(CRLF로 맞춤, 시각은 마지막 줄 끝 — 사용자 지시 2026-12-08). 복사도 같은 글.
- **캡처**: `ExportStage`가 고른 메시지를 채팅창(`[data-chat-scroll]`) 자리·메시지 영역 너비(스크롤바 제외)에 채팅창과 같은 여백·간격으로 이어 그리고(현재 테마, 패널 본체 밖 body에 그려 채팅 투명도와 무관), 보이는 높이 안에서 메시지 사이 간격의 가운데로 끊은 장을 하나씩 보여 준다. 장마다 `capture`를 부르고 main이 그 영역을 `webContents.capturePage`로 떠(화면 배율 그대로) 저장한다. 각 장 높이는 담긴 내용만큼(한 메시지가 혼자 넘치면 그 메시지만 한 장).
- **preload `catTalk.chatExport`** (모두 메인 창 렌더러에서 온 요청만 받는다):
  - `start()` → `invoke('export:start')` → `{ok, stamp, next}` — 폴더를 만들고 시각 표식 `YYYYMMDDHHmm`(이 PC 현지 시각)과 첫 번호(그 분에 이미 있는 마지막 번호 + 1)
  - `capture({stamp, n, rect})` → `invoke('export:capture')` → `{ok, n}` — `rect`(DIP 정수, 창 안)를 떠 `YYYYMMDDHHmm-n.png`로 쓴다('wx' — 이미 있으면 다음 번호, 실제로 쓴 번호를 돌려줌)
  - `saveText(text)` → `invoke('export:text')` → `{ok}` — `YYYYMMDDHHmm.txt`(같은 분에 또 쓰면 `-2.txt`, `-3.txt` …), UTF-8 BOM + 받은 글 그대로
  - `copyText(text)` → `invoke('export:copy')` → `{ok}` — 클립보드
  - `openFolder()` → `invoke('export:open')` → `{ok}` — `shell.openPath`로 저장 폴더를 탐색기로 연다(파일 선택 없음, 폴더를 만들지 않음 — 없으면 `ok:false`). 사진·텍스트 저장 성공 토스트의 [폴더 열기](누르면 토스트를 닫음, 저장 토스트는 10초 — 사용자 결정 2026-12-08)
  - `captured({ok, pages, messages})` → `send('export:captured')` — 진단 기록용
- **저장 위치**: `문서\Cat Talk\chatting`(`app.getPath('documents')`, 없으면 만든다). 명세는 설치 폴더였지만 electron-builder 제거기가 자동 업데이트·제거 때 설치 폴더를 통째로 지워(`uninstaller.nsh` `RMDir /r $INSTDIR`) 문서 폴더로 정했다(사용자 결정). 앱은 이 파일을 지우지 않는다.
- **진단 로그**: main.log `chat_export{kind:'capture'|'text'|'copy'|'start'|'open', ok, pages|messages|lines, code}` — 개수·결과 코드만, 대화 내용·파일 경로는 남기지 않는다.

## 부록 — 소스 매핑

| 영역 | 파일 |
|---|---|
| IPC 접점(dispatch)·이벤트 poll | `desktop.py` |
| 메시지 상태·프라이버시·view 조립 | `service.py` |
| SQLite 스키마·페이징·검색 | `store.py` |
| 합성 상태 머신 | `auto_merge.py` |
| 합성 연결 어댑터 | `merge_connection.py` · `merge_bridge.py` · `merge_bootstrap.py` · `merge_install.py` |
| 프레즌스/리액션/현지화 | `presence.py` · `reactions.py` · `localization.py` |
| 렌더러(호출부) | `ui/app.js` (rpc 래퍼 + 600ms refresh) |
