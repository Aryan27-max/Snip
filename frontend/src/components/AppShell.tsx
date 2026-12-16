"use client";

// The layout of every logged-in page: a navy sidebar on the left, the page on the right.
//   variant "admin"  → the admin console (design pages 3–6)
//   variant "member" → the app everyone uses (design page 10)
//   variant "cloud"  → Snip Cloud: apps that use "Login with Snip" (admins and coordinators)

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import type { ReactNode } from "react";
import { api } from "@/lib/api";
import { clearSession, type Session } from "@/lib/session";
import { can } from "@/lib/permissions";
import { useCountdown } from "@/lib/useSession";
import { CloudLogo, Logo } from "./ui";

const ADMIN_NAV = [
  { href: "/admin/users", label: "Users" },
  { href: "/admin/users/new", label: "Invite user" },
  { href: "/admin/company", label: "Company" },
  { href: "/cloud", label: "Snip Cloud →" },
  { href: "/home", label: "Open the app →" },
];

const CLOUD_NAV = [
  { href: "/cloud", label: "Projects" },
  { href: "/cloud/new", label: "New project" },
  { href: "/home", label: "Open the app →" },
];

const HOME = { href: "/home", label: "Home" };
const ACCOUNT = { href: "/account", label: "Account" };

export function AppShell({ session, variant, children }: { session: Session; variant: "admin" | "member" | "cloud"; children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const timeLeft = useCountdown(session.expiresAt);
  const { user } = session;

  const nav =
    variant === "admin"
      ? ADMIN_NAV
      : variant === "cloud"
        ? CLOUD_NAV
        : [
            HOME,
            ...(can(user.role, "see_workspaces") ? [{ href: "/workspaces", label: "Workspaces" }] : []),
            ...(can(user.role, "see_links") ? [{ href: "/links", label: "Links" }] : []),
            ...(user.role === "viewer" ? [{ href: "/shared", label: "Shared with me" }] : []), // only Viewers get single-link shares
            ...(can(user.role, "create_link") ? [{ href: "/trash", label: "Trash" }] : []),
            ACCOUNT,
            ...(can(user.role, "use_snip_cloud") ? [{ href: "/cloud", label: "Snip Cloud →" }] : []),
            ...(can(user.role, "manage_users") ? [{ href: "/admin/users", label: "Admin console →" }] : []),
          ];

  async function signOut() {
    await api("/auth/logout", { method: "POST" }).catch(() => undefined); // ends the session on the backend
    clearSession();
    router.replace("/login");
  }

  return (
    <div className="flex min-h-screen">
      <aside className="flex w-60 shrink-0 flex-col bg-navy p-4 text-white">
        <div className="mb-8 px-2 pt-2">
          {variant === "cloud" ? <CloudLogo /> : <Logo surface="dark" badge={variant === "admin" ? "ADMIN CONSOLE" : undefined} />}
          {variant !== "admin" && (
            <p className="mt-4 text-sm font-semibold">
              {user.company} <span className="block text-xs font-normal capitalize text-slate-400">{user.role}</span>
            </p>
          )}
        </div>

        <nav className="space-y-1">
          {nav.map((item) => {
            const active =
              pathname === item.href ||
              (item.href === "/cloud" && pathname.startsWith("/cloud/projects/")) ||
              (item.href === "/workspaces" && pathname.startsWith("/workspaces/")) ||
              (item.href === "/links" && pathname.startsWith("/links/"));
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`block rounded-lg px-3 py-2 text-sm ${active ? "bg-brand font-semibold" : "text-slate-300 hover:bg-navy-soft"}`}
              >
                {item.label}
              </Link>
            );
          })}
        </nav>

        <div className="mt-auto border-t border-white/10 px-2 pt-4 text-sm">
          <p className="font-semibold">{user.full_name}</p>
          <p className="text-xs capitalize text-slate-400">
            {user.role} · {user.company}
          </p>
          <p className="mt-2 text-xs text-slate-400" title="Sessions last 12 hours at most, and end after 30 idle minutes (SESSION_HOURS, SESSION_IDLE_MINUTES)">
            Session ends in <span className="font-mono text-slate-200">{timeLeft}</span>
          </p>
          <button onClick={signOut} className="mt-2 text-xs text-slate-300 underline hover:text-white">
            Sign out
          </button>
        </div>
      </aside>

      <main className="min-w-0 flex-1 p-8">{children}</main>
    </div>
  );
}
