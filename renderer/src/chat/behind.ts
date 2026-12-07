// '맨 아래로' 숏컷의 안 읽은 수(사용자 명세·결정 2026-12-07): 따라가기(LIVE)를 멈춘 뒤 받은 타인 메시지 수.
// 멈추는 경우 = 채팅 접힘(플로팅 아바타로 접은 것 포함)·펼친 채 위로 스크롤·검색 점프. LIVE로 돌아가면(맨 아래 도달·숏컷) 없앤다.
// incoming = 사이드카 incoming_count(수락된 타인 메시지 누적 — 작업표시줄 배지와 같은 기준: 내 글·야옹·차단한 사람 제외).
// 멈춘 순간의 값이 기준선이다(그 view의 메시지까지는 창에 있다). 사이드카가 다시 켜지면 0부터 세므로 줄어든 값은 기준선으로만 삼는다
// (useMessageAlerts와 같은 규칙).
export interface Behind { count: number; last: number }

export function trackBehind(prev: Behind | null, live: boolean, incoming: number | undefined): Behind | null {
  if (live) return null;
  if (incoming === undefined) return prev;
  if (!prev) return { count: 0, last: incoming };
  if (incoming === prev.last) return prev;
  return { count: prev.count + Math.max(0, incoming - prev.last), last: incoming };
}

// 배지 글자: 작업표시줄 배지(electron/badge.js MAX_COUNT)와 같이 99개를 넘으면 99+
export const BADGE_MAX = 99;
export const badgeText = (count: number) => (count > BADGE_MAX ? `${BADGE_MAX}+` : String(count));
