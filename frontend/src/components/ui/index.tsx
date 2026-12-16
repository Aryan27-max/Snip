// Small building blocks used by every screen, styled like the design.

import Image from "next/image";
import Link from "next/link";
import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode } from "react";

// ---------- The logo ----------
// Three files in /public:
//   logo.png      the "S" mark: the primary logo. Used wherever the logo is small (and as the tab icon).
//   logotext.png  the "S Snip" wordmark: used where the logo is big. Its "Snip" is WHITE with a soft
//                 glow, so it only works on dark backgrounds (the navy sidebar, the sign-in page at night).
//   cloud.png     the Snip Cloud logo: a glowing purple cloud on BLACK. Drawn with mix-blend-mode "screen",
//                 so the black melts into a dark background; only use it on dark surfaces.
//                 (The /cloud tab icon is a square copy of it: src/app/cloud/icon.png.)
//
// Both pictures have wide transparent margins. Instead of editing your files, we crop with CSS:
// a box with the drawing's shape (overflow hidden) and the full picture shifted inside it.
// The numbers are where the drawing sits inside each file, in pixels (measured once with sharp).

type Crop = { src: string; width: number; height: number; box: { x: number; y: number; w: number; h: number } };

const MARK: Crop = { src: "/logo.png", width: 1312, height: 1199, box: { x: 394, y: 277, w: 546, h: 677 } };
// The wordmark's box keeps about 30px of its glow on every side.
const WORDMARK: Crop = { src: "/logotext.png", width: 2172, height: 724, box: { x: 744, y: 218, w: 688, h: 290 } };
// The cloud and its glow, without most of the black around it.
const CLOUD: Crop = { src: "/cloud.png", width: 1536, height: 1024, box: { x: 170, y: 150, w: 1180, h: 760 } };

/** Shows only crop.box of the picture, `height` pixels tall. */
function CroppedImage({ crop, height, alt }: { crop: Crop; height: number; alt: string }) {
  const { x, y, w, h } = crop.box;
  const boxWidth = (height * w) / h;
  return (
    <span className="relative block shrink-0 overflow-hidden" style={{ height, width: boxWidth }}>
      <Image
        src={crop.src}
        alt={alt}
        width={crop.width}
        height={crop.height}
        sizes={`${Math.ceil((boxWidth * crop.width) / w)}px`} // how wide the whole picture is drawn, so Next sends a small copy
        loading="eager" // it's at the top of the page: don't wait to lazy-load it
        className="absolute max-w-none"
        style={{
          width: `${(crop.width / w) * 100}%`, // the whole picture, scaled so the box fills our width
          height: "auto",
          left: `${(-x / w) * 100}%`, // shift it so the box's corner sits at our corner
          top: `${(-y / h) * 100}%`,
        }}
      />
    </span>
  );
}

/** The Snip Cloud logo: the cloud + "Snip Cloud". For the dark sidebar of the Snip Cloud screens. */
export function CloudLogo() {
  return (
    <div className="flex items-center gap-2.5">
      <span style={{ mixBlendMode: "screen" }}>
        <CroppedImage crop={CLOUD} height={34} alt="" />
      </span>
      <span className="text-lg font-semibold tracking-tight">Snip Cloud</span>
    </div>
  );
}

/**
 * surface "light" → the small mark + "Snip" in the text colour (works on white)
 * surface "dark"  → the big wordmark (needs a dark background)
 * surface "auto"  → light normally, dark inside a .dark parent (the sign-in page at night)
 */
export function Logo({ badge, surface = "auto" }: { badge?: string; surface?: "auto" | "light" | "dark" }) {
  const small = (
    <span className="flex items-center gap-2">
      <CroppedImage crop={MARK} height={28} alt="" />
      <span className="text-lg font-semibold tracking-tight">Snip</span>
    </span>
  );
  const big = <CroppedImage crop={WORDMARK} height={36} alt="Snip" />;

  return (
    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-2">
      {surface === "light" && small}
      {surface === "dark" && big}
      {surface === "auto" && (
        <>
          <span className="dark:hidden">{small}</span>
          <span className="hidden dark:block">{big}</span>
        </>
      )}
      {badge && (
        <span className="whitespace-nowrap rounded-full border border-current px-2 py-0.5 text-[10px] font-semibold tracking-wider opacity-80">
          {badge}
        </span>
      )}
    </div>
  );
}

type Variant = "primary" | "secondary" | "danger";

