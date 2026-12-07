// '맨 아래로' 숏컷 안 읽은 수(사용자 명세·결정 2026-12-07) 규칙 검증: 따라가기를 멈춘 순간이 기준선, 멈춘 뒤 받은 타인 메시지만 센다,
// LIVE로 돌아가면 없앤다, 사이드카가 다시 켜져 줄어든 값은 기준선으로만, 99개 넘으면 99+.
// 실제 모듈을 esbuild로 묶어 부른다(tools/play/test-event.js와 같은 방식). 사용: node tools/chat/test-behind.js
const os = require('os');
const path = require('path');
const fs = require('fs');

const REPO = path.resolve(__dirname, '..', '..');
const esbuild = require(require.resolve('esbuild', { paths: [REPO] }));
const out = fs.mkdtempSync(path.join(os.tmpdir(), 'cattalk-behind-'));
esbuild.buildSync({
  entryPoints: [path.join(REPO, 'renderer', 'src', 'chat', 'behind.ts')],
  bundle: true, platform: 'node', format: 'cjs', outdir: out, logLevel: 'error',
});
const b = require(path.join(out, 'behind.js'));
fs.rmSync(out, { recursive: true, force: true });

let failed = 0;
const check = (name, ok, detail = '') => { if (!ok) failed++; console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? '  ' + JSON.stringify(detail) : ''}`); };
const same = (a, c) => JSON.stringify(a) === JSON.stringify(c);
// live·incoming 순서대로 흘려 보낸 뒤 상태
const run = (steps) => steps.reduce((s, [live, incoming]) => b.trackBehind(s, live, incoming), null);

check('LIVE면 없음', b.trackBehind(null, true, 5) === null && b.trackBehind({ count: 3, last: 5 }, true, 9) === null);
check('멈춘 순간의 값이 기준선(0부터)', same(run([[true, 4], [false, 4]]), { count: 0, last: 4 }));
check('멈춘 뒤 받은 수만 센다', same(run([[true, 4], [false, 4], [false, 5], [false, 7]]), { count: 3, last: 7 }));
check('값이 그대로면 같은 객체(다시 그리지 않음)', (() => { const s = { count: 2, last: 6 }; return b.trackBehind(s, false, 6) === s; })());
check('LIVE로 돌아가면 없애고, 다시 멈추면 그때부터', same(run([[false, 1], [false, 4], [true, 4], [false, 6], [false, 7]]), { count: 1, last: 7 }));
check('아직 view가 없으면(incoming 없음) 기다렸다가 첫 값이 기준선', same(run([[false, undefined], [false, 2], [false, 3]]), { count: 1, last: 3 }));
check('view가 잠깐 없어도(undefined) 센 수 유지', same(run([[false, 2], [false, 5], [false, undefined]]), { count: 3, last: 5 }));
check('사이드카가 다시 켜져 줄면 기준선만 바꾸고 센 수 유지', same(run([[false, 10], [false, 12], [false, 0], [false, 1]]), { count: 3, last: 1 }));
check('배지 글자: 1·99 그대로, 100부터 99+', b.badgeText(1) === '1' && b.badgeText(99) === '99' && b.badgeText(100) === '99+' && b.badgeText(1234) === '99+');
check('상한은 작업표시줄 배지와 같은 99', b.BADGE_MAX === 99
  && /const MAX_COUNT = 99;/.test(fs.readFileSync(path.join(REPO, 'electron', 'badge.js'), 'utf8')));

console.log(`\n${failed ? `${failed} FAIL` : 'ALL PASS'}`);
process.exit(failed ? 1 : 0);
