// 문구 트리거 이벤트(1.0.10) 렌더러 규칙 검증: 활성 기간(크리스마스 11/24~12/25·신년 12/26~1/31, 양 끝 포함·현지 날짜)·문구 매칭(부분 일치·대소문자 무시, 신년 '복' 단독·새해 연도)·
// 10초 쿨다운(재생 중 포함)·토글·플레이 행, 새로 올라온 글 판정(시작 시 기록·옛 글·검색 결과 제외, 로비 바뀌면 기준선 다시).
// 실제 모듈을 esbuild로 묶어 부른다(test-play.js와 같은 방식). 사용: node tools/play/test-event.js
const os = require('os');
const path = require('path');
const fs = require('fs');

const REPO = path.resolve(__dirname, '..', '..');
const esbuild = require(require.resolve('esbuild', { paths: [REPO] }));
const out = fs.mkdtempSync(path.join(os.tmpdir(), 'cattalk-event-'));
esbuild.buildSync({
  entryPoints: ['events', 'arrivals', 'play'].map((m) => path.join(REPO, 'renderer', 'src', 'chat', `${m}.ts`)),
  bundle: true, platform: 'node', format: 'cjs', outdir: out, logLevel: 'error',
});
const ev = require(path.join(out, 'events.js'));
const arr = require(path.join(out, 'arrivals.js'));
const play = require(path.join(out, 'play.js'));

