"use client";

// "/" just sends you on: to your home page if you're signed in, otherwise to sign in.

import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { getSession } from "@/lib/session";
import { PageLoading } from "@/components/ui";

export default function Index() {
  const router = useRouter();
  useEffect(() => {
    const session = getSession();
    router.replace(!session ? "/login" : session.user.role === "admin" ? "/admin/users" : "/home");
  }, [router]);
  return <PageLoading />;
}
