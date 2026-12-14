"use client";

// Day or night for the sign-in screen, remembered in localStorage.
//   const theme = useTheme();   // "light" or "dark"
//   setTheme("dark");           // every component using useTheme() re-renders
// Only the sign-in screen has dark styles; the other pages stay light.

import { useSyncExternalStore } from "react";

export type Theme = "light" | "dark";

const KEY = "snip-theme";
const EVENT = "snip-theme-changed";

function read(): Theme {
  try {
    return localStorage.getItem(KEY) === "dark" ? "dark" : "light";
  } catch {
    return "light"; // storage blocked (some private windows)
  }
}

function subscribe(onChange: () => void) {
  window.addEventListener(EVENT, onChange);
  window.addEventListener("storage", onChange); // another tab switched it
  return () => {
    window.removeEventListener(EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

export function useTheme(): Theme {
  return useSyncExternalStore(subscribe, read, () => "light");
}

export function setTheme(theme: Theme) {
  try {
    localStorage.setItem(KEY, theme);
  } catch {
    // not remembered, but still switch for this visit
  }
  window.dispatchEvent(new Event(EVENT));
}