let failed = 0;
const check = (name, ok, detail = '') => { if (!ok) failed++; console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? '  ' + detail : ''}`); };
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const at = (y, m, d, h = 12, min = 0) => new Date(y, m - 1, d, h, min, 0, 0);   // 현지 시각
const hit = (text, date = at(2026, 12, 1)) => ev.matchEvent(text, date)?.id ?? null;

// ── 활성 기간 ──
check('11/23 23:59 -> off', hit('메리 크리스마스', at(2026, 11, 23, 23, 59)) === null);
check('11/24 00:00 -> on (start inclusive)', hit('메리 크리스마스', at(2026, 11, 24, 0, 0)) === 'christmas');
check('12/25 23:59 -> on (end inclusive)', hit('메리 크리스마스', at(2026, 12, 25, 23, 59)) === 'christmas');
check('12/26 00:00 -> off', hit('메리 크리스마스', at(2026, 12, 26, 0, 0)) === null);
check('mid-year (7/1) -> off', hit('크리스마스', at(2026, 7, 1)) === null);
check('every year (2027-12-10) -> on', hit('크리스마스', at(2027, 12, 10)) === 'christmas');
check('year-wrapping window (12/30~1/2) works', ev.inWindow({ start: { month: 12, day: 30 }, end: { month: 1, day: 2 } }, at(2027, 1, 1))
  && !ev.inWindow({ start: { month: 12, day: 30 }, end: { month: 1, day: 2 } }, at(2027, 1, 3)));

// ── 문구 매칭(부분 일치·대소문자 무시) — 사용자 명세 12개 전부 ──
const PHRASES = ['메리 크리스마스', 'merry christmas', 'christmas', '크리스마스', '트리', '선물', '산타', '산타클로스', '루돌프', '겨우살이', '화이트 크리스마스', 'Xmas'];
check('event phrases = spec list', same(ev.EVENTS[0].phrases, PHRASES));
check('every phrase triggers alone', PHRASES.every((p) => hit(p) === 'christmas'));
check('case-insensitive (MERRY CHRISTMAS / xMaS / XMAS)', ['MERRY CHRISTMAS', 'xMaS', 'XMAS!!'].every((t) => hit(t) === 'christmas'));
check('substring inside a sentence', ['다들 메리크리스마스~ 아니 메리 크리스마스!', '트리 만들자', '나무트리장식', 'Happy XMAS eve', '산타할아버지'].every((t) => hit(t) === 'christmas'));
check('unrelated text -> no trigger', ['안녕하세요', '새해 복 많이', 'merry', 'Christ', '크리스', '선 물'].every((t) => hit(t) === null));
check('empty text -> no trigger', hit('') === null);

// ── 신년(사용자 명세 2026-12-29): 12/26 ~ 1/31, 문구 15개(부분 일치), '복' 단독, 새해 연도 자동 ──
const ny = (text, date) => ev.matchEvent(text, date)?.id ?? null;
const DEC = at(2026, 12, 28), JAN = at(2027, 1, 15);
check('12/25 23:59 -> christmas, not newyear', ny('새해', at(2026, 12, 25, 23, 59)) === null && ny('선물', at(2026, 12, 25, 23, 59)) === 'christmas');
check('12/26 00:00 -> newyear on (start inclusive), christmas off', ny('새해', at(2026, 12, 26, 0, 0)) === 'newyear' && ny('선물', at(2026, 12, 26, 0, 0)) === null);
check('12/31 23:59 and 1/1 00:00 -> on (wraps the year)', ny('새해', at(2026, 12, 31, 23, 59)) === 'newyear' && ny('새해', at(2027, 1, 1, 0, 0)) === 'newyear');
check('1/31 23:59 -> on (end inclusive)', ny('새해', at(2027, 1, 31, 23, 59)) === 'newyear');
check('2/1 00:00 -> off', ny('새해', at(2027, 2, 1, 0, 0)) === null);
check('mid-year (7/1) and 12/25 noon -> off', ny('근하신년', at(2027, 7, 1)) === null && ny('근하신년', at(2027, 12, 25)) === null);
check('every year (2030-12-30, 2031-01-20) -> on', ny('해돋이', at(2030, 12, 30)) === 'newyear' && ny('해돋이', at(2031, 1, 20)) === 'newyear');
const NY_PHRASES = ['새해', '새해복', '새복많', '새해 복 많이 받으세요', '복 많이 받으세요', '근하신년', '신년', '해피뉴이어', 'happy new year', 'new year',
  '카운트다운', '제야', '해돋이', '일출', '새해 소원'];
const nyDef = ev.EVENTS.find((d) => d.id === 'newyear');
check('newyear phrases = spec list (15)', !!nyDef && same(nyDef.phrases, NY_PHRASES) && nyDef.effect === 'newyear');
check('every newyear phrase triggers alone (Dec and Jan)', NY_PHRASES.every((p) => ny(p, DEC) === 'newyear' && ny(p, JAN) === 'newyear'));
check('case-insensitive (HAPPY NEW YEAR / New Year!)', ['HAPPY NEW YEAR', 'New Year!', 'happy New Year~'].every((t) => ny(t, DEC) === 'newyear'));
check('substring inside a sentence', ['다들 새해엔 대박', '제야의 종 치러 감', '내일 일출 보러 가자', '카운트다운 시작!', '신년회 언제?'].every((t) => ny(t, JAN) === 'newyear'));
// '복': 앞뒤가 글자·숫자가 아니면(공백·문장부호·기호·이모지·글 처음/끝) 발동 — 사용자 결정 2026-12-29
const ALONE = ['복', '복!', '복.', '복 받아', '올해도 복', '(복)', '복~', '복^^', '복🎉', '🧧복', '"복"', '복\n받아'];
const INSIDE = ['행복', '복수', '복구', '복잡', '행복하자', '복이 많네', '복을 빌어', '만복', '복ㅋㅋ', 'ㅎ복', '복복', '복2', '2복', '중복 금지'];
check("'복' alone triggers (space/punctuation/symbol/emoji/edges)", ALONE.every((t) => ny(t, DEC) === 'newyear'), ALONE.filter((t) => ny(t, DEC) !== 'newyear').join('|'));
check("'복' inside a word never triggers (행복·복수·복구·복잡·복이·ㅋ)", INSIDE.every((t) => ny(t, DEC) === null), INSIDE.filter((t) => ny(t, DEC) !== null).join('|'));
check("'복' alone outside the window -> off", ny('복', at(2027, 3, 3)) === null);
// 연도: 맞이하는 새해 하나만(12월 → 다음 해, 1월 → 그 해), 앞뒤에 다른 숫자가 붙으면 무시 — 사용자 결정 2026-12-29
check('newYearOf: 2026-12-28 -> 2027, 2027-01-15 -> 2027, 2027-12-26 -> 2028', ev.newYearOf(DEC) === 2027 && ev.newYearOf(JAN) === 2027
  && ev.newYearOf(at(2027, 12, 26)) === 2028);
check('Dec 2026: 2027 / 2027년 / 2027! / 2027-01-01 trigger', ['2027', '2027년', '드디어 2027!', '2027-01-01'].every((t) => ny(t, DEC) === 'newyear'));
check('Dec 2026: current year 2026 does not trigger (new year only)', ny('2026년 수고했어요', DEC) === null);
check('Jan 2027: 2027 triggers, 2028 and 2026 do not', ny('2027 화이팅', JAN) === 'newyear' && ny('2028', JAN) === null && ny('2026', JAN) === null);
check('Dec 2027: 2028 triggers, 2027 does not (reused every year)', ny('2028', at(2027, 12, 30)) === 'newyear' && ny('2027', at(2027, 12, 30)) === null);
check('digits glued -> no trigger (20271 / 12027 / 020270)', ny('20271', DEC) === null && ny('12027', DEC) === null && ny('번호 020270', DEC) === null);
check('year outside the window -> off', ny('2027', at(2027, 3, 1)) === null && ny('2027', at(2026, 12, 25)) === null);
check('christmas window untouched by newyear rules (12/1: 새해·복·2027 -> none)', ['새해', '복', '2027'].every((t) => ny(t, at(2026, 12, 1)) === null));

// ── 쿨다운(10초, 재생 중 포함)·토글 ──
check('cooldown is 10s (same as warn/praise coalescing)', ev.EVENT_COOLDOWN_MS === 10000);
check('duration 4s', ev.EVENT_DURATION_MS === 4000);
const playing = { id: 'christmas:1', effect: 'christmas', at: 0 };
check('first trigger admitted', ev.admitEvent(true, null, null, 1000));
check('ignored while one is pending/playing', !ev.admitEvent(true, playing, null, 1000));
check('ignored within 10s of play start (after it ended)', !ev.admitEvent(true, null, 1000, 1000 + 9999));
check('admitted again at 10s', ev.admitEvent(true, null, 1000, 1000 + 10000));
check('toggle off -> never admitted', !ev.admitEvent(false, null, null, 1000));

// ── 플레이 행 ──
const row = play.PLAY_FEATURES.find((f) => f.key === 'playEvent');
check('play row: 이벤트 모션 / 숨겨진 문구 찾기 / not a mention feature', !!row && row.label === '이벤트 모션' && row.hint === '숨겨진 문구 찾기' && row.mention === false);
check('play row order: 경고, 칭찬, 이벤트 모션', same(play.PLAY_FEATURES.map((f) => f.label), ['경고', '칭찬', '이벤트 모션']));
check('@ autocomplete unaffected by event toggle', play.mentionEnabled({ playWarn: false, playPraise: false, playEvent: true }) === false);

// ── 새로 올라온 글 판정 ──
const m = (seq, body, extra = {}) => ({ seq, id: `m${seq}`, sender: 's', name: 'n', body, received: 0, own: 0, status: 'received', ...extra });
const view = (messages, latest, lobby = 'L1') => ({ context: { account: 'A', lobby, generation: 'g' }, messages, latest_seq: latest });
let t = arr.takeArrivals(null, view([m(1, '메리 크리스마스'), m(2, '트리')], 2), false);
check('first response = baseline only (startup history never triggers)', t.fresh.length === 0 && t.next.seq === 2);
let u = arr.takeArrivals(t.next, view([m(1, 'a'), m(2, 'b'), m(3, '선물 받았다')], 3), false);
check('new seq after baseline -> fresh', same(u.fresh.map((x) => x.id), ['m3']) && u.next.seq === 3);
check('same response again -> nothing new', arr.takeArrivals(u.next, view([m(3, '선물')], 3), false).fresh.length === 0);
check('older messages loaded later (load more) -> not fresh', arr.takeArrivals(u.next, view([m(0, '산타')], 3), false).fresh.length === 0);
const own = arr.takeArrivals(u.next, view([m(4, '루돌프', { own: 1, status: 'pending' })], 4), false);
check('own message counts (본인 포함)', own.fresh.length === 1 && own.fresh[0].own === 1);
check('status change of the same message does not re-trigger', arr.takeArrivals(own.next, view([m(4, '루돌프', { own: 1, status: 'accepted' })], 4), false).fresh.length === 0);
const pres = arr.takeArrivals(u.next, view([m(5, '', { kind: 'member_joined' })], 5), false);
check('presence rows are not chat', pres.fresh.length === 0 && pres.next.seq === 5);
const search = arr.takeArrivals(u.next, view([m(9, '트리')], 9), true);
check('while searching: no trigger but baseline moves (no late trigger after search)', search.fresh.length === 0 && search.next.seq === 9
  && arr.takeArrivals(search.next, view([m(9, '트리')], 9), false).fresh.length === 0);
const moved = arr.takeArrivals(u.next, view([m(1, '크리스마스'), m(2, 'Xmas')], 2, 'L2'), false);
check('lobby changed -> new baseline, its backlog does not trigger', moved.fresh.length === 0 && moved.next.seq === 2 && moved.next.context.endsWith('L2'));
const vol = arr.takeArrivals(u.next, view([m(undefined, '산타', { id: 'v1', unsaved: true })], 3), false);
check('unsaved (no seq) new message -> fresh once', vol.fresh.length === 1 && arr.takeArrivals(vol.next, view([m(undefined, '산타', { id: 'v1', unsaved: true })], 3), false).fresh.length === 0);
const hist = arr.takeArrivals(u.next, view([m(7, '겨우살이')], 7), false);   // HISTORY 모드(limit 1)는 최신 글 하나만 온다
check('HISTORY mode newest message -> fresh', hist.fresh.length === 1);

fs.rmSync(out, { recursive: true, force: true });
console.log(failed ? `\n${failed} FAILED` : '\nALL PASS');
process.exit(failed ? 1 : 0);
