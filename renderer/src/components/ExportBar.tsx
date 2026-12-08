import { EXPORT_TEXT, useExport } from '../hooks/useChatExport';
import styles from './ExportBar.module.css';

// 채팅 내보내기 막대(1.2.0 예정, 사용자 결정 2026-12-07 — 선택 중에는 입력창 자리). 시작만 잡혔으면 안내 + [취소],
// 범위가 정해지면 'N개 선택' + [캡처][텍스트 저장][복사][취소]. Esc도 취소(useChatExport). 저장 중에는 버튼을 막고 진행을 보인다.
// [캡처]·[텍스트 저장]은 설치본(파일 저장)에서만 — 브라우저 dev는 복사만
export default function ExportBar() {
  const { range, selected, busy, progress, capture, saveText, copy, cancel } = useExport();
  if (!range) return null;
  if (range.end === null) {
    return (
      <div className={styles.bar} role="toolbar" aria-label="채팅 내보내기">
        <div className={styles.line}>
          <span className={styles.hint}>{EXPORT_TEXT.hint}</span>
          <button type="button" className={styles.cancel} onClick={cancel}>취소</button>
        </div>
      </div>
    );
  }
  const api = window.catTalk?.chatExport;
  const none = selected.length === 0;
  const status = busy === 'capture'
    ? (progress ? `캡처 중… ${progress.done}/${progress.total}` : '캡처 준비 중…')
    : busy ? '저장 중…' : none ? EXPORT_TEXT.empty : `${selected.length}개 선택`;
  return (
    <div className={styles.bar} role="toolbar" aria-label="채팅 내보내기">
      <div className={styles.line}><span className={styles.count}>{status}</span></div>
      <div className={styles.acts}>
        <button type="button" disabled={!api || none || !!busy} onClick={capture}>캡처</button>
        <button type="button" disabled={!api || none || !!busy} onClick={() => void saveText()}>텍스트 저장</button>
        <button type="button" disabled={none || !!busy} onClick={() => void copy()}>복사</button>
        <button type="button" className={styles.cancel} disabled={!!busy} onClick={cancel}>취소</button>
      </div>
    </div>
  );
}
