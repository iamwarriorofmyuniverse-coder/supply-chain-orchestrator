"use client";

import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";

export type EyeThemeId = "daylight" | "sepia" | "sage" | "night";
export type WarmFilterLevel = 0 | 1 | 2;
export type TextScaleId = "compact" | "default" | "large";

export interface EyeThemePreferences {
  theme: EyeThemeId;
  warmFilter: WarmFilterLevel;
  textScale: TextScaleId;
}

export interface ThemeOptionMeta {
  id: EyeThemeId;
  label: string;
  subtitle: string;
  swatchBg: string;
  swatchCard: string;
  swatchInk: string;
}

export const EYE_THEME_OPTIONS: readonly ThemeOptionMeta[] = [
  {
    id: "daylight",
    label: "Daylight",
    subtitle: "Balanced crisp slate",
    swatchBg: "#f8fafc",
    swatchCard: "#ffffff",
    swatchInk: "#0f172a",
  },
  {
    id: "sepia",
    label: "Warm Paper",
    subtitle: "Low blue-light reading",
    swatchBg: "#f4ede2",
    swatchCard: "#fbf7ef",
    swatchInk: "#2d2419",
  },
  {
    id: "sage",
    label: "Soft Sage",
    subtitle: "Calm anti-glare tint",
    swatchBg: "#eaf1ec",
    swatchCard: "#f6faf7",
    swatchInk: "#17271f",
  },
  {
    id: "night",
    label: "Dim Night",
    subtitle: "Low-glare dark slate",
    swatchBg: "#0f1419",
    swatchCard: "#161e27",
    swatchInk: "#e2e8f0",
  },
] as const;

export const STORAGE_KEY = "supply-chain-eye-theme-v1";

export const DEFAULT_THEME_PREFS: EyeThemePreferences = {
  theme: "daylight",
  warmFilter: 0,
  textScale: "default",
};

const DEFAULT_RAW = JSON.stringify(DEFAULT_THEME_PREFS);
const THEME_EVENT = "supply-chain-theme-change";

function isValidTheme(value: unknown): value is EyeThemeId {
  return value === "daylight" || value === "sepia" || value === "sage" || value === "night";
}

function isValidWarmth(value: unknown): value is WarmFilterLevel {
  return value === 0 || value === 1 || value === 2;
}

function isValidScale(value: unknown): value is TextScaleId {
  return value === "compact" || value === "default" || value === "large";
}

export function parseThemePreferences(raw: string | null): EyeThemePreferences {
  if (!raw) return DEFAULT_THEME_PREFS;
  try {
    const parsed = JSON.parse(raw) as Partial<EyeThemePreferences>;
    return {
      theme: isValidTheme(parsed.theme) ? parsed.theme : DEFAULT_THEME_PREFS.theme,
      warmFilter: isValidWarmth(parsed.warmFilter)
        ? parsed.warmFilter
        : DEFAULT_THEME_PREFS.warmFilter,
      textScale: isValidScale(parsed.textScale)
        ? parsed.textScale
        : DEFAULT_THEME_PREFS.textScale,
    };
  } catch {
    return DEFAULT_THEME_PREFS;
  }
}

export function applyThemeToDocument(prefs: EyeThemePreferences): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.dataset.theme = prefs.theme;
  root.dataset.warmth = String(prefs.warmFilter);
  root.dataset.textScale = prefs.textScale;
}

function readSnapshotString(): string {
  if (typeof window === "undefined") return DEFAULT_RAW;
  try {
    return window.localStorage.getItem(STORAGE_KEY) ?? DEFAULT_RAW;
  } catch {
    return DEFAULT_RAW;
  }
}

function getServerSnapshotString(): string {
  return DEFAULT_RAW;
}

function subscribeThemeStore(callback: () => void): () => void {
  if (typeof window === "undefined") return () => {};
  const onStorage = (ev: StorageEvent) => {
    if (ev.key === null || ev.key === STORAGE_KEY) callback();
  };
  window.addEventListener("storage", onStorage);
  window.addEventListener(THEME_EVENT, callback);
  return () => {
    window.removeEventListener("storage", onStorage);
    window.removeEventListener(THEME_EVENT, callback);
  };
}

export function useEyeTheme() {
  const raw = useSyncExternalStore(
    subscribeThemeStore,
    readSnapshotString,
    getServerSnapshotString,
  );
  const preferences = useMemo(() => parseThemePreferences(raw), [raw]);

  useEffect(() => {
    applyThemeToDocument(preferences);
  }, [preferences]);

  const updatePreferences = useCallback((patch: Partial<EyeThemePreferences>) => {
    const current = parseThemePreferences(readSnapshotString());
    const next: EyeThemePreferences = { ...current, ...patch };
    applyThemeToDocument(next);
    if (typeof window !== "undefined") {
      try {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      } catch {
        // Ignore storage quota / private-browsing failures safely
      }
      window.dispatchEvent(new Event(THEME_EVENT));
    }
  }, []);

  return { preferences, updatePreferences };
}
