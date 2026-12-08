import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { rpc } from '../rpc';
import { useUi, type Settings } from '../state/UiContext';
import { CHAT_SEND_PAUSED, errorText, JOIN_FAILED, noticeText, PROFILE_OPENING, TRADE_OPENING, VIEW_UNAVAILABLE } from '../chat/messages';
import {
  accountStatus, authorProfile, connState, displayName, isPresence, SETTING_KEYS, settingsFromView, toChatItems, toParticipant,
  type AuthorAvatars, type AvatarLookup, type ChatItem, type ChatMessage, type ConnState, type Participant, type ViewContext, type ViewMessage, type ViewResponse,
  type PlaylistEntry, type WantedEvent, type WantedResult,
} from '../chat/model';
import { CARD_MS, MAX_ENTRIES, PL_EXISTS, PL_FULL } from '../chat/playlist';
import type { Friend, IncomingInvite, InviteToast } from '../chat/friends';
import { admitEvents, finishEvent } from '../chat/playQueue';
import { admitEvent, matchEvent, type EventPlay } from '../chat/events';
import { takeArrivals, type ArrivalTracker } from '../chat/arrivals';
import { trackBehind, type Behind } from '../chat/behind';
import type { ReactionStack } from './useReactionStack';

const POLL_MS = 600;   // D-007: push 없이 view 폴링으로 전체 상태를 재구성한다
const WARN_FAILED = '경고를 보내지 못했습니다. 연결 상태를 확인하고 다시 시도해 주세요.';   // 경고 쓰기 실패 안내(D-052)
const PRAISE_FAILED = '칭찬을 보내지 못했습니다. 연결 상태를 확인하고 다시 시도해 주세요.';   // 칭찬 쓰기 실패 안내(1.0.8, 경고의 거울)
// 같은 대상 발동 화면 취합(공개수배·칭찬 도장, 10초)은 chat/playQueue.ts
const MAX_SEEN_REACTIONS = 256;
const MAX_AVATAR_REQUEST = 32;   // 사이드카 상한(64) 안에서 나눠 받는다. 남은 건 다음 폴링에
const DRAFT_SAVE_MS = 300;
const PAGE_SIZE = 50;     // LIVE 창·load-more 단위. 검색은 view 기본값(100)
const MAX_LIVE_LIMIT = 1000;   // 사이드카 상한
const JUMP_CONTEXT = 25;   // 검색 점프: 매치 앞뒤로 불러올 개수
const HIGHLIGHT_MS = 2000;   // MessageList.module.css jumped 애니메이션과 같은 시간
// 전송 쿨다운(사용자 결정, 2026-11-13). worker(업스트림, 불변)는 직전 전송 시도 후 1.0초 안의 전송을 Steam에 보내지 않고
// failed로 돌린다. 전송(Enter·전송 버튼·↻ 재전송)을 낸 순간부터 이 시간 동안 다음 전송을 막아 그 실패를 만들지 않는다.
// 1300 = 1.0초 + 관측 최대 흔들림 203ms + 여유 약 100ms(사용자 결정). 사이드카는 바로 접수하지만 worker는 0.15초 주기로 큐를
// 꺼내므로(접수→처리 0~172ms) worker가 보는 간격이 낸 간격보다 짧아질 수 있다. 실측(가짜 송신, 210쌍): 1.10초 4/30·1.15초 2/30·
// 1.20초 0/30 실패. 남는 드문 실패는 ↻ 재전송이 받는다 — D-049
export const SEND_COOLDOWN_MS = 1300;

// 화면의 대화 창. 검색 결과는 여기 넣지 않아 검색을 풀면 그대로 돌아온다
interface Timeline { messages: ViewMessage[]; hasMore: boolean; hasNewer: boolean }
const EMPTY_TIMELINE: Timeline = { messages: [], hasMore: false, hasNewer: false };

// 반응 이미지는 PNG data URI만 그린다(upstream app.js와 같은 검사)
const png = (uri: string | undefined) => (uri?.startsWith('data:image/png;base64,') ? uri : undefined);

// 안내 토스트. action = 버튼 하나(누르면 토스트를 닫고 실행), showMs = 보이는 시간(없으면 TOAST_MS 4초).
// 채팅 내보내기 저장 토스트의 [폴더 열기]·10초(사용자 결정 2026-12-08)
export interface ToastOptions { action?: { label: string; onClick(): void }; showMs?: number }
export interface Toast extends ToastOptions { id: number; text: string }
export interface Focus { id: string }   // 점프 대상. 점프마다 새 객체라 같은 메시지로 다시 가도 스크롤한다
export interface RestoredDraft { text: string }   // 같은 글이어도 복원마다 새 객체라 입력창이 다시 받는다
// 전송 쿨다운 표시용. key는 쿨다운을 시작할 때마다 올라 진행 링 애니메이션을 처음부터 다시 그린다
export interface Cooldown { active: boolean; key: number }
// 플리(D-053) 상단 카드: 추가 알림(로비 누군가 넣음, 본인 포함) / 랜덤 결과(본인만). CARD_MS 뒤 사라진다
export interface PlaylistCard { key: string; kind: 'added' | 'random'; video: string; by?: string }

