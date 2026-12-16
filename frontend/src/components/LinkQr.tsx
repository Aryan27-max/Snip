"use client";

// A link's QR code (PRD FR-Q1, FR-Q2) and "Test the redirect" (FR-Q4).
//   GET  /links/{id}/qr.svg · qr.png?download=true      the code: it holds the SHORT link, not the destination
//   POST /links/{id}/test-redirect                       what our server does for this link, step by step
// Because the QR holds the short link, a printed poster keeps working after the destination is edited.
// The test counts nothing: no click, and the visitor's rate limit isn't used up.

import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import { fileUrl, type LinkDetail, type RedirectTrace } from "@/lib/links";
import { Alert, Button, Card } from "./ui";

export function LinkQr({ link }: { link: LinkDetail }) {
  const [copied, setCopied] = useState(false);
  if (link.deleted_at) return null; // a link in Trash has no QR: it would be printed and not work

  async function copy() {
    try {
      await navigator.clipboard.writeText(link.short_url);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // the browser refused (e.g. not https): the short link is shown above to select by hand
    }
  }

  return (
    <Card className="p-5">
      <h2 className="font-semibold">QR code</h2>
      {/* eslint-disable-next-line @next/next/no-img-element -- an API image behind the session cookie, not a static asset */}
      <img
        src={fileUrl(`/links/${link.id}/qr.svg`)}
        alt={`QR code for ${link.short_url}`}
        width={240}
        height={240}
        className="mx-auto mt-3 h-60 w-60 rounded-lg border border-line"
      />
      <p className="mt-3 text-xs text-muted">
        It holds {link.short_url.replace(/^https?:\/\//, "")}, not the destination, so you can change where it goes after the posters are printed.
        A scan counts as a normal click.
      </p>
      <div className="mt-3 grid grid-cols-3 gap-2">
        <a href={fileUrl(`/links/${link.id}/qr.png`, { download: "true" })} className="rounded-lg border border-line bg-white px-2 py-1.5 text-center text-xs font-semibold hover:bg-gray-50">
          PNG
        </a>
        <a href={fileUrl(`/links/${link.id}/qr.svg`, { download: "true" })} className="rounded-lg border border-line bg-white px-2 py-1.5 text-center text-xs font-semibold hover:bg-gray-50">
          SVG
        </a>
        <button type="button" onClick={copy} className="rounded-lg border border-line bg-white px-2 py-1.5 text-xs font-semibold hover:bg-gray-50">
          {copied ? "Copied ✓" : "Copy link"}
        </button>
      </div>
    </Card>
  );
}

export function RedirectTest({ link }: { link: LinkDetail }) {
  const [trace, setTrace] = useState<RedirectTrace | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run() {
    setRunning(true);
    setError(null);
    try {
      setTrace(await api<RedirectTrace>(`/links/${link.id}/test-redirect`, { method: "POST", auth: true }));
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setRunning(false);
    }
  }

  return (
    <Card className="p-6">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="font-semibold">Test the redirect</h2>
          <p className="mt-0.5 text-sm text-muted">What our server does for {link.short_url.replace(/^https?:\/\//, "")}, step by step. Not counted as a click.</p>
        </div>
        <Button variant="secondary" className="shrink-0 whitespace-nowrap" loading={running} onClick={run}>
          {trace ? "Run again" : "Run test"}
        </Button>
      </div>
      {error && (
        <div className="mt-4">
          <Alert>{error}</Alert>
        </div>
      )}
      {trace && (
        <ol className="mt-4 space-y-1.5 rounded-lg border border-line bg-gray-50 p-3 font-mono text-[13px]">
          {trace.steps.map((step, i) => (
            <li key={i} className="grid grid-cols-[64px_20px_1fr] gap-2">
              <span className="text-right tabular-nums text-muted">{formatMs(step.ms)}</span>
              <span aria-label={step.ok === true ? "ok" : step.ok === false ? "problem" : "note"} className={mark(step.ok).color}>
                {mark(step.ok).symbol}
              </span>
              <span className="min-w-0 break-words">{step.text}</span>
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}

const formatMs = (ms: number) => (ms < 10 ? `${ms.toFixed(1)} ms` : `${Math.round(ms).toLocaleString("en-IN")} ms`);

// ✓ worked · ✕ a visitor would hit a problem here · • a note. The symbol and its label carry the meaning, not the colour alone.
function mark(ok: boolean | null) {
  if (ok === true) return { symbol: "✓", color: "text-emerald-700" };
  if (ok === false) return { symbol: "✕", color: "text-red-700" };
  return { symbol: "•", color: "text-muted" };
}
