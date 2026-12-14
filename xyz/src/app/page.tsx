// XYZ's front door: one button, "Login with Snip". It's a plain link to /login/start (a server route),
// because the sign-in is a series of full-page trips: XYZ → Snip → back to XYZ.

import Image from "next/image";
import { redirect } from "next/navigation";
import { currentUser } from "@/lib/session";

const ERRORS: Record<string, string> = {
  setup: "XYZ isn't set up yet: add the Snip client ID and secret to xyz/.env.local (see .env.example).",
  issuer: "Snip is running, but SNIP_ISSUER in xyz/.env.local doesn't match the address Snip gives itself. The XYZ terminal shows the right value.",
  unreachable: "Can't reach Snip right now. Is it running?",
  denied: "You didn't allow XYZ, so you're not signed in. You can try again any time.",
  expired: "That sign-in took too long or was started in another browser. Please try again.",
  state: "That sign-in didn't start here, so we stopped it. Please try again.",
  failed: "Signing in with Snip didn't work. Please try again.",
};

export default async function Home({ searchParams }: { searchParams: Promise<{ error?: string }> }) {
  if (await currentUser()) redirect("/welcome");
  const { error } = await searchParams;

  return (
    <main className="stage">
      <div className="orb orb-a" />
      <div className="orb orb-b" />

      <section className="card rise">
        <p className="brand">XYZ</p>
        <h1 className="rise d1">Sign in, the simple way.</h1>
        <p className="lead rise d2">XYZ keeps no passwords. Snip checks who you are, and tells us.</p>
        <a className="snip-btn rise d3" href="/login/start">
          <Image src="/snip-mark.png" alt="" width={18} height={22} priority />
          Login with Snip
        </a>
        {error && <p className="error rise d4">{ERRORS[error] ?? ERRORS.failed}</p>}
      </section>

      <p className="footnote">An example app for Login with Snip</p>
    </main>
  );
}
