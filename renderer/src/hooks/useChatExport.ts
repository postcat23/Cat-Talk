import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { exportable, exportText, rangeItems, withLead, type ExportRange } from '../chat/exportChat';
import type { ChatItem, ChatMessage } from '../chat/model';
import type { ToastOptions } from './useChatView';

// 채팅 내보내기 상태(1.2.0 예정, 사용자 명세·결정 2026-12-07 — 규칙은 chat/exportChat.ts).
//   메시지 우클릭 '내보내기'(MessageList) → 시작. 끝 메시지를 우클릭하거나 누르면 끝(다시 누르면 끝을 바꾼다).
//   선택 중에는 입력창 자리에 막대(ExportBar): 시작만이면 안내 + [취소], 범위가 정해지면 'N개 선택' + [캡처][텍스트 저장][복사][취소]. Esc도 취소.
//   [캡처]는 ExportStage가 채팅창 자리에 장마다 그려 main이 떠서 저장한다. 끝나면(성공) 선택을 닫고 결과를 토스트로 알린다.
//   저장 위치 = 문서\Cat Talk\chatting(사용자 결정 — 설치 폴더는 자동 업데이트 때 지워진다). 브라우저 dev에는 저장이 없고 복사만 된다.
//   사진·텍스트 저장 성공 토스트에는 [폴더 열기](그 폴더를 탐색기로 열고 토스트를 닫음)를 붙이고 10초 보인다(사용자 결정 2026-12-08). 복사·실패 토스트는 그대로.
export type ExportKind = 'capture' | 'text' | 'copy';
export interface CaptureJob { id: number; rows: { message: ChatMessage; lead: boolean }[] }

export interface ChatExport {
  range: ExportRange | null;
  selected: ChatMessage[];               // 내보낼 메시지(범위 확정 전에는 시작 메시지 하나)
  selectedIds: ReadonlySet<string>;      // 하이라이트
  busy: ExportKind | null;
  progress: { done: number; total: number } | null;   // 캡처 진행(장)
  job: CaptureJob | null;                // ExportStage가 그린다
  begin(id: string): void;
  pick(id: string): void;
  cancel(): void;
  capture(): void;
  saveText(): void;
  copy(): void;
  setProgress(done: number, total: number): void;
  finishCapture(result: { ok: boolean; pages: number }): void;
}

const FOLDER = '문서\\Cat Talk\\chatting';
export const SAVED_TOAST_MS = 10000;
export const EXPORT_TEXT = {
  hint: '끝 메시지를 누르세요',
  empty: '내보낼 채팅이 없어요',
  dropped: '선택한 메시지가 목록에서 빠져 내보내기를 취소했어요',
  captured: (pages: number) => `사진 ${pages}장을 저장했어요 (${FOLDER})`,
  captureFailed: '사진을 저장하지 못했어요',
  saved: `텍스트로 저장했어요 (${FOLDER})`,
  saveFailed: '텍스트를 저장하지 못했어요',
  copied: (count: number) => `채팅 ${count}개를 복사했어요`,
  copyFailed: '복사하지 못했어요',
  openFolder: '폴더 열기',
  openFailed: '폴더를 열지 못했어요',
};

