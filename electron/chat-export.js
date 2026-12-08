// 채팅 내보내기(1.2.0 예정, 사용자 명세·결정 2026-12-07) — 파일 쓰기·클립보드. 화면 캡처는 main.js가 창에서 떠서(capturePage) 넘긴다.
// 저장 위치 = 문서\Cat Talk\chatting(없으면 만든다). 명세는 설치 폴더였지만 electron-builder 제거기가 자동 업데이트·제거 때 설치 폴더를
// 통째로 지워서(uninstaller.nsh RMDir /r $INSTDIR) 문서 폴더로 정했다(사용자 결정).
// 파일명 = 내보낸 시각(이 PC 현지 시각) YYYYMMDDHHmm — 캡처는 YYYYMMDDHHmm-n.png(1부터), 텍스트는 YYYYMMDDHHmm.txt.
// 같은 분에 다시 내보내도 덮어쓰지 않는다: 캡처는 그 분의 마지막 번호 다음부터, 텍스트는 YYYYMMDDHHmm-2.txt, -3.txt …
// 텍스트는 UTF-8(BOM 포함 — Windows 메모장 등이 한글을 바로 읽게). 경로·내용은 기록하지 않는다(main.js가 개수만 남긴다).
const STAMP = /^\d{12}$/;
const MAX_TEXT = 2_000_000;     // 글자 수 상한(불러온 메시지 전체도 훨씬 작다)
const MAX_INDEX = 9999;

const pad = (n, w = 2) => String(n).padStart(w, '0');
function stampOf(d) {
  return `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}${pad(d.getHours())}${pad(d.getMinutes())}`;
}

function createChatExport({ fs, path, documentsDir, clipboard, now = () => new Date() }) {
  const folder = () => path.join(documentsDir(), 'Cat Talk', 'chatting');
  async function ensure() {
    const dir = folder();
    await fs.mkdir(dir, { recursive: true });
    return dir;
  }

  // 캡처 시작: 시각 표식과 첫 번호(그 분에 이미 있는 마지막 번호 + 1)
  async function start() {
    const dir = await ensure();
    const stamp = stampOf(now());
    const pattern = new RegExp(`^${stamp}-(\\d+)\\.png$`, 'i');
    const used = (await fs.readdir(dir)).map((name) => pattern.exec(name)).filter(Boolean).map((m) => Number(m[1]));
    return { stamp, next: (used.length ? Math.max(...used) : 0) + 1 };
  }

  // 'wx'로 써서 이미 있는 파일은 덮어쓰지 않는다(겹치면 다음 번호). 실제로 쓴 번호를 돌려준다
  async function savePng(stamp, n, png) {
    if (typeof stamp !== 'string' || !STAMP.test(stamp) || !Number.isInteger(n) || n < 1 || n > MAX_INDEX || !Buffer.isBuffer(png) || png.length === 0) {
      throw new Error('invalid_export');
    }
    const dir = await ensure();
    for (let k = n; k <= MAX_INDEX; k++) {
      try {
        await fs.writeFile(path.join(dir, `${stamp}-${k}.png`), png, { flag: 'wx' });
        return { n: k };
      } catch (error) {
        if (error.code !== 'EEXIST') throw error;
      }
    }
    throw new Error('export_full');
  }

  const validText = (text) => typeof text === 'string' && text.length > 0 && text.length <= MAX_TEXT;

  async function saveText(text) {
    if (!validText(text)) throw new Error('invalid_export');
    const dir = await ensure();
    const stamp = stampOf(now());
    for (let k = 1; k <= MAX_INDEX; k++) {
      const name = k === 1 ? `${stamp}.txt` : `${stamp}-${k}.txt`;
      try {
        await fs.writeFile(path.join(dir, name), '﻿' + text, { encoding: 'utf8', flag: 'wx' });
        return { name };
      } catch (error) {
        if (error.code !== 'EEXIST') throw error;
      }
    }
    throw new Error('export_full');
  }

  function copyText(text) {
    if (!validText(text)) throw new Error('invalid_export');
    clipboard.writeText(text);
    return { ok: true };
  }

  return { folder, start, savePng, saveText, copyText };
}

module.exports = { createChatExport, stampOf };
