"use client";

// Small hooks that follow a CSS media query, e.g. useMediaQuery("(min-width: 1024px)").
// They re-render when the answer changes (window resized, a setting switched).

import { useSyncExternalStore } from "react";

export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (onChange) => {
      const media = window.matchMedia(query);
      media.addEventListener("change", onChange);
      return () => media.removeEventListener("change", onChange);
    },
    () => window.matchMedia(query).matches,
    () => false, // on the server there is no screen: assume "no"
  );
}

/** True when the person has asked their computer for less motion
 *  (macOS: System Settings → Accessibility → Display → Reduce motion).
 *  The sign-in screen then stops the 3D animation and the typing effect. */
export function useReducedMotion(): boolean {
  return useMediaQuery("(prefers-reduced-motion: reduce)");
}
