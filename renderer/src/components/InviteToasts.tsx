import { useEffect, useRef, useState } from 'react';
import { useUi } from '../state/UiContext';
import { useChat } from '../hooks/useChatView';
import { toastBundles, toastText } from '../chat/friends';
import { displayName } from '../chat/model';
import NoticeCard, { TOAST_MS } from './NoticeCard';

// 응답 없이 끝난 받은 초대 — 채팅 상단 토스트(사용자 명세 2026-12-07). 사이드카가 들고 있다가 닫으면 지운다.
//   만료: '○○님이 보낸 초대가 만료되었어요' + [참가](늦은 참가 — worker가 로비를 다시 확인한 뒤 입장, 실패면 안내) + 닫기.
//     사용자가 닫을 때까지 남는다.
//   철회(초대자 전원이 그 로비를 떠남·취소): '○○님이 초대를 취소했어요' + 닫기. 펼쳐 있을 때만 — 접힌 동안 온 철회는 바로 닫는다(사용자 결정).
//     일반 알림 토스트와 같은 시간(TOAST_MS 4초) 뒤 저절로 닫힌다(사용자 지시 2026-12-07). 새 철회가 묶음에 더해지면 그때부터 다시 잰다
//   같은 종류가 여럿이면 가장 최근 것 + ' 외 N건'으로 묶는다. [참가]는 가장 최근 만료 초대로, 닫기는 묶음 전부(사용자 결정)
export default function InviteToasts() {
  const { overlays } = useUi();
  const { inviteToasts, nicknames, joinFromToast, closeInviteToasts } = useChat();
  const [closing, setClosing] = useState<ReadonlySet<string>>(() => new Set());   // 닫기를 누른 토스트(view에서 빠질 때까지 숨김)
  const seenWithdrawn = useRef(new Set<string>());
  const collapsed = overlays.collapsed;

  useEffect(() => {
    const fresh = inviteToasts.filter((t) => t.kind === 'withdrawn' && !seenWithdrawn.current.has(t.id)).map((t) => t.id);
    for (const id of fresh) seenWithdrawn.current.add(id);
    if (collapsed && fresh.length) {
      setClosing((current) => new Set([...current, ...fresh]));
      closeInviteToasts(fresh);
    }
  }, [inviteToasts, collapsed, closeInviteToasts]);
  useEffect(() => {
    setClosing((current) => {
      const live = new Set(inviteToasts.map((t) => t.id));
      const next = new Set([...current].filter((id) => live.has(id)));
      return next.size === current.size ? current : next;
    });
  }, [inviteToasts]);

  const close = (ids: string[]) => {
    setClosing((current) => new Set([...current, ...ids]));
    closeInviteToasts(ids);
  };
  const shown = inviteToasts.filter((t) => !closing.has(t.id));
  // 철회 묶음 자동 닫기: 묶음의 가장 최근 철회가 바뀔 때마다 TOAST_MS를 다시 재고, 끝나면 그때 묶음 전부를 닫는다
  const withdrawn = shown.filter((t) => t.kind === 'withdrawn');
  const latestWithdrawn = withdrawn.length ? withdrawn[withdrawn.length - 1].id : '';
  const autoClose = useRef(() => {});
  autoClose.current = () => close(withdrawn.map((t) => t.id));
  useEffect(() => {
    if (!latestWithdrawn) return;
    const timer = window.setTimeout(() => autoClose.current(), TOAST_MS);
    return () => window.clearTimeout(timer);
  }, [latestWithdrawn]);
  return (
    <>
      {toastBundles(shown).map((bundle) => (
        <NoticeCard key={`invite-${bundle.kind}`} text={toastText(bundle, displayName(bundle.latest.from, bundle.latest.name, nicknames))}
          action={bundle.kind === 'expired' ? { label: '참가', onClick: () => void joinFromToast(bundle.latest.id) } : undefined}
          onClose={() => close(bundle.ids)} />
      ))}
    </>
  );
}
