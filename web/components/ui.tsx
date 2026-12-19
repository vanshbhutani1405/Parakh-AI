"use client";

import Link from "next/link";
import { useState, type ButtonHTMLAttributes, type ReactNode } from "react";

export function Logo({ href = "/dashboard" }: { href?: string }) {
  return (
    <Link href={href} className="inline-flex items-center gap-2.5 whitespace-nowrap rounded-lg" aria-label="Parakh AI home">
      <span className="grid h-8 w-8 place-items-center rounded-[10px] bg-brand-600 shadow-sm" aria-hidden>
        <svg width="18" height="18" viewBox="0 0 18 18" fill="none">
          <rect x="2" y="7" width="2.6" height="4" rx="1.3" fill="#fff" />
          <rect x="6.4" y="3.5" width="2.6" height="11" rx="1.3" fill="#fff" />
          <rect x="10.8" y="5.5" width="2.6" height="7" rx="1.3" fill="#fff" />
          <rect x="15.2" y="8" width="2.6" height="2" rx="1" fill="#fff" opacity=".7" />
        </svg>
      </span>
      <span className="text-[17px] font-semibold tracking-tight text-ink-900">
        Parakh <span className="font-medium text-brand-600">AI</span>
      </span>
    </Link>
  );
}

type Variant = "primary" | "secondary" | "ghost" | "danger";

const VARIANTS: Record<Variant, string> = {
  primary: "bg-brand-600 text-white shadow-sm hover:bg-brand-700 active:bg-brand-700",
  secondary: "border border-ink-300 bg-white text-ink-900 shadow-sm hover:bg-surface hover:border-ink-500/50",
  ghost: "text-ink-700 hover:bg-ink-100",
  danger: "bg-bad-600 text-white shadow-sm hover:bg-[#912018]",
};

export function Button({
  variant = "primary",
  loading = false,
  className = "",
  children,
  disabled,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; loading?: boolean }) {
  return (
    <button
      {...props}
      disabled={disabled || loading}
      className={`inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-sm font-medium transition-[background-color,box-shadow,transform,border-color] duration-150 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-50 disabled:active:scale-100 ${VARIANTS[variant]} ${className}`}
    >
      {loading && <Spinner />}
      {children}
    </button>
  );
}

export function Spinner({ className = "" }: { className?: string }) {
  return (
    <svg className={`h-4 w-4 animate-spin ${className}`} viewBox="0 0 24 24" fill="none" aria-hidden>
      <circle cx="12" cy="12" r="9" stroke="currentColor" strokeWidth="3" opacity=".25" />
      <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  );
}

type Tone = "neutral" | "blue" | "green" | "amber" | "red";
const TONES: Record<Tone, string> = {
  neutral: "bg-ink-100 text-ink-700",
  blue: "bg-brand-50 text-brand-700",
  green: "bg-ok-50 text-ok-600",
  amber: "bg-warn-50 text-warn-600",
  red: "bg-bad-50 text-bad-600",
};

export function Badge({ tone = "neutral", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium ${TONES[tone]}`}>
      {children}
    </span>
  );
}

export function Notice({ tone = "red", title, children }: { tone?: "red" | "amber" | "blue" | "green"; title?: string; children?: ReactNode }) {
  const styles = {
    red: "border-bad-600/20 bg-bad-50 text-bad-600",
    amber: "border-warn-600/20 bg-warn-50 text-warn-600",
    blue: "border-brand-200 bg-brand-50 text-brand-700",
    green: "border-ok-600/20 bg-ok-50 text-ok-600",
  }[tone];
  return (
    <div role={tone === "red" ? "alert" : "status"} className={`rounded-xl border px-4 py-3 text-sm ${styles}`}>
      {title && <p className="font-medium">{title}</p>}
      {children && <div className={title ? "mt-0.5 opacity-90" : ""}>{children}</div>}
    </div>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-8 flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
      <div className="min-w-0">
        <h1 className="text-[28px] leading-tight sm:text-[32px]">{title}</h1>
        {subtitle && <div className="mt-1.5 text-ink-500">{subtitle}</div>}
      </div>
      {actions && <div className="flex shrink-0 flex-wrap gap-2">{actions}</div>}
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div role="status" className="flex items-center gap-3 py-16 text-ink-500">
      <Spinner className="text-brand-600" /> {label}…
    </div>
  );
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  return (
    <Button
      type="button"
      variant="secondary"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setState("copied");
        } catch {
          setState("failed");
        }
        setTimeout(() => setState("idle"), 2000);
      }}
    >
      {state === "copied" ? "Copied" : state === "failed" ? "Copy failed" : label}
      <span aria-live="polite" className="sr-only">
        {state === "copied" ? "Copied to clipboard" : ""}
      </span>
    </Button>
  );
}
