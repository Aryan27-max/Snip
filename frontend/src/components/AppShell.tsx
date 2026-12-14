"use client";

// The layout of every logged-in page: a navy sidebar on the left, the page on the right.
//   variant "admin"  → the admin console (design pages 3–6)
//   variant "member" → the app everyone uses (design page 10)
//   variant "cloud"  → Snip Cloud: apps that use "Login with Snip" (admins and maintainers)

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import type { ReactNode } from "react";
import { clearSession, type Session } from "@/lib/session";
import { useCountdown } from "@/lib/useSession";
import { CloudLogo, Logo } from "./ui";

const ADMIN_NAV = [
  { href: "/admin/users", label: "Users" },
  { href: "/admin/users/new", label: "Invite user" },
  { href: "/admin/workspace", label: "Workspace" },
  { href: "/cloud", label: "Snip Cloud →" },
  { href: "/home", label: "Open the app →" },
];

const CLOUD_NAV = [
  { href: "/cloud", label: "Projects" },
  { href: "/cloud/new", label: "New project" },
  { href: "/home", label: "Open the app →" },
];

const MEMBER_NAV = [
  { href: "/home", label: "Home" },
  { href: "/account", label: "Account" },
];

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
            ...MEMBER_NAV,
            ...(user.role === "admin" || user.role === "maintainer" ? [{ href: "/cloud", label: "Snip Cloud →" }] : []),
            ...(user.role === "admin" ? [{ href: "/admin/users", label: "Admin console →" }] : []),
          ];

  function signOut() {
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
            const active = pathname === item.href || (item.href === "/cloud" && pathname.startsWith("/cloud/projects/"));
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
          <p className="mt-2 text-xs text-slate-400" title="Tokens last 2 minutes (TOKEN_MINUTES in the backend's .env)">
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
