import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useLog, LOG_MAX } from "./log";
import { useTelemetry, SPARK_N } from "./telemetry";
import { useWindows } from "./windows";
import { useWidgets } from "./widgets";
import { AMBIENT, useHudUi } from "./ui";
import { socket } from "@/api/socket";
import { frameBatch } from "@/lib/frame";

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
});

const meter = (state = "IDLE", wake_score = 0) => ({
  type: "meter" as const,
  rms_db: -50,
  peak_db: -40,
  wake_score,
  vad_prob: 0,
  silence_ms: 0,
  state,
  since_ms: 0,
  queue_depth: 0,
});

describe("log", () => {
  it("streams phrased replies into one line and caps the log", () => {
    const log = useLog();
    log.push("utt", "che ore sono");
    log.reply("Sono", 0);
    log.reply("Sono le 14.", 1);
    expect(log.entries[0].subs.map((s) => s.text)).toEqual(["PAWN: Sono le 14."]);
    for (let i = 0; i < LOG_MAX + 5; i++) log.push("note", `n${i}`);
    expect(log.entries).toHaveLength(LOG_MAX);
  });

  it("replaces the partial line with the transcript", () => {
    const log = useLog();
    log.showPartial("metti");
    log.showPartial("metti un timer");
    expect(log.entries).toHaveLength(1);
    log.dropPartial();
    expect(log.entries).toHaveLength(0);
  });
});

describe("telemetry", () => {
  it("keeps the last SPARK_N wake scores and follows the meter state", () => {
    const tel = useTelemetry();
    for (let i = 0; i < SPARK_N + 10; i++) tel.applyMeter(meter("IDLE", i / 100));
    expect(tel.spark).toHaveLength(SPARK_N);
    tel.applyMeter(meter("LISTEN"));
    expect(tel.state).toBe("LISTEN");
    expect(tel.awake).toBe(true);
  });
});

describe("frameBatch", () => {
  it("applies only the latest value once per frame", () => {
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => frames.push(cb));
    const seen: number[] = [];
    const push = frameBatch((v: number) => seen.push(v));
    push(1);
    push(2);
    push(3);
    expect(frames).toHaveLength(1);
    frames[0](0);
    expect(seen).toEqual([3]);
    vi.unstubAllGlobals();
  });
});

describe("windows", () => {
  it("places anchored windows without overlapping and keeps them on stage", () => {
    const wm = useWindows();
    wm.layer.w = 1000;
    wm.layer.h = 600;
    wm.open({ id: "a", anchor: "tr", w: 300, content: { type: "panel", panel: "x" } });
    wm.settle("a", { w: 300, h: 200 });
    wm.open({ id: "b", anchor: "tr", w: 300, content: { type: "panel", panel: "x" } });
    wm.settle("b", { w: 300, h: 200 });
    const [a, b] = wm.wins;
    expect(a.x + 300).toBeLessThanOrEqual(1000);
    expect(b.y).toBeGreaterThanOrEqual(a.y + 200);
    wm.measured("b", { w: 300, h: 500 }); // content grew: pulled back inside
    expect(b.y + 500).toBeLessThanOrEqual(600);
  });

  it("closes with a reason, then drops the window after its animation", () => {
    const wm = useWindows();
    const reasons: string[] = [];
    wm.open({ id: "w", content: { type: "panel", panel: "x" } });
    wm.onClose("w", (r) => reasons.push(r));
    wm.close("w", "user");
    expect(reasons).toEqual(["user"]);
    expect(wm.get("w")?.closing).toBe(true);
    wm.remove("w");
    expect(wm.get("w")).toBeNull();
  });
});

