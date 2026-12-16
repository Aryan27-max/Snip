"use client";

// "Who can see this link" (PRD FR-L6, section 8): the workspace (Option A) and single-link shares with
// Viewers (Option B), with "+ Share with a viewer" for the link's owner and the workspace's coordinators.
//   GET    /links/{id}/share-candidates?q=     people to pick, and why some can't be picked (FR-S2)
//   POST   /links/{id}/shares                  {user_id, days}  share, or change the end date
//   DELETE /links/{id}/shares/{user_id}        take it away at once
// Only active Viewers can be picked; the others are greyed out with the reason. Every share ends (FR-S3).

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { LinkDetail, Share, ShareCandidate } from "@/lib/links";
import { formatDate } from "@/lib/rules";
import { Alert, Button, Card } from "./ui";

const ENDS = [
  { days: 7, label: "In 7 days" },
  { days: 30, label: "In 30 days" },
  { days: 90, label: "In 90 days" },
];

export function LinkSharing({ link, onChanged }: { link: LinkDetail; onChanged: () => void }) {
  const manages = link.history_visible && link.access === "workspace"; // the owner and the workspace's coordinators
  const [picking, setPicking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null);

  if (link.access === "share") {
    const mine = link.shares[0];
    return (
      <Card className="p-5">
        <h2 className="font-semibold">Shared with you</h2>
        <p className="mt-2 text-sm">
          {mine?.shared_by ?? "Someone"} shared this link with you{mine && <> until <b>{formatDate(mine.expires_at)}</b></>}.
        </p>
        <p className="mt-2 text-sm text-muted">You see this link and its stats only. The rest of its workspace stays private.</p>
      </Card>
    );
  }

  async function remove(share: Share) {
    if (!confirm(`Stop sharing this link with ${share.user.full_name}? They lose access at once.`)) return;
    setBusy(share.user.id);
    setError(null);
    try {
      await api(`/links/${link.id}/shares/${share.user.id}`, { method: "DELETE", auth: true });
      onChanged();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(null);
    }
  }

  const active = link.shares.filter((s) => !s.expired);
  return (
    <Card className="p-5">
      <h2 className="font-semibold">Who can see this link</h2>
      {link.visible_to && (
        <>
          <p className="mt-3 text-xs font-semibold uppercase tracking-wide text-muted">Through the workspace</p>
          <p className="mt-1 text-sm">
            Everyone in {link.visible_to.workspace} · {link.visible_to.people} {link.visible_to.people === 1 ? "person" : "people"}
          </p>
        </>
      )}
      {(manages || active.length > 0) && (
        <>
          <p className="mt-4 text-xs font-semibold uppercase tracking-wide text-muted">Shared individually</p>
          {active.length === 0 && <p className="mt-1 text-sm text-muted">Not shared with anyone.</p>}
          <ul className="mt-1 space-y-2">
            {active.map((share) => (
              <li key={share.user.id} className="flex items-start justify-between gap-2 text-sm">
                <span className="min-w-0">
                  <span className="font-medium">{share.user.full_name}</span> · Viewer · until {formatDate(share.expires_at)}
                  <span className="block text-xs text-muted">shared by {share.shared_by ?? "someone"}</span>
                </span>
                {manages && (
                  <Button variant="secondary" className="!px-2 !py-1 text-xs" loading={busy === share.user.id} onClick={() => remove(share)}>
                    Remove
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      {error && (
        <div className="mt-3">
          <Alert>{error}</Alert>
        </div>
      )}
      {link.can_share && !picking && (
        <Button variant="secondary" className="mt-4 w-full" onClick={() => setPicking(true)}>
          + Share with a viewer
        </Button>
      )}
      {picking && (
        <SharePicker
          link={link}
          onDone={() => {
            setPicking(false);
            onChanged();
          }}
          onCancel={() => setPicking(false)}
        />
      )}
    </Card>
  );
}

function SharePicker({ link, onDone, onCancel }: { link: LinkDetail; onDone: () => void; onCancel: () => void }) {
  const [q, setQ] = useState("");
  const [people, setPeople] = useState<ShareCandidate[] | null>(null);
  const [chosen, setChosen] = useState<number | null>(null);
  const [days, setDays] = useState(30);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const timer = setTimeout(() => {
      api<{ candidates: ShareCandidate[] }>(`/links/${link.id}/share-candidates?q=${encodeURIComponent(q.trim())}`, { auth: true })
        .then((d) => setPeople(d.candidates))
        .catch((e: ApiError) => setError(e.message));
    }, q ? 250 : 0);
    return () => clearTimeout(timer);
  }, [link.id, q]);

  async function share() {
    if (chosen === null) return;
    setSaving(true);
    setError(null);
    try {
      await api(`/links/${link.id}/shares`, { method: "POST", auth: true, body: { user_id: chosen, days } });
      onDone();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="mt-4 border-t border-line pt-4">
      <p className="text-sm font-semibold">Share with a viewer</p>
      <p className="mt-1 text-xs text-muted">
        They see this one link and its stats — nothing else in {link.workspace.name}, and they can&apos;t change it.
      </p>
      <input
        aria-label="Search people"
        placeholder="Search by name or email"
        value={q}
        onChange={(e) => setQ(e.target.value)}
        className="mt-3 w-full rounded-lg border border-line px-3 py-2 text-sm"
      />
      <ul className="mt-2 max-h-56 space-y-1 overflow-y-auto" role="radiogroup" aria-label="Viewer">
        {people === null && <li className="text-sm text-muted">Loading…</li>}
        {people?.length === 0 && <li className="text-sm text-muted">Nobody matches.</li>}
        {people?.map((p) => (
          <li key={p.id}>
            <label
              className={`flex items-start gap-2 rounded-lg px-2 py-1.5 text-sm ${p.selectable ? "cursor-pointer hover:bg-gray-50" : "cursor-not-allowed opacity-50"}`}
            >
              <input type="radio" name="viewer" className="mt-1" disabled={!p.selectable} checked={chosen === p.id} onChange={() => setChosen(p.id)} />
              <span className="min-w-0">
                <span className="font-medium">{p.full_name}</span> <span className="text-muted">· {p.email}</span>
                <span className="block text-xs text-muted">
                  {p.reason ?? (p.shared_until ? `Viewer · shared until ${formatDate(p.shared_until)} (sharing again changes it)` : "Viewer")}
                </span>
              </span>
            </label>
          </li>
        ))}
      </ul>
      <p className="mt-2 text-xs text-muted">
        Only active Viewers can be picked: invited by an admin and signed in at least once. Not listed? Ask an admin to invite them as a Viewer.
      </p>
      <label className="mt-3 block text-sm font-semibold" htmlFor="share-ends">
        Access ends
      </label>
      <select id="share-ends" value={days} onChange={(e) => setDays(Number(e.target.value))} className="mt-1 w-full rounded-lg border border-line bg-white px-2 py-2 text-sm">
        {ENDS.map((end) => (
          <option key={end.days} value={end.days}>
            {end.label}
          </option>
        ))}
      </select>
      {error && (
        <div className="mt-3">
          <Alert>{error}</Alert>
        </div>
      )}
      <div className="mt-3 flex gap-2">
        <Button disabled={chosen === null} loading={saving} onClick={share}>
          Share
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
