// After a good sign-in. Who you are comes from XYZ's session cookie, made from Snip's checked ID token.

import Image from "next/image";
import { redirect } from "next/navigation";
import { currentUser } from "@/lib/session";

export default async function Welcome() {
  const user = await currentUser();
  if (!user) redirect("/");
  const first = user.name?.split(" ")[0] ?? "there";

  return (
    <main className="stage">
      <div className="orb orb-a" />
      <div className="orb orb-b" />

      <section className="welcome">
        <svg className="check" viewBox="0 0 72 72" fill="none" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
          <circle cx="36" cy="36" r="34" />
          <path d="M24 37l8 8 16-17" />
        </svg>
        <h1 className="rise d1">Hey {first}, welcome,</h1>
        <p className="big rise d2">you have successfully signed up with Snip</p>
        <div className="rise d3">
          <Image className="wordmark" src="/snip-wordmark.png" alt="Snip" width={206} height={87} priority />
        </div>
        <form action="/logout" method="post" className="rise d4">
          <button className="signout" type="submit">
            Sign out
          </button>
        </form>
      </section>
    </main>
  );
}
