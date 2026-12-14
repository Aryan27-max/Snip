// The centred layout of the sign-in, set-password and message screens (design pages 2, 7, 8, 9).

import type { ReactNode } from "react";
import { Logo } from "./ui";

export function AuthCard({ badge, children, wide }: { badge?: string; children: ReactNode; wide?: boolean }) {
  return (
    <main className="flex min-h-screen flex-col items-center justify-center px-4 py-12">
      <div className={`w-full ${wide ? "max-w-lg" : "max-w-md"}`}>
        <div className="mb-6 text-ink">
          <Logo badge={badge} />
        </div>
        <div className="rounded-2xl border border-line bg-white p-8 shadow-sm">{children}</div>
      </div>
    </main>
  );
}
