// 브리지 없는 브라우저 dev(npm run dev)용 사이드카 대역. 메모리에서만 동작하고 어디에도 송신하지 않는다.
import type { UiSettings, ViewResponse } from '../chat/model';
import type { Theme } from '../state/UiContext';
import { INITIAL_MESSAGES, INITIAL_NICKNAMES, ME_ID, PROFILES } from './mockData';

const SEND_ACK_MS = 700;   // 목업의 '전송 중…' → '전송됨' 시뮬레이션

const messages = [...INITIAL_MESSAGES];
let nextSeq = messages.length + 1;
let revision = 1;
let incoming = 0;   // 사이드카 incoming_count 대역(수락된 타인 메시지 누적 수)
let theme: Theme = 'system';
const notifications = { notification_flash: true, notification_toast: true };
let reactionsEnabled = true;
const uiSettings: UiSettings = { chat_opacity: 100, presence_notices: true, clear_cats: false, auto_open_chest: false, play_warn: true, play_praise: true, play_event: true };
const drafts = new Map<string, string>();
const nicknames: Record<string, string> = { ...INITIAL_NICKNAMES };
const blocked: Record<string, string> = {};   // 앱 차단(D-033): id → 차단 시점 이름
// 경고·공개수배(D-052) 대역: 실제는 로비 멤버 데이터 합산. 목업은 내 경고만 세고 3이면 공개수배 1건 + 0으로
const warnCounts: Record<string, number> = {};
let wantedQueue: { id: string; target: string }[] = [];
// 칭찬(1.0.8, 경고의 거울) 대역: 내 칭찬만 세고 3이면 칭찬 도장 1건 + 0으로. 자기 자신은 거절(사용자 명세)
const praiseCounts: Record<string, number> = {};
let praisedQueue: { id: string; target: string }[] = [];
const NICKNAME_MAX = 15;   // 사이드카와 같은 상한(코드 포인트)
// 플리 공유(D-053) 대역: 실제는 로비 멤버 데이터 cattalk.pl 합집합. 목업은 다른 참여자 곡 하나로 시작하고 내 추가·삭제만 다룬다
const PL_MAX = 10;
const playlist: { id: string; by: string; t: number }[] = [{ id: '09R8_2nJtjg', by: 'p2', t: 1 }];
let playlistAdded: { id: string; video: string; by: string }[] = [];

const CONTEXT = { account: ME_ID, lobby: 'mock-lobby', generation: 'mock' };

interface ViewArgs { query?: string; before?: number; start?: number; limit?: number }

// store.message_page와 같은 경계: before는 seq 미만 최신순, start는 seq 이상 오름차순, 둘 다 없으면 최신 limit개
function view({ query = '', before, start, limit = 100 }: ViewArgs): ViewResponse {
  const needle = query.toLowerCase();
  // 업스트림처럼 차단한 사람의 지난 메시지·입퇴장도 view에서 뺀다(D-033)
  const visible = messages.filter((m) => !(m.sender in blocked));
  const matching = needle ? visible.filter((m) => !m.kind && m.body.toLowerCase().includes(needle)) : visible;
  const bounded = matching.filter((m) => (before === undefined || m.seq! < before) && (start === undefined || m.seq! >= start));
  const rows = start === undefined ? bounded.slice(-limit) : bounded.slice(0, limit);
  const first = rows[0]?.seq ?? start, last = rows.at(-1)?.seq ?? before;
  return {
    context: CONTEXT, state: 'ready', notice: '', game_build: '',
    connected: true, lobby_verified: true, can_send: true, storage_error: false, revision,
    messages: rows.map((m) => ({ ...m })),
    has_more: first !== undefined && matching.some((m) => m.seq! < first),
    has_newer: last !== undefined && matching.some((m) => m.seq! > last),
    latest_seq: messages.at(-1)?.seq ?? 0,
    incoming_count: incoming,
    last_speaker: lastSpeaker(visible),
    profiles: PROFILES,
    participants: Object.fromEntries(Object.entries(PROFILES).map(([id, p]) => [id, { ...p, blocked: id in blocked }])),
    blocks_ready: true,
    blocked_users: Object.keys(blocked).sort().map((steam_id) => ({ steam_id, name: blocked[steam_id] })),
    theme, notifications: { ...notifications }, reactions_enabled: reactionsEnabled, ui_settings: { ...uiSettings }, reactions: [],
    draft: drafts.get(CONTEXT.lobby) ?? '',
    nicknames: { ...nicknames },
    warns: { ...warnCounts },
    praises: { ...praiseCounts },
    ...(!needle && { wanted: takeWanted(), praised: takePraised() }),
    playlist: playlist.filter((e) => !(e.by in blocked)).map((e) => ({ ...e })),
    playlist_mine: playlist.filter((e) => e.by === ME_ID).map((e) => e.id),
    ...(!needle && { playlist_added: takePlaylistAdded(), playlist_failed: [] }),
  };
}

