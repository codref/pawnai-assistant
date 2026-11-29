<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useWindows, type Win } from "@/stores/windows";
import WidgetBody from "../widgets/WidgetBody.vue";
import { panels } from "../panels";

const props = defineProps<{ win: Win }>();
const wm = useWindows();
const root = ref<HTMLElement | null>(null);
const opening = ref(true);
const flashing = ref(false);
const narrow = typeof matchMedia === "function" ? matchMedia("(max-width: 900px)") : null;

const focused = computed(() => wm.topmost()?.id === props.win.id);
const style = computed(() => ({
  left: `${props.win.x}px`,
  top: `${props.win.y}px`,
  width: `${props.win.w}px`,
  height: props.win.h ? `${props.win.h}px` : undefined,
  zIndex: String(props.win.z),
  visibility: props.win.placed ? undefined : ("hidden" as const),
}));
const panel = computed(() => (props.win.content.type === "panel" ? panels[props.win.content.panel] : null));

let ro: ResizeObserver | null = null;
onMounted(async () => {
  await nextTick();
  await nextTick();
  const el = root.value;
  if (!el) return;
  wm.settle(props.win.id, { w: el.offsetWidth, h: el.offsetHeight });
  // Async content (lazy widgets/panels) lands after the first settle: re-place the
  // window while it is still fresh, afterwards only keep it inside the stage.
  const freshUntil = performance.now() + 800;
  ro = new ResizeObserver(() =>
    wm.measured(props.win.id, { w: el.offsetWidth, h: el.offsetHeight }, performance.now() < freshUntil),
  );
  ro.observe(el);
});
onBeforeUnmount(() => ro?.disconnect());

watch(
  () => props.win.flashSeq,
  async () => {
    flashing.value = false;
    await nextTick();
    void root.value?.offsetWidth; // restart the animation
    flashing.value = true;
  },
);

function onAnimationEnd(e: AnimationEvent) {
  if (e.target !== root.value) return;
  if (props.win.closing) wm.remove(props.win.id);
  opening.value = false;
  flashing.value = false;
}

watch(
  () => props.win.closing,
  (closing) => {
    // No animation (reduced motion / hidden page): drop right away.
    if (closing && root.value && getComputedStyle(root.value).animationName === "none") wm.remove(props.win.id);
  },
  { flush: "post" },
);

function drag(ev: PointerEvent, onMove: (dx: number, dy: number) => void) {
  if (narrow?.matches || ev.button !== 0) return;
  if ((ev.target as HTMLElement).closest("button, input, a, select, textarea")) return;
  ev.preventDefault();
  wm.focus(props.win.id);
  const handle = ev.currentTarget as HTMLElement;
  handle.setPointerCapture(ev.pointerId);
  const sx = ev.clientX;
  const sy = ev.clientY;
  const move = (e: PointerEvent) => onMove(e.clientX - sx, e.clientY - sy);
  const up = () => {
    handle.removeEventListener("pointermove", move);
    handle.removeEventListener("pointerup", up);
    handle.removeEventListener("pointercancel", up);
    wm.pin(props.win.id);
  };
  handle.addEventListener("pointermove", move);
  handle.addEventListener("pointerup", up);
  handle.addEventListener("pointercancel", up);
}

function onHeadDown(ev: PointerEvent) {
  const { x, y } = props.win;
  drag(ev, (dx, dy) => wm.moveTo(props.win.id, x + dx, y + dy));
}

function onGripDown(ev: PointerEvent) {
  const el = root.value;
  if (!el) return;
  const w = el.offsetWidth;
  const h = el.offsetHeight;
  drag(ev, (dx, dy) => wm.resizeTo(props.win.id, w + dx, h + dy));
}
</script>

<template>
  <section
    v-show="!win.minimized"
    ref="root"
    class="wm-win"
    :class="{ focused, opening, closing: win.closing, flash: flashing }"
    :style="style"
    role="dialog"
    :aria-modal="win.modal ? 'true' : undefined"
    :aria-label="win.title"
    :data-kind="win.kind"
    tabindex="-1"
    @pointerdown.capture="wm.focus(win.id)"
    @animationend="onAnimationEnd"
  >
    <div class="wm-frame">
      <div class="wm-inner">
        <header class="wm-head" @pointerdown="onHeadDown">
          <span class="wm-idx">[{{ win.idx }}]</span>
          <h3 class="wm-title">{{ win.title }}</h3>
          <span class="wm-sub">{{ win.sub }}</span>
          <div class="wm-ctl">
            <button v-if="win.minimizable" type="button" class="wm-btn" aria-label="Minimize" @click="wm.minimize(win.id)">▁</button>
            <button v-if="win.closable" type="button" class="wm-btn wm-x" aria-label="Close" @click="wm.close(win.id, 'user')">✕</button>
          </div>
        </header>
        <div class="wm-body">
          <WidgetBody v-if="win.content.type === 'widget'" :id="win.content.widgetId" />
          <component :is="panel" v-else-if="panel" :win-id="win.id" />
        </div>
      </div>
    </div>
    <i class="wm-corner tl" />
    <i class="wm-corner br" />
    <div v-if="win.resizable" class="wm-grip" aria-hidden="true" @pointerdown="onGripDown" />
  </section>
</template>
