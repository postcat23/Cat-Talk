// 친구 초대 렌더러 규칙(사용자 명세 2026-12-07) 검증: 보낸 쪽 30초 잠금·'봤어요', 받은 초대 카드 묶음·쌓기 순서·제목,
// 끝난 초대 토스트 묶음·문구, 오클릭 방지 시간, 입장 확인 실패 문구. 실제 모듈을 esbuild로 묶어 부른다(test-event.js와 같은 방식).
// 사용: node tools/invite/test-invite-ui.js
const os = require('os');
const path = require('path');
const fs = require('fs');

const REPO = path.resolve(__dirname, '..', '..');
const esbuild = require(require.resolve('esbuild', { paths: [REPO] }));
const out = fs.mkdtempSync(path.join(os.tmpdir(), 'cattalk-invite-ui-'));
esbuild.buildSync({
  entryPoints: ['friends', 'messages', 'invitePreview'].map((m) => path.join(REPO, 'renderer', 'src', 'chat', `${m}.ts`)),
  bundle: true, platform: 'node', format: 'cjs', outdir: out, logLevel: 'error',
});
const fr = require(path.join(out, 'friends.js'));
const msg = require(path.join(out, 'messages.js'));
const pv = require(path.join(out, 'invitePreview.js'));
fs.rmSync(out, { recursive: true, force: true });