// 플로팅 아바타(1.0.10) 마지막 발화자: 사이드카처럼 보이는 대화의 마지막 채팅(입퇴장 제외), 검색·창과 무관
function lastSpeaker(visible: typeof messages): ViewResponse['last_speaker'] {
  const m = visible.filter((v) => !v.kind).at(-1);
  return m ? { id: m.id, sender: m.sender, name: m.name, own: Boolean(m.own) } : null;
}

// 사이드카 set_nickname 대역(D-032). 목업 id(p1…)는 Steam ID가 아니어서 uint64 검증 대신 PROFILES에 있는지만 본다.
// 에러는 사이드카가 렌더러에 주는 코드와 맞춘다(account_changed·invalid_nickname은 request_failed로 접힘).
function setNickname({ account, steam_id: uid, name }: Record<string, unknown>) {
  if (account !== CONTEXT.account) return { error: 'request_failed' };
  if (typeof uid !== 'string' || !(uid in PROFILES)) return { error: 'invalid_steam_id' };
  if (typeof name !== 'string' || [...name.trim()].length > NICKNAME_MAX) return { error: 'request_failed' };
  if (name.trim()) nicknames[uid] = name.trim();
  else delete nicknames[uid];
  return { ok: true };
}

// 사이드카 block_user 대역(D-033): 업스트림 set_blocked처럼 현재 계정·bool·자기 자신 제외를 검사한다(아니면 block_unavailable).
// 이미 차단돼 있으면 처음 이름을 유지한다
function setBlocked({ account, steam_id: uid, blocked: on }: Record<string, unknown>) {
  if (account !== CONTEXT.account || typeof on !== 'boolean' || typeof uid !== 'string' || !(uid in PROFILES) || uid === ME_ID) {
    return { error: 'block_unavailable' };
  }
  if (!on) delete blocked[uid];
  else if (!(uid in blocked)) blocked[uid] = PROFILES[uid].name ?? '';
  return { ok: true };
}

// worker(업스트림)의 1초 규칙 대역: 직전 전송 시도 후 1.0초 안이면 Steam에 보내지 않고 failed. 실패는 시도로 세지 않는다
const WORKER_SEND_GAP_MS = 1000;
let lastAttempt = -Infinity;

function send(text: string) {
  const seq = nextSeq++;
  const row = { seq, id: 'local-' + seq, sender: ME_ID, name: PROFILES[ME_ID].name ?? '', body: text, received: Date.now() / 1000, own: 1, status: 'pending' };
  messages.push(row);
  revision++;
  const now = performance.now();
  const accepted = now - lastAttempt >= WORKER_SEND_GAP_MS;
  if (accepted) lastAttempt = now;
  window.setTimeout(() => { row.status = accepted ? 'accepted' : 'failed'; revision++; }, SEND_ACK_MS);
  return { id: row.id };
}

// 다른 참여자의 글이 도착한 것처럼 넣는다(브라우저 dev 확인용 — 접힌 상태 스크롤 고정·숏컷 안 읽은 수 등).
// 앱 안에는 부르는 곳이 없다. 개발자 도구에서 (await import('/src/mock/mockBridge.ts')).mockReceive('p4', '안녕')
// kind를 주면 그 사람의 입퇴장 행(채팅 내보내기 포함 규칙 확인용)
export function mockReceive(sender: string, body: string, kind?: 'member_joined' | 'member_left') {
  if (!(sender in PROFILES) || sender === ME_ID) throw new Error('mock_unknown_sender');
  const seq = nextSeq++;
  messages.push({ seq, id: 'r' + seq, sender, name: PROFILES[sender].name ?? '', body, received: Date.now() / 1000, own: 0, status: 'received', ...(kind && { kind }) });
  if (!kind && !(sender in blocked)) incoming++;   // 사이드카처럼 차단한 사람 글·입퇴장은 세지 않는다
  revision++;
}