describe("widgets", () => {
  it("opens, updates with the changed keys, and reports a user close", () => {
    const sent: unknown[] = [];
    vi.spyOn(socket, "send").mockImplementation((m) => (sent.push(m), true));
    const widgets = useWidgets();
    const wm = useWindows();
    widgets.handle({ type: "ui", op: "open", id: "timer:1", kind: "countdown", command: "timer", title: "TIMER", anchor: "tr", data: { state: "running" } });
    expect(wm.get("timer:1")?.title).toBe("TIMER");
    widgets.handle({ type: "ui", op: "update", id: "timer:1", kind: null, command: null, title: null, anchor: null, data: { state: "expired" } });
    const entry = widgets.entries.get("timer:1")!;
    expect(entry.data.state).toBe("expired");
    expect(entry.changed).toEqual({ state: "expired" });
    wm.close("timer:1", "user");
    expect(sent).toEqual([{ type: "ui_action", id: "timer:1", action: "close", data: {} }]);
    expect(widgets.entries.has("timer:1")).toBe(false);
  });

  it("replay closes windows the server no longer has", () => {
    const widgets = useWidgets();
    const wm = useWindows();
    const base = { type: "ui" as const, op: "open" as const, kind: "kv", command: "x", title: "X", anchor: "tr", data: {} };
    widgets.handle({ ...base, id: "a" });
    widgets.handle({ ...base, id: "b" });
    widgets.replay([{ ...base, id: "b" }]);
    expect(wm.get("a")?.closing).toBe(true);
    expect(wm.get("b")?.closing).toBe(false);
  });
});

describe("recorder waveform peaks", () => {
  it("keeps a bounded trace, cleared when a new take starts", async () => {
    const { useRecorder, PEAK_HISTORY } = await import("./recorder");
    const rec = useRecorder();
    rec.setStatus({ reachable: true, recording: true });
    rec.pushLevel(-30, [0.1, 0.2]);
    expect(rec.levelDb).toBe(-30);
    expect(rec.peaks).toEqual([0.1, 0.2]);
    rec.pushLevel(-20, new Array(PEAK_HISTORY).fill(0.5));
    expect(rec.peaks.length).toBe(PEAK_HISTORY);
    expect(rec.peakTotal).toBe(PEAK_HISTORY + 2);
    rec.setStatus({ reachable: true, recording: false });
    expect(rec.peaks.length).toBe(PEAK_HISTORY); // frozen after stop
    rec.setStatus({ reachable: true, recording: true });
    expect(rec.peaks.length).toBe(0);
  });
});

describe("ambient window", () => {
  it("opens one panel window, focuses it again, and toggles it closed", () => {
    const ui = useHudUi();
    const wm = useWindows();
    ui.openAmbient();
    ui.openAmbient();
    const wins = wm.wins.filter((w) => w.id === AMBIENT);
    expect(wins).toHaveLength(1);
    expect(wins[0].content).toEqual({ type: "panel", panel: "ambient" });
    ui.toggleAmbient();
    expect(wm.get(AMBIENT)?.closing ?? true).toBe(true);
  });
});

describe("ambient in the transcript", () => {
  const cand = (id: string, state: string, started: string) => ({
    id,
    state,
    label: `amb-${id}`,
    title: "",
    reason: "",
    started_at: started,
    closed: false,
    speech_s: 30,
    duration_s: 40,
  });

  it("keeps one line per conversation, updated in place by its events", async () => {
    const { onRecorderEvent } = await import("@/lib/recorderFeed");
    const log = useLog();
    const t = new Date().toISOString();
    onRecorderEvent({ name: "ambient_opened", ...cand("a", "listening", t) });
    log.push("utt", "ciao");
    onRecorderEvent({ name: "ambient_undecided", ...cand("a", "undecided", t), reason: "unsure" });
    const lines = log.entries.filter((e) => e.ambient?.id === "a");
    expect(lines).toHaveLength(1);
    expect(lines[0].ambient?.state).toBe("undecided");
    expect(lines[0].text).toContain("keep it?");
    expect(log.entries[0].text).toBe("ciao"); // stays at its place in the timeline
  });

  it("never evicts a conversation that waits for a decision", () => {
    const log = useLog();
    log.ambient(cand("b", "undecided", new Date().toISOString()), "keep it?");
    for (let i = 0; i < LOG_MAX + 5; i++) log.push("note", `n${i}`);
    expect(log.entries).toHaveLength(LOG_MAX);
    expect(log.entries.some((e) => e.ambient?.id === "b")).toBe(true);
  });

  it("seeds the backlog from the status, oldest first, in time order", async () => {
    const { syncAmbient } = await import("@/lib/recorderFeed");
    const log = useLog();
    log.push("utt", "now");
    syncAmbient({
      reachable: true,
      recording: false,
      ambient: {
        enabled: true,
        checker: true,
        current: cand("cur", "listening", new Date(Date.now() - 60_000).toISOString()),
        kept: [cand("old", "rejected", new Date(Date.now() - 3_600_000).toISOString())],
      },
    });
    expect(log.entries.map((e) => e.ambient?.id ?? e.text)).toEqual(["now", "cur", "old"]);
  });
});