let failed = 0;
const check = (name, ok, detail = '') => { if (!ok) failed++; console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? '  ' + JSON.stringify(detail) : ''}`); };
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const friend = (over = {}) => ({ id: '76561198000000001', name: '가', cattalk: true, lobby: 'other', joinable: true, waiting: false, seen: false, ...over });

// ── 값 ──
check('만료 30초(worker INVITE_TTL과 같음)', fr.INVITE_TTL_MS === 30000);
check('오클릭 방지 300ms', fr.CLICK_GUARD_MS === 300);

// ── 보낸 쪽 행 버튼 ──
check('잠금 중이면 응답 대기중(로비 안·밖 모두)', fr.friendAction(friend(), true, true).label === '응답 대기중'
  && fr.friendAction(friend(), false, true).kind === 'waiting');
check('상대가 봤으면(seen) 봤어요, 여전히 잠금', same(fr.friendAction(friend({ waiting: true, seen: true }), true, false),
  { kind: 'waiting', label: '봤어요', enabled: false }));
check('잠금이 풀리면 다시 초대(캣톡 ON·로비 안)', same(fr.friendAction(friend({ lobby: 'none' }), true, false), { kind: 'invite', label: '초대', enabled: true }));

// ── 30초 로컬 잠금 ──
const id = '76561198000000001';
const t0 = 1_000_000;
let locks = new Map([[id, { at: t0, registered: false }]]);
let next = fr.updateLocks(locks, [friend()], t0 + 1000);
check('view가 아직 응답 대기를 싣지 않았으면 그대로 잠금(같은 맵)', next === locks);
next = fr.updateLocks(locks, [friend({ waiting: true })], t0 + 1000);
check('view가 응답 대기를 실으면 registered', next.get(id)?.registered === true && next !== locks);
locks = next;
check('응답 대기가 이어지는 동안은 그대로', fr.updateLocks(locks, [friend({ waiting: true })], t0 + 20000) === locks);
check('상대가 참가·거절하면(응답 대기가 내려감) 바로 푼다', fr.updateLocks(locks, [friend({ waiting: false })], t0 + 5000).size === 0);
check('30초가 지나면 푼다(응답 대기가 안 실렸어도)', fr.updateLocks(new Map([[id, { at: t0, registered: false }]]), [friend()], t0 + 30000).size === 0);
check('29.9초에는 아직 잠금', fr.updateLocks(new Map([[id, { at: t0, registered: false }]]), [friend()], t0 + 29900).size === 1);
check('목록에서 친구가 빠져도 registered면 푼다', fr.updateLocks(locks, [], t0 + 5000).size === 0);

// ── 받은 초대 카드 ──
const L1 = '109775241420296034', L2 = '109775241197052862';
const inv = (nonce, from, name, lobby, members) => ({ nonce, from, name, lobby, members });
const cards = fr.inviteCards([
  inv('00000001', 'A', '가', L1, 2),
  inv('00000002', 'B', '나', L2, 5),
  inv('00000003', 'C', '다', L1, 3),
  inv('00000004', 'A', '가', L1, 4),   // 같은 사람의 같은 로비 초대(사이드카는 바꿔치기하지만 렌더러도 중복 없이)
]);
check('같은 로비는 카드 하나, 카드 순서는 그 로비 첫 초대 순서(첫 카드가 가운데)', same(cards.map((c) => c.lobby), [L1, L2]));
check('카드의 초대 번호는 전부, 초대자는 먼저 온 순서·중복 없이', same(cards[0].nonces, ['00000001', '00000003', '00000004'])
  && same(cards[0].inviters.map((i) => i.from), ['A', 'C']));
check('카드 인원은 가장 최근 초대의 값', cards[0].members === 4 && cards[1].members === 5);
check('제목: 한 명은 \'님이 초대했습니다\'', fr.cardTitleRest(cards[1]) === '님이 초대했습니다');
check('제목: 여럿은 \'님 외 N명이 초대를 보냈어요\'', fr.cardTitleRest(cards[0]) === '님 외 1명이 초대를 보냈어요');
check('거절해 가운데 카드가 빠지면 아래 카드가 가운데', same(fr.inviteCards([inv('00000002', 'B', '나', L2, 5)]).map((c) => c.lobby), [L2]));
check('초대가 없으면 카드 없음', same(fr.inviteCards([]), []));

// ── 끝난 초대 토스트 ──
const toasts = [
  { id: 't1', kind: 'expired', from: 'A', name: '가' },
  { id: 't2', kind: 'withdrawn', from: 'B', name: '나' },
  { id: 't3', kind: 'expired', from: 'C', name: '다' },
];
const bundles = fr.toastBundles(toasts);
check('토스트는 종류별로 묶는다(만료 → 철회 순)', same(bundles.map((b) => b.kind), ['expired', 'withdrawn']));
check('만료 묶음: 가장 최근 것이 대표, 외 1건, 닫기는 묶음 전부', bundles[0].latest.id === 't3' && bundles[0].others === 1 && same(bundles[0].ids, ['t1', 't3']));
check('문구: 만료 묶음', fr.toastText(bundles[0], '다') === '다님이 보낸 초대가 만료되었어요 외 1건');
check('문구: 철회 하나', fr.toastText(bundles[1], '나') === '나님이 초대를 취소했어요');
check('토스트가 없으면 묶음 없음', same(fr.toastBundles([]), []));

// ── 입장 전 확인 실패 문구(사용자 결정 2026-12-07) ──
check('확인 실패 문구 4종', msg.JOIN_FAILED.closed === '로비가 닫혔어요' && msg.JOIN_FAILED.full === '로비가 가득 찼어요'
  && msg.JOIN_FAILED.kicked === '이 로비에는 들어갈 수 없어요' && msg.JOIN_FAILED.unchecked === '로비를 확인하지 못했어요');

// ── 초대 받기 미리보기(개발용, 사용자 지시·결정 2026-12-07) ──
check('미리보기: -beta 빌드·브라우저 dev에서만', pv.previewEnabled('1.0.11-beta.10', false) && pv.previewEnabled(undefined, true)
  && !pv.previewEnabled('1.0.11', false) && !pv.previewEnabled(undefined, false));
check('미리보기: 버튼 5개(1건·병합·쌓기·만료·철회)', same(pv.PREVIEW_BUTTONS.map((b) => b.label), ['1건', '병합', '쌓기', '만료', '철회']));
check('미리보기: 모두 10초', pv.PREVIEW_ENDS_MS === 10000);
const P0 = 5_000_000;
let ps = pv.previewAdd(pv.PREVIEW_EMPTY, 'merge', P0);
let pcards = fr.inviteCards(ps.invites);
check('미리보기 병합: 같은 로비 세 명 → 카드 하나 \'미리보기 1님 외 2명\'', pcards.length === 1 && pcards[0].inviters[0].name === '미리보기 1'
  && fr.cardTitleRest(pcards[0]) === '님 외 2명이 초대를 보냈어요');
ps = pv.previewAdd(ps, 'stack', P0 + 100);
pcards = fr.inviteCards(ps.invites);
check('미리보기 쌓기: 다른 로비 세 장이 병합 카드 아래에', pcards.length === 4 && pcards.slice(1).every((c) => fr.cardTitleRest(c) === '님이 초대했습니다'));
check('미리보기 id: 실제 초대 번호·토스트 id(16진)와 겹치지 않음', ps.invites.every((i) => pv.isPreviewId(i.nonce) && !/^[0-9a-f]{8}$/.test(i.nonce))
  && !pv.isPreviewId('5e55a002') && new Set(ps.invites.map((i) => i.nonce)).size === ps.invites.length);
check('미리보기: 다음 끝날 시각 = 가장 먼저 더한 것 + 10초', pv.previewNextDue(ps) === P0 + 10000 && pv.previewNextDue(pv.PREVIEW_EMPTY) === null);
check('미리보기: 10초 전에는 그대로(같은 객체)', pv.previewTick(ps, P0 + 9999) === ps);
let after = pv.previewTick(ps, P0 + 10000);
check('미리보기 만료: 병합 카드 세 초대가 함께 끝나면 토스트는 하나(마지막 초대자)', after.invites.length === 3 && after.toasts.length === 1
  && after.toasts[0].kind === 'expired' && after.toasts[0].name === '미리보기 3' && pv.isPreviewId(after.toasts[0].id));
after = pv.previewTick(after, P0 + 10100);
check('미리보기 만료: 쌓은 세 장은 토스트 셋 → \'외 3건\' 묶음(앞 토스트 포함)', after.invites.length === 0 && after.toasts.length === 4
  && fr.toastText(fr.toastBundles(after.toasts)[0], 'x') === 'x님이 보낸 초대가 만료되었어요 외 3건');
const wd = pv.previewTick(pv.previewAdd(pv.PREVIEW_EMPTY, 'withdraw', P0), P0 + 10000);
check('미리보기 철회: 10초 뒤 철회 토스트', same(wd.toasts.map((t) => t.kind), ['withdrawn']) && wd.invites.length === 0);
const ex = pv.previewAdd(pv.PREVIEW_EMPTY, 'expire', P0);
check('미리보기 [만료]: 초대 없이 바로 만료 토스트([1건]과 구분)', ex.invites.length === 0 && same(ex.toasts.map((t) => [t.kind, t.name]), [['expired', '미리보기 1']])
  && pv.isPreviewId(ex.toasts[0].id) && pv.previewNextDue(ex) === null);
const ex2 = pv.previewAdd(ex, 'expire', P0 + 1);
check('미리보기 [만료] 두 번: 토스트 둘 → \'외 1건\' 묶음, id가 서로 다름', ex2.toasts.length === 2 && ex2.toasts[0].id !== ex2.toasts[1].id
  && fr.toastText(fr.toastBundles(ex2.toasts)[0], 'x') === 'x님이 보낸 초대가 만료되었어요 외 1건');
const one = pv.previewAdd(pv.PREVIEW_EMPTY, 'single', P0);
check('미리보기 답: 그 카드 초대를 빼고 토스트 없음', pv.previewAnswer(one, [one.invites[0].nonce]).invites.length === 0
  && pv.previewAnswer(one, [one.invites[0].nonce]).toasts.length === 0 && pv.previewAnswer(one, ['zz']) === one);
check('미리보기 닫기: 그 토스트만 뺀다', pv.previewClose(after, [after.toasts[0].id]).toasts.length === 3 && pv.previewClose(after, ['zz']) === after);
check('미리보기 [참가]: 확인 실패 안내 4종을 차례로 돈다', same([0, 1, 2, 3, 4].map(pv.previewFailCode), ['closed', 'full', 'kicked', 'unchecked', 'closed'])
  && pv.PREVIEW_FAILS.every((code) => msg.JOIN_FAILED[code]));

console.log(`\n${failed ? `${failed} FAIL` : 'ALL PASS'}`);
process.exit(failed ? 1 : 0);
