import { useEffect, useMemo, useRef, useState } from 'react';
import { useUi } from '../state/UiContext';
import { useChat } from '../hooks/useChatView';
import { friendAction, INVITE_PENDING_MS, sortFriends } from '../chat/friends';
import { NO_FRIENDS } from '../chat/messages';
import { displayName, paletteColor } from '../chat/model';
import Cat from './Cat';
import styles from './FriendList.module.css';

// 드로어 '친구 목록'(feat/lobby-invite). 6행까지 보이고 넘치면 목록 안에서 스크롤한다(사용자 결정 2026-12-01).
// 행: [아바타] 이름 · 상태 배지(캣톡 ON/OFF) · 액션 버튼(규칙은 chat/friends.ts). '내가 로비에 있음'은 실제 상태(로비 확인됨)를 쓴다.
// 2인 실측 베타(2026-12-02): 온라인인 실제 Steam 친구다. 캣톡 ON 먼저, 그다음 로비 목록처럼 가나다순(chat/friends.ts sortFriends).
// [초대] = P2P 초대(응답·만료까지 '응답 대기중'), [참가] = 친구 로비로 입장(게임이 지금 로비를 나가고 옮긴다) 후 드로어를 닫는다.
// 아바타: 같은 로비 친구는 로비 목록과 같은 실아바타·배경(참여자 정보, 사용자 지적 2026-12-02). 로비 밖 친구는 스킨을 몰라 게임 기본 고양이다
export default function FriendList() {
  const { dispatch } = useUi();
  const { conn, defaultAvatar, friends, nicknames, byId, inviteFriend, joinFriend } = useChat();
  const inLobby = conn === 'good';
  const rows = useMemo(() => sortFriends(friends, (f) => displayName(f.id, f.name, nicknames)), [friends, nicknames]);
  // [초대]를 누른 뒤 view가 '응답 대기중'을 싣기 전까지 미리 잠가 둔다(INVITE_PENDING_MS)
  const [pending, setPending] = useState<ReadonlySet<string>>(() => new Set());
  const timers = useRef(new Map<string, number>());
  useEffect(() => {
    const held = timers.current;
    return () => { for (const timer of held.values()) clearTimeout(timer); };
  }, []);

  const invite = (id: string) => {
    setPending((current) => new Set(current).add(id));
    clearTimeout(timers.current.get(id));
    timers.current.set(id, window.setTimeout(() => {
      timers.current.delete(id);
      setPending((current) => { const next = new Set(current); next.delete(id); return next; });
    }, INVITE_PENDING_MS));
    void inviteFriend(id);
  };
  const join = (id: string) => {
    void joinFriend(id);
    dispatch({ type: 'closeOverlays' });
  };

  if (rows.length === 0) return <p className={styles.note}>{NO_FRIENDS}</p>;
  return (
    <div className={`thin-scroll ${styles.list}`}>
      {rows.map((f) => {
        const action = friendAction(f, inLobby, pending.has(f.id));
        const member = byId(f.id);   // 같은 로비 참여자면 로비 목록과 같은 아바타(아바타 준비 전이면 그 규칙대로 기본 고양이·실루엣)
        return (
          <div key={f.id} className={styles.row}>
            <span className={styles.av} style={{ background: member?.color ?? paletteColor(f.id) }}>
              <Cat src={member ? member.avatar : defaultAvatar} framing="face" />
            </span>
            <span className={styles.name}>{displayName(f.id, f.name, nicknames)}</span>
            <span className={styles.badge} data-on={f.cattalk || undefined}>
              <span className={styles.dot} aria-hidden="true" /><span className={styles.label}>{f.cattalk ? '캣톡 ON' : '캣톡 OFF'}</span>
            </span>
            <button className={action.enabled ? `${styles.act} ${styles.primary}` : styles.act} disabled={!action.enabled} data-kind={action.kind}
              onClick={() => (action.kind === 'invite' ? invite(f.id) : join(f.id))}>{action.label}</button>
          </div>
        );
      })}
    </div>
  );
}
