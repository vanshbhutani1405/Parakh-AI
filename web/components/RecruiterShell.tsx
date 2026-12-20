"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { Button, Logo } from "./ui";

const NAV = [
  { href: "/dashboard", label: "Interviews" },
  { href: "/interviews/new", label: "New interview" },
  { href: "/architecture", label: "Architecture" },
];

export function RecruiterShell({ children, onSignOut }: { children: ReactNode; onSignOut: () => void }) {
  const path = usePathname();
  return (
    <div className="min-h-screen">
      <div className="ambient" aria-hidden />
      <header className="sticky top-0 z-20 border-b border-ink-200/80 bg-white/90 backdrop-blur-sm">
        <div className="mx-auto flex h-16 max-w-6xl items-center justify-between gap-4 px-5">
          <div className="flex items-center gap-8">
            <Logo />
            <nav aria-label="Primary" className="hidden gap-1 sm:flex">
              {NAV.map((n) => {
                const active = path === n.href;
                return (
                  <Link
                    key={n.href}
                    href={n.href}
                    aria-current={active ? "page" : undefined}
                    className={`rounded-lg px-3 py-1.5 text-sm font-medium transition-colors ${active ? "bg-brand-50 text-brand-700" : "text-ink-500 hover:bg-ink-100 hover:text-ink-900"}`}
                  >
                    {n.label}
                  </Link>
                );
              })}
            </nav>
          </div>
          <Button variant="ghost" onClick={onSignOut}>
            Sign out
          </Button>
        </div>
        <nav aria-label="Primary mobile" className="flex gap-1 border-t border-ink-200/60 px-4 py-1.5 sm:hidden">
          {NAV.map((n) => (
            <Link key={n.href} href={n.href} className={`rounded-lg px-3 py-1.5 text-sm font-medium ${path === n.href ? "bg-brand-50 text-brand-700" : "text-ink-500"}`}>
              {n.label}
            </Link>
          ))}
        </nav>
      </header>
      <main className="mx-auto max-w-6xl px-5 py-10 animate-rise">{children}</main>
    </div>
  );
}
