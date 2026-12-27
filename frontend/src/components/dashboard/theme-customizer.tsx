"use client";

import { useEffect, useRef, useState } from "react";
import { Check, Eye, RotateCcw, SunMedium, Type } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  DEFAULT_THEME_PREFS,
  EYE_THEME_OPTIONS,
  type TextScaleId,
  type WarmFilterLevel,
  useEyeTheme,
} from "@/lib/theme";
import { cn } from "@/lib/utils";

const WARMTH_LEVELS: readonly { id: WarmFilterLevel; label: string }[] = [
  { id: 0, label: "Off" },
  { id: 1, label: "Warm 10%" },
  { id: 2, label: "Amber 20%" },
];

const TEXT_SCALES: readonly { id: TextScaleId; label: string }[] = [
  { id: "compact", label: "Compact" },
  { id: "default", label: "Default" },
  { id: "large", label: "Large" },
];

export function ThemeCustomizer() {
  const { preferences, updatePreferences } = useEyeTheme();
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (ev: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(ev.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const activeMeta =
    EYE_THEME_OPTIONS.find((item) => item.id === preferences.theme) ?? EYE_THEME_OPTIONS[0];
  const isModified =
    preferences.theme !== DEFAULT_THEME_PREFS.theme ||
    preferences.warmFilter !== DEFAULT_THEME_PREFS.warmFilter ||
    preferences.textScale !== DEFAULT_THEME_PREFS.textScale;

  return (
    <div ref={containerRef} className="relative">
      <Button
        type="button"
        size="sm"
        variant="outline"
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-label="Customize eye-comfort theme"
        data-testid="theme-customizer-trigger"
        onClick={() => setOpen((prev) => !prev)}
      >
        <Eye className="h-3.5 w-3.5" />
        <span>{activeMeta?.label ?? "Theme"}</span>
        {preferences.warmFilter > 0 ? (
          <span
            aria-hidden="true"
            className="h-2 w-2 rounded-full bg-[var(--tone-warning-solid)]"
          />
        ) : null}
      </Button>

      {open ? (
        <div
          role="dialog"
          aria-label="Eye comfort theme settings"
          data-testid="theme-customizer-popover"
          className="fixed inset-x-4 top-16 z-50 rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 text-[var(--card-foreground)] shadow-lg sm:absolute sm:inset-x-auto sm:top-full sm:right-0 sm:mt-2 sm:w-80"
        >
          <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-2.5">
            <div className="flex items-center gap-2">
              <Eye className="h-4 w-4 text-[var(--tone-info-text)]" />
              <span className="text-sm font-semibold text-[var(--foreground)]">
                Eye Comfort &amp; Theme
              </span>
            </div>
            {isModified ? (
              <button
                type="button"
                onClick={() => updatePreferences(DEFAULT_THEME_PREFS)}
                className="inline-flex cursor-pointer items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-subtle)] hover:text-[var(--foreground)]"
              >
                <RotateCcw className="h-3 w-3" />
                Reset
              </button>
            ) : null}
          </div>

          <div className="mt-3 space-y-4">
            <div>
              <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">
                Color Palette
              </p>
              <div className="grid grid-cols-2 gap-2">
                {EYE_THEME_OPTIONS.map((option) => {
                  const selected = preferences.theme === option.id;
                  return (
                    <button
                      key={option.id}
                      type="button"
                      data-testid={`theme-option-${option.id}`}
                      aria-pressed={selected}
                      onClick={() => updatePreferences({ theme: option.id })}
                      className={cn(
                        "flex cursor-pointer flex-col items-start gap-1 rounded-lg border p-2.5 text-left transition-all",
                        selected
                          ? "border-[var(--primary)] bg-[var(--surface-subtle)] ring-1 ring-[var(--primary)]"
                          : "border-[var(--border)] bg-[var(--card)] hover:bg-[var(--surface-hover)]",
                      )}
                    >
                      <div className="flex w-full items-center justify-between gap-1">
                        <span className="flex items-center gap-1">
                          <span
                            className="inline-block h-3.5 w-3.5 rounded-full border border-black/15"
                            style={{ backgroundColor: option.swatchBg }}
                          />
                          <span
                            className="inline-block h-3.5 w-3.5 rounded-full border border-black/15"
                            style={{ backgroundColor: option.swatchCard }}
                          />
                          <span
                            className="inline-block h-3.5 w-3.5 rounded-full border border-black/15"
                            style={{ backgroundColor: option.swatchInk }}
                          />
                        </span>
                        {selected ? (
                          <Check className="h-3.5 w-3.5 text-[var(--primary)]" />
                        ) : null}
                      </div>
                      <span className="text-xs font-semibold text-[var(--foreground)]">
                        {option.label}
                      </span>
                      <span className="text-[11px] leading-tight text-[var(--muted-foreground)]">
                        {option.subtitle}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>

            <div>
              <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">
                <SunMedium className="h-3.5 w-3.5" />
                <span>Blue-Light Filter</span>
              </div>
              <div className="grid grid-cols-3 gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface-subtle)] p-1">
                {WARMTH_LEVELS.map((level) => {
                  const selected = preferences.warmFilter === level.id;
                  return (
                    <button
                      key={level.id}
                      type="button"
                      data-testid={`warmth-option-${level.id}`}
                      aria-pressed={selected}
                      onClick={() => updatePreferences({ warmFilter: level.id })}
                      className={cn(
                        "cursor-pointer rounded-md px-2 py-1.5 text-xs font-medium transition-colors",
                        selected
                          ? "bg-[var(--card)] text-[var(--foreground)] shadow-2xs"
                          : "text-[var(--muted-foreground)] hover:text-[var(--foreground)]",
                      )}
                    >
                      {level.label}
                    </button>
                  );
                })}
              </div>
            </div>

            <div>
              <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">
                <Type className="h-3.5 w-3.5" />
                <span>Reading Scale</span>
              </div>
              <div className="grid grid-cols-3 gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface-subtle)] p-1">
                {TEXT_SCALES.map((scale) => {
                  const selected = preferences.textScale === scale.id;
                  return (
                    <button
                      key={scale.id}
                      type="button"
                      data-testid={`scale-option-${scale.id}`}
                      aria-pressed={selected}
                      onClick={() => updatePreferences({ textScale: scale.id })}
                      className={cn(
                        "cursor-pointer rounded-md px-2 py-1.5 text-xs font-medium transition-colors",
                        selected
                          ? "bg-[var(--card)] text-[var(--foreground)] shadow-2xs"
                          : "text-[var(--muted-foreground)] hover:text-[var(--foreground)]",
                      )}
                    >
                      {scale.label}
                    </button>
                  );
                })}
              </div>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