export interface Chat {
  items: ChatItem[];
  participants: Participant[];
  me: Participant | null;
  nicknames: Record<string, string>;   // 현재 계정의 표시 이름 덮어쓰기(steam_id → 이름, D-032)
  blockedUsers: { id: string; name: string }[];   // 앱 차단 목록(D-033). name은 닉네임 반영, 이름을 모르면 Steam ID
  blocksReady: boolean;                           // 차단 목록을 읽지 못했으면 false(업스트림이 상대 대화를 보류)
  conn: ConnState;
  accountStatus: string;
  notice: string;
  toast: Toast | null;
  canSend: boolean;
  // 1.0.8 티어: 채팅 송신(T1)이 멈춰도 Cat Talk 명령(경고·칭찬·플리, T0)은 쓸 수 있다 — 입력창은 이것으로 연다
  canCommand: boolean;
  degraded: string[];   // 멈춘 게이트(chat_send·avatars). 소프트 배너 문구의 재료
  incoming: number | undefined;
  // 플로팅 아바타(1.0.10): 대화 목록에 보이는 마지막 채팅의 발화자(본인 포함, own). 대화가 없으면 null(실루엣). 검색 중에도 갱신된다
  lastSpeaker: (Participant & { own: boolean }) | null;
  // 게임 기본 고양이(아바타 준비 전·브라우저 dev면 undefined → 실루엣). 로비 밖이라 스킨을 모르는 친구 목록·초대 모달이 쓴다
  defaultAvatar: string | undefined;
  // 친구 목록·받은 초대(feat/lobby-invite 2인 실측 베타, chat/friends.ts). 요청이 접수되면 true — 결과(응답 대기·입장)는 다음 view로 온다
  friends: Friend[];
  invites: IncomingInvite[];
  inviteFriend(id: string): Promise<boolean>;
  joinFriend(id: string): Promise<boolean>;
  // 받은 초대 카드에 답한다 — 같은 로비 초대 묶음(nonces) 전부에, [참가]여도 입장은 한 번(사용자 명세 2026-12-07)
  answerInvite(nonces: string[], answer: 'accept' | 'decline'): Promise<boolean>;
  // 받은 초대 모달이 실제로 1초 넘게 보였다(InviteModal). 이때만 worker가 보낸 쪽에 '받음'을 보낸다(보안 수정 2026-12-03)
  seenInvite(nonce: string): void;
  // 응답 없이 끝난 받은 초대 토스트(만료·철회, 닫을 때까지). [참가] = 늦은 참가(로비를 다시 확인한 뒤 입장), 닫기 = 묶음 전부(12-07)
  inviteToasts: InviteToast[];
  joinFromToast(id: string): Promise<boolean>;
  closeInviteToasts(ids: string[]): void;
  restoredDraft: RestoredDraft | null;
  query: string;
  live: boolean;   // 바닥에서 최신을 따라가는 중. 아니면 창을 고정한다
  focus: Focus | null;
  // HISTORY 중 이 로비의 가장 최신 메시지('맨 아래로' 숏컷 알약 미리보기 — 창에 불러왔는지와 무관, 사용자 명세 2026-12-07). LIVE·검색 중이면 null
  newest: ChatMessage | null;
  behind: number;   // 따라가기를 멈춘 뒤 받은 타인 메시지 수('맨 아래로' 숏컷 배지, chat/behind.ts). LIVE·검색 중이면 0
  byId(uid: string): Participant | undefined;
  setQuery(query: string): void;
  setLive(live: boolean): void;
  loadOlder(): Promise<void>;
  loadNewer(): Promise<void>;
  jumpTo(seq: number): Promise<void>;
  send(text: string): Promise<boolean>;   // 쿨다운 중이거나 보낼 수 없으면 false(글은 입력창에 남는다)
  resend(id: string): Promise<void>;      // 전송 실패한 내 메시지를 다시 보낸다(옛 행은 사라지고 맨 아래에 새로). 쿨다운 공유
  cooldown: Cooldown;
  openProfile(uid: string): Promise<void>;
  openTrade(uid: string): Promise<void>;
  setNickname(uid: string, name: string): Promise<void>;   // 빈 값이면 초기화(기본 Steam 닉네임으로 복귀)
  setBlocked(uid: string, blocked: boolean): Promise<void>;   // 앱 차단·해제(D-033). 성공 안내 없이 목록 변화로 보인다
  refresh(): Promise<void>;
  notify(text: string, options?: ToastOptions): void;   // 안내 토스트(에러 토스트와 같은 자리). 신고 등록 결과 등
  closeToast(id: number): void;   // 그 토스트가 아직 떠 있으면 닫는다(버튼 토스트의 ×·버튼)
  warn(target: string): Promise<boolean>;   // 경고(D-052): 내 cattalk.warns의 대상 +1. 채팅으로 보내지 않는다
  wanted: WantedEvent | null;                // 띄울 공개수배(차례대로 하나씩, 대상별로 묶임)
  dismissWanted(id: string, result: Extract<WantedResult, 'shown' | 'expired' | 'absent'>): void;   // 끝났거나 버리면 다음 것으로
  praise(target: string): Promise<boolean>;  // 칭찬(1.0.8, 경고의 거울): 내 cattalk.praise의 대상 +1. 자기 자신은 안 된다
  praised: WantedEvent | null;               // 띄울 칭찬 도장(차례대로 하나씩, 대상별로 묶임)
  dismissPraised(id: string, result: Extract<WantedResult, 'shown' | 'expired' | 'absent'>): void;
  // 문구 트리거 이벤트(1.0.10, chat/events.ts): 띄울 효과(하나씩, 로컬 발동). 재생을 시작하면 eventStarted(쿨다운 시작),
  // 끝났거나(재생 완료·보류 1분 지남) 버리면 dismissEvent
  event: EventPlay | null;
  eventStarted(id: string): void;
  dismissEvent(id: string): void;
  // 플리 공유(D-053). playlist = 보이는 로비 목록(등록순, 차단 제외), playlistMine = 내 곡. add·remove는 내 cattalk.pl 쓰기를 보낸다
  // (성공 = 접수, 실패는 안내 후 false). showRandom은 랜덤 결과 카드를 띄운다
  playlist: PlaylistEntry[];
  playlistMine: string[];
  playlistCards: PlaylistCard[];
  playlistAdd(id: string): Promise<boolean>;
  playlistRemove(id: string): Promise<boolean>;
  showRandom(id: string): void;
  saveSettings(patch: Partial<Settings>): void;
  saveDraft(text: string, now?: boolean): void;
  sending: boolean;      // 보낸 메시지의 응답을 기다리는 중. 그동안 앱 업데이트(재시작)를 막는다(D-030)
  hasDraft(): boolean;   // 입력창에 쓰던 글이 있는지(복원된 초안 포함). 업데이트 재시작 전 확인용
}

// 발동 화면 대기열 하나(공개수배 전단 D-052 / 칭찬 도장 1.0.8 — 같은 규칙, chat/playQueue.ts). enabled = 드로어 '플레이' 토글.
// 끄면 받는 대로 버리고, 대기 중이던 것도 버린다(다시 켜도 꺼져 있던 동안의 것은 띄우지 않는다). on = 그 종류 쓰기를 보낼지 판정용.
// 처리 결과는 사이드카 진단 로그에 남긴다(display 액션, 결과 코드만 — 대상·로비는 보내지 않는다. 실패는 무시)
function usePlayQueue(enabled: boolean, display: 'wanted_display' | 'praised_display') {
  const [queue, setQueue] = useState<WantedEvent[]>([]);
  const ref = useRef<WantedEvent[]>([]);             // 대기열과 같은 값. 판정·진단 기록을 상태 갱신 함수 밖에서 하려고 둔다
  const ended = useRef(new Map<string, number>());   // 대상 → 그 대상 화면이 끝까지 재생된 시각(Date.now). 취합 판정용
  const on = useRef(enabled);
  const report = useCallback((result: WantedResult) => { rpc(display, { result }).catch(() => {}); }, [display]);
  const set = useCallback((next: WantedEvent[]) => {
    ref.current = next;
    setQueue(next);
  }, []);
  const take = useCallback((fresh: WantedEvent[] | undefined) => {
    if (!fresh?.length) return;
    const admitted = admitEvents(ref.current, fresh, on.current, ended.current, Date.now());
    admitted.reports.forEach(report);
    if (admitted.queue !== ref.current) set(admitted.queue);
  }, [report, set]);
  useEffect(() => {
    on.current = enabled;
    if (enabled || ref.current.length === 0) return;
    ref.current.forEach(() => report('off'));
    set([]);
  }, [enabled, report, set]);
  const dismiss = useCallback((id: string, result: Extract<WantedResult, 'shown' | 'expired' | 'absent'>) => {
    const next = finishEvent(ref.current, id, result, ended.current, Date.now());
    if (!next) return;
    report(result);
    set(next);
  }, [report, set]);
  return { current: queue[0] ?? null, take, dismiss, on };
}

