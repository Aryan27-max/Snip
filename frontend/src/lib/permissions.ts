// Who may do what: the permission matrix from the product requirements (PRD v1.1, section 02).
//
// A copy of middleware/permissions.py on the backend, used to HIDE what a role can't do. Hiding is only a
// convenience: the API refuses with 403 anyway. tests/org/test_roles.py fails if this table and the backend's differ,
// so change both together.
//
//   can(user.role, "use_snip_cloud")           → true / false
//   useSession({ roles: rolesFor("use_snip_cloud") })

import type { Role } from "./session";

export const ROLES: readonly Role[] = ["admin", "coordinator", "member", "viewer"];
export const INVITABLE_ROLES = ["coordinator", "member", "viewer"] as const; // admins are the company's founders

export const MATRIX = {
  manage_users: ["admin"],
  use_snip_cloud: ["admin", "coordinator"],
  see_workspaces: ["coordinator", "member", "viewer"],
  create_workspace: ["coordinator"],
  manage_workspace_people: ["coordinator"],
  see_links: ["coordinator", "member", "viewer"],
  create_link: ["coordinator", "member"],
  edit_any_link: ["coordinator"],
  edit_own_link: ["coordinator", "member"],
  short_alias: ["coordinator"],
  share_any_link: ["coordinator"],
  share_own_link: ["coordinator", "member"],
  restore_any_link: ["coordinator"],
  restore_own_link: ["coordinator", "member"],
  see_stats: ["coordinator", "member", "viewer"],
  make_reports: ["coordinator", "member", "viewer"],
  see_system_health: ["admin"], // and only the company that runs Snip: the session's user.system_health says so
} as const satisfies Record<string, readonly Role[]>;

export type Action = keyof typeof MATRIX;

export function can(role: Role | undefined, action: Action): boolean {
  return !!role && (MATRIX[action] as readonly Role[]).includes(role);
}

export function rolesFor(action: Action): Role[] {
  return [...MATRIX[action]];
}
