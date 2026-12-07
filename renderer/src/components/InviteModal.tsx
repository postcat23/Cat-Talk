import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useUi } from '../state/UiContext';
import { useChat } from '../hooks/useChatView';
import { usePageVisible } from '../hooks/useHeldPlayback';
import { useWindowShown } from '../hooks/useWindowShown';
import { cardTitleRest, CLICK_GUARD_MS, inviteCards, type InviteCard } from '../chat/friends';
import { displayName, paletteColor } from '../chat/model';
import Cat from './Cat';
import styles from './InviteModal.module.css';

// '받음'(보안 수정 2026-12-03, 사용자 지시): 가운데 카드가 실제로 화면에 보이는 동안 이 시간을 넘기면 사이드카에 알린다(invite_seen).
// 그때 worker가 보낸 쪽에 '받음'을 보낸다 — 화면에 아무것도 뜨지 않은 채 '캣톡 실행 중'이 드러나지 않게. 가려지면 타이머를 처음부터
// 다시 잰다. 보임 = 창이 보임(main: 최소화·숨김·화면 잠금 아님) + 채팅창 펼침 + 드로어·참여자·플리·신고·닉네임 창 없음 +
// 카드 위에 그려지는 이벤트 효과 없음. 모니터 꺼짐·다른 가상 데스크톱은 알 수 없다. 아래에 쌓인 카드는 가운데로 올라왔을 때 센다
const SEEN_AFTER_MS = 1000;   // 사용자 결정(2026-12-03): 1초 넘게 보인 뒤