// 문구 트리거 이벤트 효과(1.0.10). enabled = 드로어 '플레이 > 이벤트 모션'. 대기·재생 중인 것이 있거나 마지막 재생 시작 뒤
// 10초(쿨다운)가 안 지났으면 새 문구를 무시한다(도배 방지). 끄면 대기·재생 중인 것도 버린다
function useEventMotion(enabled: boolean) {
  const [current, setCurrent] = useState<EventPlay | null>(null);
  const ref = useRef<EventPlay | null>(null);
  const startedAt = useRef<number | null>(null);
  const on = useRef(enabled);
  const count = useRef(0);
  const set = useCallback((next: EventPlay | null) => {
    ref.current = next;
    setCurrent(next);
  }, []);
  useEffect(() => {
    on.current = enabled;
    if (!enabled && ref.current) set(null);
  }, [enabled, set]);
  // 새로 올라온 글들(오래된 것부터). 기간 안 문구가 든 첫 글 하나로 판정한다
  const take = useCallback((texts: string[]) => {
    const now = Date.now();
    const def = texts.map((text) => matchEvent(text, new Date(now))).find(Boolean);
    if (def && admitEvent(on.current, ref.current, startedAt.current, now)) set({ id: `${def.id}:${++count.current}`, effect: def.effect, at: now });
  }, [set]);
  const started = useCallback((id: string) => { if (ref.current?.id === id) startedAt.current = Date.now(); }, []);
  const dismiss = useCallback((id: string) => { if (ref.current?.id === id) set(null); }, [set]);
  return { current, take, started, dismiss };
}

