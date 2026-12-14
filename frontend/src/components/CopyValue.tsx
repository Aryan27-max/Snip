"use client";

// A value in a monospace box with a Copy button: used for the client ID and the client secret.

import { useState } from "react";

export function CopyValue({ label, value, secret = false }: { label: string; value: string; secret?: boolean }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // the browser refused (e.g. not https): the person can still select the text
    }
  }

  return (
    <div>
      <p className="mb-1.5 text-sm font-semibold">{label}</p>
      <div className={`flex items-center gap-2 rounded-lg border px-3 py-2 ${secret ? "border-amber-300 bg-amber-50" : "border-line bg-gray-50"}`}>
        <code className="min-w-0 flex-1 break-all text-sm">{value}</code>
        <button type="button" onClick={copy} className="shrink-0 rounded-md border border-line bg-white px-2.5 py-1 text-xs font-semibold hover:bg-gray-50">
          {copied ? "Copied ✓" : "Copy"}
        </button>
      </div>
    </div>
  );
}
