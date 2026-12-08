// 브라우저 dev는 브리지가 없어 목업이 대신 응답한다. 동적 import라 빌드 산출물에는 목데이터가 들어가지 않는다.
async function resolveBridge() {
  // dev 실행(Electron CATTALK_DEV)에서도 주소에 ?mock=1이면 목업 대화를 쓴다 — 실제 창(캡처·파일 저장)을 Steam 없이 시험할 때(빌드 산출물에는 없다)
  if (import.meta.env.DEV && new URLSearchParams(location.search).has('mock')) return (await import('./mock/mockBridge')).mockBridge;
  if (window.bridge) return window.bridge;
  if (import.meta.env.DEV) return (await import('./mock/mockBridge')).mockBridge;
  throw new Error('bridge_down');
}

// payload는 {action, ...args} JSON 문자열, 응답도 JSON 문자열(docs/ipc-contract.md).
export async function rpc<T = Record<string, unknown>>(action: string, args: Record<string, unknown> = {}): Promise<T> {
  const bridge = await resolveBridge();
  const raw = await bridge.request(JSON.stringify({ action, ...args }));
  const result = JSON.parse(raw);
  if (result.error) throw new Error(result.error);
  return result as T;
}
