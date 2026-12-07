// 친구 목록·받은 초대(feat/lobby-invite). 미리보기(2026-12-01, 모의)를 2인 실측 베타(2026-12-02, 사용자 지시)에서 실제 Steam에 연결했다.
// 표시 대상은 온라인인 Steam 친구다(사용자 결정 2026-12-02 — 게임 친구 목록과 같은 기준, 차단 제외는 사이드카가 한다).
// 정렬(사용자 결정 2026-12-02): 캣톡 ON인 친구가 위, 그다음은 로비 목록('함께 있는 고양이')처럼 표시 이름의 한국어 가나다순
// (sortFriends). 데이터는 view의 friends·invites로 온다.
// Steam에서 게임 활동을 숨긴 친구도 목록에 나오지만, 캣톡 키가 보이지 않아 OFF로 나온다(그래서 초대할 수 없다).
//   캣톡 ON/OFF : 친구 캣톡이 리치 프레즌스에 쓰는 키(heartbeat 10초, 30초 넘게 안 고쳐지면 OFF — 사용자 결정)
//   [초대]      : P2P 초대. 응답이나 만료(30초, 사용자 명세 2026-12-07)까지 그 행이 '응답 대기중'으로 잠긴다
//   [참가]      : 친구 로비로 입장(steam://joinlobby — 게임이 지금 로비를 나가고 옮긴다). Steam 로비 초대는 보내지 않는다(사용자 결정)
//
// 액션 버튼(사용자 결정 2026-12-01, 위에서부터 먼저 맞는 것):
//   내가 초대를 보냄                  → '응답 대기중'(행 잠금, 응답·시간 초과에 해제). 상대가 '받음'을 보냈으면 '봤어요'(12-07)
//   [내가 로비 안] 같은 로비          → '함께 있음'(비활성)
//   [내가 로비 안] 그 밖              → '초대'(친구 캣톡 OFF면 비활성)
//   [내가 로비 밖] 친구가 입장 가능한 로비 → '참가'(친구 캣톡 ON/OFF 무관 — 내 쪽에서 로비 입장만 연다)
//   [내가 로비 밖] 그 밖              → '초대'(비활성)
// 상태 배지는 늘 '캣톡 ON' / '캣톡 OFF'.
//
// 초대 UX(사용자 명세 2026-12-07):
//   보낸 쪽: [초대]를 누르면 그 행을 30초(INVITE_TTL_MS) 동안 로컬로 잠근다('받음'을 기다리지 않음 — 다시 초대 막기).
//     상대가 참가·거절하면(view의 waiting이 켜졌다 꺼짐) 바로 풀고, 30초 동안 답이 없으면 만료로 푼다(updateLocks).
//   받는 쪽: 같은 로비의 초대는 카드 하나로 묶고('○○님 외 N명이 초대를 보냈어요'), 다른 로비 카드는 먼저 온 것부터 쌓는다(inviteCards).
//     응답 없이 끝난 초대는 상단 지속 토스트 — 만료는 [참가](늦은 참가), 철회는 펼쳐 있을 때만. 같은 종류는 '외 N건'으로 묶는다(toastBundles).

export type FriendLobby = 'none' | 'mine' | 'other';

export interface Friend {
  id: string;           // SteamID64
  name: string;         // Steam 이름(내가 붙인 Steam 닉네임 우선). 앱 닉네임 덮어쓰기는 화면이 입힌다
  cattalk: boolean;     // 친구의 캣톡 실행 여부(상태 배지)
  lobby: FriendLobby;   // mine = 내가 있는 로비(내가 로비 밖이면 로비 없음으로 본다)
  joinable: boolean;    // lobby가 other이고 그 로비 ID를 안다(공개 설정은 따지지 않는다 — 비공개 방 입장이 측정 대상)
  waiting: boolean;     // 내가 보낸 초대에 응답을 기다리는 중
  seen: boolean;        // 그 초대를 상대가 봤다(상대 모달이 1초 넘게 보여 '받음'이 옴, 12-07)
}

export type FriendAction =
  | { kind: 'invite'; label: '초대'; enabled: boolean }
  | { kind: 'join'; label: '참가'; enabled: true }
  | { kind: 'waiting'; label: '응답 대기중' | '봤어요'; enabled: false }
  | { kind: 'together'; label: '함께 있음'; enabled: false };

export function friendAction(friend: Friend, inLobby: boolean, waiting: boolean): FriendAction {
  if (waiting || friend.waiting) return { kind: 'waiting', label: friend.seen ? '봤어요' : '응답 대기중', enabled: false };
  if (inLobby) {
    if (friend.lobby === 'mine') return { kind: 'together', label: '함께 있음', enabled: false };
    return { kind: 'invite', label: '초대', enabled: friend.cattalk };
  }
  if (friend.lobby === 'other' && friend.joinable) return { kind: 'join', label: '참가', enabled: true };
  return { kind: 'invite', label: '초대', enabled: false };
}

