// One shared 1 Hz tick for every countdown, aligned to whole seconds of the server
// clock (so digits change on time), stopped when nobody listens or the page is hidden.
import { watch } from "vue";
import { pageHidden } from "./visibility";

type Fn = () => void;
const subs = new Set<Fn>();
let timer: ReturnType<typeof setTimeout> | null = null;
let clock: () => number = () => Date.now();

function schedule() {
  if (timer || !subs.size || pageHidden.value) return;
  const wait = 1000 - (clock() % 1000) + 5;
  timer = setTimeout(() => {
    timer = null;
    for (const fn of subs) fn();
    schedule();
  }, wait);
}

function halt() {
  if (timer) clearTimeout(timer);
  timer = null;
}

watch(pageHidden, (hidden) => {
  if (hidden) halt();
  else {
    for (const fn of subs) fn();
    schedule();
  }
});

export function setTickerClock(fn: () => number): void {
  clock = fn;
}

export function onSecond(fn: Fn): () => void {
  subs.add(fn);
  schedule();
  return () => {
    subs.delete(fn);
    if (!subs.size) halt();
  };
}
