// Coalesce bursts (meter messages) into at most one apply per animation frame.
// Hidden pages get no frames, so only the latest value is kept until they show again.
export function frameBatch<T>(apply: (value: T) => void): (value: T) => void {
  let pending: { value: T } | null = null;
  let scheduled = false;
  const raf =
    typeof requestAnimationFrame === "function"
      ? requestAnimationFrame
      : (cb: FrameRequestCallback) => setTimeout(() => cb(performance.now()), 16) as unknown as number;
  return (value: T) => {
    pending = { value };
    if (scheduled) return;
    scheduled = true;
    raf(() => {
      scheduled = false;
      const p = pending;
      pending = null;
      if (p) apply(p.value);
    });
  };
}
