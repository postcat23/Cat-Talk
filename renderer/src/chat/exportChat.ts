// 채팅 내보내기(1.2.0 예정, 사용자 명세·결정 2026-12-07) — 범위 선택·포함 규칙·텍스트 형식·캡처 분할. 화면·파일 쓰기와 분리한 순수 함수.
//   선택: 메시지 우클릭 '내보내기' = 시작, 끝 메시지 우클릭(또는 클릭) = 끝. 두 끝 포함, 순서 무관. 범위는 지금 불러온 메시지 안.
//   포함: 사람 채팅만 — 입퇴장 알림 제외. 야옹·경고·칭찬·공개수배·이벤트 효과는 대화 목록에 없고(반응·발동 화면으로만 온다),
//     차단한 사람 글은 view가 이미 뺀다. 아직 로비에 나가지 않은 내 글(전송 실패·전송 중·저장 안 됨)도 뺀다(사용자 결정).
//   텍스트: 메시지마다 '닉네임: 내용 (HH:MM)'(채팅창과 같은 24시간, 날짜 구분줄 없음). 닉네임은 채팅창 표시 이름(앱 닉네임 반영).
//     글 안 줄바꿈은 원문 그대로 둔다(사용자 지시 2026-12-08) — 여러 줄 글은 여러 줄이 되고 시각은 마지막 줄 끝에 붙는다.
//   캡처: 선택한 메시지를 채팅창 너비로 이어 그린 '스트립'을 채팅창에 보이는 높이 안에서 메시지 사이 간격에서 끊는다(말풍선이 잘리지 않게).
//     각 장 높이는 담긴 내용만큼(사용자 결정 — 아래 빈 공간 없음).
import type { ChatItem, ChatMessage } from './model';

export interface ExportRange { start: string; end: string | null }

// 범위 안 항목(두 끝 포함·순서 무관, 끝이 없으면 시작 하나). 시작이나 끝이 지금 목록에 없으면 null(로비가 바뀌었거나 창에서 빠짐)
export function rangeItems(items: readonly ChatItem[], range: ExportRange): ChatItem[] | null {
  const a = items.findIndex((i) => i.id === range.start);
  if (a < 0) return null;
  if (range.end === null) return [items[a]];
  const b = items.findIndex((i) => i.id === range.end);
  if (b < 0) return null;
  return items.slice(Math.min(a, b), Math.max(a, b) + 1);
}

export function exportable(items: readonly ChatItem[]): ChatMessage[] {
  return items.filter((i): i is ChatMessage => i.kind === 'msg' && !i.undelivered);
}

// 글 안의 줄바꿈(Shift+Enter)은 그대로 둔다. 원문의 LF·CRLF는 파일의 다른 줄 끝과 같은 CRLF로 맞춘다(줄 앞뒤 공백·빈 줄은 원문 그대로)
export const textLine = (m: ChatMessage) => `${m.author.name}: ${m.text.replace(/\r?\n/g, '\r\n')} (${m.time})`;
// 줄 끝은 CRLF(Windows 메모장·붙여넣기 대상 기준)
export const exportText = (messages: readonly ChatMessage[]) => messages.map(textLine).join('\r\n');

// 캡처 묶음 머리: 내보내는 메시지 안에서 바로 위 메시지와 보낸 사람이 다르면 머리(고양이·닉네임)를 붙인다(채팅창과 같은 규칙 —
// 사이의 입퇴장 알림·뺀 글은 없는 것으로 본다)
export function withLead(messages: readonly ChatMessage[]): { message: ChatMessage; lead: boolean }[] {
  return messages.map((message, i) => ({ message, lead: i === 0 || messages[i - 1].sender !== message.sender }));
}

export interface Page { top: number; height: number; first: number; last: number }

// boxes = 스트립 위쪽 기준 메시지 박스(위·아래 경계), stripHeight = 스트립 전체 높이(위아래 여백 포함), pageHeight = 채팅창에 보이는 높이.
// 자르는 자리는 메시지 사이 간격의 가운데. 한 장에 pageHeight 이하로 되도록 많이 담고, 한 메시지가 혼자 넘으면 그 메시지만 한 장
export function splitPages(boxes: readonly { top: number; bottom: number }[], stripHeight: number, pageHeight: number): Page[] {
  const n = boxes.length;
  if (n === 0 || pageHeight <= 0) return [];
  const cuts = [0];
  for (let k = 1; k < n; k++) cuts.push(Math.round((boxes[k - 1].bottom + boxes[k].top) / 2));
  cuts.push(Math.max(Math.ceil(stripHeight), cuts[n - 1] + 1));
  const pages: Page[] = [];
  let a = 0;
  while (a < n) {
    let b = a + 1;
    while (b < n && cuts[b + 1] - cuts[a] <= pageHeight) b++;
    pages.push({ top: cuts[a], height: cuts[b] - cuts[a], first: a, last: b - 1 });
    a = b;
  }
  return pages;
}