// warnEnabled·praiseEnabled = 드로어 '플레이 > 경고'·'칭찬'(서로 독립). 끄면 그 종류의 발동 화면을 받는 대로 버리고 그 쓰기를 보내지 않는다(내 화면·내 입력만)
export function useChatView(pushReaction: ReactionStack['push'], reactionsEnabled: boolean, warnEnabled: boolean,
  praiseEnabled: boolean, eventEnabled: boolean): Chat {
  const { dispatch, overlays } = useUi();
  const [view, setView] = useState<ViewResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const [query, setQueryState] = useState('');
  const [toast, setToast] = useState<Toast | null>(null);
  const [avatars, setAvatars] = useState<Record<string, string>>({});
  // 나간 사람 아바타 유지(1.0.10): 보낸 사람 → 마지막으로 본 avatar_id. 지금 멤버와, 렌더러가 들고 있는 메시지의 보낸 사람만 남긴다
  const [authorAvatars, setAuthorAvatars] = useState<AuthorAvatars>({});
  const [restoredDraft, setRestoredDraft] = useState<RestoredDraft | null>(null);
  const [timeline, setTimeline] = useState(EMPTY_TIMELINE);
  const [results, setResults] = useState<ViewMessage[] | null>(null);   // 첫 응답 전에는 창을 그대로 둬 스크롤 위치를 잃지 않는다
  const [live, setLiveState] = useState(true);
  const [focus, setFocus] = useState<Focus | null>(null);
  const [latest, setLatest] = useState<ViewMessage | null>(null);   // HISTORY 폴링이 받은 최신 메시지
  const [sending, setSending] = useState(false);
  const [cooldown, setCooldown] = useState<Cooldown>({ active: false, key: 0 });
  const { current: wanted, take: takeWantedEvents, dismiss: dismissWanted, on: warnOn } = usePlayQueue(warnEnabled, 'wanted_display');
  const { current: praised, take: takePraisedEvents, dismiss: dismissPraised, on: praiseOn } = usePlayQueue(praiseEnabled, 'praised_display');
  const { current: event, take: takeEvent, started: eventStarted, dismiss: dismissEvent } = useEventMotion(eventEnabled);
  const arrivals = useRef<ArrivalTracker | null>(null);   // 새로 올라온 글 판정 기준선(chat/arrivals.ts)
  const [playlistCards, setPlaylistCards] = useState<PlaylistCard[]>([]);
  const seenPlaylist = useRef(new Set<string>());   // 이미 띄운 추가 알림 id(사이드카가 한 번만 주지만 응답을 버린 회차 대비)
  const cooldownUntil = useRef(0);   // performance.now() 기준. 판정은 이 값으로 하고 cooldown 상태는 표시용이다
  const cooldownTimer = useRef(0);

  const viewRef = useRef<ViewResponse | null>(null);
  const queryRef = useRef('');
  const version = useRef(0);          // 검색이 바뀌면 올려서, 진행 중이던 이전 응답을 버린다
  const busy = useRef(false);
  const again = useRef(false);
  const signature = useRef('');
  const hydrated = useRef(false);
  const seenReactions = useRef(new Set<string>());
  const requestedAvatars = useRef(new Set<string>());
  const nextToast = useRef(1);
  const openingProfile = useRef(false);
  const openingTrade = useRef(false);
  const draftScope = useRef<Pick<ViewContext, 'account' | 'lobby'> | null>(null);   // 입력창 글이 속한 계정·로비
  const pendingDraft = useRef<{ text: string; timer: number } | null>(null);
  const draftText = useRef('');   // 입력창의 마지막 글. 입력(saveDraft)과 로비 초안 복원(takeDraft) 둘 다 기록한다
  const timelineRef = useRef(EMPTY_TIMELINE);
  const liveRef = useRef(true);
  const liveLimit = useRef(PAGE_SIZE);   // 창을 못 채워 스크롤할 수 없을 때만 늘어난다
  const loading = useRef(false);
  const focusTimer = useRef(0);
  const resetLive = useRef(() => {});   // poll이 setLive보다 먼저 정의돼 있어 ref로 부른다
  const reactionInput = useRef({ pushReaction, reactionsEnabled });
  useEffect(() => { reactionInput.current = { pushReaction, reactionsEnabled }; });

  const showError = useCallback((error: unknown) => {
    setToast({ id: nextToast.current++, text: errorText(error) });
  }, []);
  const notify = useCallback((text: string, options?: ToastOptions) => setToast({ id: nextToast.current++, text, ...options }), []);
  const closeToast = useCallback((id: number) => setToast((current) => (current?.id === id ? null : current)), []);

  const applyTimeline = useCallback((next: Timeline) => {
    timelineRef.current = next;
    setTimeline(next);
  }, []);

  const takeReactions = useCallback((data: ViewResponse, requestedAt: number) => {
    const seen = seenReactions.current;
    for (const event of data.reactions ?? []) {
      if (seen.has(event.id)) continue;
      seen.add(event.id);
      if (seen.size > MAX_SEEN_REACTIONS) seen.delete(seen.values().next().value as string);
      // 늦게 도착한 응답이 만료된 반응을 되살리지 않게 한다
      if (event.expires_in_ms > performance.now() - requestedAt) {
        reactionInput.current.pushReaction(event.sender, event.kind, event.text ?? '', png(event.avatar), png(event.image));
      }
    }
  }, []);

  // 경고·공개수배(D-052)·칭찬(1.0.8): 새 발동은 종류별 대기열 뒤에(같은 발동은 한 번, 같은 대상 취합 — chat/playQueue.ts),
  // 쓰기 실패는 안내 토스트
  const takePlay = useCallback((data: ViewResponse) => {
    takeWantedEvents(data.wanted);
    takePraisedEvents(data.praised);
    if (data.warn_failed) setToast({ id: nextToast.current++, text: WARN_FAILED });
    if (data.praise_failed) setToast({ id: nextToast.current++, text: PRAISE_FAILED });
  }, [takeWantedEvents, takePraisedEvents]);

  // 플리(D-053) 상단 카드는 CARD_MS 뒤 스스로 빠진다
  const pushPlaylistCard = useCallback((card: PlaylistCard) => {
    setPlaylistCards((cards) => [...cards.filter((c) => c.key !== card.key), card]);
    window.setTimeout(() => setPlaylistCards((cards) => cards.filter((c) => c.key !== card.key)), CARD_MS);
  }, []);

  // 플리 추가 알림(로비 전원, 본인 포함)과 쓰기 실패 안내. 사이드카가 한 번만 준다
  const takePlaylist = useCallback((data: ViewResponse) => {
    const seen = seenPlaylist.current;
    for (const added of data.playlist_added ?? []) {
      if (seen.has(added.id)) continue;
      seen.add(added.id);
      if (seen.size > MAX_SEEN_REACTIONS) seen.delete(seen.values().next().value as string);
      pushPlaylistCard({ key: added.id, kind: 'added', video: added.video, by: added.by });
    }
    for (const code of data.playlist_failed ?? []) setToast({ id: nextToast.current++, text: errorText(new Error(code)) });
  }, [pushPlaylistCard]);

  // view에는 id만 온다. 처음 보는 이미지만 받아 메모리에 둔다(디스크·localStorage에 쓰지 않는다).
  // 받아 둔 이미지는 아래 정리 효과가 지금 쓰는 것만 남긴다
  const fetchAvatars = useCallback((data: ViewResponse) => {
    const requested = requestedAvatars.current;
    // profiles(차단 제외 멤버 + 나)와 participants(차단 포함 멤버)를 둘 다 본다. 나간 사람은 둘 다에 없다(authorAvatars가 기억)
    const ids = [...new Set([...Object.values(data.participants), ...Object.values(data.profiles)].map((p) => p.avatar_id).concat(data.default_avatar_id))]
      .filter((id): id is string => Boolean(id) && !requested.has(id as string))
      .slice(0, MAX_AVATAR_REQUEST);
    if (ids.length === 0) return;
    ids.forEach((id) => requested.add(id));
    rpc<{ images: Record<string, string> }>('avatars', { ids })
      .then(({ images }) => setAvatars((current) => ({ ...current, ...images })))
      .catch(() => ids.forEach((id) => requested.delete(id)));   // 표시는 기본 고양이(없으면 실루엣), 다음 폴링에서 재시도
  }, []);

  // 멤버의 avatar_id를 보낸 사람별로 기억한다(바뀌면 새 값). 나간 뒤에는 view에 없으므로 마지막 값이 남는다
  const rememberAuthors = useCallback((data: ViewResponse) => {
    setAuthorAvatars((current) => {
      let next = current;
      for (const [uid, profile] of [...Object.entries(data.participants), ...Object.entries(data.profiles)]) {
        if (!profile.avatar_id || next[uid] === profile.avatar_id) continue;
        if (next === current) next = { ...current };
        next[uid] = profile.avatar_id;
      }
      return next;
    });
  }, []);

  // 배경 저장이라 실패해도 알리지 않는다. 글은 입력창에 남아 있고 다음 입력 때 다시 저장한다.
  const flushDraft = useCallback(() => {
    const pending = pendingDraft.current, scope = draftScope.current;
    if (!pending || !scope) return;
    clearTimeout(pending.timer);
    pendingDraft.current = null;
    rpc('draft', { ...scope, text: pending.text }).catch(() => {});
  }, []);

  const saveDraft = useCallback((text: string, now = false) => {
    draftText.current = text;
    if (pendingDraft.current) clearTimeout(pendingDraft.current.timer);
    pendingDraft.current = { text, timer: window.setTimeout(flushDraft, DRAFT_SAVE_MS) };
    if (now) flushDraft();
  }, [flushDraft]);

  // 처음 들어왔거나 계정·로비가 바뀌면 입력창을 그 로비의 초안으로 바꾼다. 쓰던 글은 이전 로비에 먼저 저장한다.
  // 같은 로비에서는 폴링이 입력 중인 글을 덮지 않게 다시 넣지 않는다. 로비가 비는 구간(재연결 등)도 글을 유지한다.
  const takeDraft = useCallback((data: ViewResponse) => {
    const { account, lobby } = data.context, scope = draftScope.current;
    if (!account || !lobby || (scope?.account === account && scope.lobby === lobby)) return false;
    flushDraft();
    draftScope.current = { account, lobby };
    draftText.current = data.draft ?? '';   // 복원은 입력창이 saveDraft로 알리지 않는다
    setRestoredDraft({ text: data.draft ?? '' });
    return true;
  }, [flushDraft]);

  const poll = useCallback(async () => {
    if (busy.current) { again.current = true; return; }
    busy.current = true;
    const sent = version.current, requestedAt = performance.now();
    const q = queryRef.current;
    try {
      const data = await rpc<ViewResponse>('view', {
        // HISTORY는 창을 고정하므로 메시지는 창에 쓰지 않고 메타데이터·최신 메시지(숏컷)·새 글 판정(이벤트 효과)에만 쓴다.
        // 한 폴링 사이에 온 글을 모두 보도록 LIVE 기본 창만큼 받는다 — 1개만 받으면 접힌 동안(사용자 명세 2026-12-07부터 HISTORY)
        // 이벤트 문구 바로 뒤에 다른 글이 오면 문구를 놓친다
        ...(q ? { query: q } : { limit: liveRef.current ? liveLimit.current : PAGE_SIZE }),
        reactions: reactionInput.current.reactionsEnabled && !q && !document.hidden,
      });
      takeReactions(data, requestedAt);   // 사이드카는 준 반응을 지우므로 응답을 버려도 받아 둔다
      takePlay(data);                      // 공개수배·칭찬 도장과 쓰기 실패도 사이드카가 한 번만 준다(D-052·1.0.8)
      takePlaylist(data);                  // 플리 추가 알림·쓰기 실패도 한 번만 준다(D-053)
      // 친구 초대 입장 전 로비 확인 실패(사용자 명세 2026-12-07)도 한 번만 준다 — 안내만 하고 게임은 지금 로비에 그대로
      for (const code of data.invite_join_failed ?? []) setToast({ id: nextToast.current++, text: JOIN_FAILED[code] ?? errorText(new Error(code)) });
      if (sent !== version.current) return;
      setFailed(false);
      fetchAvatars(data);
      rememberAuthors(data);
      // 문구 트리거 이벤트(1.0.10): 대화 목록에 새로 올라온 글만 본다(시작 시 기록·위로 불러온 옛 글·검색 결과 제외)
      const arrived = takeArrivals(arrivals.current, data, Boolean(q));
      arrivals.current = arrived.next;
      if (arrived.fresh.length) takeEvent(arrived.fresh.map((m) => m.body));
      viewRef.current = data;
      // 다른 로비로 옮겼으면 고정해 둔 창도 그 로비 것이 아니다
      if (takeDraft(data)) {
        liveLimit.current = PAGE_SIZE;
        applyTimeline(EMPTY_TIMELINE);
        if (!liveRef.current) { resetLive.current(); return; }
      }
      // 저장 안 된 메시지는 latest_seq를 바꾸지 않아 signature 비교 전에 받는다. 맨 끝이 입퇴장 행이면 직전 메시지를 유지한다
      const newest = !q && !liveRef.current ? data.messages.filter((m) => !isPresence(m)).at(-1) : undefined;
      if (newest) setLatest((current) => (current?.id === newest.id ? current : newest));
      // 설정은 시작 시 1회만 받는다. 이후로는 렌더러가 값을 쥐고 저장만 요청한다(폴링이 조작을 되돌리지 않게).
      if (!hydrated.current) {
        hydrated.current = true;
        dispatch({ type: 'setSettings', patch: settingsFromView(data) });
      }
      // revision은 하트비트마다 오르므로 비교에서 뺀다. 내용이 같으면 다시 그리지 않는다.
      const meta = q || liveRef.current ? data : { ...data, messages: [] };
      const { revision: _revision, reactions: _reactions, draft: _draft, ...content } = meta;
      const next = JSON.stringify(content);
      if (next !== signature.current) {
        signature.current = next;
        setView(meta);
        if (q) setResults(data.messages);
        else if (liveRef.current) applyTimeline({ messages: data.messages, hasMore: data.has_more, hasNewer: false });
      }
    } catch {
      if (sent === version.current) { setFailed(true); viewRef.current = null; signature.current = ''; }
    } finally {
      busy.current = false;
      if (again.current) { again.current = false; void poll(); }
    }
  }, [applyTimeline, dispatch, fetchAvatars, rememberAuthors, takeDraft, takeReactions, takePlaylist, takePlay, takeEvent]);

  useEffect(() => {
    void poll();
    const timer = window.setInterval(() => void poll(), POLL_MS);
    return () => clearInterval(timer);
  }, [poll]);

  const setQuery = useCallback((next: string) => {
    if (next === queryRef.current) return;
    queryRef.current = next;
    setQueryState(next);
    if (!next) setResults(null);
    version.current++;
    signature.current = '';
    void poll();
  }, [poll]);

  const setLive = useCallback((next: boolean) => {
    if (next === liveRef.current) return;
    liveRef.current = next;
    setLiveState(next);
    version.current++;   // 이전 모드로 보낸 폴링 응답이 창을 건드리지 않게 한다
    signature.current = '';
    if (next) { liveLimit.current = PAGE_SIZE; setLatest(null); void poll(); }
    // 따라가기를 멈추면 LIVE 창의 마지막 메시지가 곧 최신이다 — 다음 폴링(최대 0.6초)을 기다리지 않고 숏컷 알약을 바로 띄운다
    else setLatest(timelineRef.current.messages.filter((m) => !isPresence(m)).at(-1) ?? null);
  }, [poll]);
  useEffect(() => { resetLive.current = () => setLive(true); }, [setLive]);

  // 접힘(채팅 접기·플로팅 아바타로 접기, 사용자 명세 2026-12-07): 접힌 동안은 읽는 중이 아니므로 따라가기를 멈추고 창을 고정한다 —
  // 새 메시지가 와도 위치를 옮기지 않고, 쌓인 글은 '맨 아래로' 숏컷(+ 안 읽은 수)으로 간다. 로비가 바뀌어 LIVE로 돌아가도 접혀 있으면 다시 고정한다.
  // 레이아웃 효과라 접힌 직후 도착한 LIVE 폴링 응답이 창을 바꾸기 전에 멈춘다(setLive가 version을 올려 그 응답을 버린다).
  // 펼친 뒤 다시 따라갈지는 MessageList가 정한다(맨 아래이고 뒤에 새 글이 없을 때)
  useLayoutEffect(() => { if (overlays.collapsed && live) setLive(false); }, [overlays.collapsed, live, setLive]);

  // 창 앞에 과거 페이지를 붙인다. seq는 연속이 아니라 현재 창의 가장 오래된 seq를 경계로 쓴다.
  const loadOlder = useCallback(async () => {
    const { messages, hasMore } = timelineRef.current;
    const first = messages.find((m) => m.seq !== undefined)?.seq;
    if (loading.current || !hasMore || first === undefined || queryRef.current) return;
    // LIVE에서 여기 오는 건 창이 화면을 못 채운 경우뿐이다. 폴링이 덮어쓰므로 창 자체를 키운다
    if (liveRef.current) {
      liveLimit.current = Math.min(liveLimit.current + PAGE_SIZE, MAX_LIVE_LIMIT);
      void poll();
      return;
    }
    loading.current = true;
    const sent = version.current;
    try {
      const page = await rpc<ViewResponse>('view', { before: first, limit: PAGE_SIZE });
      if (sent !== version.current) return;
      const current = timelineRef.current;
      applyTimeline({ ...current, messages: [...page.messages, ...current.messages], hasMore: page.has_more });
    } catch (error) {
      if (sent === version.current) showError(error);
    } finally {
      loading.current = false;
    }
  }, [applyTimeline, poll, showError]);

  // 창의 바닥에 닿았을 때 부른다. 뒤에 더 있으면 이어 붙이고, 없으면 최신에 닿은 것이라 LIVE로 돌아간다.
  // 창을 고정한 뒤 도착한 메시지는 hasNewer에 없어서 폴링의 latest_seq로 판단한다.
  const loadNewer = useCallback(async () => {
    const { messages, hasNewer } = timelineRef.current;
    const last = messages.filter((m) => m.seq !== undefined).at(-1)?.seq;
    if (loading.current || liveRef.current || queryRef.current) return;
    if (last === undefined || !(hasNewer || (viewRef.current?.latest_seq ?? 0) > last)) { setLive(true); return; }
    loading.current = true;
    const sent = version.current;
    try {
      const page = await rpc<ViewResponse>('view', { start: last + 1, limit: PAGE_SIZE });
      if (sent !== version.current) return;
      const current = timelineRef.current;
      const known = new Set(current.messages.map((m) => m.id));   // 저장 안 된 메시지는 seq 경계로 걸러지지 않는다
      applyTimeline({ ...current, messages: [...current.messages, ...page.messages.filter((m) => !known.has(m.id))], hasNewer: page.has_newer });
    } catch (error) {
      if (sent === version.current) showError(error);
    } finally {
      loading.current = false;
    }
  }, [applyTimeline, setLive, showError]);

  // 검색 매치 주변을 HISTORY 창으로 불러온다. seq가 연속이 아니라서 매치를 경계로 앞(before)·뒤(start, 매치 포함)를 따로 받는다.
  const jumpTo = useCallback(async (seq: number) => {
    const sent = ++version.current;
    try {
      const [older, newer] = await Promise.all([
        rpc<ViewResponse>('view', { before: seq, limit: JUMP_CONTEXT }),
        rpc<ViewResponse>('view', { start: seq, limit: JUMP_CONTEXT + 1 }),
      ]);
      if (sent !== version.current) return;
      version.current++;   // 기다리는 사이 보낸 검색 폴링을 버린다
      liveRef.current = false;
      setLiveState(false);
      applyTimeline({ messages: [...older.messages, ...newer.messages], hasMore: older.has_more, hasNewer: newer.has_newer });
      queryRef.current = '';
      setQueryState('');
      setResults(null);
      signature.current = '';
      dispatch({ type: 'toggleSearch' });
      setFocus({ id: newer.messages[0]?.id ?? '' });
      clearTimeout(focusTimer.current);
      focusTimer.current = window.setTimeout(() => setFocus(null), HIGHLIGHT_MS);
    } catch (error) {
      if (sent === version.current) showError(error);
    }
  }, [applyTimeline, dispatch, showError]);

  // 쿨다운 중이면 false. 아니면 지금부터 쿨다운을 시작하고 true(전송을 낸 순간 기준 — 사이드카 응답을 기다리지 않는다)
  const takeSendSlot = useCallback(() => {
    const now = performance.now();
    if (now < cooldownUntil.current) return false;
    cooldownUntil.current = now + SEND_COOLDOWN_MS;
    clearTimeout(cooldownTimer.current);
    setCooldown((c) => ({ active: true, key: c.key + 1 }));
    cooldownTimer.current = window.setTimeout(() => setCooldown((c) => ({ ...c, active: false })), SEND_COOLDOWN_MS);
    return true;
  }, []);
  useEffect(() => () => clearTimeout(cooldownTimer.current), []);

  // 사용자가 입력창에서 보낸 텍스트만 여기로 온다. 자동 송신 경로는 없다.
  const send = useCallback(async (text: string) => {
    const current = viewRef.current;
    if (!current?.can_send) {
      // 채팅 송신만 멈춘 상태(1.0.8 T1): 글은 입력창에 남기고 이유를 알린다. 경고·칭찬·플리 명령은 이 경로로 오지 않는다
      if (current?.can_command && current.degraded?.includes('chat_send')) notify(CHAT_SEND_PAUSED);
      return false;
    }
    if (!takeSendSlot()) return false;
    setSending(true);
    try {
      await rpc('send', { context: current.context, text });
      setLive(true);
      void poll();
      return true;
    } catch (error) {
      showError(error);
      return false;
    } finally {
      setSending(false);
    }
  }, [notify, poll, setLive, showError, takeSendSlot]);

  // ↻ 재전송: 사용자가 누른 실패 메시지만. 사이드카가 저장된 원문으로 다시 보내고 옛 행을 지운다(새 행은 맨 아래).
  // 쿨다운을 send와 함께 써서 연타·연속 전송으로 다시 실패하지 않게 한다. 맨 아래로 간 메시지가 보이게 LIVE로 돌린다
  const resend = useCallback(async (id: string) => {
    const current = viewRef.current;
    if (!current?.can_send || !takeSendSlot()) return;
    setSending(true);
    try {
      await rpc('resend', { context: current.context, id });
      setLive(true);
      void poll();
    } catch (error) {
      showError(error);
    } finally {
      setSending(false);
    }
  }, [poll, setLive, showError, takeSendSlot]);

  const hasDraft = useCallback(() => draftText.current.trim() !== '', []);

  const openProfile = useCallback(async (uid: string) => {
    if (openingProfile.current) return;
    openingProfile.current = true;
    // 토스트는 모달 아래에 깔리므로 닫아서 보이게 한다. 실패하면 에러 토스트가 이 자리를 대신한다
    dispatch({ type: 'closeOverlays' });
    setToast({ id: nextToast.current++, text: PROFILE_OPENING });
    try {
      await rpc('open_steam_profile', { steam_id: uid, context: viewRef.current?.context });
    } catch (error) {
      showError(error);
    } finally {
      openingProfile.current = false;
    }
  }, [dispatch, showError]);

  // 교환 요청(거래 제안) 페이지 열기. 프로필 열기와 같은 구조이고, 대상 검증도 사이드카가 같은 기준으로 한다
  const openTrade = useCallback(async (uid: string) => {
    if (openingTrade.current) return;
    openingTrade.current = true;
    dispatch({ type: 'closeOverlays' });
    setToast({ id: nextToast.current++, text: TRADE_OPENING });
    try {
      await rpc('open_steam_trade', { steam_id: uid, context: viewRef.current?.context });
    } catch (error) {
      showError(error);
    } finally {
      openingTrade.current = false;
    }
  }, [dispatch, showError]);

  // 참여자 표시 이름 덮어쓰기(D-032). 저장 뒤 바로 view를 다시 받아 목록·대화에 반영한다(낙관적 갱신 없음)
  const setNickname = useCallback(async (uid: string, name: string) => {
    try {
      await rpc('set_nickname', { account: viewRef.current?.context.account ?? '', steam_id: uid, name: name.trim() });
      void poll();
    } catch (error) {
      // 에러 토스트는 참여자 모달 아래에 깔리므로 닫아서 보이게 한다(프로필 열기와 같은 방식)
      dispatch({ type: 'closeOverlays' });
      showError(error);
    }
  }, [dispatch, poll, showError]);

  // 앱 차단·해제(D-033). 업스트림이 차단한 사람의 채팅·입퇴장·반응을 거르고, 목록은 view의 blocked 플래그로 숨긴다.
  // 성공하면 바로 view를 다시 받는다. 실패하면 오버레이를 닫고 에러 토스트(드로어·참여자 모달 아래에 깔리므로)
  const setBlocked = useCallback(async (uid: string, blocked: boolean) => {
    try {
      await rpc('block_user', { account: viewRef.current?.context.account ?? '', steam_id: uid, blocked });
      void poll();
    } catch (error) {
      dispatch({ type: 'closeOverlays' });
      showError(error);
    }
  }, [dispatch, poll, showError]);

  const refresh = useCallback(async () => {
    try { await rpc('refresh'); }
    catch (error) { showError(error); }
    void poll();
  }, [poll, showError]);

  const saveSettings = useCallback((patch: Partial<Settings>) => {
    for (const name of Object.keys(patch) as (keyof Settings)[]) {
      const key = SETTING_KEYS[name];
      if (!key) continue;
      rpc('setting', { key, value: patch[name] }).catch((error) => {
        showError(error);
        // 저장에 실패하면 화면도 사이드카가 가진 값으로 되돌린다
        const stored = viewRef.current && settingsFromView(viewRef.current)[name];
        if (stored !== undefined && stored !== null) dispatch({ type: 'setSettings', patch: { [name]: stored } });
      });
    }
  }, [dispatch, showError]);

  const shown = failed ? null : view;

  // 기억 범위(무한 누적 방지): 지금 멤버와, 렌더러가 들고 있는 메시지(대화 창·검색 결과·HISTORY 최신·마지막 발화자)의 보낸 사람.
  // 메시지가 창에서 빠지면(로비 이동·검색 종료·HISTORY 이동 포함) 그 사람의 기억도 지운다. view는 마지막으로 받은 것(폴링 실패 중에도 유지)
  useEffect(() => {
    const keep = new Set([...Object.keys(view?.profiles ?? {}), ...Object.keys(view?.participants ?? {})]);
    for (const m of timeline.messages) keep.add(m.sender);
    for (const m of results ?? []) keep.add(m.sender);
    if (latest) keep.add(latest.sender);
    if (view?.last_speaker) keep.add(view.last_speaker.sender);
    setAuthorAvatars((current) => {
      const gone = Object.keys(current).filter((uid) => !keep.has(uid));
      if (gone.length === 0) return current;
      const next = { ...current };
      for (const uid of gone) delete next[uid];
      return next;
    });
  }, [view, timeline, results, latest]);

  // 받아 둔 이미지도 지금 쓰는 것만 남긴다: 지금 멤버·기억한 작성자의 avatar_id와 기본 고양이. 지운 id는 다시 쓰이면 다시 받는다
  useEffect(() => {
    const keep = new Set(Object.values(authorAvatars));
    for (const p of [...Object.values(view?.profiles ?? {}), ...Object.values(view?.participants ?? {})]) if (p.avatar_id) keep.add(p.avatar_id);
    if (view?.default_avatar_id) keep.add(view.default_avatar_id);
    const gone = Object.keys(avatars).filter((id) => !keep.has(id));
    if (gone.length === 0) return;
    for (const id of gone) requestedAvatars.current.delete(id);
    setAvatars((current) => {
      const next = { ...current };
      for (const id of gone) delete next[id];
      return next;
    });
  }, [avatars, authorAvatars, view]);

  // 아바타 준비 상태는 마지막으로 받은 view 기준: 폴링이 잠깐 실패해도 HISTORY 창의 고양이를 받아 둔 이미지로 유지한다
  const ready = view?.avatar_stage === 'ready';
  // 아바타가 아직 없거나(스킨 변경 중 포함) 받기 전이면 게임 기본 고양이. 그것도 없으면(시작 직후 로딩·렌더 불가·브라우저 dev) 실루엣
  const placeholder = ready && view?.default_avatar_id ? avatars[view.default_avatar_id] : undefined;
  const avatarOf = useCallback<AvatarLookup>(
    (id) => (ready ? (id && avatars[id]) || placeholder : undefined), [ready, avatars, placeholder]);
  const items = useMemo(() => {
    // 연결이 끊겨도 HISTORY는 고정한 창을 계속 보여 준다
    const source = query || live ? shown : view;
    if (!source) return [];
    return toChatItems({ ...source, messages: (query && results) || timeline.messages }, avatarOf, authorAvatars);
  }, [shown, view, query, results, live, timeline, avatarOf, authorAvatars]);
  // 숏컷 모양은 안 읽음 유무로만 정한다(사용자 명세 2026-12-07 '최근 메시지 숏컷 일관화'): 최신 메시지가 창에 불러와졌는지로 갈리면
  // 아래를 이어 붙일 때·새 글이 올 때마다 알약과 ↓가 번갈아 깜빡였다. 그래서 창과 무관하게 HISTORY면 늘 최신 메시지를 미리 보인다
  const newest = useMemo(() => {
    if (live || query || !view || !latest) return null;
    const [item] = toChatItems({ ...view, messages: [latest] }, avatarOf, authorAvatars);
    return item.kind === 'msg' ? item : null;
  }, [live, query, view, latest, avatarOf, authorAvatars]);
  // 숏컷 배지: 따라가기를 멈춘 순간의 incoming_count가 기준선(그 view의 메시지까지는 창에 있다). view는 마지막으로 받은 것
  const [behindState, setBehindState] = useState<Behind | null>(null);
  const incoming = view?.incoming_count;
  useEffect(() => setBehindState((prev) => trackBehind(prev, live, incoming)), [live, incoming]);
  const behind = live || query ? 0 : behindState?.count ?? 0;
  const participants = useMemo(
    // 앱에서 차단한 멤버는 목록·상단바 참여자 수에서 뺀다(D-033). view.participants에는 blocked 플래그와 함께 남아 있다
    () => Object.entries(shown?.participants ?? {}).filter(([, p]) => !p.blocked)
      .map(([uid, p]) => toParticipant(uid, p, '이름 확인 중', avatarOf, shown?.nicknames, shown?.warns, shown?.praises)),
    [shown, avatarOf],
  );
  const nicknames = useMemo(() => shown?.nicknames ?? {}, [shown]);
  const blockedUsers = useMemo(
    () => (shown?.blocked_users ?? []).map((u) => ({ id: u.steam_id, name: displayName(u.steam_id, u.name || u.steam_id, shown?.nicknames) })),
    [shown],
  );
  const account = shown?.context.account ?? '';
  const me = useMemo(
    () => (account && shown?.profiles[account]
      ? toParticipant(account, shown.profiles[account], '계정 확인 중', avatarOf, undefined, shown.warns, shown.praises) : null),
    [account, shown, avatarOf],
  );
  // 마지막 발화자는 마지막으로 받은 view 기준(HISTORY 창처럼 폴링이 잠깐 실패해도 바꾸지 않는다). 이름·아바타는 대화 목록과 같은 규칙
  // (닉네임 반영, 나간 사람은 메시지에 남은 이름·기억해 둔 스킨, 아바타가 아직 없으면 기본 고양이 → 실루엣)
  const lastSpeaker = useMemo(() => {
    const last = view?.last_speaker;
    if (!view || !last) return null;
    const author = toParticipant(last.sender, authorProfile(view, last.sender, authorAvatars),
      last.name || (last.own ? '나' : '이름 확인 중'), avatarOf, view.nicknames, view.warns, view.praises);
    return { ...author, own: last.own };
  }, [view, avatarOf, authorAvatars]);
  const lookup = useMemo(() => new Map(participants.map((p) => [p.id, p])), [participants]);
  const byId = useCallback((uid: string) => lookup.get(uid), [lookup]);

  // 경고(D-052)·칭찬(1.0.8): 사이드카가 worker로 멤버 데이터 쓰기를 보낸다. 결과는 비동기(실패는 다음 view의 warn_failed·praise_failed)
  const playWrite = useCallback(async (action: 'warn' | 'praise', target: string) => {
    const current = viewRef.current;
    // 경고·칭찬은 Cat Talk 멤버 데이터 쓰기(T0)라 채팅 송신이 멈춰도 된다(1.0.8). 꺼져 있으면 입력창이 먼저 막고 안내한다
    if (!(current?.can_command ?? current?.can_send) || !(action === 'warn' ? warnOn : praiseOn).current) return false;
    try {
      await rpc(action, { context: current.context, target });
      void poll();
      return true;
    } catch (error) {
      showError(error);
      return false;
    }
  }, [poll, showError, warnOn, praiseOn]);
  const warn = useCallback((target: string) => playWrite('warn', target), [playWrite]);
  // 칭찬은 자기 자신을 대상으로 할 수 없다(사용자 명세 — Steam ID 비교). 입력창이 먼저 막고, 여기서도 한 번 더 막는다(사이드카·worker도)
  const praise = useCallback((target: string) => (target === viewRef.current?.context.account ? Promise.resolve(false)
    : playWrite('praise', target)), [playWrite]);
  // 플리(D-053): 추가는 보이는 로비 목록에 이미 있거나 내 곡이 10개면 바로 안내한다(사이드카도 같은 검사를 한 번 더 한다).
  // 접수되면 true — 추가 알림은 내 멤버 데이터가 바뀐 뒤 다른 사람과 같은 길(view의 playlist_added)로 온다
  const playlist = useMemo(() => shown?.playlist ?? [], [shown]);
  const playlistMine = useMemo(() => shown?.playlist_mine ?? [], [shown]);
  const playlistWrite = useCallback(async (action: 'playlist_add' | 'playlist_remove', id: string) => {
    const current = viewRef.current;
    if (!current) return false;
    try {
      await rpc(action, { context: current.context, id });
      void poll();
      return true;
    } catch (error) {
      showError(error);
      return false;
    }
  }, [poll, showError]);
  const playlistAdd = useCallback(async (id: string) => {
    const current = viewRef.current;
    if (current?.playlist?.some((e) => e.id === id)) { notify(PL_EXISTS); return false; }
    if ((current?.playlist_mine?.length ?? 0) >= MAX_ENTRIES) { notify(PL_FULL); return false; }
    return playlistWrite('playlist_add', id);
  }, [notify, playlistWrite]);
  const playlistRemove = useCallback((id: string) => playlistWrite('playlist_remove', id), [playlistWrite]);
  const showRandom = useCallback((id: string) => pushPlaylistCard({ key: `random:${Date.now()}:${id}`, kind: 'random', video: id }), [pushPlaylistCard]);

  // 친구 목록·받은 초대(feat/lobby-invite 2인 실측 베타). 사이드카가 검증해 worker로 넘긴다. 거절(연결이 바뀌는 중 등)은 공용 안내
  const friends = useMemo(() => shown?.friends ?? [], [shown]);
  const invites = useMemo(() => shown?.invites ?? [], [shown]);
  const inviteToasts = useMemo(() => shown?.invite_toasts ?? [], [shown]);
  const inviteRequest = useCallback(async (action: 'friend_invite' | 'friend_join' | 'invite_answer' | 'invite_toast_join',
    args: Record<string, unknown>) => {
    try {
      await rpc(action, args);
      void poll();
      return true;
    } catch (error) {
      showError(error);
      return false;
    }
  }, [poll, showError]);
  const inviteFriend = useCallback((id: string) => inviteRequest('friend_invite', { to: id }), [inviteRequest]);
  const joinFriend = useCallback((id: string) => inviteRequest('friend_join', { friend: id }), [inviteRequest]);
  const answerInvite = useCallback((nonces: string[], answer: 'accept' | 'decline') => inviteRequest('invite_answer', { nonces, answer }),
    [inviteRequest]);
  // 실패는 그대로 둔다 — '받음'이 안 나가는 쪽이 안전하다(사용자의 [참가]·[거절]은 따로 간다)
  const seenInvite = useCallback((nonce: string) => { rpc('invite_seen', { nonce }).catch(() => {}); }, []);
  const joinFromToast = useCallback((id: string) => inviteRequest('invite_toast_join', { id }), [inviteRequest]);
  const closeInviteToasts = useCallback((ids: string[]) => {
    rpc('invite_toast_close', { ids }).then(() => void poll(), () => {});
  }, [poll]);

  return {
    items, participants, me, nicknames, blockedUsers, query, live, focus, newest, behind, toast, restoredDraft, byId, setQuery, setLive, loadOlder, loadNewer, jumpTo, send, resend, cooldown, openProfile, openTrade, setNickname, setBlocked, refresh, notify, closeToast, saveSettings, saveDraft, sending, hasDraft,
    warn, wanted, dismissWanted, praise, praised, dismissPraised, event, eventStarted, dismissEvent,
    playlist, playlistMine, playlistCards, playlistAdd, playlistRemove, showRandom,
    blocksReady: shown?.blocks_ready ?? true,
    conn: failed ? 'off' : connState(view),
    accountStatus: accountStatus(shown),
    notice: failed ? VIEW_UNAVAILABLE : noticeText(view),
    canSend: shown?.can_send === true,
    canCommand: (shown?.can_command ?? shown?.can_send) === true,
    degraded: shown?.degraded ?? [],
    incoming: shown?.incoming_count,
    lastSpeaker,
    defaultAvatar: placeholder,
    friends, invites, inviteFriend, joinFriend, answerInvite, seenInvite, inviteToasts, joinFromToast, closeInviteToasts,
  };
}

export const ChatContext = createContext<Chat | null>(null);

export function useChat() {
  const chat = useContext(ChatContext);
  if (!chat) throw new Error('useChat must be used inside ChatContext');
  return chat;
}
