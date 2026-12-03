// 친구 목록·받은 초대(feat/lobby-invite). 미리보기(2026-12-01, 모의)를 2인 실측 베타(2026-12-02, 사용자 지시)에서 실제 Steam에 연결했다.
// 표시 대상은 온라인인 Steam 친구다(사용자 결정 2026-12-02 — 게임 친구 목록과 같은 기준, 차단 제외는 사이드카가 한다).
// 정렬(사용자 결정 2026-12-02): 캣톡 ON인 친구가 위, 그다음은 로비 목록('함께 있는 고양이')처럼 표시 이름의 한국어 가나다순
// (sortFriends). 데이터는 view의 friends·invites로 온다.
// Steam에서 게임 활동을 숨긴 친구도 목록에 나오지만, 캣톡 키가 보이지 않아 OFF로 나온다(그래서 초대할 수 없다).
//   캣톡 ON/OFF : 친구 캣톡이 리치 프레즌스에 쓰는 키(heartbeat 10초, 30초 넘게 안 고쳐지면 OFF — 사용자 결정)
//   [초대]      : P2P 초대. 응답이나 만료(10초, 사용자 결정)까지 그 행이 '응답 대기중'으로 잠긴다
//   [참가]      : 친구 로비로 입장(steam://joinlobby — 게임이 지금 로비를 나가고 옮긴다). Steam 로비 초대는 보내지 않는다(사용자 결정)
//
// 액션 버튼(사용자 결정 2026-12-01, 위에서부터 먼저 맞는 것):
//   내가 초대를 보냄                  → '응답 대기중'(행 잠금, 응답·시간 초과에 해제)
//   [내가 로비 안] 같은 로비          → '함께 있음'(비활성)
//   [내가 로비 안] 그 밖              → '초대'(친구 캣톡 OFF면 비활성)
//   [내가 로비 밖] 친구가 입장 가능한 로비 → '참가'(친구 캣톡 ON/OFF 무관 — 내 쪽에서 로비 입장만 연다)
//   [내가 로비 밖] 그 밖              → '초대'(비활성)
// 상태 배지는 늘 '캣톡 ON' / '캣톡 OFF'.

export type FriendLobby = 'none' | 'mine' | 'other';

export interface Friend {
  id: string;           // SteamID64
  name: string;         // Steam 이름(내가 붙인 Steam 닉네임 우선). 앱 닉네임 덮어쓰기는 화면이 입힌다
  cattalk: boolean;     // 친구의 캣톡 실행 여부(상태 배지)
  lobby: FriendLobby;   // mine = 내가 있는 로비(내가 로비 밖이면 로비 없음으로 본다)
  joinable: boolean;    // lobby가 other이고 그 로비 ID를 안다(공개 설정은 따지지 않는다 — 비공개 방 입장이 측정 대상)
  waiting: boolean;     // 내가 보낸 초대에 응답을 기다리는 중
}

export type FriendAction =
  | { kind: 'invite'; label: '초대'; enabled: boolean }
  | { kind: 'join'; label: '참가'; enabled: true }
  | { kind: 'waiting'; label: '응답 대기중'; enabled: false }
  | { kind: 'together'; label: '함께 있음'; enabled: false };

export function friendAction(friend: Friend, inLobby: boolean, waiting: boolean): FriendAction {
  if (waiting || friend.waiting) return { kind: 'waiting', label: '응답 대기중', enabled: false };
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

// [초대]를 누른 뒤 사이드카가 '응답 대기중'을 view에 싣기까지(worker 0.15초 주기 + view 폴링 0.6초) 버튼을 미리 잠가 두는 시간.
// 그 뒤로는 view의 waiting이 응답·만료(10초)에 풀어 준다. 보내지 못했으면(worker 거절) 이 시간 뒤 다시 '초대'가 된다
export const INVITE_PENDING_MS = 2_000;

// 받은 초대(답하지 않은 것, 먼저 온 것부터). 로비명은 아직 없어 생략한다(사용자 명세 — 있으면 표시)
export interface IncomingInvite {
  nonce: string;
  from: string;      // 초대한 친구 SteamID64
  name: string;
  members: number;   // 초대한 쪽 로비 인원(보낸 순간)
}