export function useChatExport(items: readonly ChatItem[], query: string, notify: (text: string, options?: ToastOptions) => void): ChatExport {
  const [range, setRange] = useState<ExportRange | null>(null);
  const [busy, setBusyState] = useState<ExportKind | null>(null);
  const [progress, setProgressState] = useState<{ done: number; total: number } | null>(null);
  const [job, setJob] = useState<CaptureJob | null>(null);
  const jobId = useRef(0);
  const busyRef = useRef<ExportKind | null>(null);   // 연타·Esc 판정은 그리기 전에도 바로 보이게 ref로
  const setBusy = useCallback((value: ExportKind | null) => {
    busyRef.current = value;
    setBusyState(value);
  }, []);

  const ranged = useMemo(() => (range ? rangeItems(items, range) : null), [items, range]);
  const selected = useMemo(() => (ranged ? exportable(ranged) : []), [ranged]);
  const selectedIds = useMemo(() => new Set(selected.map((m) => m.id)), [selected]);

  const cancel = useCallback(() => {
    if (busyRef.current) return;
    setRange(null);
  }, []);

  // 시작·끝 메시지가 지금 목록에서 빠지면(로비 이동·새 글에 밀려남) 선택을 끝낸다. 검색을 열어도 끝낸다(알리지 않음).
  // 저장 중에는 그린 내용(job·글)이 이미 정해져 있어 그대로 둔다
  useEffect(() => {
    if (!range || busy) return;
    if (query) setRange(null);
    else if (!ranged) {
      setRange(null);
      notify(EXPORT_TEXT.dropped);
    }
  }, [range, ranged, query, busy, notify]);

  useEffect(() => {
    if (!range) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || busyRef.current) return;
      e.preventDefault();
      setRange(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [range]);

  const begin = useCallback((id: string) => {
    if (!busyRef.current) setRange({ start: id, end: null });
  }, []);
  const pick = useCallback((id: string) => {
    if (!busyRef.current) setRange((r) => (r ? { ...r, end: id } : r));
  }, []);

  // 저장 성공 토스트의 [폴더 열기]. 못 열면(그 사이 폴더를 지움 등) 안내만
  const savedToast = useMemo<ToastOptions>(() => ({
    showMs: SAVED_TOAST_MS,
    action: {
      label: EXPORT_TEXT.openFolder,
      onClick: () => {
        const api = window.catTalk?.chatExport;
        if (!api) return;
        api.openFolder().then((r) => { if (!r.ok) notify(EXPORT_TEXT.openFailed); }, () => notify(EXPORT_TEXT.openFailed));
      },
    },
  }), [notify]);

  const capture = useCallback(() => {
    if (!window.catTalk?.chatExport || !selected.length || busyRef.current) return;
    setBusy('capture');
    setProgressState(null);
    setJob({ id: ++jobId.current, rows: withLead(selected) });
  }, [selected, setBusy]);
  const setProgress = useCallback((done: number, total: number) => setProgressState({ done, total }), []);
  const finishCapture = useCallback(({ ok, pages }: { ok: boolean; pages: number }) => {
    setJob(null);
    setBusy(null);
    setProgressState(null);
    if (ok) notify(EXPORT_TEXT.captured(pages), savedToast);
    else notify(EXPORT_TEXT.captureFailed);
    if (ok) setRange(null);
  }, [notify, savedToast, setBusy]);

  const saveText = useCallback(async () => {
    const api = window.catTalk?.chatExport;
    if (!api || !selected.length || busyRef.current) return;
    setBusy('text');
    const result = await api.saveText(exportText(selected)).catch(() => ({ ok: false }));
    setBusy(null);
    if (result.ok) notify(EXPORT_TEXT.saved, savedToast);
    else notify(EXPORT_TEXT.saveFailed);
    if (result.ok) setRange(null);
  }, [selected, notify, savedToast, setBusy]);

  // 복사: 설치본은 main(클립보드), 브라우저 dev는 navigator.clipboard
  const copy = useCallback(async () => {
    if (!selected.length || busyRef.current) return;
    const api = window.catTalk?.chatExport;
    const text = exportText(selected);
    setBusy('copy');
    let ok = false;
    try {
      ok = api ? (await api.copyText(text)).ok : (await navigator.clipboard.writeText(text), true);
    } catch {
      ok = false;
    }
    setBusy(null);
    notify(ok ? EXPORT_TEXT.copied(selected.length) : EXPORT_TEXT.copyFailed);
    if (ok) setRange(null);
  }, [selected, notify, setBusy]);

  return { range, selected, selectedIds, busy, progress, job, begin, pick, cancel, capture, saveText, copy, setProgress, finishCapture };
}

export const ExportContext = createContext<ChatExport | null>(null);

export function useExport() {
  const value = useContext(ExportContext);
  if (!value) throw new Error('useExport must be used inside ExportContext');
  return value;
}