// 캣톡 ON 먼저, 그다음 표시 이름(앱 닉네임 반영)을 로비 목록과 같은 비교(localeCompare 'ko' — 숫자·한글 가나다·영문 순)로.
// 이름이 같으면 SteamID로 순서를 고정한다
export function sortFriends(friends: readonly Friend[], nameOf: (friend: Friend) => string): Friend[] {
  return [...friends].sort((a, b) => Number(b.cattalk) - Number(a.cattalk)
    || nameOf(a).localeCompare(nameOf(b), 'ko') || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
}

// 초대 만료(사용자 명세 2026-12-07 — worker INVITE_TTL과 같다). [초대]를 누른 행은 이만큼 로컬로 잠근다
export const INVITE_TTL_MS = 30_000;

// [초대] 행 잠금. registered = view가 그 친구의 응답 대기(waiting)를 한 번이라도 실었음
export interface InviteLock { at: number; registered: boolean }

// 잠금 갱신: 30초가 지났거나, view가 응답 대기를 실었다가(registered) 내렸으면(참가·거절·만료·취소) 푼다.
// view가 아직 싣지 않았으면(사이드카·worker 처리 중, 또는 worker가 보내지 못함) 30초까지 잠가 둔다. 바뀐 것이 없으면 같은 맵을 돌려준다
export function updateLocks(locks: ReadonlyMap<string, InviteLock>, friends: readonly Friend[], now: number): ReadonlyMap<string, InviteLock> {
  const byId = new Map(friends.map((f) => [f.id, f]));
  let next: Map<string, InviteLock> | null = null;
  for (const [id, lock] of locks) {
    const waiting = byId.get(id)?.waiting === true;
    const expired = now - lock.at >= INVITE_TTL_MS;
    const answered = lock.registered && !waiting;
    if (expired || answered || (waiting && !lock.registered)) {
      next ??= new Map(locks);
      if (expired || answered) next.delete(id);
      else next.set(id, { ...lock, registered: true });
    }
  }
  return next ?? locks;
}

// 받은 초대(답하지 않은 것, 먼저 온 것부터). 로비명은 아직 없어 생략한다(사용자 명세 — 있으면 표시)
export interface IncomingInvite {
  nonce: string;
  from: string;      // 초대한 친구 SteamID64
  name: string;
  members: number;   // 초대한 쪽 로비 인원(보낸 순간)
  lobby: string;     // 초대한 로비 SteamID64 — 같은 로비 초대를 카드 하나로 묶는 열쇠(12-07)
}

// 받은 초대 카드(사용자 명세 2026-12-07): 로비 하나 = 카드 하나. 초대자는 먼저 온 순서, 인원은 가장 최근 초대의 값.
// 카드 순서 = 그 로비의 첫 초대가 온 순서(맨 앞이 가운데 카드)
export interface InviteCard {
  lobby: string;
  nonces: string[];
  inviters: { from: string; name: string }[];
  members: number;
}

export function inviteCards(invites: readonly IncomingInvite[]): InviteCard[] {
  const cards = new Map<string, InviteCard>();
  for (const invite of invites) {
    const card = cards.get(invite.lobby);
    if (!card) {
      cards.set(invite.lobby, { lobby: invite.lobby, nonces: [invite.nonce], inviters: [{ from: invite.from, name: invite.name }], members: invite.members });
      continue;
    }
    card.nonces.push(invite.nonce);
    if (!card.inviters.some((i) => i.from === invite.from)) card.inviters.push({ from: invite.from, name: invite.name });
    card.members = invite.members;
  }
  return [...cards.values()];
}

// 카드 제목(사용자 명세): 한 명 '○○님이 초대했습니다', 여럿 '○○님 외 N명이 초대를 보냈어요'(○○ = 먼저 초대한 사람)
export function cardTitleRest(card: InviteCard) {
  const others = card.inviters.length - 1;
  return others > 0 ? `님 외 ${others}명이 초대를 보냈어요` : '님이 초대했습니다';
}

// 모달이 뜬 직후(또는 아래 카드가 가운데로 올라온 직후) 이 시간 동안의 클릭은 무시한다 — 오클릭 방지(사용자 명세 '~300ms')
export const CLICK_GUARD_MS = 300;

// 응답 없이 끝난 받은 초대 — 상단 지속 토스트(사이드카 invite_toasts, 오래된 것부터). expired = 만료, withdrawn = 초대자 전원 이탈·취소
export interface InviteToast { id: string; kind: 'expired' | 'withdrawn'; from: string; name: string }

// 같은 종류 토스트 묶음: 가장 최근 것을 보이고 나머지는 '외 N건'(사용자 결정 2026-12-07 — [참가]는 가장 최근 만료 초대, 닫기는 묶음 전부)
export interface ToastBundle { kind: InviteToast['kind']; latest: InviteToast; others: number; ids: string[] }

export function toastBundles(toasts: readonly InviteToast[]): ToastBundle[] {
  const bundles: ToastBundle[] = [];
  for (const kind of ['expired', 'withdrawn'] as const) {
    const items = toasts.filter((t) => t.kind === kind);
    if (items.length) bundles.push({ kind, latest: items[items.length - 1], others: items.length - 1, ids: items.map((t) => t.id) });
  }
  return bundles;
}

// 토스트 문구(사용자 명세: 만료 '○○님이 보낸 초대가 만료되었어요', 철회 '○○님이 초대를 취소했어요'(사용자 결정), 묶음은 ' 외 N건')
export function toastText(bundle: ToastBundle, name: string) {
  const base = bundle.kind === 'expired' ? `${name}님이 보낸 초대가 만료되었어요` : `${name}님이 초대를 취소했어요`;
  return bundle.others > 0 ? `${base} 외 ${bundle.others}건` : base;
}
