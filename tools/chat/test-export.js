// 채팅 내보내기(1.2.0 예정, 사용자 명세·결정 2026-12-07) 규칙 검증: 범위(두 끝 포함·순서 무관·빠지면 null), 포함 규칙(입퇴장·보내지 않은 내 글 제외),
// 텍스트 한 줄 형식·CRLF·줄바꿈, 묶음 머리, 캡처 분할(메시지 사이에서만 자름·장마다 보이는 높이 이하·내용 높이), 저장(문서\Cat Talk\chatting,
// YYYYMMDDHHmm-n.png·YYYYMMDDHHmm.txt, 같은 분 덮어쓰지 않음, UTF-8 BOM). 사용: node tools/chat/test-export.js
const os = require('os');
const path = require('path');
const fs = require('fs');

const REPO = path.resolve(__dirname, '..', '..');
const esbuild = require(require.resolve('esbuild', { paths: [REPO] }));
const out = fs.mkdtempSync(path.join(os.tmpdir(), 'cattalk-export-'));
esbuild.buildSync({
  entryPoints: [path.join(REPO, 'renderer', 'src', 'chat', 'exportChat.ts')],
  bundle: true, platform: 'node', format: 'cjs', outdir: out, logLevel: 'error',
});
const ex = require(path.join(out, 'exportChat.js'));
fs.rmSync(out, { recursive: true, force: true });
const { createChatExport, stampOf } = require(path.join(REPO, 'electron', 'chat-export.js'));

