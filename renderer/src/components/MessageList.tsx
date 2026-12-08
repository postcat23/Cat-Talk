import { useEffect, useLayoutEffect, useRef, useState, type MouseEvent } from 'react';
import { useUi } from '../state/UiContext';
import { useChat, type Focus } from '../hooks/useChatView';
import { useExport } from '../hooks/useChatExport';
import { badgeText } from '../chat/behind';
import Cat from './Cat';
import Message from './Message';
import styles from './MessageList.module.css';

const BOTTOM_SLOP = 2;
const NEAR_TOP = 200;   // 맨 위에서 이 거리 안에 들어오면 과거를 미리 불러온다

export default function MessageList() {
  const { settings, overlays } = useUi();
  const { items, query, live, focus, newest, behind, setLive, loadOlder, loadNewer, jumpTo, resend, cooldown } = useChat();
  const scroll = useRef<HTMLDivElement>(null);
  const firstId = useRef<string | undefined>(undefined);
  const height = useRef(0);   // 직전 scrollHeight: 과거 페이지가 붙은 만큼 scrollTop을 보정한다
  const searching = useRef(false);
  const searchTop = useRef(0);   // 검색을 풀면 HISTORY는 보던 자리로 돌아간다
  const focused = useRef<Focus | null>(null);
  // 지금 맨 아래인가(숏컷 표시 판단). 스크롤·창 변화 뒤에 잰다 — 접힘 고정처럼 따라가기만 멈추고 맨 아래에 있으면 숏컷을 띄우지 않는다
  const [bottom, setBottom] = useState(true);
  const collapsed = useRef(overlays.collapsed);   // 접힘(가장자리 불러오기를 멈춘다). 아래 효과들보다 먼저 갱신한다
  const exporter = useExport();
  // 메시지 우클릭 메뉴(채팅 내보내기, 1.2.0 예정): 누른 자리에 '내보내기' 하나. 밖을 누르거나 Esc·스크롤·창 전환이면 닫는다
  const [menu, setMenu] = useState<{ x: number; y: number; id: string } | null>(null);
  const menuEl = useRef<HTMLDivElement>(null);

  const atBottom = (el: HTMLDivElement) => el.scrollHeight - el.scrollTop - el.clientHeight < BOTTOM_SLOP;

  // 접힌 동안(사용자 명세 2026-12-07)은 가장자리 불러오기를 하지 않는다 — 고정한 창이 맨 아래에 있어도 뒤를 붙이거나 LIVE로 돌아가지 않게
  function loadNearEdge(el: HTMLDivElement) {
    if (collapsed.current) return;
    if (el.scrollTop < NEAR_TOP) void loadOlder();
    if (!live && atBottom(el)) void loadNewer();
  }

  // 펼치면 접기 전 위치 그대로다. 맨 아래였다면 평소 바닥 규칙대로: 접힌 사이 새 글이 없으면 다시 따라가고(LIVE),
  // 있으면 뒤를 이어 붙여 아래로 내려 읽게 하고 숏컷(+ 안 읽은 수)으로 최신에 갈 수 있게 둔다. 맨 아래가 아니었으면 그대로(HISTORY)
  useLayoutEffect(() => {
    const expanded = collapsed.current && !overlays.collapsed;
    collapsed.current = overlays.collapsed;
    const el = scroll.current;
    if (expanded && el && !query) loadNearEdge(el);
  }, [overlays.collapsed]);   // 접힘이 바뀔 때만(창·검색 변화는 아래 레이아웃 효과가 맡는다)

  // 검색 점프면 매치를 가운데로, LIVE면 맨 아래를 따라가고, 창 앞에 과거가 붙었으면 보던 위치를 그대로 둔다.
  useLayoutEffect(() => {
    const el = scroll.current;
    if (!el) return;
    const first = items[0]?.id;
    const target = focus && focus !== focused.current && !query
      ? el.querySelector<HTMLElement>(`[data-id="${CSS.escape(focus.id)}"]`) : null;
    focused.current = focus;
    const prepended = !live && !query && !searching.current && firstId.current !== undefined && first !== firstId.current
      && items.some((item) => item.id === firstId.current);
    if (query) {
      if (!searching.current) searchTop.current = el.scrollTop;
      el.scrollTop = 0;
    }
    else if (target) {
      const box = el.getBoundingClientRect(), row = target.getBoundingClientRect();
      el.scrollTop += row.top - box.top - (box.height - row.height) / 2;
    }
    else if (prepended) el.scrollTop += el.scrollHeight - height.current;
    else if (live) el.scrollTop = el.scrollHeight;
    else if (searching.current) el.scrollTop = searchTop.current;
    searching.current = Boolean(query);
    firstId.current = first;
    height.current = el.scrollHeight;
    setBottom(atBottom(el));
    if (!query) loadNearEdge(el);
  }, [items, query, live, focus]);

  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    const onDown = (e: globalThis.MouseEvent) => { if (!menuEl.current?.contains(e.target as Node)) close(); };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close(); };
    window.addEventListener('mousedown', onDown);
    window.addEventListener('keydown', onKey);
    window.addEventListener('blur', close);
    window.addEventListener('resize', close);
    return () => {
      window.removeEventListener('mousedown', onDown);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('blur', close);
      window.removeEventListener('resize', close);
    };
  }, [menu]);

  // 우클릭: 선택 중이 아니면 메뉴, 선택 중이면 그 메시지를 끝으로(사용자 명세). 검색 결과 목록에는 없다
  function onMenu(e: MouseEvent<HTMLDivElement>, id: string) {
    e.preventDefault();
    if (exporter.busy) return;
    if (exporter.range) { exporter.pick(id); return; }
    setMenu({ x: Math.min(e.clientX, window.innerWidth - 112), y: Math.min(e.clientY, window.innerHeight - 44), id });
  }

  function onScroll() {
    setMenu(null);
    const el = scroll.current;
    if (!el || query) return;
    height.current = el.scrollHeight;
    setBottom(atBottom(el));
    if (!atBottom(el)) setLive(false);
    loadNearEdge(el);
  }

  // 숏컷의 안 읽은 수(사용자 결정 2026-12-07): 작업표시줄 배지처럼 빨간 원·흰 숫자·99+, 알약 오른쪽 끝
  const unread = behind > 0 ? ` (새 메시지 ${behind}개)` : '';

  return (
    <>
      <div className={`${styles.scroll} thin-scroll`} ref={scroll} onScroll={onScroll} data-chat-scroll="">
        {items.length === 0 && <div className={`${styles.presence} ${styles.empty}`}>{query ? '검색 결과가 없습니다' : '대화를 기다리고 있습니다'}</div>}
        {items.map((item, i) => {
          if (item.kind === 'presence') {
            return settings.presence ? <div key={item.id} className={styles.presence}>{item.text}</div> : null;
          }
          // 직전 항목이 같은 발신자의 메시지가 아니면 묶음의 첫 메시지(lead)
          const prev = items[i - 1];
          const lead = !(prev && prev.kind === 'msg' && prev.sender === item.sender);
          const { seq } = item;
          // ↻ 재전송은 대화 화면에서만. 검색 결과는 누르면 그 위치로 점프하는 목록이라 붙이지 않는다
          return <Message key={item.id} message={item} lead={lead} afterNotice={settings.presence && prev?.kind === 'presence'}
            jumped={item.id === focus?.id} onJump={query && seq !== undefined ? () => void jumpTo(seq) : undefined}
            onResend={!query && item.resendable ? () => void resend(item.id) : undefined} resendDisabled={cooldown.active}
            selected={!query && exporter.selectedIds.has(item.id)}
            onPick={!query && exporter.range && !exporter.busy ? () => exporter.pick(item.id) : undefined}
            onMenu={query ? undefined : (e) => onMenu(e, item.id)} />;
        })}
      </div>
      {menu && (
        <div ref={menuEl} className={styles.ctx} role="menu" style={{ left: menu.x, top: menu.y }}>
          <button type="button" role="menuitem" onClick={() => { exporter.begin(menu.id); setMenu(null); }}>내보내기</button>
        </div>
      )}
      {/* '맨 아래로' 숏컷(사용자 명세·결정 2026-12-07): 모양은 최신 메시지 미리보기 알약 하나. 안 읽은 게 있으면 개수 배지가 붙고,
          위로 올려 읽거나 검색 점프 뒤처럼 안 읽은 게 없어도 개수 없이 보인다. 맨 아래로 따라잡으면(LIVE) 숨긴다. 누르면 최신으로.
          안 읽은 게 없고 맨 아래면 숨긴다 — 접으면 따라가기만 멈추므로(맨 아래 그대로) 접는 순간 알약이 뜨던 문제(1.1.1 제보) */}
      {!query && !live && newest && (behind > 0 || !bottom) && (
        <button className={styles.toBottom} aria-label={`맨 아래로${unread}: ${newest.author.name} ${newest.text}`} onClick={() => setLive(true)}>
          <span className={newest.author.avatar ? `${styles.pcat} ${styles.stand}` : styles.pcat}><Cat src={newest.author.avatar} framing="sprite" /></span>
          <span className={styles.pname}>{newest.author.name}</span>
          <span className={styles.pbody}>{newest.text}</span>
          {behind > 0 && <span className={styles.badge} data-badge="" aria-hidden="true">{badgeText(behind)}</span>}
        </button>
      )}
    </>
  );
}
