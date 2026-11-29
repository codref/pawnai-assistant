// html[data-hidden] pauses every CSS animation (styles/tokens.css) while the tab is hidden.
import { ref } from "vue";

export const pageHidden = ref(typeof document !== "undefined" && document.hidden);

export function trackVisibility(): void {
  const apply = () => {
    pageHidden.value = document.hidden;
    document.documentElement.toggleAttribute("data-hidden", document.hidden);
  };
  document.addEventListener("visibilitychange", apply);
  apply();
}
