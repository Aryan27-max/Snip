"use client";

// Picks people for a workspace, each as a Member or Viewer (or Coordinator, for company coordinators).
// The list comes from GET /workspaces/people. Invited and disabled people are shown greyed out with the reason
// (only active people can be added, PRD FR-W2). The role menu only offers what the person's company role
// allows: a company Viewer can only be a viewer. The backend and Postgres check all of this again.

import { useMemo, useState } from "react";
import { whyNotPickable, type Person, type WorkspaceRole } from "@/lib/workspaces";
import { RoleBadge } from "./ui";

export type Picked = Record<number, WorkspaceRole>; // user_id → role in the workspace

export function PeoplePicker({
  people,
  picked,
  onChange,
  exclude = [],
}: {
  people: Person[];
  picked: Picked;
  onChange: (next: Picked) => void;
  exclude?: number[]; // already in the workspace
}) {
  const [search, setSearch] = useState("");

  const shown = useMemo(() => {
    const q = search.trim().toLowerCase();
    return people.filter(
      (p) => !p.you && !exclude.includes(p.user_id) && (!q || p.full_name.toLowerCase().includes(q) || p.email.includes(q)),
    );
  }, [people, search, exclude]);

  function toggle(person: Person) {
    const next = { ...picked };
    if (next[person.user_id]) delete next[person.user_id];
    else next[person.user_id] = person.role_choices.includes("member") ? "member" : person.role_choices[0];
    onChange(next);
  }

  return (
    <div>
      <input
        value={search}
        onChange={(e) => setSearch(e.target.value)}
        placeholder="Search by name or email"
        aria-label="Search people"
        className="w-full rounded-lg border border-line bg-white px-3 py-2.5 text-sm outline-none focus:border-brand"
      />
      <ul className="mt-3 max-h-80 divide-y divide-line overflow-y-auto rounded-lg border border-line">
        {shown.length === 0 && <li className="px-3 py-4 text-sm text-muted">Nobody to add.</li>}
        {shown.map((person) => {
          const why = whyNotPickable(person);
          const role = picked[person.user_id];
          return (
            <li key={person.user_id} className={`flex items-center gap-3 px-3 py-2.5 ${why ? "opacity-60" : ""}`}>
              <input
                type="checkbox"
                checked={!!role}
                disabled={!!why}
                onChange={() => toggle(person)}
                aria-label={`Add ${person.full_name}`}
                className="h-4 w-4 accent-brand"
              />
              <div className="min-w-0 flex-1">
                <p className="text-sm font-semibold">
                  {person.full_name} <RoleBadge role={person.company_role} />
                </p>
                <p className="truncate text-xs text-muted">
                  {person.email}
                  {why && ` · ${why}`}
                </p>
              </div>
              {role && (
                <select
                  value={role}
                  onChange={(e) => onChange({ ...picked, [person.user_id]: e.target.value as WorkspaceRole })}
                  aria-label={`Role for ${person.full_name}`}
                  className="rounded-lg border border-line bg-white px-2 py-1.5 text-sm capitalize"
                >
                  {person.role_choices.map((choice) => (
                    <option key={choice} value={choice}>
                      {choice}
                    </option>
                  ))}
                </select>
              )}
            </li>
          );
        })}
      </ul>
      <p className="mt-2 text-xs text-muted">
        Only active people can be added. A company Viewer can only be a viewer here. Only admins change someone&apos;s
        company role.
      </p>
    </div>
  );
}
