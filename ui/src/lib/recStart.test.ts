import { describe, expect, it } from "vitest";
import type { RecStartOptions } from "@/api/settings";
import { COMBINED_MONITOR, buildSources, rememberedSource, toStartBody } from "./recStart";

const opts = (over: Partial<RecStartOptions> = {}): RecStartOptions => ({
  recording: false,
  sessions: [],
  devices: [{ id: 3, name: "USB mic", is_default: true }],
  sinks: [{ name: "alsa_out", monitor: "alsa_out.monitor", description: "Speakers", state: "IDLE" }],
  combined: { available: true, active: false },
  defaults: {},
  ...over,
});

describe("toStartBody", () => {
  it("sends a null label for the auto-generated name", () => {
    expect(toStartBody("", "default")).toEqual({ label: null });
    expect(toStartBody("   ", "default")).toEqual({ label: null });
    expect(toStartBody(null, "default")).toEqual({ label: null });
  });
  it("keeps the name and maps the source", () => {
    expect(toStartBody(" standup ", `sink:${COMBINED_MONITOR}`)).toEqual({ label: "standup", sink: COMBINED_MONITOR });
    expect(toStartBody("x", "mic:3")).toEqual({ label: "x", device_id: 3 });
  });
});

describe("buildSources", () => {
  it("lists default, mics, sinks and a not-loaded combined_io", () => {
    const s = buildSources(opts());
    expect(s.map((o) => o.value)).toEqual(["default", "mic:3", "sink:alsa_out.monitor", `sink:${COMBINED_MONITOR}`]);
    expect(s.at(-1)?.caption).toContain("not loaded");
  });
  it("does not duplicate an active combined_io and names the configured default", () => {
    const s = buildSources(
      opts({
        sinks: [{ name: "combined_io", monitor: COMBINED_MONITOR, description: "Combined", state: "RUNNING" }],
        defaults: { sink: COMBINED_MONITOR },
      }),
    );
    expect(s.filter((o) => o.value === `sink:${COMBINED_MONITOR}`)).toHaveLength(1);
    expect(s[0].caption).toBe(`settings: ${COMBINED_MONITOR}`);
  });
  it("falls back to default when the remembered source is gone", () => {
    expect(rememberedSource(buildSources(opts()))).toBe("default");
  });
});