describe("language", () => {
  const msg = (over: Record<string, unknown> = {}) => ({
    type: "language" as const,
    mode: "auto",
    current: "it",
    allowed: ["it", "en", "fr"],
    detected: "fr",
    prob: 0.52,
    kept: true,
    ...over,
  });

  it("tracks auto / lock and flags a kept low-confidence detection", async () => {
    const { useLanguage } = await import("./language");
    const lang = useLanguage();
    lang.apply(msg());
    expect(lang.steerable).toBe(true);
    expect(lang.locked).toBe(false);
    expect(lang.kept).toBe(true);
    lang.apply(msg({ mode: "en", current: "en", detected: "en", prob: 1, kept: false }));
    expect(lang.locked).toBe(true);
    expect(lang.kept).toBe(false);
    lang.apply(msg({ allowed: ["it"] }));
    expect(lang.steerable).toBe(false);
  });

  it("sends set_language only on a change", async () => {
    const { useLanguage } = await import("./language");
    const sent: Record<string, unknown>[] = [];
    vi.spyOn(socket, "send").mockImplementation((m) => (sent.push(m), true));
    const lang = useLanguage();
    lang.apply(msg());
    lang.set("auto");
    lang.set("en");
    expect(sent).toEqual([{ type: "set_language", mode: "en" }]);
  });

  it("tags transcript lines with the turn language", async () => {
    const { langTag } = await import("@/lib/hud");
    expect(langTag({ text: "ciao", language: "it", detected: "it", language_prob: 0.9 })).toBe("IT · ");
    expect(langTag({ text: "ok", language: "it", detected: "en", language_prob: 0.41 })).toBe("IT (heard EN 41%) · ");
    expect(langTag({ text: "", language: "it" })).toBe("");
    expect(langTag({ text: "x" })).toBe("");
  });
});

describe("recorder signal", () => {
  const take = (extra: object = {}) => ({ reachable: true, recording: true, elapsed_sec: 0, ...extra });

  it("warns after 20 s of silence, and not while the source is lost", async () => {
    const { useRecorder } = await import("./recorder");
    const rec = useRecorder();
    rec.setStatus({ reachable: true, recording: false });
    rec.setStatus(take());
    const t0 = Date.now();
    rec.pushLevel(-90, [0, 0]);
    expect(rec.silentAt(t0 + 10_000)).toBe(0);
    expect(rec.silentAt(t0 + 25_000)).toBeGreaterThan(20);
    rec.pushLevel(-30, [0.2]);
    expect(rec.silentAt(Date.now() + 10_000)).toBe(0);
    rec.setStatus(take({ source: { ok: false, lost_sec: 4, silent_sec: 0, gaps_sec: 0 } }));
    expect(rec.lost).toBe(true);
    expect(rec.silentAt(Date.now() + 60_000)).toBe(0);
    expect(rec.lostAt(Date.now() + 2_000)).toBeGreaterThan(5.5);
  });

  it("assumes a signal when an older recorder does not report it", async () => {
    const { useRecorder } = await import("./recorder");
    const rec = useRecorder();
    rec.setStatus(take());
    expect(rec.lost).toBe(false);
    expect(rec.state).toBe("recording");
  });
});

