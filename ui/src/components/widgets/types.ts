import type { WidgetEntry } from "@/stores/widgets";

export interface WidgetApi {
  id: string;
  now(): number;
  action(name: string, data?: Record<string, unknown>): void;
  close(): void;
  setStatus(text: string): void;
  flash(): void;
}

export interface WidgetProps {
  entry: WidgetEntry;
  api: WidgetApi;
}
