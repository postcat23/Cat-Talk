import { useUi } from '../state/UiContext';
import { useChat } from '../hooks/useChatView';
import { PREVIEW_BUTTONS } from '../chat/invitePreview';
import styles from './FriendList.module.css';

// 초대 받기 미리보기(개발용 — -beta 빌드·브라우저 dev에서만, 사용자 지시 2026-12-07, chat/invitePreview.ts).
// 드로어 친구 목록 아래 시나리오 버튼 묶음. 누르면 드로어를 닫고 가짜 초대(또는 [만료]는 바로 만료 토스트)를 더한다
export default function InvitePreviewButtons() {
  const { dispatch } = useUi();
  const { invitePreview } = useChat();
  if (!invitePreview) return null;
  return (
    <div className={styles.preview}>
      <span className={styles.ptitle}>초대 받기 미리보기</span>
      <div className={styles.pbtns}>
        {PREVIEW_BUTTONS.map(({ scenario, label }) => (
          <button key={scenario} type="button" className={styles.act} data-preview={scenario} onClick={() => { dispatch({ type: 'closeOverlays' }); invitePreview(scenario); }}>{label}</button>
        ))}
      </div>
    </div>
  );
}