let failed = 0;
const check = (name, ok, detail = '') => { if (!ok) failed++; console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? '  ' + JSON.stringify(detail) : ''}`); };
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

const msg = (id, sender, name, text, time, extra = {}) => ({ kind: 'msg', id, sender, author: { id: sender, name }, own: false, text, time, ...extra });
const items = [
  msg('m1', 'a', '리버', '안녕', '18:01'),
  { kind: 'presence', id: 'p1', text: '가나다님이 들어왔습니다.' },
  msg('m2', 'a', '리버', '오늘 뭐 해', '18:02'),
  msg('m3', 'me', 'ConE', '보낸 글', '18:03', { own: true }),
  msg('m4', 'me', 'ConE', '실패한 글', '18:03', { own: true, undelivered: true }),
  msg('m5', 'b', '깡', '줄\n바꿈', '18:04'),
];

// ── 범위 ──
check('범위: 시작만이면 그 메시지 하나', same(ex.rangeItems(items, { start: 'm2', end: null }).map((i) => i.id), ['m2']));
check('범위: 두 끝 포함', same(ex.rangeItems(items, { start: 'm1', end: 'm3' }).map((i) => i.id), ['m1', 'p1', 'm2', 'm3']));
check('범위: 순서 무관(끝이 위)', same(ex.rangeItems(items, { start: 'm3', end: 'm1' }).map((i) => i.id), ['m1', 'p1', 'm2', 'm3']));
check('범위: 시작이나 끝이 목록에 없으면 null', ex.rangeItems(items, { start: 'zz', end: null }) === null && ex.rangeItems(items, { start: 'm1', end: 'zz' }) === null);

// ── 포함 규칙 ──
const all = ex.exportable(ex.rangeItems(items, { start: 'm1', end: 'm5' }));
check('포함: 사람 채팅만 — 입퇴장 알림·보내지 않은 내 글 제외', same(all.map((m) => m.id), ['m1', 'm2', 'm3', 'm5']));

// ── 텍스트 ──
check('텍스트 한 줄: 닉네임: 내용 (HH:MM)', ex.textLine(all[0]) === '리버: 안녕 (18:01)');
check('텍스트: 글 안 줄바꿈은 원문 그대로(CRLF로), 시각은 마지막 줄 끝', ex.textLine(all[3]) === '깡: 줄\r\n바꿈 (18:04)');
const multi = msg('m9', 'b', '깡', '첫 줄\r\n  들여쓴 둘째 줄 \n\n빈 줄 다음', '18:05');
check('텍스트: 여러 줄·빈 줄·줄 앞뒤 공백·CRLF 섞인 원문도 줄바꿈 그대로', ex.textLine(multi) === '깡: 첫 줄\r\n  들여쓴 둘째 줄 \r\n\r\n빈 줄 다음 (18:05)');
check('텍스트: 줄 끝 CRLF, 날짜 구분줄 없음', ex.exportText(all) === '리버: 안녕 (18:01)\r\n리버: 오늘 뭐 해 (18:02)\r\nConE: 보낸 글 (18:03)\r\n깡: 줄\r\n바꿈 (18:04)');

// ── 묶음 머리 ──
check('머리: 보낸 사람이 바뀔 때만(사이 입퇴장·뺀 글은 없는 것으로)', same(ex.withLead(all).map((r) => r.lead), [true, false, true, true]));

// ── 캡처 분할 ──
// 메시지 높이 40, 간격 4(머리 묶음 마진 16 포함 예시), 위 여백 12·아래 14
const boxes = [];
let y = 12;
for (let i = 0; i < 20; i++) { const top = y + (i % 3 === 0 ? 16 : 0); boxes.push({ top, bottom: top + 40 }); y = top + 40 + 4; }
const strip = boxes.at(-1).bottom + 14;
const pages = ex.splitPages(boxes, strip, 200);
check('분할: 모든 장이 보이는 높이 이하', pages.every((p) => p.height <= 200), pages.map((p) => p.height));
check('분할: 장이 이어지고(빈틈·겹침 없음) 스트립 전체를 덮는다', pages[0].top === 0 && pages.every((p, i) => i === 0 || p.top === pages[i - 1].top + pages[i - 1].height)
  && pages.at(-1).top + pages.at(-1).height === strip);
check('분할: 메시지가 장 경계에 걸리지 않는다(말풍선 안 잘림)', boxes.every((b) => pages.some((p) => b.top >= p.top && b.bottom <= p.top + p.height)));
check('분할: 모든 메시지가 정확히 한 장에, 순서대로', same(pages.flatMap((p) => Array.from({ length: p.last - p.first + 1 }, (_, k) => p.first + k)), boxes.map((_, i) => i)));
check('분할: 한 장에 되도록 많이(다음 메시지를 더하면 넘침)', pages.slice(0, -1).every((p) => {
  const nextCut = Math.round((boxes[p.last + 1].bottom + (boxes[p.last + 2]?.top ?? strip)) / 2);
  return (p.last + 2 >= boxes.length ? strip : nextCut) - p.top > 200;
}));
check('분할: 다 들어가면 한 장(내용 높이 = 스트립 높이)', same(ex.splitPages(boxes.slice(0, 2), boxes[1].bottom + 14, 900), [{ top: 0, height: boxes[1].bottom + 14, first: 0, last: 1 }]));
check('분할: 한 메시지가 혼자 넘치면 그 메시지만 한 장', same(ex.splitPages([{ top: 12, bottom: 400 }, { top: 404, bottom: 444 }], 458, 300).map((p) => [p.first, p.last]), [[0, 0], [1, 1]]));
check('분할: 메시지가 없으면 장 없음', same(ex.splitPages([], 0, 300), []));

// ── 저장(main 모듈, 임시 폴더를 문서 폴더로) ──
(async () => {
  const docs = fs.mkdtempSync(path.join(os.tmpdir(), 'cattalk-docs-'));
  let clip = null;
  const at = new Date(2026, 11, 7, 18, 30, 15);
  const exporter = createChatExport({ fs: fs.promises, path, documentsDir: () => docs, clipboard: { writeText: (t) => { clip = t; } }, now: () => at });
  check('시각 표식 YYYYMMDDHHmm(현지 시각)', stampOf(at) === '202612071830' && stampOf(new Date(2026, 0, 5, 3, 4)) === '202601050304');
  const dir = path.join(docs, 'Cat Talk', 'chatting');
  check('폴더 = 문서\\Cat Talk\\chatting', exporter.folder() === dir);
  const s1 = await exporter.start();
  check('캡처 시작: 폴더를 만들고 1번부터', fs.existsSync(dir) && same(s1, { stamp: '202612071830', next: 1 }));
  const png = Buffer.from([0x89, 0x50, 0x4e, 0x47]);
  const r1 = await exporter.savePng(s1.stamp, 1, png);
  const r2 = await exporter.savePng(s1.stamp, 2, png);
  check('캡처 파일명 YYYYMMDDHHmm-n.png', r1.n === 1 && r2.n === 2 && fs.existsSync(path.join(dir, '202612071830-1.png')) && fs.existsSync(path.join(dir, '202612071830-2.png')));
  const s2 = await exporter.start();
  check('같은 분에 다시 캡처: 마지막 번호 다음부터(덮어쓰지 않음)', s2.next === 3);
  const r3 = await exporter.savePng(s1.stamp, 2, png);
  check('이미 있는 번호로 쓰려 하면 다음 빈 번호로', r3.n === 3 && fs.existsSync(path.join(dir, '202612071830-3.png')));
  await exporter.saveText('리버: 안녕 (18:01)\r\nConE: 응 (18:02)');
  const text = fs.readFileSync(path.join(dir, '202612071830.txt'));
  check('텍스트 파일 YYYYMMDDHHmm.txt, UTF-8 BOM + 그대로(CRLF)', text.subarray(0, 3).equals(Buffer.from([0xef, 0xbb, 0xbf]))
    && text.subarray(3).toString('utf8') === '리버: 안녕 (18:01)\r\nConE: 응 (18:02)');
  await exporter.saveText('둘째');
  check('같은 분에 다시 텍스트: YYYYMMDDHHmm-2.txt(덮어쓰지 않음)', fs.readFileSync(path.join(dir, '202612071830-2.txt'), 'utf8') === '﻿둘째'
    && fs.readFileSync(path.join(dir, '202612071830.txt'), 'utf8').startsWith('﻿리버'));
  exporter.copyText('리버: 안녕 (18:01)');
  check('복사: 클립보드에 같은 글', clip === '리버: 안녕 (18:01)');
  let bad = 0;
  for (const call of [() => exporter.savePng('../x', 1, png), () => exporter.savePng('202612071830', 0, png), () => exporter.savePng('202612071830', 1, Buffer.alloc(0)),
    () => exporter.saveText(''), () => exporter.saveText(5)]) {
    try { await call(); } catch { bad++; }
  }
  try { exporter.copyText(''); } catch { bad++; }
  check('잘못된 값(경로 문자·번호 0·빈 그림·빈 글)은 거절', bad === 6);
  check('폴더 밖에 파일을 만들지 않음', fs.readdirSync(path.join(docs, 'Cat Talk')).join() === 'chatting');
  fs.rmSync(docs, { recursive: true, force: true });
  console.log(`\n${failed ? `${failed} FAIL` : 'ALL PASS'}`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
