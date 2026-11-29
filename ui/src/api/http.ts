// JSON calls to `pawn-assistant serve` (same origin).
export class HttpError extends Error {
  constructor(
    readonly status: number,
    readonly detail: unknown,
  ) {
    super(typeof detail === "string" ? detail : `HTTP ${status}`);
  }
}

export async function api<T = unknown>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = (data as { detail?: unknown } | null)?.detail ?? data;
    throw new HttpError(res.status, detail);
  }
  return data as T;
}

export function errorText(e: unknown): string {
  if (e instanceof HttpError) {
    const d = e.detail as { errors?: Record<string, string> } | string | null;
    if (typeof d === "string") return d;
    if (d && typeof d === "object" && d.errors) return Object.entries(d.errors).map(([k, v]) => `${k}: ${v}`).join("; ");
    return e.message;
  }
  return e instanceof Error ? e.message : String(e);
}
