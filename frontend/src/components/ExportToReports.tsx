"use client";

// "Export CSV" on the Links and Shared-with-me pages (Phase 21, PRD FR-RP7). The file is made in the background
// as a report, like the Reports page's, so a big list never holds up the page: POST /reports with kind "links" or
// "shared". The button then says where to find it. (GET /links/export.csv and /links/shared.csv still answer
// at once, for scripts and up to 10,000 links.)

import Link from "next/link";
import { useRef, useState } from "react";
import type { ApiError } from "@/lib/api";
import { askForReport, myTimeZone, type NewReport } from "@/lib/reports";
import { Button } from "./ui";

export function ExportToReports({ request }: { request: Omit<NewReport, "time_zone" | "email_me" | "format"> }) {
  const [state, setState] = useState<"idle" | "busy" | "asked">("idle");
  const [error, setError] = useState<string | null>(null);
  const attempt = useRef<{ body: string; key: string } | null>(null); // the same request again keeps its Idempotency-Key

  async function ask() {
    setState("busy");
    setError(null);
    const body: NewReport = { ...request, format: "csv", time_zone: myTimeZone(), email_me: false };
    const sent = JSON.stringify(body);
    if (attempt.current?.body !== sent) attempt.current = { body: sent, key: crypto.randomUUID() };
    try {
      await askForReport(body, attempt.current.key);
      attempt.current = null;
      setState("asked");
    } catch (e) {
      setError((e as ApiError).message);
      setState("idle");
    }
  }

  return (
    <span className="flex items-center gap-2">
      {state === "asked" && (
        <span role="status" className="text-sm text-muted">
          Being made:{" "}
          <Link href="/reports" className="font-semibold text-brand hover:underline">
            find it in Reports
          </Link>
        </span>
      )}
      {error && (
        <span role="alert" className="max-w-xs text-sm text-red-700">
          {error}
        </span>
      )}
      <Button variant="secondary" className="!px-3 !py-2" loading={state === "busy"} onClick={ask}>
        Export CSV
      </Button>
    </span>
  );
}
