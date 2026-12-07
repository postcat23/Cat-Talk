import { useEffect, useRef, useState, type ReactNode } from 'react';
import { OVERLAY_HEIGHT, useUi, type ChatHeight, type Settings, type Side, type Theme } from '../state/UiContext';
import { useChat } from '../hooks/useChatView';
import { useChest } from '../hooks/useAutoChest';
import { updateStatusText, useUpdate, type UpdateState } from '../hooks/useAppUpdate';
import { useDisplays } from '../hooks/useDisplays';
import { gameStateLabel, STATE_LABEL } from '../chat/autoChest';
import { BLOCKS_UNAVAILABLE, NO_BLOCKED_USERS } from '../chat/messages';
import { PLAY_FEATURES } from '../chat/play';
import Cat from './Cat';
import FriendList from './FriendList';
import InvitePreviewButtons from './InvitePreviewButtons';
import styles from './Drawer.module.css';

// 앱 버전은 main의 app.getVersion()(package.json의 version)이다. '앱 업데이트' 배지로 늘 보인다(설치 버전).
// 브라우저 dev에는 Electron이 없어 표시하지 않는다.
const APP_VERSION = window.catTalk?.version ? `v${window.catTalk.version}` : null;
// 버전 배지 글자색(사용자 결정, 2026-11-13). 없는 상태(확인 중·확인 전)는 회색(--muted)
const UPDATE_TONE: Partial<Record<UpdateState, 'good' | 'warn' | 'bad'>> = {
  latest: 'good', disabled: 'good', downloading: 'warn', ready: 'warn', check_failed: 'bad', download_failed: 'bad',
};

const GAME_CHECK_MS = 3000;   // 드로어가 열려 있는 동안 게임 켜짐 여부를 다시 보는 간격(버튼 문구 '게임 재시작'·'게임 실행')

type Option<T> = { value: T; label: string };

const THEMES: Option<Theme>[] = [{ value: 'light', label: '라이트' }, { value: 'dark', label: '다크' }, { value: 'system', label: '시스템' }];
const SIDES: Option<Side>[] = [{ value: 'left', label: '왼쪽' }, { value: 'right', label: '오른쪽' }];
const HEIGHTS: Option<ChatHeight>[] = [{ value: '100%', label: '100%' }, { value: '70%', label: '70%' }, { value: '50%', label: '50%' }];
// 디스플레이 버튼: 1..count(main이 왼쪽부터 센 번호 = [식별] 오버레이 번호)
const displayOptions = (count: number): Option<string>[] => Array.from({ length: count }, (_, i) => ({ value: String(i + 1), label: String(i + 1) }));

type BoolKey = { [K in keyof Settings]: Settings[K] extends boolean ? K : never }[keyof Settings];
const SWITCHES: { key: BoolKey; label: string }[] = [
  { key: 'taskbarAlert', label: '작업 표시줄 알림' },
  { key: 'toastAlert', label: '팝업 알림' },
  { key: 'catInteraction', label: '고양이 상호작용 표시' },
  { key: 'presence', label: '입퇴장 문구 표시' },
  { key: 'clearCats', label: '모든 고양이 투명화' },
  // 플로팅 아바타(1.0.10, 사용자 명세): 투명화 바로 아래, 투명화와 독립. 창 배치처럼 main(window-state.json)이 저장한다
  { key: 'floatingAvatar', label: '플로팅 아바타' },
  { key: 'hideTaskbarIcon', label: '작업 표시줄에서 아이콘 숨기기' },
];

function Seg<T extends string>({ options, value, onChange }: { options: Option<T>[]; value: T; onChange: (v: T) => void }) {
  return (
    <div className={styles.seg}>
      {options.map((o) => (
        <button key={o.value} className={o.value === value ? styles.on : undefined} onClick={() => onChange(o.value)}>{o.label}</button>
      ))}
    </div>
  );
}

