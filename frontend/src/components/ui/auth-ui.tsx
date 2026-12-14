"use client";

// The building blocks of the sign-in screen, in the shadcn style (from the "auth-ui" component):
//   Label, Button, Input, PasswordInput  – form controls (Radix label, cva button variants)
//   OtpInput                              – the six boxes for the emailed code
//   Notice                                – a one-line message: error, warning or success
//   AuthUI                                – the split layout: form on the left, a picture panel on the right
//
// The original component came with demo sign-in / sign-up forms, a Google button and stock photos.
// Here the real forms live in components/LoginFlow.tsx (our backend has no Google sign-in,
// and the picture panel shows a 3D scene instead of photos), so only the reusable parts are kept.
// The colours are the Snip theme: bg-primary is brand indigo, border-input is the grey line (globals.css).
// Inside class="dark" the same names switch to the night colours, so every piece works in both themes.

import { useEffect, useRef, useState, type ComponentProps, type ReactNode } from "react";
import { Slot } from "@radix-ui/react-slot";
import * as LabelPrimitive from "@radix-ui/react-label";
import { cva, type VariantProps } from "class-variance-authority";
import { CircleAlert, CircleCheck, Clock, Eye, EyeOff, Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { useReducedMotion } from "@/lib/useReducedMotion";
import { Typewriter } from "./typewriter";

// ---------- Label ----------

export function Label({ className, ...props }: ComponentProps<typeof LabelPrimitive.Root>) {
  return (
    <LabelPrimitive.Root
      className={cn(
        "text-sm font-semibold leading-none text-foreground peer-disabled:cursor-not-allowed peer-disabled:opacity-70",
        className,
      )}
      {...props}
    />
  );
}

// ---------- Button ----------

export const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-lg text-sm font-semibold transition-all outline-none focus-visible:ring-4 focus-visible:ring-ring/20 disabled:pointer-events-none disabled:opacity-60 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        default:
          "bg-primary text-primary-foreground shadow-md shadow-primary/25 hover:bg-brand-dark hover:shadow-lg hover:shadow-primary/30 active:scale-[0.99]",
        outline:
          "border border-input bg-background text-foreground shadow-sm shadow-black/5 hover:border-primary/30 hover:bg-accent hover:text-accent-foreground",
        secondary: "bg-secondary text-secondary-foreground hover:bg-secondary/70",
        ghost: "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
      },
      size: {
        default: "h-10 px-4",
        sm: "h-9 px-3",
        lg: "h-11 px-6",
      },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
);

type ButtonProps = ComponentProps<"button"> &
  VariantProps<typeof buttonVariants> & {
    asChild?: boolean; // style the child instead, e.g. <Button asChild><Link …/></Button>
    loading?: boolean; // shows a spinner and blocks clicks
  };

export function Button({ className, variant, size, asChild = false, loading = false, disabled, children, ...props }: ButtonProps) {
  const classes = cn(buttonVariants({ variant, size }), className);
  if (asChild) {
    return (
      <Slot className={classes} {...props}>
        {children}
      </Slot>
    );
  }
  return (
    <button className={classes} disabled={disabled || loading} aria-busy={loading || undefined} {...props}>
      {loading && <Loader2 className="animate-spin" aria-hidden="true" />}
      {children}
    </button>
  );
}

// ---------- Input (with an optional icon on the left) ----------

type InputProps = ComponentProps<"input"> & { startIcon?: ReactNode };

export function Input({ className, type, startIcon, ...props }: InputProps) {
  const input = (
    <input
      type={type}
      className={cn(
        "flex h-11 w-full rounded-lg border border-input bg-background px-3 text-sm text-foreground shadow-sm shadow-black/5 outline-none transition-[border-color,box-shadow] placeholder:text-muted-foreground/60 focus-visible:border-primary focus-visible:ring-4 focus-visible:ring-primary/10 disabled:cursor-not-allowed disabled:opacity-50",
        startIcon ? "ps-10" : "",
        className,
      )}
      {...props}
    />
  );
  if (!startIcon) return input;
  return (
    <div className="group relative">
      <span className="pointer-events-none absolute inset-y-0 start-0 flex w-10 items-center justify-center text-muted-foreground/70 transition-colors group-focus-within:text-primary [&_svg]:size-4">
        {startIcon}
      </span>
      {input}
    </div>
  );
}

// ---------- PasswordInput (with a show / hide eye button) ----------

export function PasswordInput({ className, ...props }: Omit<InputProps, "type">) {
  const [show, setShow] = useState(false);
  return (
    <div className="relative">
      <Input type={show ? "text" : "password"} className={cn("pe-10", className)} {...props} />
      <button
        type="button"
        onClick={() => setShow((s) => !s)}
        className="absolute inset-y-0 end-0 flex w-10 items-center justify-center rounded-e-lg text-muted-foreground/80 transition-colors hover:text-foreground focus-visible:text-primary focus-visible:outline-none"
        aria-label={show ? "Hide password" : "Show password"}
        aria-pressed={show}
      >
        {show ? <EyeOff className="size-4" aria-hidden="true" /> : <Eye className="size-4" aria-hidden="true" />}
      </button>
    </div>
  );
}

// ---------- OtpInput (six boxes for the emailed code) ----------
// One real <input> lies invisibly over six drawn boxes, so typing, pasting, Backspace and
// the phone's "fill code from email" all work like a normal text box.

type OtpInputProps = Omit<ComponentProps<"input">, "value" | "onChange" | "type"> & {
  value: string;
  onChange: (value: string) => void;
  length?: number;
  invalid?: boolean;
  shakeKey?: number; // change it to shake the boxes (after a wrong code)
};