// 받은 초대(사용자 명세 2026-12-01 → 초대 UX 2026-12-07): 대화 영역을 덮는 배경 위의 카드.
//   카드 = 로비 하나. 같은 로비 초대는 한 카드로 묶어 '○○님 외 N명이 초대를 보냈어요'(○○ = 먼저 초대한 사람), 한 명이면
//   '○○님이 초대했습니다' → 인원 'N명' → [참가][거절]. [참가]·[거절]은 그 카드의 초대 전부에 답하고 입장은 한 번이다.
//   다른 로비 카드는 쌓는다: 먼저 온 카드가 가운데, 나머지는 그 아래로 스크롤. 거절하면 아래 카드가 가운데로 올라온다.
//   카드는 참가·거절 전까지 남고(Esc 없음 — 사용자 결정), 만료·철회되면 view에서 빠져 상단 지속 토스트로 바뀐다(ReactionStack).
//   오클릭 방지: 모달이 보이기 시작한 직후·카드가 새로 생기거나 가운데로 올라온 직후 CLICK_GUARD_MS 동안의 클릭은 무시한다.
// 배경 클릭으로는 닫지 않는다. 새 로비 카드가 생기면 같은 자리의 드로어·참여자·플리 창을 닫는다
export default function InviteModal() {
  const { dispatch, overlays } = useUi();
  const { defaultAvatar, invites, nicknames, answerInvite, seenInvite, event } = useChat();
  const pageVisible = usePageVisible();
  const windowShown = useWindowShown();
  const [answered, setAnswered] = useState<ReadonlySet<string>>(() => new Set());   // 답한 초대(view에서 빠질 때까지 숨김)
  const cards = useMemo(() => inviteCards(invites.filter((i) => !answered.has(i.nonce))), [invites, answered]);
  const center = cards[0] ?? null;
  const centerKey = center ? center.nonces.join(',') : '';
  const centerLobby = center?.lobby ?? '';
  const lobbyKey = cards.map((c) => c.lobby).join(',');
  // event: 이벤트 효과(EventMotion)는 같은 z-index로 이 카드보다 나중에 그려져 카드를 덮는다 — 대기·재생 중이면 가려진 것으로 본다
  const onScreen = !!center && windowShown && pageVisible && !overlays.collapsed && !overlays.drawerOpen && !overlays.modalOpen
    && overlays.playlist === null && overlays.reportKind === null && overlays.nicknameFor === null && !event;

  // '받음': 가운데 카드가 1초 넘게 보이면 그 카드의 초대 전부(사이드카가 초대마다 한 번만 보낸다). 폴링마다 카드 객체가 새로 만들어지므로
  // 키(초대 번호 목록)로만 다시 잰다
  useEffect(() => {
    if (!centerKey || !onScreen) return;
    const timer = window.setTimeout(() => { for (const nonce of centerKey.split(',')) seenInvite(nonce); }, SEEN_AFTER_MS);
    return () => window.clearTimeout(timer);
  }, [centerKey, onScreen, seenInvite]);

  // 처음 보는 로비 카드가 생기면 드로어·참여자·플리 창을 닫는다(카드가 빠질 때는 건드리지 않는다)
  const knownLobbies = useRef(new Set<string>());
  useEffect(() => {
    let fresh = false;
    for (const lobby of lobbyKey ? lobbyKey.split(',') : []) {
      if (!knownLobbies.current.has(lobby)) { knownLobbies.current.add(lobby); fresh = true; }
    }
    if (fresh) dispatch({ type: 'closeOverlays' });
  }, [lobbyKey, dispatch]);
  // view에서 빠진 초대는 답한 목록에서도 지운다
  useEffect(() => {
    setAnswered((current) => {
      const live = new Set(invites.map((i) => i.nonce));
      const next = new Set([...current].filter((id) => live.has(id)));
      return next.size === current.size ? current : next;
    });
  }, [invites]);

  // 오클릭 방지 기준 시각. 레이아웃 효과라 클릭보다 먼저 정해진다
  const guard = useRef({ visibleSince: 0, centerSince: 0, cardSince: new Map<string, number>() });
  useLayoutEffect(() => { if (onScreen) guard.current.visibleSince = performance.now(); }, [onScreen]);
  useLayoutEffect(() => { guard.current.centerSince = performance.now(); }, [centerLobby]);
  useLayoutEffect(() => {
    const since = guard.current.cardSince;
    const live = lobbyKey ? lobbyKey.split(',') : [];
    for (const lobby of live) if (!since.has(lobby)) since.set(lobby, performance.now());
    for (const lobby of [...since.keys()]) if (!live.includes(lobby)) since.delete(lobby);
  }, [lobbyKey]);
  const clickable = (lobby: string, isCenter: boolean) => {
    const g = guard.current;
    const since = Math.max(g.visibleSince, g.cardSince.get(lobby) ?? 0, isCenter ? g.centerSince : 0);
    return performance.now() - since >= CLICK_GUARD_MS;
  };

  // 가운데 카드: 첫 카드의 가운데가 대화 영역 가운데에 오도록 위 여백을 잰다. 가운데 카드가 바뀌면 맨 위로 되돌린다
  const stackRef = useRef<HTMLDivElement>(null);
  const firstRef = useRef<HTMLDivElement>(null);
  const [lead, setLead] = useState(0);
  useLayoutEffect(() => {
    const stack = stackRef.current, first = firstRef.current;
    if (!stack || !first) return;
    stack.scrollTop = 0;
    const measure = () => setLead(Math.max(0, Math.floor((stack.clientHeight - first.offsetHeight) / 2)));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(stack);
    observer.observe(first);
    return () => observer.disconnect();
  }, [centerLobby]);

  if (!center) return null;
  const answer = (card: InviteCard, choice: 'accept' | 'decline', isCenter: boolean) => {
    if (!clickable(card.lobby, isCenter)) return;
    setAnswered((current) => {
      const next = new Set(current);
      for (const nonce of card.nonces) next.add(nonce);
      return next;
    });
    void answerInvite(card.nonces, choice);
  };
  return (
    <div className={styles.backdrop}>
      <div ref={stackRef} className={`thin-scroll ${styles.stack}`} style={{ paddingTop: lead }}>
        {cards.map((card, index) => {
          const first = card.inviters[0];
          const isCenter = index === 0;
          return (
            <div key={card.lobby} ref={isCenter ? firstRef : undefined} className={styles.card} role="dialog" aria-modal={isCenter}
              aria-labelledby={`invite-title-${index}`}>
              <span className={styles.av} style={{ background: paletteColor(first.from) }}><Cat src={defaultAvatar} framing="face" /></span>
              <p id={`invite-title-${index}`} className={styles.title}>
                <strong>{displayName(first.from, first.name, nicknames)}</strong>{cardTitleRest(card)}
              </p>
              <p className={styles.count}>{card.members}명</p>
              <div className={styles.actions}>
                <button type="button" className={styles.join} onClick={() => answer(card, 'accept', isCenter)}>참가</button>
                <button type="button" onClick={() => answer(card, 'decline', isCenter)}>거절</button>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
