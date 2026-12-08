// electron/preload.js가 contextBridge로 노출하는 bridge (원본 QWebChannel bridge.request와 같은 역할).
interface Window {
  // Electron에서만 존재. 브라우저 dev에서는 undefined라 rpc가 목업으로 폴백한다.
  bridge?: {
    request(payload: string): Promise<string>;
  };
  // 창 제어. Electron에서만 존재하고 브라우저 dev(npm run dev)에서는 undefined.
  catTalk?: {
    initial: { side: 'left' | 'right'; heightPct: 100 | 70 | 50; hideTaskbar: boolean; floating?: boolean };
    version: string;   // app.getVersion() — package.json의 version
    update: {
      status(): Promise<import('./hooks/useAppUpdate').UpdateStatus>;
      check(manual?: boolean): Promise<{ ok: boolean; reason?: string }>;
      install(): Promise<{ ok: boolean; reason?: string }>;
      onStatus(cb: (status: import('./hooks/useAppUpdate').UpdateStatus) => void): () => void;
    };
    report: {
      available: boolean;
      preview(): Promise<{ parts: { name: string; bytes: number }[]; name: string; bytes: number }>;
      openPreview(): Promise<{ ok: boolean }>;
      submit(args: { kind: 'bug' | 'request'; title: string; body: string; conn: string }): Promise<{ ok: boolean; reason?: string }>;
    };
    // 받은 초대 '받음'(보안 수정 2026-12-03): 창이 실제로 보이는지(최소화·숨김·화면 잠금이면 false)
    windowShown: {
      get(): Promise<boolean>;
      onChange(cb: (shown: boolean) => void): () => void;
    };
    onExpand(cb: () => void): () => void;
    display: {
      info(): Promise<import('./hooks/useDisplays').DisplayInfo>;
      select(n: number): void;
      identify(): void;
      onChange(cb: (info: import('./hooks/useDisplays').DisplayInfo) => void): () => void;
    };
    playlist: {
      title(id: string): Promise<string | null>;
      open(ids: string[]): Promise<{ ok: boolean; mode?: 'single' | 'list' | 'fallback'; reason?: string }>;
    };
    // 채팅 내보내기(1.2.0 예정) — 문서\Cat Talk\chatting
    chatExport: {
      start(): Promise<{ ok: boolean; stamp?: string; next?: number }>;
      capture(args: { stamp: string; n: number; rect: { x: number; y: number; width: number; height: number } }): Promise<{ ok: boolean; n?: number }>;
      saveText(text: string): Promise<{ ok: boolean }>;
      copyText(text: string): Promise<{ ok: boolean }>;
      openFolder(): Promise<{ ok: boolean }>;   // 저장 토스트 [폴더 열기] — 문서\Cat Talk\chatting
      captured(info: { ok: boolean; pages: number; messages: number }): void;
    };
    // 플로팅 아바타(1.0.10). inward = 라벨·광선이 나가는 화면 안쪽
    floating: {
      setEnabled(on: boolean): void;
      setInteractive(interactive: boolean): void;
      dragStart(): void;
      dragEnd(): Promise<{ moved: boolean }>;
      focusMain(): void;
      layout(): Promise<{ inward: 'left' | 'right' }>;
      onLayout(cb: (layout: { inward: 'left' | 'right' }) => void): () => void;
    };
    setDockSide(side: 'left' | 'right'): void;
    setChatHeight(pct: 100 | 70 | 50): void;
    setSkipTaskbar(hide: boolean): void;
    setInteractive(interactive: boolean): void;
    setUnread(alert: { count: number; toast: boolean; taskbar: boolean }): void;
    chest: {
      status(wanted: boolean): Promise<import('./chat/autoChest').ChestStatus>;
      enable(feature: import('./chat/autoChest').Feature): Promise<import('./chat/autoChest').ChestResult>;
      disable(feature: import('./chat/autoChest').Feature): Promise<import('./chat/autoChest').ChestResult>;
      reapply(features: import('./chat/autoChest').Feature[]): Promise<import('./chat/autoChest').ChestResult>;
      restore(): Promise<import('./chat/autoChest').ChestResult>;
      cancel(): void;
      onProgress(cb: (progress: import('./chat/autoChest').ChestProgress) => void): () => void;
      onChanged(cb: () => void): () => void;
    };
    game: {
      status(): Promise<import('./chat/autoChest').GameStatus>;
      restart(): Promise<import('./chat/autoChest').ChestResult>;
    };
  };
}
