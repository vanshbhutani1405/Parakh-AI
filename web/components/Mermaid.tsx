"use client";

import { useEffect, useId, useRef, useState } from "react";

// Mermaid keeps global state, so diagrams render one at a time.
let queue: Promise<unknown> = Promise.resolve();

let configured = false;
async function load() {
  const mermaid = (await import("mermaid")).default;
  if (!configured) {
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      theme: "base",
      fontFamily: '"Inter Variable", Inter, system-ui, sans-serif',
      themeVariables: {
        fontSize: "14px",
        background: "#ffffff",
        primaryColor: "#ffffff",
        primaryBorderColor: "#155eff",
        primaryTextColor: "#0b1220",
        secondaryColor: "#eff4ff",
        tertiaryColor: "#f9fafb",
        lineColor: "#528bff",
        textColor: "#344054",
        noteBkgColor: "#eff4ff",
        noteBorderColor: "#b2ccff",
        actorBkg: "#eff4ff",
        actorBorder: "#155eff",
        actorTextColor: "#0b1220",
        signalColor: "#004eeb",
        signalTextColor: "#344054",
        labelBoxBkgColor: "#eff4ff",
        labelBoxBorderColor: "#155eff",
        clusterBkg: "#f9fafb",
        clusterBorder: "#d0d5dd",
        edgeLabelBackground: "#ffffff",
      },
      flowchart: { useMaxWidth: false, curve: "basis", htmlLabels: true, padding: 14, nodeSpacing: 36, rankSpacing: 44 },
      sequence: { useMaxWidth: false, mirrorActors: false, actorMargin: 24, messageMargin: 24, boxMargin: 8, width: 130 },
    });
    configured = true;
  }
  return mermaid;
}

export function Mermaid({ chart, label }: { chart: string; label: string }) {
  const host = useRef<HTMLDivElement>(null);
  const id = `m${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");

  useEffect(() => {
    let alive = true;
    queue = queue.then(async () => {
      try {
        const mermaid = await load();
        const { svg } = await mermaid.render(id, chart);
        if (alive && host.current) {
          host.current.innerHTML = svg;
          setState("ready");
        }
      } catch {
        if (alive) setState("error");
      }
    });
    return () => {
      alive = false;
    };
  }, [chart, id]);

  return (
    <figure className="m-0">
      <div className="card overflow-hidden">
        <div className="overflow-x-auto p-4 sm:p-6" tabIndex={0} role="group" aria-label={`${label} (scrolls sideways on small screens)`}>
          {state === "loading" && <div className="h-56 animate-pulse rounded-xl bg-surface" aria-hidden />}
          {state === "error" && <p className="py-10 text-center text-sm text-ink-500">This diagram could not be drawn in your browser.</p>}
          <div ref={host} role="img" aria-label={label} className="mx-auto flex w-max justify-center md:w-fit md:max-w-full [&_svg]:h-auto [&_svg]:max-w-none md:[&_svg]:max-w-full" />
        </div>
      </div>
      <figcaption className="mt-2 px-1 text-xs text-ink-500">{label}<span className="sm:hidden"> · scroll sideways</span></figcaption>
    </figure>
  );
}
