"use client";

// "/" just sends you on: to your home page if you're signed in, otherwise to sign in.
// No saved copy? The session cookie may still be good (GET /auth/me), e.g. in a new tab.

import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { api } from "@/lib/api";
import { getSession, saveSession, type Session, type SignedIn } from "@/lib/session";
import { PageLoading } from "@/components/ui";

export default function Index() {
  const router = useRouter();
  useEffect(() => {
    const go = (session: Session | null) =>
      router.replace(!session ? "/login" : session.user.role === "admin" ? "/admin/users" : "/home");
    const saved = getSession();
    if (saved) go(saved);
    else api<SignedIn>("/auth/me").then((result) => go(saveSession(result)), () => go(null));
  }, [router]);
  return <PageLoading />;
}