const VARIANTS: Record<Variant, string> = {
  primary: "bg-brand text-white hover:bg-brand-dark",
  secondary: "border border-line bg-white text-ink hover:bg-gray-50",
  danger: "border border-red-200 bg-white text-red-600 hover:bg-red-50",
};
const BASE = "inline-flex items-center justify-center rounded-lg px-4 py-2.5 text-sm font-semibold transition";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; loading?: boolean };

export function Button({ variant = "primary", loading, className = "", children, disabled, ...rest }: ButtonProps) {
  return (
    <button
      {...rest}
      disabled={disabled || loading}
      className={`${BASE} disabled:cursor-not-allowed disabled:opacity-60 ${VARIANTS[variant]} ${className}`}
    >
      {loading ? "Please wait…" : children}
    </button>
  );
}

/** A link that looks like a button (a <button> inside a link isn't valid HTML). */
export function ButtonLink({ href, variant = "primary", className = "", children }: { href: string; variant?: Variant; className?: string; children: ReactNode }) {
  return (
    <Link href={href} className={`${BASE} ${VARIANTS[variant]} ${className}`}>
      {children}
    </Link>
  );
}

type FieldProps = InputHTMLAttributes<HTMLInputElement> & {
  label: string;
  hint?: ReactNode;
  prefix?: string;
};

export function Field({ label, hint, prefix, id, className = "", ...rest }: FieldProps) {
  const inputId = id ?? rest.name;
  return (
    <div className={className}>
      <label htmlFor={inputId} className="mb-1.5 block text-sm font-semibold">
        {label}
      </label>
      <div className="flex rounded-lg border border-line bg-white focus-within:border-brand focus-within:ring-2 focus-within:ring-brand/15">
        {prefix && <span className="flex items-center border-r border-line px-3 text-sm text-muted">{prefix}</span>}
        <input id={inputId} {...rest} className="w-full rounded-lg bg-transparent px-3 py-2.5 text-sm outline-none" />
      </div>
      {hint && <div className="mt-1.5 text-xs text-muted">{hint}</div>}
    </div>
  );
}

export function Alert({ tone = "error", children }: { tone?: "error" | "success" | "info" | "warning"; children: ReactNode }) {
  const styles = {
    error: "border-red-200 bg-red-50 text-red-800",
    success: "border-emerald-200 bg-emerald-50 text-emerald-800",
    info: "border-indigo-200 bg-brand-soft text-indigo-900",
    warning: "border-amber-200 bg-amber-50 text-amber-900",
  }[tone];
  return (
    <div role={tone === "error" ? "alert" : "status"} className={`rounded-lg border px-3.5 py-3 text-sm ${styles}`}>
      {children}
    </div>
  );
}

const ROLE_BADGE: Record<string, string> = {
  admin: "bg-navy text-white",
  coordinator: "bg-indigo-50 text-brand",
  member: "border border-line bg-white text-ink",
  viewer: "border border-line bg-white text-muted",
};

export function RoleBadge({ role }: { role: string }) {
  return (
    <span className={`rounded-md px-2 py-0.5 text-xs font-semibold capitalize ${ROLE_BADGE[role] ?? ""}`}>{role}</span>
  );
}

const STATUS_BADGE: Record<string, { label: string; style: string }> = {
  active: { label: "Active", style: "border-emerald-200 bg-emerald-50 text-emerald-700" },
  invited: { label: "Invite not accepted", style: "border-amber-200 bg-amber-50 text-amber-800" },
  invite_sent: { label: "Invite sent", style: "border-amber-200 bg-amber-50 text-amber-800" },
  invite_expired: { label: "Invite expired", style: "border-red-200 bg-red-50 text-red-700" },
  invite_revoked: { label: "Invite revoked", style: "border-line bg-gray-100 text-muted" },
  disabled: { label: "Disabled", style: "border-gray-300 bg-gray-100 text-gray-700" },
};

export function StatusBadge({ status }: { status: string }) {
  const badge = STATUS_BADGE[status];
  return <span className={`rounded-full border px-2 py-0.5 text-xs font-semibold ${badge.style}`}>{badge.label}</span>;
}

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <div className={`rounded-xl border border-line bg-white ${className}`}>{children}</div>;
}

/** A grey placeholder while a browser-only page loads. */
export function PageLoading() {
  return <div className="p-10 text-sm text-muted">Loading…</div>;
}
