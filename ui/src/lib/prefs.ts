// Per-viewer conveniences in localStorage (best effort: private windows may refuse).
import { ref, watch, type Ref } from "vue";

export function storedRef<T>(key: string, fallback: T): Ref<T> {
  let initial = fallback;
  try {
    const raw = localStorage.getItem(key);
    if (raw != null) initial = JSON.parse(raw) as T;
  } catch {
    /* ignore */
  }
  const r = ref(initial) as Ref<T>;
  watch(r, (v) => {
    try {
      localStorage.setItem(key, JSON.stringify(v));
    } catch {
      /* ignore */
    }
  });
  return r;
}
