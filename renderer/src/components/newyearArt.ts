// 신년 이벤트 효과의 도트 그림 조각. 사용자가 승인한 시안 v5(2026-12-31)를 겹(레이어)마다 1칸 = 1px PNG로 내보낸 것이다(assets/newyear).
// 직접 설계한 도트다(일월오봉도·민화 소나무·전통 구름 문양은 구성만 참고 — 기존 그림을 베끼지 않았다). 앱은 3배로 그린다(image-rendering: pixelated).
// 좌표·크기는 칸 단위(1칸 = DOT px), 각 조각이 들어 있는 상자(띠·그림·족자)의 왼쪽 위 기준이다.
// 움직임(구름 위아래·물결 줄 좌우·물마루 앞뒤·폭포 흐름·해달 떠오름·족자 펼침)은 EventMotion.module.css의 키프레임이 맡는다.
// 겹을 다시 합친 그림이 시안 생성기 출력과 칸 단위로 같은 것을 확인했다(움직임 조합 180가지·구름 흔들림 27가지).
import mountainsSrc from '../assets/newyear/mountains.png';
import fallLeftSrc from '../assets/newyear/fall-left.png';
import fallRightSrc from '../assets/newyear/fall-right.png';
import dropsSrc from '../assets/newyear/drops.png';
import crestASrc from '../assets/newyear/crest-a.png';
import crestAFlipSrc from '../assets/newyear/crest-a-flip.png';
import crestBSrc from '../assets/newyear/crest-b.png';
import crestBFlipSrc from '../assets/newyear/crest-b-flip.png';
import wave0Src from '../assets/newyear/wave-0.png';
import wave1Src from '../assets/newyear/wave-1.png';
import wave2Src from '../assets/newyear/wave-2.png';
import wave3Src from '../assets/newyear/wave-3.png';
import sunSrc from '../assets/newyear/sun.png';
import moonSrc from '../assets/newyear/moon.png';
import pineLeftSrc from '../assets/newyear/pine-left.png';
import pineRightSrc from '../assets/newyear/pine-right.png';
import cloudBigSrc from '../assets/newyear/cloud-big.png';
import cloudSmallSrc from '../assets/newyear/cloud-small.png';
import cloudSmallFlipSrc from '../assets/newyear/cloud-small-flip.png';
import scrollSrc from '../assets/newyear/scroll.png';
import rollerLeftSrc from '../assets/newyear/roller-left.png';
import rollerRightSrc from '../assets/newyear/roller-right.png';

export const DOT = 3;
export interface Piece { src: string; w: number; h: number; x: number; y: number }
const piece = (src: string, w: number, h: number, x = 0, y = 0): Piece => ({ src, w, h, x, y });

// ── 위쪽 띠: 130×41칸(390×123px), 상단바 바로 아래. 구름(뒤) + 소나무 둘(앞, 화면 옆에서 들어오는 가지, 움직이지 않음).
// 맨 위 1칸은 비워 둔다(솔잎 테두리가 상단바에 붙어 잘려 보이지 않게 — 사용자 지시 2026-12-31 "잘리지 않고 온전히")
export const BAND = { w: 130, h: 41 };
// 구름: 2초 주기로 3px 위아래(구름마다 박자를 phase만큼 어긋나게)
export const CLOUDS = [
  { ...piece(cloudBigSrc, 72, 20, 29, 3), phase: 0 },
  { ...piece(cloudSmallSrc, 48, 14, 20, 26), phase: 0.35 },
  { ...piece(cloudSmallFlipSrc, 48, 14, 62, 25), phase: 0.7 },
];
export const PINES = [piece(pineLeftSrc, 64, 40, 0, 1), piece(pineRightSrc, 64, 40, 66, 1)];

// ── 가운데 그림(일월오봉도): 122×84칸(366×252px, 족자 폭과 같다). 아래 목록 순서 = 그리는 순서(뒤 → 앞)
export const SCENE = { w: 122, h: 84 };
// 해(오른쪽 빨강)·달(왼쪽 베이지): 16칸 원(테두리 선 없음 — 사용자 지시 2026-12-31), 다 뜬 자리 = 중심 10줄. 산 뒤(중심 40줄)에서 함께 떠오른다
export const MOON = piece(moonSrc, 16, 16, 23 - 8, 10 - 8);
export const SUN = piece(sunSrc, 16, 16, 98 - 8, 10 - 8);
// 다 뜬 뒤 원 뒤쪽 빛: 중심(칸)·색. 지름 54px·흐림 9px은 CSS
export const GLOWS = [{ x: 23, y: 10, color: 'rgba(240, 200, 140, .55)' }, { x: 98, y: 10, color: 'rgba(255, 110, 80, .55)' }];
export const MOUNTAINS = piece(mountainsSrc, 122, 84);
// 폭포 둘: 흐름 3장을 가로로 붙인 띠(한 장 8칸). 0.15초마다 다음 장
export const FALL_FRAME = 8;
export const FALLS = [piece(fallLeftSrc, 24, 33, 15, 33), piece(fallRightSrc, 24, 33, 99, 33)];
// 물마루 위 물방울
export const DROPS = piece(dropsSrc, 119, 6, 0, 48);
// 물마루 10개(그리는 순서대로 — 뒤 것이 앞 것을 덮는다). dir = 말리는 쪽(1 오른쪽, -1 왼쪽): 그쪽으로 1칸 앞뒤로 움직인다
const CREST_SRC = { A: crestASrc, AFlip: crestAFlipSrc, B: crestBSrc, BFlip: crestBFlipSrc };
const CREST_SPOTS: [number, 1 | -1, keyof typeof CREST_SRC][] = [
  [-4, 1, 'A'], [10, -1, 'BFlip'], [25, 1, 'A'], [40, 1, 'B'], [53, -1, 'AFlip'],
  [114, -1, 'AFlip'], [100, 1, 'B'], [85, -1, 'AFlip'], [70, -1, 'BFlip'], [57, 1, 'A'],
];
export const CRESTS = CREST_SPOTS.map(([x, dir, kind]) => ({ ...piece(CREST_SRC[kind], 12, 11, x, 54), dir }));
// 물 바탕(남색): 65줄부터 그림 끝까지
export const WATER = { y: 65, color: '#222c3c' };
// 물결 줄 넷(아래 줄이 위 줄을 덮는다): 좌우로 4칸 더 그려 두어 2칸 밀려도 끝이 비지 않는다. 이웃 줄은 반대로 움직인다
export const WAVES = [piece(wave0Src, 130, 6, -4, 63), piece(wave1Src, 130, 6, -4, 69), piece(wave2Src, 130, 6, -4, 75), piece(wave3Src, 130, 3, -4, 81)];

// ── 족자: 122×54칸(366×162px), 그림 바로 아래 6px. 양 끝 족자봉(6칸)은 따로 그려 펼칠 때 바깥으로 밀려난다
export const SCROLL = piece(scrollSrc, 122, 54);
export const SCROLL_GAP = 6;
export const ROLLERS = [piece(rollerLeftSrc, 6, 54, 0, 0), piece(rollerRightSrc, 6, 54, 116, 0)];
