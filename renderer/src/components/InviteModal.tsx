import { useEffect, useState } from 'react';
import { useUi } from '../state/UiContext';
import { useChat } from '../hooks/useChatView';
import { usePageVisible } from '../hooks/useHeldPlayback';
import { useWindowShown } from '../hooks/useWindowShown';
import { displayName, paletteColor } from '../chat/model';
import Cat from './Cat';
import styles from './InviteModal.module.css';

// '받음'(보안 수정 2026-12-03, 사용자 지시): 모달이 실제로 화면에 보이는 동안 이 시간을 넘기면 사이드카에 알린다(invite_seen).
// 그때 worker가 보낸 쪽에 '받음'을 보낸다 — 화면에 아무것도 뜨지 않은 채 '캣톡 실행 중'이 드러나지 않게. 가려지면 타이머를 처음부터
// 다시 잰다. 보임 = 창이 보임(main: 최소화·숨김·화면 잠금 아님) + 채팅창 펼침 + 드로어·참여자·플리·신고·닉네임 창 없음 +
// 카드 위에 그려지는 이벤트 효과 없음. 모니터 꺼짐·다른 가상 데스크톱은 알 수 없다
const SEEN_AFTER_MS = 1000;   // 사용자 결정(2026-12-03): 1초 넘게 보인 뒤

// 받은 초대: 대화 영역 가운데 오버레이. 위에서부터 초대한 사람 아바타 → "[이름]님이 초대했습니다" → 인원 "N명" → [참가] [거절]
// (사용자 명세 2026-12-01). 로비명은 아직 없어 생략한다.
// 2인 실측 베타(2026-12-02): view의 받은 초대(먼저 온 것부터)를 하나씩 띄운다. 만료(10초)되거나 보낸 쪽이 거두면 view에서 빠져 닫힌다.
//   [참가] = 수락을 보내고 그 로비로 입장(게임이 지금 로비를 나가고 옮긴다), [거절] = 거절을 보낸다.
//   Esc = 응답 없이 닫기(보낸 쪽은 만료로 풀린다). 배경 클릭으로는 닫지 않는다.
// 새 초대가 뜰 때 같은 자리의 드로어·참여자·플리 창을 닫는다(미리보기와 같은 흐름)
export default function InviteModal() {
  const { dispatch, overlays } = useUi();
  const { defaultAvatar, invites, nicknames, answerInvite, dismissInvite, seenInvite, event } = useChat();
  const pageVisible = usePageVisible();
  const windowShown = useWindowShown();
  const [closed, setClosed] = useState<ReadonlySet<string>>(() => new Set());   // 답했거나 Esc로 닫은 초대(view에서 빠질 때까지 숨김)
  const invite = invites.find((i) => !closed.has(i.nonce)) ?? null;
  const nonce = invite?.nonce;
  // event: 이벤트 효과(EventMotion)는 같은 z-index로 이 카드보다 나중에 그려져 카드를 덮는다 — 대기·재생 중이면 가려진 것으로 본다
  const onScreen = !!nonce && windowShown && pageVisible && !overlays.collapsed && !overlays.drawerOpen && !overlays.modalOpen
    && overlays.playlist === null && overlays.reportKind === null && overlays.nicknameFor === null && !event;

  useEffect(() => {
    if (!nonce || !onScreen) return;
    const timer = window.setTimeout(() => seenInvite(nonce), SEEN_AFTER_MS);
    return () => window.clearTimeout(timer);
  }, [nonce, onScreen, seenInvite]);

  useEffect(() => {
    if (nonce) dispatch({ type: 'closeOverlays' });
  }, [nonce, dispatch]);
  // view에서 빠진 초대는 숨김 목록에서도 지운다
  useEffect(() => {
    setClosed((current) => {
      const live = new Set(invites.map((i) => i.nonce));
      const next = new Set([...current].filter((id) => live.has(id)));
      return next.size === current.size ? current : next;
    });
  }, [invites]);
  // Esc는 모달이 실제로 보일 때만, 다른 곳(신고 창·입력창 멘션 제안 등)이 이미 처리하지 않은 것만 받는다 — 가려진 초대를 다른 용도의
  // Esc로 모르는 새 닫지 않게(보안 수정 2026-12-03)
  useEffect(() => {
    if (!nonce || !onScreen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.isComposing || e.defaultPrevented) return;
      setClosed((current) => new Set(current).add(nonce));
      dismissInvite(nonce);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [nonce, onScreen, dismissInvite]);

  if (!invite) return null;
  const answer = (choice: 'accept' | 'decline') => {
    setClosed((current) => new Set(current).add(invite.nonce));
    void answerInvite(invite.nonce, choice);
  };
  return (
    <div className={styles.backdrop}>
      <div className={styles.card} role="dialog" aria-modal="true" aria-labelledby="invite-title">
        <span className={styles.av} style={{ background: paletteColor(invite.from) }}><Cat src={defaultAvatar} framing="face" /></span>
        <p id="invite-title" className={styles.title}><strong>{displayName(invite.from, invite.name, nicknames)}</strong>님이 초대했습니다</p>
        <p className={styles.count}>{invite.members}명</p>
        <div className={styles.actions}>
          <button type="button" className={styles.join} onClick={() => answer('accept')}>참가</button>
          <button type="button" onClick={() => answer('decline')}>거절</button>
        </div>
      </div>
    </div>
  );
}
