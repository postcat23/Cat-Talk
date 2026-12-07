import { useEffect, useState } from 'react';
import card from './ReactionStack.module.css';
import styles from './NoticeCard.module.css';

// 일반 알림 토스트가 보이는 시간(upstream 토스트와 같은 시간). 철회된 초대 토스트도 이 시간 뒤 닫힌다(InviteToasts, 2026-12-07)
export const TOAST_MS = 4000;

// 안내 카드. showMs가 있으면 그 시간 뒤 사라지고, 없으면 닫거나 상태가 풀릴 때까지 남는다.
// action: 버튼 하나(예: 카운트다운 취소, 재시작). onClose가 있으면 ×가 카드를 숨기는 대신 그것을 부른다.
// action만 있고 onClose가 없으면 ×를 보이지 않는다(카운트다운은 취소로만 닫는다). icon: 문구 앞 이모지(플리 카드 🎵, D-053)
export default function NoticeCard({ text, showMs, action, onClose, icon }: { text: string; showMs?: number; action?: { label: string; onClick(): void }; onClose?(): void; icon?: string }) {
  const [visible, setVisible] = useState(true);

  useEffect(() => {
    if (showMs === undefined) return;
    const t = window.setTimeout(() => setVisible(false), showMs);
    return () => clearTimeout(t);
  }, [showMs]);

  if (!visible) return null;
  return (
    <div className={`${card.card} ${styles.notice}`}>
      {icon && <span className={styles.icon} aria-hidden="true">{icon}</span>}
      <span className={`${card.rtxt} ${styles.rtxt}`}>{text}</span>
      {action && <button className={styles.action} onClick={action.onClick}>{action.label}</button>}
      {(!action || onClose) && <button className={styles.x} aria-label="닫기" onClick={onClose ?? (() => setVisible(false))}>×</button>}
    </div>
  );
}
