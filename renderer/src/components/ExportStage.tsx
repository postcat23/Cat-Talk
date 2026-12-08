import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { splitPages } from '../chat/exportChat';
import { useExport } from '../hooks/useChatExport';
import Message from './Message';
import styles from './ExportStage.module.css';

// 채팅 내보내기 [캡처](1.2.0 예정, 사용자 명세·결정 2026-12-07). 고른 메시지를 채팅창(스크롤 영역) 자리·너비에 이어 그리고(스트립 —
// 채팅창과 같은 여백·간격·말풍선, 현재 테마), 채팅창에 보이는 높이 안에서 메시지 사이 간격으로 끊은 장(chat/exportChat.ts splitPages)을
// 하나씩 보여 주며 main이 창에서 그 영역을 떠 PNG로 저장한다(화면 배율 그대로). 각 장 높이는 담긴 내용만큼(사용자 결정).
// 무대는 패널 본체 밖(body)에 그려 채팅 투명도와 무관하게 불투명하다. 저장하는 동안 채팅창 위에 장이 차례로 잠깐 보인다.
const frame = () => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));

interface Frame { left: number; top: number; width: number; pageHeight: number }

export default function ExportStage() {
  const { job, setProgress, finishCapture } = useExport();
  const stage = useRef<HTMLDivElement>(null);
  const strip = useRef<HTMLDivElement>(null);
  const [place, setPlace] = useState<Frame | null>(null);
  const [clip, setClip] = useState({ top: 0, height: 0 });

  // 채팅창(스크롤 영역)의 자리·너비(스크롤바 제외)·보이는 높이
  useLayoutEffect(() => {
    if (!job) { setPlace(null); return; }
    const scroll = document.querySelector<HTMLElement>('[data-chat-scroll]');
    if (!scroll) { finishCapture({ ok: false, pages: 0 }); return; }
    const r = scroll.getBoundingClientRect();
    setPlace({ left: Math.round(r.left), top: Math.round(r.top), width: scroll.clientWidth, pageHeight: scroll.clientHeight });
    setClip({ top: 0, height: scroll.clientHeight });
  }, [job, finishCapture]);

  useEffect(() => {
    if (!job || !place) return;
    let alive = true;   // StrictMode(dev)·취소로 효과가 걷히면 남은 장을 찍지 않는다
    void (async () => {
      const api = window.catTalk?.chatExport;
      let done = 0;
      let ok = false;
      try {
        await frame();
        if (!alive) return;
        const el = strip.current;
        if (!api || !el) throw new Error('no_stage');
        const base = el.getBoundingClientRect().top;
        const boxes = [...el.querySelectorAll<HTMLElement>(':scope > [data-id]')].map((m) => {
          const b = m.getBoundingClientRect();
          return { top: b.top - base, bottom: b.bottom - base };
        });
        const pages = splitPages(boxes, el.scrollHeight, place.pageHeight);
        const session = await api.start();
        if (!alive) return;
        if (!session.ok || !session.stamp) throw new Error('start');
        let n = session.next ?? 1;
        setProgress(0, pages.length);
        for (const page of pages) {
          setClip({ top: page.top, height: page.height });
          await frame();
          if (!alive) return;
          const r = stage.current!.getBoundingClientRect();
          const result = await api.capture({ stamp: session.stamp, n,
            rect: { x: Math.round(r.left), y: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height) } });
          if (!alive) return;
          if (!result.ok) throw new Error('capture');
          n = (result.n ?? n) + 1;
          setProgress(++done, pages.length);
        }
        ok = done > 0;
      } catch {
        ok = false;
      }
      api?.captured({ ok, pages: done, messages: job.rows.length });
      finishCapture({ ok, pages: done });
    })();
    return () => { alive = false; };
  }, [job, place, setProgress, finishCapture]);

  if (!job || !place) return null;
  return createPortal(
    <div ref={stage} className={styles.stage} aria-hidden="true"
      style={{ left: place.left, top: place.top, width: place.width, height: clip.height }}>
      <div ref={strip} className={styles.strip} style={{ transform: `translateY(${-clip.top}px)` }}>
        {job.rows.map(({ message, lead }) => <Message key={message.id} message={message} lead={lead} />)}
      </div>
    </div>,
    document.body,
  );
}
