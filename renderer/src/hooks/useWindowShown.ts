import { useEffect, useState } from 'react';

// 창이 실제로 화면에 보이는지(main이 알려 준다 — 최소화·숨김(트레이)·화면 잠금이면 false). 받은 초대 '받음' 판정에 쓴다(보안 수정
// 2026-12-03). 이 창은 backgroundThrottling을 꺼 두어 최소화돼도 document.visibilityState가 'visible'로 남으므로 usePageVisible만으로는
// 알 수 없다. 설치본은 main 값을 받기 전까지 false(보수적), 브라우저 dev(catTalk 없음)는 늘 true.
export function useWindowShown(): boolean {
  const api = window.catTalk?.windowShown;
  const [shown, setShown] = useState(!api);
  useEffect(() => {
    if (!api) return undefined;
    let alive = true;
    let changed = false;   // 첫 값을 받기 전에 바뀜 알림이 오면 그쪽이 더 새 값이다
    api.get().then((value) => { if (alive && !changed) setShown(value === true); }, () => {});
    const off = api.onChange((value) => { changed = true; setShown(value); });
    return () => { alive = false; off(); };
  }, [api]);
  return shown;
}
