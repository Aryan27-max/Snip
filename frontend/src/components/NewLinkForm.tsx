"use client";

// "Create link" (PRD FR-L1, FR-L2): destination, optional custom alias, title, tags, workspace.
//   GET  /links/alias-check?alias=&workspace_id=   is the alias free and allowed? (asked as you type)
//   POST /links                                     make it, with an Idempotency-Key (PRD FR-ID2): pressing
//                                                   Create twice, or again after a timeout, makes ONE link
// Coordinators may use aliases of 3 characters or fewer in workspaces they coordinate; members need 4+.

import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError } from "@/lib/api";
import { aliasProblem, ALIAS_MAX, destinationProblem, parseTags, TITLE_MAX, type LinkDetail } from "@/lib/links";
import type { WorkspaceSummary } from "@/lib/workspaces";
import { Alert, Button, Card } from "./ui";

type AliasCheck = { available: boolean; message?: string; short_url?: string };

export function NewLinkForm({
  workspaces,
  workspaceId,
  shortBase,
  onCreated,
}: {
  workspaces: WorkspaceSummary[]; // the ones you can create links in
  workspaceId: number | null; // the one picked on the page, if any
  shortBase: string; // "localhost:8000/" or "snip.to/"
  onCreated: (link: LinkDetail) => void;
}) {
  const [chosen, setChosen] = useState<number | null>(null); // picked in this form's own menu
  const [destination, setDestination] = useState("");
  const [alias, setAlias] = useState("");
  const [title, setTitle] = useState("");
  const [tags, setTags] = useState("");
  const [answer, setAnswer] = useState<{ key: string; result: AliasCheck } | null>(null); // the server's latest answer
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // The Idempotency-Key for what's in the form now: the same request sent again keeps its key (the server then
  // returns the link it already made); a changed form, or a new link after a success, gets a new key.
  const attempt = useRef<{ body: string; key: string } | null>(null);

  // Where the link goes: this form's choice, else the workspace picked on the page, else the first one.
  const has = (id: number | null) => id !== null && workspaces.some((w) => w.id === id);
  const target = has(chosen) ? chosen : has(workspaceId) ? workspaceId : (workspaces[0]?.id ?? null);
  const aliasKey = `${target}:${alias.trim()}`;
  const check = answer?.key === aliasKey ? answer.result : null; // only an answer about what's typed now

  const coordinatorHere = workspaces.find((w) => w.id === target)?.my_role === "coordinator";
  const localAliasProblem = aliasProblem(alias, coordinatorHere);
  const destProblem = destinationProblem(destination);

  // Ask the server about the alias a moment after typing stops (it knows reserved and taken codes).
  useEffect(() => {
    const value = alias.trim();
    if (!value || localAliasProblem || !target) return;
    const timer = setTimeout(() => {
      const params = new URLSearchParams({ alias: value, workspace_id: String(target) });
      api<AliasCheck>(`/links/alias-check?${params}`, { auth: true })
        .then((result) => setAnswer({ key: `${target}:${value}`, result }))
        .catch(() => undefined); // no answer: the server checks again on Create anyway
    }, 350);
    return () => clearTimeout(timer);
  }, [alias, target, localAliasProblem]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!target) return;
    setSaving(true);
    setError(null);
    const body = { workspace_id: target, destination, alias: alias.trim() || null, title, tags: parseTags(tags) };
    const sent = JSON.stringify(body);
    if (attempt.current?.body !== sent) attempt.current = { body: sent, key: crypto.randomUUID() };
    try {
      const link = await api<LinkDetail>("/links", {
        method: "POST",
        auth: true,
        body,
        headers: { "Idempotency-Key": attempt.current.key },
      });
      attempt.current = null; // done: the next link gets a new key
      setDestination("");
      setAlias("");
      setTitle("");
      setTags("");
      onCreated(link);
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setSaving(false);
    }
  }

  if (workspaces.length === 0) return null;
  const aliasMessage = localAliasProblem ?? (check && !check.available ? check.message : null);

  return (
    <Card className="mt-6 p-5">
      <form onSubmit={submit}>
        <div className="grid grid-cols-[1.4fr_1fr_auto] items-start gap-3">
          <div>
            <label htmlFor="destination" className="mb-1.5 block text-sm font-semibold">
              Destination URL
            </label>
            <input
              id="destination"
              value={destination}
              onChange={(e) => setDestination(e.target.value)}
              placeholder="https://acme.in/sale/diwali-2026"
              required
              className="w-full rounded-lg border border-line px-3 py-2.5 text-sm outline-none focus:border-brand"
            />
            {destProblem && <p className="mt-1 text-xs text-red-600">{destProblem}</p>}
          </div>
          <div>
            <label htmlFor="alias" className="mb-1.5 block text-sm font-semibold">
              Short link <span className="font-normal text-muted">(optional alias)</span>
            </label>
            <div className="flex rounded-lg border border-line focus-within:border-brand">
              <span className="flex items-center border-r border-line px-2.5 text-sm text-muted">{shortBase}</span>
              <input
                id="alias"
                value={alias}
                onChange={(e) => setAlias(e.target.value)}
                maxLength={ALIAS_MAX}
                placeholder="random"
                className="w-full rounded-lg px-3 py-2.5 text-sm outline-none"
              />
            </div>
            {aliasMessage ? (
              <p className="mt-1 text-xs text-red-600">{aliasMessage}</p>
            ) : (
              check?.available && <p className="mt-1 text-xs text-emerald-700">✓ Available</p>
            )}
          </div>
          <div className="pt-[26px]">
            <Button type="submit" loading={saving} disabled={!destination.trim() || !!destProblem || !!aliasMessage || !target}>
              Create link
            </Button>
          </div>
        </div>

        <div className="mt-3 grid grid-cols-[1.4fr_1fr_auto] gap-3">
          <input
            aria-label="Title"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={TITLE_MAX}
            placeholder="Title (optional): Diwali Sale 2026 — WhatsApp"
            className="rounded-lg border border-line px-3 py-2 text-sm outline-none focus:border-brand"
          />
          <input
            aria-label="Tags"
            value={tags}
            onChange={(e) => setTags(e.target.value)}
            placeholder="Tags, comma separated"
            className="rounded-lg border border-line px-3 py-2 text-sm outline-none focus:border-brand"
          />
          {workspaces.length > 1 ? (
            <select
              aria-label="Workspace"
              value={target ?? ""}
              onChange={(e) => setChosen(Number(e.target.value))}
              className="w-48 rounded-lg border border-line bg-white px-2 py-2 text-sm"
            >
              {workspaces.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
          ) : (
            <span className="w-48 self-center truncate text-sm text-muted">in {workspaces[0].name}</span>
          )}
        </div>

        <p className="mt-3 text-xs text-muted">
          {coordinatorHere
            ? "Any alias, including short ones like 'dw' (3 characters or fewer is coordinator-only). Leave it empty for a random 7-character code."
            : "Custom aliases need at least 4 characters. Leave it empty for a random 7-character code."}
        </p>
        {error && (
          <div className="mt-3">
            <Alert>{error}</Alert>
          </div>
        )}
      </form>
    </Card>
  );
}