export function OtpInput({ value, onChange, length = 6, invalid, shakeKey = 0, className, ...props }: OtpInputProps) {
  const [focused, setFocused] = useState(false);
  const boxes = useRef<HTMLDivElement>(null);
  const seenShake = useRef(shakeKey);
  const reduced = useReducedMotion();

  useEffect(() => {
    if (shakeKey === seenShake.current) return;
    seenShake.current = shakeKey;
    if (reduced) return;
    boxes.current?.animate(
      [0, -8, 8, -6, 6, -3, 0].map((x) => ({ transform: `translateX(${x}px)` })),
      { duration: 420, easing: "ease-in-out" },
    );
  }, [shakeKey, reduced]);

  return (
    <div className={cn("relative", className)}>
      <div
        ref={boxes}
        aria-hidden="true"
        className="grid gap-2"
        style={{ gridTemplateColumns: `repeat(${length}, minmax(0, 1fr))` }}
      >
        {Array.from({ length }, (_, i) => {
          const digit = value[i];
          const current = focused && (i === value.length || (value.length === length && i === length - 1));
          return (
            <div
              key={i}
              className={cn(
                "flex h-14 items-center justify-center rounded-xl border bg-background font-mono text-2xl font-semibold text-foreground shadow-sm shadow-black/5 transition-all duration-150",
                digit ? "border-foreground/20" : "border-input",
                current && "border-primary ring-4 ring-primary/15",
                invalid && "border-red-300 bg-red-50/50 dark:border-red-500/50 dark:bg-red-500/10",
              )}
            >
              {digit ? (
                <span key={digit} className="animate-in fade-in zoom-in-50 duration-150">
                  {digit}
                </span>
              ) : (
                focused && i === value.length && <span className="h-6 w-px animate-caret-blink bg-foreground" />
              )}
            </div>
          );
        })}
      </div>
      <input
        {...props}
        type="text"
        inputMode="numeric"
        autoComplete="one-time-code"
        spellCheck={false}
        value={value}
        onChange={(e) => {
          const digits = e.target.value.replace(/\D/g, "");
          // Typing into six full boxes starts a new code with what was just typed.
          onChange(value.length === length && digits.length > length ? digits.slice(length, length * 2) : digits.slice(0, length));
        }}
        onPaste={(e) => {
          const pasted = e.clipboardData.getData("text").replace(/\D/g, "");
          if (!pasted) return;
          e.preventDefault(); // a pasted code replaces whatever was there
          onChange(pasted.slice(0, length));
        }}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        // Keep the cursor at the end (the boxes fill left to right), but allow "select all".
        onSelect={(e) => {
          const el = e.currentTarget;
          const end = el.value.length;
          const all = el.selectionStart === 0 && el.selectionEnd === end;
          if (!all && (el.selectionStart !== end || el.selectionEnd !== end)) el.setSelectionRange(end, end);
        }}
        aria-invalid={invalid || undefined}
        className="absolute inset-0 h-full w-full cursor-text bg-transparent text-base text-transparent caret-transparent outline-none selection:bg-transparent"
      />
    </div>
  );
}

// ---------- Notice (a short message under a form) ----------

const NOTICE = {
  error: { icon: CircleAlert, style: "text-red-600 dark:text-red-400" },
  warning: { icon: Clock, style: "text-amber-700 dark:text-amber-400" },
  success: { icon: CircleCheck, style: "text-emerald-700 dark:text-emerald-400" },
};

export function Notice({ tone = "error", children }: { tone?: keyof typeof NOTICE; children: ReactNode }) {
  const { icon: Icon, style } = NOTICE[tone];
  return (
    <p role={tone === "error" ? "alert" : "status"} className={cn("flex items-start gap-2 text-sm", style)}>
      <Icon className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <span>{children}</span>
    </p>
  );
}

// ---------- AuthUI (the split-screen layout) ----------

type AuthUIProps = {
  children: ReactNode; // the form, centred on the left
  header?: ReactNode; // top of the left side (the logo and the day / night switch)
  visual?: ReactNode; // fills the right panel (the 3D scene)
  quote: { text: string | string[]; author: string }; // typed out at the bottom of the panel
  dark?: boolean; // night colours for the whole screen, panel included
};

export function AuthUI({ children, header, visual, quote, dark = false }: AuthUIProps) {
  return (
    <div className={cn("min-h-screen w-full bg-background text-foreground lg:grid lg:grid-cols-2", dark && "dark")}>
      <div className="flex min-h-screen flex-col px-6 py-6 sm:px-10 lg:py-8">
        {header}
        <main className="flex flex-1 items-center justify-center py-12">
          <div className="w-full max-w-[360px]">{children}</div>
        </main>
      </div>

      {/* The picture panel: decoration only, so screen readers skip it. Hidden on small screens. */}
      <aside aria-hidden="true" className="relative hidden self-start p-3 lg:sticky lg:top-0 lg:block lg:h-screen">
        <div className="relative h-full overflow-hidden rounded-[28px] bg-panel">
          <div className="absolute inset-0 bg-[radial-gradient(50%_40%_at_50%_43%,rgba(99,102,241,0.10),transparent_70%)] dark:bg-[radial-gradient(50%_40%_at_50%_43%,rgba(99,102,241,0.20),transparent_70%)]" />
          <div className="absolute inset-0">{visual}</div>
          <blockquote className="absolute inset-x-0 bottom-0 px-12 pb-12">
            <p className="max-w-sm text-lg font-medium leading-snug tracking-tight text-foreground/85">
              <Typewriter text={quote.text} loop />
            </p>
            <cite className="mt-2 block text-sm not-italic text-muted-foreground">— {quote.author}</cite>
          </blockquote>
        </div>
      </aside>
    </div>
  );
}
