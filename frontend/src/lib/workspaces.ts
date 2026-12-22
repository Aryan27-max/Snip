// Workspaces: the shapes the /workspaces API sends back (routes/org/workspaces.py on the backend).

import type { Role } from "./session";

export type WorkspaceRole = "coordinator" | "member" | "viewer";
export type PersonStatus = "active" | "invited" | "disabled";

export type WorkspaceSummary = {
  id: number;
  name: string;
  description: string | null;
  created_at: string;
  archived_at: string | null;
  people: number;
  links: number; // live links (Trash not counted)
  coordinators: string[];
  my_role: WorkspaceRole | null; // null: a coordinator looking at someone else's workspace
  can_manage: boolean; // one of its coordinators
  can_take_over: boolean; // it has no coordinator left, and you're a coordinator
};

export type WorkspaceMember = {
  user_id: number;
  full_name: string;
  email: string;
  company_role: Role;
  role: WorkspaceRole;
  status: PersonStatus;
  added_at: string;
  added_by: string | null;
  you: boolean;
  role_choices: WorkspaceRole[]; // empty for coordinators: they aren't changed here
};

export type Workspace = WorkspaceSummary & { members: WorkspaceMember[] };

/** Someone a coordinator could add (GET /workspaces/people). */
export type Person = {
  user_id: number;
  full_name: string;
  email: string;
  company_role: Role;
  status: PersonStatus;
  role_choices: WorkspaceRole[];
  you: boolean;
};

export const NAME_MAX = 60;
export const DESCRIPTION_MAX = 300;

export const WORKSPACE_ROLE_INFO: Record<WorkspaceRole, string> = {
  coordinator: "Manages the workspace, its people and every link in it.",
  member: "Creates links; edits and deletes only their own.",
  viewer: "Sees links and stats, exports CSV. Changes nothing.",
};

/** Why someone can't be picked, or null if they can. */
export function whyNotPickable(person: Person): string | null {
  if (person.status === "invited") return "invite not accepted yet";
  if (person.status === "disabled") return "disabled";
  return null;
}
