<script setup lang="ts">
// The presence orb: SVG + CSS replacing the Phaser scene. Rules (draft/03):
// only transform/opacity animate, IDLE is completely static, one-shot cues are
// keyed elements that replay their animation once, everything pauses when hidden.
import { computed } from "vue";
import { useTelemetry } from "@/stores/telemetry";

const tel = useTelemetry();

const clamp01 = (v: number) => Math.max(0, Math.min(1, v));
// Quantized so small meter jitter doesn't restyle the SVG.
const q = (v: number) => Math.round(v * 50) / 50;

const level = computed(() => (tel.awake && tel.meter ? q(clamp01((tel.meter.rms_db + 60) / 50)) : 0));
const stir = computed(() => (tel.awake && tel.meter ? q(clamp01(tel.meter.wake_score)) : 0));
const style = computed(() => ({ "--level": String(level.value), "--stir": String(stir.value) }));
const listening = computed(() => tel.state === "LISTEN" || tel.state === "HOLD");
</script>

<template>
  <div class="orb" :data-state="tel.state" :style="style" role="img" :aria-label="`PAWN ${tel.state}`">
    <svg viewBox="0 0 400 400" preserveAspectRatio="xMidYMid meet" aria-hidden="true">
      <defs>
        <radialGradient id="orb-glow">
          <stop offset="0" stop-color="currentColor" stop-opacity="0.28" />
          <stop offset="0.55" stop-color="currentColor" stop-opacity="0.07" />
          <stop offset="1" stop-color="currentColor" stop-opacity="0" />
        </radialGradient>
      </defs>
      <circle class="halo" cx="200" cy="200" r="190" fill="url(#orb-glow)" />
      <circle class="deco deco-ticks" cx="200" cy="200" r="168" />
      <circle class="deco deco-arc" cx="200" cy="200" r="150" />
      <g class="deco deco-cross">
        <path d="M200 8v18M200 374v18M8 200h18M374 200h18" />
      </g>
      <circle class="ring-outer" cx="200" cy="200" r="100" />
      <circle class="ring-main" cx="200" cy="200" r="82" />
      <circle v-if="listening" class="ring-listen" cx="200" cy="200" r="82" />
      <circle v-if="tel.state === 'SPEAK'" class="ring-speak" cx="200" cy="200" r="88" />
      <slot name="rings" />
      <circle class="core" cx="200" cy="200" r="36" />
      <circle v-if="tel.beepSeq" :key="`beep${tel.beepSeq}`" class="cue-beep" cx="200" cy="200" r="82" />
      <g class="glyph">
        <text x="200" y="200" text-anchor="middle" dominant-baseline="central">♟</text>
      </g>
      <g v-if="tel.bargeSeq" :key="`barge${tel.bargeSeq}`" class="cue-glitch" aria-hidden="true">
        <text class="g-r" x="200" y="200" text-anchor="middle" dominant-baseline="central">♟</text>
        <text class="g-c" x="200" y="200" text-anchor="middle" dominant-baseline="central">♟</text>
      </g>
    </svg>
  </div>
</template>

<style scoped>
.orb {
  --c: #1f8497;
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  container-type: size; /* the svg is sized from the stage, not from its own aspect */
  color: var(--c);
  pointer-events: none;
}

.orb[data-state="STIR"],
.orb[data-state="BUSY"] {
  --c: var(--amber);
}
.orb[data-state="AWAKE"],
.orb[data-state="LISTEN"] {
  --c: var(--cyan);
}
.orb[data-state="HOLD"] {
  --c: #7ad4e0;
}
.orb[data-state="THINK"] {
  --c: var(--think);
}
.orb[data-state="SPEAK"] {
  --c: var(--speak);
}
.orb[data-state="FAULT"] {
  --c: var(--fault);
}

/* Largest centred square that fits the stage (~92%), so resizing scales the orb around the middle. */
svg {
  width: min(92cqw, 92cqh);
  height: min(92cqw, 92cqh);
  overflow: visible;
}

.halo {
  fill-opacity: 1;
  stroke: none;
  opacity: calc(0.45 + 0.4 * var(--stir) + 0.3 * var(--level));
  transition: opacity 160ms linear;
}

