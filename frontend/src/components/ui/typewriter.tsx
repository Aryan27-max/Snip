"use client";

// Types a line one letter at a time. With loop, it deletes it again and types the next line.
// Adapted from preetsuthar17/typewriter-text: it counts letters instead of building a string,
// clears every timer it starts, and shows the whole line at once when the person prefers less motion.

import { useEffect, useState } from "react";
import { useReducedMotion } from "@/lib/useReducedMotion";

export interface TypewriterProps {
  text: string | string[];
  speed?: number; // ms per letter typed
  deleteSpeed?: number; // ms per letter deleted
  delay?: number; // ms to wait on a finished line before deleting it
  loop?: boolean;
  cursor?: string;
  className?: string;
}

export function Typewriter({
  text,
  speed = 60,
  deleteSpeed = 30,
  delay = 2200,
  loop = false,
  cursor = "|",
  className,
}: TypewriterProps) {
  const lines = Array.isArray(text) ? text : [text];
  const reduced = useReducedMotion();
  const [line, setLine] = useState(0);
  const [shown, setShown] = useState(0); // letters of the current line on screen
  const [deleting, setDeleting] = useState(false);
  const current = lines[line % lines.length] ?? "";

  useEffect(() => {
    if (reduced) return;
    let wait = deleting ? deleteSpeed : speed;
    let next: () => void;
    if (!deleting && shown < current.length) {
      next = () => setShown(shown + 1);
    } else if (!deleting) {
      if (!loop) return; // finished, and not looping
      wait = delay;
      next = () => setDeleting(true);
    } else if (shown > 0) {
      next = () => setShown(shown - 1);
    } else {
      next = () => {
        setDeleting(false);
        setLine((n) => (n + 1) % lines.length);
      };
    }
    const timer = setTimeout(next, wait);
    return () => clearTimeout(timer);
  }, [reduced, shown, deleting, current.length, lines.length, loop, speed, deleteSpeed, delay]);

  return (
    <span className={className}>
      <span className="sr-only">{current}</span>
      <span aria-hidden="true">
        {reduced ? current : current.slice(0, shown)}
        <span className="animate-pulse">{cursor}</span>
      </span>
    </span>
  );
}
