// cn() joins class names and lets later Tailwind classes win over earlier ones:
//   cn("px-4 text-sm", isBig && "text-lg")  →  "px-4 text-lg"
// The shadcn-style components in src/components/ui use it.

import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}
