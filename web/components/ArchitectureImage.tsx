"use client";

import { useState } from "react";

export function ArchitectureImage() {
  const [missing, setMissing] = useState(false);
  if (missing) {
    return (
      <div className="grid min-h-64 place-items-center rounded-2xl bg-surface p-8 text-center text-sm text-ink-500">
        The architecture image is not available. Copy <code className="mx-1 rounded bg-ink-100 px-1.5 py-0.5">architecture.png</code> to
        <code className="mx-1 rounded bg-ink-100 px-1.5 py-0.5">web/public/</code>.
      </div>
    );
  }
  return (
    // Plain img on purpose: the file keeps its own aspect ratio and is never resized or re-encoded.
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src="/architecture.png"
      alt="Parakh AI system architecture: browsers, the FastAPI control plane, LiveKit and the voice agent, model providers and the Postgres database."
      className="block h-auto w-full rounded-xl"
      onError={() => setMissing(true)}
    />
  );
}