describe("listen", () => {
  const spy = () => {
    const sent: Record<string, unknown>[] = [];
    vi.spyOn(socket, "send").mockImplementation((m) => (sent.push(m), true));
    return sent;
  };

  it("mirrors the status and toggles back to auto when that is what auto would pick", async () => {
    const { useListen } = await import("./listen");
    const tel = useTelemetry();
    const listen = useListen();
    const sent = spy();
    tel.applyStatus({ wake_paused: true, wake_pause_reason: "recording", wake_override: null, recording_active: true });
    expect(listen.paused).toBe(true);
    expect(listen.reason).toBe("recording");
    listen.toggle(); // listen during the take: an override
    tel.applyStatus({ wake_paused: false, wake_pause_reason: null, wake_override: false, recording_active: true });
    listen.toggle(); // mute again = what the recording wants: back to auto
    tel.applyStatus({ wake_paused: false, wake_pause_reason: null, wake_override: null, recording_active: false });
    listen.toggle(); // no take: a plain mute
    expect(sent).toEqual([
      { type: "set_listen", paused: false },
      { type: "set_listen", paused: null },
      { type: "set_listen", paused: true },
    ]);
  });

  it("sends stop_speaking only while PAWN is busy", async () => {
    const { useListen } = await import("./listen");
    const tel = useTelemetry();
    const listen = useListen();
    const sent = spy();
    expect(listen.stopSpeaking()).toBe(false);
    tel.setState("SPEAK");
    expect(listen.stopSpeaking()).toBe(true);
    expect(sent).toEqual([{ type: "stop_speaking" }]);
  });
});

describe("prompt", () => {
  it("sends trimmed prompts and quick drops, filters presets by recording", async () => {
    const { usePrompt, DROP_PREFIX } = await import("./prompt");
    const sent: Record<string, unknown>[] = [];
    vi.spyOn(socket, "send").mockImplementation((m) => (sent.push(m), true));
    const p = usePrompt();
    expect(p.send("   ")).toBe(false);
    p.send("  che ore sono ");
    p.drop("comprare il latte");
    expect(sent).toEqual([
      { type: "prompt", text: "che ore sono" },
      { type: "prompt", text: `${DROP_PREFIX}comprare il latte` },
    ]);
    p.setPresets([
      { label: "Time", text: "che ore sono", when: "always" },
      { label: "Mark", text: "nota: punto importante", when: "recording" },
      { label: "Radio", text: "accendi la radio", when: "idle" },
    ]);
    expect(p.visible(true).map((x) => x.label)).toEqual(["Time", "Mark"]);
    expect(p.visible(false).map((x) => x.label)).toEqual(["Time", "Radio"]);
  });
});

describe("audio route", () => {
  const route = (id: string, label: string, kind: string) => ({ id, label, kind, sink: `${id}.out`, source: `${id}.in`, sink_label: "", source_label: "" });
  const msg = (over: Record<string, unknown> = {}) => ({
    type: "audio_route" as const,
    current: "auto",
    pending: null,
    error: null,
    routes: [route("usb-Jabra", "Jabra Speak2 55 MS", "speakerphone"), route("usb-Logi", "Logitech USB Headset", "headset")],
    ...over,
  });

  it("tracks current / pending and labels the chip", async () => {
    const { useAudioRoute, shortLabel } = await import("./audioRoute");
    const audio = useAudioRoute();
    audio.apply(msg());
    expect(audio.current).toBeNull();
    expect(shortLabel(audio.current)).toBe("AUTO");
    audio.apply(msg({ current: "usb-Jabra", pending: "usb-Logi" }));
    expect(shortLabel(audio.current)).toBe("JABRA");
    expect(audio.pending?.kind).toBe("headset");
  });

  it("cycles the detected combos and rescans with id null", async () => {
    const { useAudioRoute } = await import("./audioRoute");
    const sent: Record<string, unknown>[] = [];
    vi.spyOn(socket, "send").mockImplementation((m) => (sent.push(m), true));
    const audio = useAudioRoute();
    audio.apply(msg());
    audio.cycle(); // auto → first combo
    audio.apply(msg({ current: "usb-Jabra" }));
    audio.cycle(); // → headset
    audio.apply(msg({ current: "usb-Logi" }));
    audio.cycle(); // wraps
    audio.set("usb-Jabra"); // already pending/current? no: current is Logi
    audio.apply(msg({ current: "usb-Jabra" }));
    audio.set("usb-Jabra"); // no-op
    audio.rescan();
    expect(sent).toEqual([
      { type: "set_audio_route", id: "usb-Jabra" },
      { type: "set_audio_route", id: "usb-Logi" },
      { type: "set_audio_route", id: "usb-Jabra" },
      { type: "set_audio_route", id: "usb-Jabra" },
      { type: "set_audio_route", id: null },
    ]);
  });
});