function Switch({ on, label, onToggle, disabled }: { on: boolean; label: string; onToggle: () => void; disabled?: boolean }) {
  return <button className={on ? `${styles.sw} ${styles.on}` : styles.sw} role="switch" aria-checked={on} aria-label={label} disabled={disabled} onClick={onToggle} />;
}

// 접는 섹션(친구 목록·차단 목록, 사용자 명세 2026-12-01): 제목 줄 전체가 토글이고 오른쪽 화살표가 펼침/접힘을 보여 준다
function Section({ title, open, onToggle, children }: { title: string; open: boolean; onToggle: () => void; children: ReactNode }) {
  return (
    <section className={styles.sec}>
      <h3><button className={styles.shead} aria-expanded={open} onClick={onToggle}>{title}<span className={styles.chev} aria-hidden="true" /></button></h3>
      {open && children}
    </section>
  );
}

export default function Drawer() {
  const { settings, overlays, dispatch } = useUi();
  const { me, accountStatus, saveSettings, sending, hasDraft, blockedUsers, blocksReady, setBlocked } = useChat();
  const apply = (patch: Partial<Settings>) => dispatch({ type: 'setSettings', patch });
  const set = (patch: Partial<Settings>) => { apply(patch); saveSettings(patch); };
  const chest = useChest();
  const displays = useDisplays();
  // Electron: 실제 상태(패치+플래그)가 버튼을 정한다. 브라우저 dev: 설정값만.
  const chestOn = chest ? chest.state === 'on' : settings.autoOpenChest;
  const chestBusy = !!chest && (chest.busy || chest.state === 'installing' || chest.state === 'restoring');
  // 끄기(플래그 삭제)는 호환 안 됨·게임 없음·설치 도구 불일치에서도 안전하므로 진행 중일 때만 막는다
  const enableBlocked = chestBusy || chest?.state === 'incompatible' || chest?.state === 'no_game' || chest?.state === 'patcher_mismatch';
  const turnChest = async (on: boolean) => {
    if (!chest) { set({ autoOpenChest: on }); return; }
    const result = await (on ? chest.enable('chest') : chest.disable('chest'));
    if (result.ok) set({ autoOpenChest: on });
  };
  // 모든 고양이 투명화: 게임 패치를 상자 자동 오픈과 함께 쓴다(설치돼 있으면 즉시, 아니면 같은 설치 흐름). 앱 안 고양이 표시도 이 설정을 따른다.
  const clearOn = chest ? chest.transparent === 'on' : settings.clearCats;
  const turnClear = async (on: boolean) => {
    if (!chest) { set({ clearCats: on }); return; }
    const result = await (on ? chest.enable('transparent') : chest.disable('transparent'));
    if (result.ok) set({ clearCats: on });
  };
  // 앱 업데이트(D-030): 내려받아 둔 업데이트를 [재시작하여 설치]로 적용(재시작)한다. 보내는 중이면 끝날 때까지 막고,
  // 쓰던 글이 있으면 대화 영역에 확인 카드를 띄우므로 드로어를 닫아 가리지 않게 한다.
  // 상자 설치·원본 복원 진행 카드가 떠 있는 동안(결과 문구 포함)에도 막는다 — 재시작이 게임 패치 흐름을 끊지 않게(D-039)
  const update = useUpdate();
  const updateReady = update?.state === 'ready';
  const updateFailed = update?.state === 'check_failed' || update?.state === 'download_failed';
  const updateText = update ? updateStatusText(update) : '';
  const updateBlocked = sending || !!chest?.progress;
  // 드로어를 열 때마다 확인한다(버튼 없음). 진행 중·준비됨·직전 확인 30초 이내면 main이 묻지 않는다
  const checkUpdate = update?.check;
  useEffect(() => { if (overlays.drawerOpen) checkUpdate?.(); }, [overlays.drawerOpen, checkUpdate]);
  const startUpdate = () => {
    if (!update || updateBlocked) return;
    const draft = hasDraft();
    if (draft) dispatch({ type: 'closeOverlays' });
    update.request(draft);
  };
  // 게임 재시작·실행: 드로어가 열려 있는 동안 게임이 켜졌는지 다시 보고 버튼 문구를 맞춘다.
  // 게임을 못 찾았거나 상자 설치·복원·재시작이 진행 중(결과 문구 포함)이면 막는다
  const refreshGame = chest?.refreshGame;
  useEffect(() => {
    if (!overlays.drawerOpen || !refreshGame) return;
    void refreshGame();
    const timer = window.setInterval(() => void refreshGame(), GAME_CHECK_MS);
    return () => clearInterval(timer);
  }, [overlays.drawerOpen, refreshGame]);
  const gameRunning = chest?.game?.running === true;
  const gameBlocked = !chest?.game?.found || chestBusy || !!chest?.progress;
  // 친구 목록·차단 목록 접기: 기억하지 않고 드로어를 열 때마다 친구 펼침 · 차단 접힘으로 시작한다(사용자 결정 2026-12-01)
  const [friendsOpen, setFriendsOpen] = useState(true);
  const [blocksOpen, setBlocksOpen] = useState(false);
  useEffect(() => {
    if (!overlays.drawerOpen) return;
    setFriendsOpen(true);
    setBlocksOpen(false);
  }, [overlays.drawerOpen]);
  // 드로어가 대화 영역(입력창 제외) 바닥까지 꽉 차면 하단 둥근 모서리를 없앤다 — 뒤 패널이 모서리로 비치지 않게(70%·50%의 .full과 같은 규칙).
  // 꽉 차는지는 모니터 세로 길이·내용(차단 목록 등)에 따라 달라 크기가 바뀔 때마다 다시 본다(사용자 결정, 2026-11-17)
  const aside = useRef<HTMLElement>(null);
  const [filled, setFilled] = useState(false);
  useEffect(() => {
    const el = aside.current, area = el?.parentElement;
    if (!el || !area) return;
    const check = () => setFilled(el.offsetHeight >= area.clientHeight - 1);
    const observer = new ResizeObserver(check);
    observer.observe(el);
    observer.observe(area);
    return () => observer.disconnect();
  }, []);

  return (
    <aside ref={aside} className={['thin-scroll', styles.drawer, overlays.drawerOpen && styles.show, OVERLAY_HEIGHT[settings.height] === '100%' ? styles.full : styles.tall,
      filled && styles.flat].filter(Boolean).join(' ')} aria-label="메뉴">
      {/* 헤더 한 줄: 유저 프로필 … 닫기. 실아바타는 배경 없이 아래 구분선 위에 서 있다 */}
      <div className={me?.avatar ? `${styles.dhead} ${styles.standing}` : styles.dhead}>
        <div className={styles.acct}>
          <span className={me?.avatar ? `${styles.av} ${styles.stand}` : styles.av}><Cat src={me?.avatar} framing="sprite" /></span>
          <div><strong>{me?.name ?? '계정 확인 중'}</strong><div className={styles.sub}>{accountStatus}</div></div>
        </div>
        <button className={styles.dclose} aria-label="닫기" onClick={() => dispatch({ type: 'closeOverlays' })}>×</button>
      </div>
      <div className={styles.divider} />
      {/* 앱 업데이트: 프로필 바로 아래(사용자 지시 2026-11-24 — 전에는 차단 목록 아래 맨 밑). 버그 신고·요청 사항은 맨 밑 그대로 */}
      <div className={styles.update}>
        <div className={styles.uhead}>앱 업데이트</div>
        <div className={styles.urow}>
          {APP_VERSION && <span className={styles.ubadge} data-tone={update ? UPDATE_TONE[update.state] : undefined}>{APP_VERSION}</span>}
          {updateText && <span className={styles.utext}>{updateText}</span>}
          {updateReady && <button className={styles.upbtn} disabled={updateBlocked} onClick={startUpdate}>재시작하여 설치</button>}
          {updateFailed && <button className={`${styles.upbtn} ${styles.retry}`} onClick={update?.retry}>다시 시도</button>}
        </div>
      </div>
      <div className={styles.divider} />
      <h3>설정</h3>
      <div className={styles.set}><span>테마</span><Seg options={THEMES} value={settings.theme} onChange={(theme) => set({ theme })} /></div>
      {/* 디스플레이 선택(사용자 명세, 2026-11-18): 모니터가 2개 이상일 때만. 지금 창이 있는 모니터가 켜져 있고, 누르면 그 모니터로
          옮긴다(채팅 위치·높이 유지). [식별]은 각 모니터 가운데에 번호를 잠깐 띄운다. 저장은 main(window-state.json)이 한다 */}
      {displays && displays.count > 1 && (
        <div className={styles.set}>
          <span>디스플레이 선택</span>
          <div className={styles.dsel}>
            <Seg options={displayOptions(displays.count)} value={String(displays.current)} onChange={(n) => window.catTalk?.display.select(Number(n))} />
            <button className={`${styles.cbtn} ${styles.active}`} onClick={() => window.catTalk?.display.identify()}>식별</button>
          </div>
        </div>
      )}
      <div className={styles.set}><span>채팅 위치</span><Seg options={SIDES} value={settings.side} onChange={(side) => set({ side })} /></div>
      <div className={styles.set}><span>채팅 높이</span><Seg options={HEIGHTS} value={settings.height} onChange={(height) => set({ height })} /></div>
      <div className={styles.set}>
        <span>채팅 투명도</span>
        <input className={styles.range} type="range" min={20} max={100} value={settings.opacity} aria-label="채팅 투명도"
          onChange={(e) => apply({ opacity: Number(e.target.value) })}
          onPointerUp={() => saveSettings({ opacity: settings.opacity })} onKeyUp={() => saveSettings({ opacity: settings.opacity })} />
      </div>
      {SWITCHES.map(({ key, label }) => (
        <div key={key} className={styles.set}>
          <span>{label}</span>
          {key === 'clearCats'
            ? <Switch on={clearOn} label={label} disabled={clearOn ? chestBusy : enableBlocked} onToggle={() => void turnClear(!clearOn)} />
            : <Switch on={settings[key]} label={label} onToggle={() => set({ [key]: !settings[key] })} />}
        </div>
      ))}
      {/* 게임 카드(상자 카드와 같은 모양): 재시작(켜져 있으면 카운트다운 뒤 종료 → Steam 해제 대기 → 재실행)·실행(꺼져 있으면).
          대화 기록은 그대로. 브라우저 dev엔 없다 */}
      {chest && (
        <div className={styles.chest}>
          <span className={styles.cicon}>🎮</span>
          <span className={styles.ctitle}>
            게임
            {chest.game && <span className={styles.cstate}>{gameStateLabel(chest.game)}</span>}
          </span>
          <div className={styles.cbtns}>
            <button className={`${styles.cbtn} ${styles.active}`} disabled={gameBlocked} onClick={() => void chest.restartGame()}>{gameRunning ? '재시작' : '실행'}</button>
          </div>
        </div>
      )}
      {/* 구분선은 프로필↔앱 업데이트, 앱 업데이트↔설정, 설정 영역↔친구·차단 목록 3개. 상자 카드는 자체 배경이 구분 역할.
          켜기 = 설치돼 있으면 플래그만, 아니면 카운트다운 후 설치(재적용 포함), 끄기 = 플래그 삭제(D-019) */}
      <div className={styles.chest}>
        <span className={styles.cicon}>📦</span>
        <span className={styles.ctitle}>
          상자 자동 오픈
          {chest?.state && <span className={styles.cstate}>{STATE_LABEL[chest.state]}</span>}
        </span>
        <div className={styles.cbtns}>
          <button className={chestOn ? `${styles.cbtn} ${styles.active}` : styles.cbtn} aria-pressed={chestOn} disabled={enableBlocked}
            onClick={() => void turnChest(true)}>켜기</button>
          <button className={chestOn ? styles.cbtn : `${styles.cbtn} ${styles.active}`} aria-pressed={!chestOn} disabled={chestBusy}
            onClick={() => void turnChest(false)}>끄기</button>
        </div>
      </div>
      {/* 플레이(사용자 명세, 2026-11-17): 재미 기능 켜기/끄기. 헤더 아래 기능마다 한 줄(chat/play.ts PLAY_FEATURES에 행을 더한다).
          내 화면·내 입력에만 적용되고 남의 화면은 그대로다. 상자 카드와 같은 모양·버튼 */}
      <div className={`${styles.chest} ${styles.play}`}>
        <div className={styles.phead}>
          <span className={styles.cicon}>🎉</span>
          <span className={styles.ctitle}>플레이</span>
        </div>
        {PLAY_FEATURES.map(({ key, label, hint }) => (
          <div key={key} className={styles.prow}>
            <span>{label}<span className={styles.cstate}>{hint}</span></span>
            <div className={styles.cbtns} role="group" aria-label={label}>
              <button className={settings[key] ? `${styles.cbtn} ${styles.active}` : styles.cbtn} aria-pressed={settings[key]}
                onClick={() => set({ [key]: true })}>켜기</button>
              <button className={settings[key] ? styles.cbtn : `${styles.cbtn} ${styles.active}`} aria-pressed={!settings[key]}
                onClick={() => set({ [key]: false })}>끄기</button>
            </div>
          </div>
        ))}
      </div>
      <div className={styles.divider} />
      {/* 친구 목록(feat/lobby-invite): 차단 목록 바로 위. 온라인인 Steam 친구(차단 제외, 캣톡 ON 먼저) */}
      <Section title="친구 목록" open={friendsOpen} onToggle={() => setFriendsOpen((v) => !v)}>
        <FriendList />
        <InvitePreviewButtons />
      </Section>
      {/* 차단 목록(D-033): 앱에서 차단한 사람(이름은 닉네임 반영). 해제하면 목록·대화에 다시 보인다.
          3행까지 보이고 넘치면 목록 안에서 스크롤한다(사용자 결정 2026-12-01) */}
      <Section title="차단 목록" open={blocksOpen} onToggle={() => setBlocksOpen((v) => !v)}>
        {!blocksReady ? <p className={styles.bnote}>{BLOCKS_UNAVAILABLE}</p>
          : blockedUsers.length === 0 ? <p className={styles.bnote}>{NO_BLOCKED_USERS}</p>
          : (
            <div className={`thin-scroll ${styles.blist}`}>
              {blockedUsers.map((u) => (
                <div key={u.id} className={styles.set}>
                  <span className={styles.bname}>{u.name}</span>
                  <button className={styles.bbtn} onClick={() => void setBlocked(u.id, false)}>차단 해제</button>
                </div>
              ))}
            </div>
          )}
      </Section>
      {/* 버그 신고·요청 사항(D-050): 앱 가운데 모달 → Discord 포럼. 웹훅이 없는 빌드(dev 등)는 비활성. 브라우저 dev엔 없다 */}
      {window.catTalk && (
        <div className={styles.report}>
          <button className={styles.rbtn} disabled={!window.catTalk.report.available} onClick={() => dispatch({ type: 'openReport', kind: 'bug' })}>버그 신고</button>
          <button className={styles.rbtn} disabled={!window.catTalk.report.available} onClick={() => dispatch({ type: 'openReport', kind: 'request' })}>요청 사항</button>
        </div>
      )}
    </aside>
  );
}
