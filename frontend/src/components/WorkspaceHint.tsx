"use client";

// "Workspace found from your email domain: Oracle (@oracle.com)" under the email box (design pages 2 and 7).
// Calls GET /companies/lookup a moment after the person stops typing.

import { useEffect, useState } from "react";
import { api } from "@/lib/api";

type Lookup = { found: boolean; domain: string; name?: string };

export function WorkspaceHint({ email }: { email: string }) {
  const domain = email.includes("@") ? email.split("@").pop()!.trim().toLowerCase() : "";
  const [result, setResult] = useState<Lookup | null>(null);

  useEffect(() => {
    if (!domain.includes(".")) return;
    const timer = setTimeout(() => {
      api<Lookup>(`/companies/lookup?email=${encodeURIComponent(email)}`)
        .then(setResult)
        .catch(() => setResult(null));
    }, 350);
    return () => clearTimeout(timer);
  }, [domain, email]);

  // Only show the answer for the domain that's typed right now.
  if (!result || result.domain !== domain) return null;
  if (!result.found) {
    return <p className="mt-1.5 text-xs text-muted dark:text-zinc-400">No company on Snip uses @{domain}. Sign in with your work email.</p>;
  }
  return (
    <p className="mt-1.5 text-xs font-medium text-emerald-700 dark:text-emerald-400">
      ✓ Workspace found from your email domain: {result.name} (@{result.domain})
    </p>
  );
}