.deco {
  fill: none;
  stroke: currentColor;
  transform-box: fill-box;
  transform-origin: center;
}
.deco-ticks {
  stroke-width: 6;
  stroke-dasharray: 1.2 10.5;
  opacity: 0.28;
}
.deco-arc {
  stroke-width: 1.5;
  stroke-dasharray: 90 60 20 60 140 573;
  opacity: 0.35;
}
.deco-cross path {
  stroke: currentColor;
  stroke-width: 1.5;
  opacity: 0.35;
}
/* Idle stays static; any other state slowly sweeps the arc ring. */
.orb:not([data-state="IDLE"]) .deco-arc {
  animation: spin 24s linear infinite;
}
.orb[data-state="THINK"] .deco-arc,
.orb[data-state="BUSY"] .deco-arc {
  animation-duration: 6s;
}
.orb[data-state="THINK"] .deco-ticks,
.orb[data-state="BUSY"] .deco-ticks {
  animation: spin 40s linear reverse infinite;
}

circle,
.glyph,
.cue-glitch {
  transform-box: fill-box;
  transform-origin: center;
}

circle {
  fill: none;
  stroke: currentColor;
}

.ring-outer {
  stroke-width: 1;
  opacity: 0.2;
  transform: scale(calc(1 + 0.12 * var(--level)));
  transition: transform 90ms linear;
}

.ring-main {
  stroke-width: 2;
  opacity: calc(0.35 + 0.45 * var(--stir));
  transform: scale(calc(1 + 0.08 * var(--stir) + 0.12 * var(--level)));
  transition: transform 90ms linear, opacity 90ms linear;
}

.ring-listen {
  stroke: var(--cyan);
  stroke-width: 3;
  opacity: 0.55;
  transform: scale(calc(1.05 + 0.35 * var(--level)));
  transition: transform 90ms linear;
}

.ring-speak {
  stroke: var(--speak);
  stroke-width: 3;
  animation: speak-wave 0.69s ease-in-out infinite alternate;
}

.core {
  fill: currentColor;
  stroke: none;
  opacity: calc(0.25 + 0.5 * var(--stir));
  transform: scale(calc(1 + 0.08 * var(--stir) + 0.12 * var(--level)));
  transition: transform 90ms linear, opacity 160ms linear;
}

.orb[data-state="FAULT"] .core {
  opacity: 0.85;
  animation: fault-jitter 0.5s steps(2, end) infinite;
}

.glyph {
  fill: currentColor;
  font-size: 72px;
  opacity: calc(0.55 + 0.45 * var(--stir));
  transition: opacity 160ms linear;
}

.orb[data-state="BUSY"] .glyph,
.orb[data-state="THINK"] .glyph {
  opacity: 0.87;
  animation: spin 5.65s linear infinite;
}

.cue-beep {
  stroke: #e8fdff;
  stroke-width: 4;
  opacity: 0;
  animation: beep 280ms ease-out;
}

.cue-glitch text {
  font-size: 72px;
  opacity: 0;
}
.cue-glitch .g-r {
  fill: var(--fault);
  animation: glitch-r 200ms steps(4, end);
}
.cue-glitch .g-c {
  fill: var(--cyan);
  animation: glitch-c 200ms steps(4, end);
}

@keyframes speak-wave {
  from {
    transform: scale(1.08);
    opacity: 0.35;
  }
  to {
    transform: scale(1.2);
    opacity: 0.75;
  }
}

@keyframes beep {
  0% {
    transform: scale(1);
    opacity: 0.95;
  }
  100% {
    transform: scale(1.6);
    opacity: 0;
  }
}

@keyframes spin {
  to {
    transform: rotate(1turn);
  }
}

@keyframes fault-jitter {
  50% {
    transform: translateX(3px) scale(1.04);
  }
}

@keyframes glitch-r {
  0%,
  100% {
    opacity: 0;
  }
  25%,
  75% {
    opacity: 0.8;
    transform: translateX(-6px);
  }
  50% {
    opacity: 0.8;
    transform: translateX(5px);
  }
}

@keyframes glitch-c {
  0%,
  100% {
    opacity: 0;
  }
  25%,
  75% {
    opacity: 0.8;
    transform: translateX(6px);
  }
  50% {
    opacity: 0.8;
    transform: translateX(-4px);
  }
}
</style>