// 사이드카 resend 대역: 내 전송 실패 행만 지우고 같은 원문으로 다시 보낸다(새 행은 맨 아래). 아니면 resend_unavailable
function resend({ id }: Record<string, unknown>) {
  const index = messages.findIndex((m) => m.id === id && m.own === 1 && m.status === 'failed');
  if (index < 0) return { error: 'resend_unavailable' };
  const [old] = messages.splice(index, 1);
  return send(old.body);
}

function setting(key: string, value: unknown) {
  if (key === 'theme') theme = value as Theme;
  else if (key === 'reactions_enabled') reactionsEnabled = value as boolean;
  else if (key in notifications) notifications[key as keyof typeof notifications] = value as boolean;
  else if (key in uiSettings) Object.assign(uiSettings, { [key]: value });
  return { ok: true };
}

function takeWanted() {
  const taken = wantedQueue;
  wantedQueue = [];
  return taken;
}

function takePraised() {
  const taken = praisedQueue;
  praisedQueue = [];
  return taken;
}

function praise({ target }: Record<string, unknown>) {
  if (target === ME_ID) return { error: 'praise_self' };
  if (typeof target !== 'string' || !(target in PROFILES) || target in blocked) return { error: 'praise_unavailable' };
  const count = (praiseCounts[target] ?? 0) + 1;
  if (count >= 3) {
    delete praiseCounts[target];
    praisedQueue.push({ id: `mock:praise:${target}:${Date.now()}`, target });
  } else praiseCounts[target] = count;
  revision++;
  return { ok: true };
}

function warn({ target }: Record<string, unknown>) {
  if (typeof target !== 'string' || !(target in PROFILES) || target in blocked) return { error: 'warn_unavailable' };
  const count = (warnCounts[target] ?? 0) + 1;
  if (count >= 3) {
    delete warnCounts[target];
    wantedQueue.push({ id: `mock:${target}:${Date.now()}`, target });
  } else warnCounts[target] = count;
  revision++;
  return { ok: true };
}

function takePlaylistAdded() {
  const taken = playlistAdded;
  playlistAdded = [];
  return taken;
}

// 사이드카 playlist_add·playlist_remove 대역: 보이는 목록 중복·내 10개 상한을 같은 코드로 거절한다
function playlistWrite(add: boolean, { id }: Record<string, unknown>) {
  if (typeof id !== 'string' || !/^[A-Za-z0-9_-]{11}$/.test(id)) return { error: add ? 'playlist_unavailable' : 'playlist_remove_unavailable' };
  if (!add) {
    const index = playlist.findIndex((e) => e.id === id && e.by === ME_ID);
    if (index >= 0) playlist.splice(index, 1);
  } else {
    if (playlist.some((e) => e.id === id && !(e.by in blocked))) return { error: 'playlist_exists' };
    if (playlist.filter((e) => e.by === ME_ID).length >= PL_MAX) return { error: 'playlist_full' };
    const t = Math.floor(Date.now() / 1000);
    playlist.push({ id, by: ME_ID, t });
    playlistAdded.push({ id: `mock:${ME_ID}:${id}:${t}`, video: id, by: ME_ID });
  }
  revision++;
  return { ok: true };
}

function dispatch(args: Record<string, unknown>) {
  switch (args.action) {
    case 'view': return view(args as ViewArgs);
    case 'send': return send(args.text as string);
    case 'resend': return resend(args);
    case 'setting': return setting(args.key as string, args.value);
    case 'draft': drafts.set(args.lobby as string, args.text as string); return { ok: true };
    case 'refresh': return { ok: true };
    case 'open_steam_profile': return { ok: true };
    case 'open_steam_trade': return { ok: true };
    case 'set_nickname': return setNickname(args);
    case 'block_user': return setBlocked(args);
    case 'warn': return warn(args);
    case 'wanted_display': return { ok: true };   // 진단 로그 전용(사이드카가 결과 코드만 남긴다)
    case 'praise': return praise(args);
    case 'praised_display': return { ok: true };
    case 'playlist_add': return playlistWrite(true, args);
    case 'playlist_remove': return playlistWrite(false, args);
    // 친구 목록·받은 초대(feat/lobby-invite 2인 실측 베타): 브라우저 dev에는 Steam 친구가 없어 접수만 한다(목록은 비어 있다)
    case 'friend_invite': case 'friend_join': case 'invite_answer': case 'invite_dismiss': case 'invite_seen':
    case 'invite_toast_join': case 'invite_toast_close': return { ok: true };
    default: return { error: 'not_wired' };
  }
}

export const mockBridge = {
  async request(payload: string) {
    return JSON.stringify(dispatch(JSON.parse(payload)));
  },
};
