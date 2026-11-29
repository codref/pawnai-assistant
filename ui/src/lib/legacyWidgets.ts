// Compatibility with third-party command plugins that ship a widget.js:
//
//   PawnWidgets.register("kind", { mount(body, data, api) { … return { update(data, changed), unmount() } } })
//
// api: action(name, data), close(), setStatus(text), flash(), now() (server-clock ms), win.
// Built-in plugins use native Vue widgets instead (components/widgets).

export interface LegacyApi {
  win: { id: string };
  now(): number;
  action(name: string, data?: Record<string, unknown>): void;
  close(): void;
  setStatus(text: string): void;
  flash(): void;
}
export interface LegacyInstance {
  update?(data: Record<string, unknown>, changed: Record<string, unknown>): void;
  unmount?(): void;
}
export interface LegacyWidget {
  mount(body: HTMLElement, data: Record<string, unknown>, api: LegacyApi): LegacyInstance | null | void;
}

const kinds = new Map<string, LegacyWidget>();
const loaded = new Set<string>();
let ready: Promise<void> = Promise.resolve();

function el(tag: string, cls?: string | null, text?: string | null): HTMLElement {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}

export function installLegacyGlobal(): void {
  (window as unknown as { PawnWidgets: unknown }).PawnWidgets = {
    register(kind: string, def: LegacyWidget) {
      kinds.set(kind, def);
    },
    has(kind: string) {
      return kinds.has(kind);
    },
    el,
  };
}

export function legacyKind(kind: string): LegacyWidget | undefined {
  return kinds.get(kind);
}

function loadOne(url: string): Promise<void> {
  if (loaded.has(url)) return Promise.resolve();
  loaded.add(url);
  return new Promise((resolve) => {
    let node: HTMLLinkElement | HTMLScriptElement;
    if (url.endsWith(".css")) {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = url;
      node = link;
    } else {
      const script = document.createElement("script");
      script.src = url;
      script.async = false; // keep declaration order
      node = script;
    }
    node.onload = () => resolve();
    node.onerror = () => {
      console.warn("widget asset failed:", url);
      resolve();
    };
    document.head.appendChild(node);
  });
}

/** hello.assets: load plugin css/js; legacyReady() resolves once they are in. */
export function loadAssets(assets: { js?: string[]; css?: string[] } | undefined): Promise<void> {
  const urls = [...(assets?.css ?? []), ...(assets?.js ?? [])];
  ready = ready.then(() => Promise.all(urls.map(loadOne)).then(() => undefined));
  return ready;
}

export function legacyReady(): Promise<void> {
  return ready;
}
