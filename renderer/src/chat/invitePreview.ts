// 초대 받기 미리보기(개발용, 사용자 지시 2026-12-07 — 초대 UX beta 리뷰용, beta.1의 '초대 받기 미리보기' 방식).
// 단독 PC에서 받은 초대 모달·쌓기·병합('외 N명')·만료/철회 토스트·늦은 참가·오클릭 방지를 띄워 볼 수 있게 한다.
// 렌더러 안의 가짜 데이터만 쓴다 — 사이드카·worker·Steam으로는 아무것도 가지 않는다(받음·응답·입장 없음).
// 보이는 곳: 버전에 '-beta'가 있는 빌드(또는 브라우저 dev)의 드로어 친구 목록 아래 버튼 묶음(사용자 결정 2026-12-07).
import type { IncomingInvite, InviteToast } from './friends';

// 사용자 결정(2026-12-07 '모두 10초'): 미리보기 초대는 10초 뒤 끝난다 — [철회]는 철회, 나머지는 만료([만료]는 바로 토스트)
export const PREVIEW_ENDS_MS = 10_000;

export type PreviewScenario = 'single' | 'merge' | 'stack' | 'expire' | 'withdraw';
export const PREVIEW_BUTTONS: readonly { scenario: PreviewScenario; label: string }[] = [
  { scenario: 'single', label: '1건' },
  { scenario: 'merge', label: '병합' },
  { scenario: 'stack', label: '쌓기' },
  { scenario: 'expire', label: '만료' },
  { scenario: 'withdraw', label: '철회' },
];

// 미리보기 [참가](모달 카드·만료 토스트)는 입장 대신 확인 실패 안내를 이 순서로 돌려 보인다(사용자 결정 2026-12-07).
// 모달 카드는 닫히고 만료 토스트는 남는다 — 실제 실패와 같은 동작
export const PREVIEW_FAILS = ['closed', 'full', 'kicked', 'unchecked'] as const;
export const previewFailCode = (count: number) => PREVIEW_FAILS[count % PREVIEW_FAILS.length];

export interface PreviewInvite extends IncomingInvite { ends: number; end: InviteToast['kind'] }
export interface PreviewState { invites: PreviewInvite[]; toasts: InviteToast[]; seq: number }
export const PREVIEW_EMPTY: PreviewState = { invites: [], toasts: [], seq: 0 };

// 실제 초대 번호·토스트 id는 16진 8자리라 'pv'로 시작하는 값과 겹치지 않는다
export const isPreviewId = (id: string) => id.startsWith('pv');

export function previewEnabled(version: string | undefined, dev: boolean) {
  return dev || /-beta/.test(version ?? '');
}

// 가짜 초대자 '미리보기 1·2·3'(기본 고양이 — 실제 친구가 아니다). 인원은 보기용 값
const inviter = (k: number) => ({ from: `pv-friend-${k}`, name: `미리보기 ${k}` });

// 버튼 하나 = 시나리오 하나를 더한다(누른 만큼 쌓인다). 누르면 드로어를 닫는다(InvitePreviewButtons)
//   1건: 한 명 / 병합: 같은 로비에 세 명 → '미리보기 1님 외 2명' / 쌓기: 다른 로비 세 장 / 철회: 한 명, 10초 뒤 철회
//   만료: 초대 없이 바로 만료 토스트(늦은 참가·'외 N건' 묶음 확인용 — [1건]과 구분, 사용자 지시 2026-12-07)
export function previewAdd(state: PreviewState, scenario: PreviewScenario, now: number): PreviewState {
  let seq = state.seq;
  const lobby = () => `pv-lobby-${++seq}`;
  const invite = (lobbyId: string, k: number, members: number, end: InviteToast['kind'] = 'expired'): PreviewInvite =>
    ({ nonce: `pv${++seq}`, lobby: lobbyId, ...inviter(k), members, ends: now + PREVIEW_ENDS_MS, end });
  if (scenario === 'expire') {
    return { ...state, toasts: [...state.toasts, { id: `pvt${++seq}`, kind: 'expired', ...inviter(1) }], seq };
  }
  const added: PreviewInvite[] = [];
  if (scenario === 'single') added.push(invite(lobby(), 1, 3));
  else if (scenario === 'withdraw') added.push(invite(lobby(), 1, 3, 'withdrawn'));
  else if (scenario === 'merge') { const l = lobby(); added.push(invite(l, 1, 4), invite(l, 2, 4), invite(l, 3, 4)); }
  else added.push(invite(lobby(), 1, 3), invite(lobby(), 2, 5), invite(lobby(), 3, 7));
  return { ...state, invites: [...state.invites, ...added], seq };
}

// 끝날 시각이 지난 초대를 뺀다. 실제(worker end_incoming)처럼 같은 로비 카드의 마지막 초대가 끝날 때만 토스트를 하나 올린다
export function previewTick(state: PreviewState, now: number): PreviewState {
  const due = state.invites.filter((i) => i.ends <= now);
  if (due.length === 0) return state;
  let seq = state.seq;
  let live = state.invites;
  const toasts = [...state.toasts];
  for (const ended of due) {
    live = live.filter((i) => i !== ended);
    if (!live.some((i) => i.lobby === ended.lobby)) toasts.push({ id: `pvt${++seq}`, kind: ended.end, from: ended.from, name: ended.name });
  }
  return { invites: live, toasts, seq };
}

export function previewNextDue(state: PreviewState): number | null {
  return state.invites.length ? Math.min(...state.invites.map((i) => i.ends)) : null;
}

// [참가]·[거절]한 카드의 초대를 뺀다(토스트 없음 — 실제로도 답한 초대는 토스트가 없다)
export function previewAnswer(state: PreviewState, nonces: readonly string[]): PreviewState {
  const invites = state.invites.filter((i) => !nonces.includes(i.nonce));
  return invites.length === state.invites.length ? state : { ...state, invites };
}

export function previewClose(state: PreviewState, ids: readonly string[]): PreviewState {
  const toasts = state.toasts.filter((t) => !ids.includes(t.id));
  return toasts.length === state.toasts.length ? state : { ...state, toasts };
}
