<script setup lang="ts">
// Pawn plugin: "keypad" unlock window. Keys and digits typed on the keyboard.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
const KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "⌫", "0", "OK"];
const d = computed(() => props.entry.data as { length?: number; nonce?: number; result?: string });
const code = ref("");
const msg = ref("ENTER CODE");
const wrong = ref(false);
const locked = ref(false);
const maxLen = Math.max(4, Math.min(12, d.value.length || 8));
const slots = computed(() => Math.max(d.value.length || 4, code.value.length));
let lastNonce = d.value.nonce || 0;

function press(key: string) {
  if (locked.value) return;
  if (key === "⌫") code.value = code.value.slice(0, -1);
  else if (key === "OK") {
    if (!code.value) return;
    props.api.action("submit", { code: code.value });
    code.value = "";
    msg.value = "CHECKING…";
  } else if (code.value.length < maxLen) {
    code.value += key;
    msg.value = "ENTER CODE";
    wrong.value = false;
  }
}

watch(
  () => d.value.nonce,
  async (nonce) => {
    if ((nonce || 0) === lastNonce) return;
    lastNonce = nonce || 0;
    wrong.value = false;
    await new Promise((r) => requestAnimationFrame(r)); // restart the shake
    if (d.value.result === "wrong") {
      wrong.value = true;
      msg.value = "WRONG CODE";
      props.api.flash();
    } else if (d.value.result === "locked") {
      locked.value = true;
      msg.value = "LOCKED";
    }
  },
);

function onKey(ev: KeyboardEvent) {
  if (/^[0-9]$/.test(ev.key)) press(ev.key);
  else if (ev.key === "Backspace") press("⌫");
  else if (ev.key === "Enter") press("OK");
  else return;
  ev.preventDefault();
  ev.stopPropagation();
}
onMounted(() => document.addEventListener("keydown", onKey, true));
onBeforeUnmount(() => {
  document.removeEventListener("keydown", onKey, true);
  code.value = "";
});
</script>

<template>
  <div class="kp" :class="{ wrong, locked }">
    <div class="kp-display" aria-label="code">
      <i v-for="i in slots" :key="i" :class="{ on: i <= code.length }" />
    </div>
    <div class="kp-msg">{{ msg }}</div>
    <div class="kp-grid">
      <button
        v-for="k in KEYS"
        :key="k"
        type="button"
        class="hud-btn kp-key"
        :class="{ 'kp-ok': k === 'OK' }"
        @pointerdown.prevent="press(k)"
      >
        {{ k }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.kp {
  display: grid;
  gap: 0.6rem;
  justify-items: center;
  user-select: none;
}
.kp-display {
  display: flex;
  gap: 0.5rem;
  min-height: 1.2rem;
  align-items: center;
}
.kp-display i {
  width: 0.85rem;
  height: 0.85rem;
  border: 1px solid var(--cyan-dim);
  transform: rotate(45deg);
}
.kp-display i.on {
  background: var(--cyan);
  box-shadow: 0 0 8px rgba(61, 231, 255, 0.6);
}
.kp-msg {
  font-size: 0.64rem;
  letter-spacing: 0.22em;
  color: var(--muted);
}
.kp-grid {
  display: grid;
  grid-template-columns: repeat(3, 4.2rem);
  gap: 0.45rem;
}
.kp-key {
  height: 3.4rem;
  font-family: var(--font-display);
  font-size: 1.25rem;
  letter-spacing: 0;
  touch-action: manipulation;
}
.kp-ok {
  color: var(--speak);
  border-color: var(--speak);
}
.wrong {
  animation: kp-shake 0.38s ease;
}
.wrong .kp-msg,
.locked .kp-msg {
  color: var(--fault);
}
.locked .kp-key {
  opacity: 0.35;
  pointer-events: none;
}
@keyframes kp-shake {
  0%,
  100% {
    transform: translateX(0);
  }
  20% {
    transform: translateX(-8px);
  }
  40% {
    transform: translateX(8px);
  }
  60% {
    transform: translateX(-5px);
  }
  80% {
    transform: translateX(5px);
  }
}
</style>
