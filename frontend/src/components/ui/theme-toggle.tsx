"use client";

// The day / night switch. The new theme sweeps across the whole page with a soft edge:
// left → right into night, right → left back to day.
//
// How: the browser's View Transitions API takes a picture of the page, we switch the theme
// (flushSync makes React draw it at once), and the CSS in globals.css (html[data-theme-wipe])
// slides a soft mask over the new page. Browsers without the API, or people who asked for
// less motion, get an instant switch.

import { flushSync } from "react-dom";
import { Moon, Sun } from "lucide-react";
import { cn } from "@/lib/utils";
import { setTheme, useTheme } from "@/lib/theme";
import { useReducedMotion } from "@/lib/useReducedMotion";

export function ThemeToggle({ className }: { className?: string }) {
  const dark = useTheme() === "dark";
  const reduced = useReducedMotion();

  const toggle = () => {
    const next = dark ? "light" : "dark";
    if (reduced || !document.startViewTransition) {
      setTheme(next);
      return;
    }
    const root = document.documentElement;
    root.dataset.themeWipe = next === "dark" ? "ltr" : "rtl";
    const transition = document.startViewTransition(() => flushSync(() => setTheme(next)));
    transition.finished.finally(() => delete root.dataset.themeWipe);
  };

  return (
    <button
      type="button"
      role="switch"
      aria-checked={dark}
      aria-label="Dark mode"
      onClick={toggle}
      // Its own view-transition name keeps it out of the sweep, so the knob slides smoothly.
      style={{ viewTransitionName: "theme-toggle" }}
      className={cn(
        "relative inline-flex h-8 w-14 shrink-0 items-center rounded-full border border-border bg-secondary p-0.5 outline-none transition-colors duration-500 hover:border-primary/30 focus-visible:ring-4 focus-visible:ring-ring/20",
        className,
      )}
    >
      <Sun className="absolute left-2 size-3.5 text-muted-foreground/60" aria-hidden="true" />
      <Moon className="absolute right-2 size-3.5 text-muted-foreground/60" aria-hidden="true" />
      <span
        className={cn(
          "relative flex size-6.5 items-center justify-center rounded-full bg-background shadow-sm ring-1 ring-black/5 transition-transform duration-500 ease-[cubic-bezier(0.34,1.4,0.64,1)]",
          dark && "translate-x-6",
        )}
      >
        <Sun
          className={cn("absolute size-3.5 text-amber-500 transition-all duration-500", dark ? "rotate-90 scale-0 opacity-0" : "opacity-100")}
          aria-hidden="true"
        />
        <Moon
          className={cn("absolute size-3.5 text-indigo-300 transition-all duration-500", dark ? "opacity-100" : "-rotate-90 scale-0 opacity-0")}
          aria-hidden="true"
        />
      </span>
    </button>
  );
}
