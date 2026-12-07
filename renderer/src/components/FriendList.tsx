import { useEffect, useMemo, useRef, useState } from 'react';
import { useUi } from '../state/UiContext';
import { useChat } from '../hooks/useChatView';
import { friendAction, INVITE_TTL_MS, sortFriends, updateLocks, type InviteLock } from '../chat/friends';
import { NO_FRIENDS } from '../chat/messages';
import { displayName, paletteColor } from '../chat/model';
import Cat from './Cat';
import styles from './FriendList.module.css';

// 드로어 '친구 목록'(feat/lobby-invite). 6행까지 보이고 넘치면 목록 안에서 스크롤한다(사용자 결정 2026-12-01).
// 행: [아바타] 이름 · 상태 배지(캣톡 ON/OFF) · 액션 버튼(규칙은 chat/friends.ts). '내가 로비에 있음'은 실제 상태(로비 확인됨)를 쓴다.
// 2인 실측 베타(2026-12-02): 온라인인 실제 Steam 친구다. 캣톡 ON 먼저, 그다음 로비 목록처럼 가나다순(chat/friends.ts sortFriends).
// [초대] = P2P 초대(응답·만료까지 '응답 대기중', 상대가 보면 '봤어요'), [참가] = 친구 로비로 입장(로비를 다시 확인한 뒤 게임이 지금
// 로비를 나가고 옮긴다 — 확인 실패면 안내만) 후 드로어를 닫는다.
// 아바타: 같은 로비 친구는 로비 목록과 같은 실아바타·배경(참여자 정보, 사용자 지적 2026-12-02). 로비 밖 친구는 스킨을 몰라 게임 기본 고양이다
export default function FriendList() {
  const { dispatch } = useUi();
  const { conn, defaultAvatar, friends, nicknames, byId, inviteFriend, joinFriend } = useChat();
  const inLobby = conn === 'good';
  const rows = useMemo(() => sortFriends(friends, (f) => displayName(f.id, f.name, nicknames)), [friends, nicknames]);
  // [초대]를 누른 행은 30초 동안 로컬로 잠근다('받음'을 기다리지 않음, 사용자 명세 2026-12-07 — 다시 초대 막기). 상대가 참가·거절하면
  // view의 응답 대기가 켜졌다 꺼지므로 바로 풀고, 그렇지 않으면 30초에 푼다(chat/friends.ts updateLocks). 요청 자체가 거절되면 바로 푼다
  const [locks, setLocks] = useState<ReadonlyMap<string, InviteLock>>(() => new Map());
  const latest = useRef(friends);
  latest.current = friends;
  useEffect(() => { setLocks((current) => updateLocks(current, friends, Date.now())); }, [friends]);
  useEffect(() => {
    if (locks.size === 0) return;
    const due = Math.min(...[...locks.values()].map((lock) => lock.at + INVITE_TTL_MS));
    const timer = window.setTimeout(() => setLocks((current) => updateLocks(current, latest.current, Date.now())), Math.max(0, due - Date.now()));
    return () => window.clearTimeout(timer);
  }, [locks]);

  const invite = (id: string) => {
    setLocks((current) => new Map(current).set(id, { at: Date.now(), registered: false }));
    void inviteFriend(id).then((ok) => {
      if (!ok) setLocks((current) => { const next = new Map(current); next.delete(id); return next; });
    });
  };
  const join = (id: string) => {
    void joinFriend(id);
    dispatch({ type: 'closeOverlays' });
  };

  if (rows.length === 0) return <p className={styles.note}>{NO_FRIENDS}</p>;
  return (
    <div className={`thin-scroll ${styles.list}`}>
      {rows.map((f) => {
        const action = friendAction(f, inLobby, locks.has(f.id));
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
