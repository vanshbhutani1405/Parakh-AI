"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, candidate, errorMessage } from "@/lib/api";
import { startAfterConsent } from "@/lib/consent-flow";
import { fmtMinutes } from "@/lib/format";
import { inviteSecret } from "@/lib/session";
import type { CandidateDetails, JoinResponse } from "@/lib/types";
import { LiveInterview } from "@/components/LiveInterview";
import { Button, Loading, Logo, Notice } from "@/components/ui";

type Screen =
  | { kind: "loading" }
  | { kind: "invalid" }
  | { kind: "expired" }
  | { kind: "ended" }
  | { kind: "declined" }
  | { kind: "error"; message: string }
  | { kind: "consent"; details: CandidateDetails }
  | { kind: "live"; details: CandidateDetails; join: JoinResponse }
  | { kind: "done"; how: "ended" | "completed" };

export default function Lobby() {
  const [screen, setScreen] = useState<Screen>({ kind: "loading" });
  const [secret, setSecret] = useState<string | null>(null);
  const [agreed, setAgreed] = useState(false);
  const [step, setStep] = useState<"mic" | "join" | null>(null);
  const [consentSaved, setConsentSaved] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const load = useCallback(async () => {
    // The invite secret arrives in the URL fragment. Keep it for this tab only and take it off the address bar.
    let s = window.location.hash.slice(1);
    if (s) {
      inviteSecret.set(s);
      window.history.replaceState(null, "", window.location.pathname);
    } else {
      s = inviteSecret.get() ?? "";
    }
    if (!s) return setScreen({ kind: "invalid" });
    setSecret(s);
    try {
      const details = await candidate.details(s);
      if (details.status === "completed") {
        inviteSecret.clear();
        return setScreen({ kind: "ended" });
      }
      setScreen({ kind: "consent", details });
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        inviteSecret.clear();
        setScreen({ kind: "invalid" });
      } else if (e instanceof ApiError && e.status === 410) {
        inviteSecret.clear();
        setScreen({ kind: "expired" });
      } else setScreen({ kind: "error", message: errorMessage(e) });
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const onFinished = useCallback((how: "ended" | "completed") => setScreen({ kind: "done", how }), []);

  async function start(details: CandidateDetails) {
    if (!agreed || !secret) return; // no agreement, no join, no token, no microphone, no connection
    setProblem(null);
    setStep("join");
    // Order matters: the API persists consent inside join, and only after it succeeds is the browser
    // asked for the microphone. A retry repeats join, which is idempotent on the server.
    const result = await startAfterConsent({
      join: async () => {
        const j = await candidate.join(secret, details.disclosure_version);
        setConsentSaved(true);
        return j;
      },
      requestMicrophone: async () => {
        setStep("mic");
        // Permission only; the stream is released at once and LiveKit opens its own after this.
        const probe = await navigator.mediaDevices.getUserMedia({ audio: true });
        probe.getTracks().forEach((t) => t.stop());
      },
    });
    setStep(null);
    if (result.kind === "ready") return setScreen({ kind: "live", details, join: result.join });
    if (result.kind === "mic_denied") {
      return setProblem(
        "Your agreement is saved, but the interview needs microphone access. Allow it in your browser's site settings, then try again. Nothing has connected yet.",
      );
    }
    const e = result.error;
    if (e instanceof ApiError && e.status === 410) return setScreen({ kind: "expired" });
    if (e instanceof ApiError && e.status === 401) return setScreen({ kind: "invalid" });
    if (e instanceof ApiError && e.status === 409) {
      setProblem(`${e.message}.`);
      void load();
    } else setProblem(errorMessage(e));
  }

  function decline() {
    inviteSecret.clear();
    setSecret(null);
    setScreen({ kind: "declined" });
  }

  return (
    <div className="relative min-h-screen px-5 py-10">
      <div className="ambient" aria-hidden />
      <div className="mx-auto flex max-w-xl flex-col gap-8">
        <div className="flex justify-center"><Logo href="/lobby" /></div>

        {screen.kind === "loading" && <Loading label="Checking your invitation" />}

        {screen.kind === "invalid" && (
          <Message title="This invitation link is not valid">Open the personal link you were sent. If you were sent a new one, use that instead. Contact the recruiter if you need help.</Message>
        )}
        {screen.kind === "expired" && <Message title="This invitation has expired">Please ask the recruiter for a new invitation.</Message>}
        {screen.kind === "ended" && <Message title="This interview is already complete">Thank you. There is nothing more to do here.</Message>}
        {screen.kind === "declined" && (
          <Message title="You chose not to continue">No microphone access, connection or interview was started. You can close this page, or reopen your invitation link if you change your mind.</Message>
        )}
        {screen.kind === "error" && (
          <div className="card space-y-4 p-8">
            <Notice title="We could not load your invitation">{screen.message}</Notice>
            <Button variant="secondary" onClick={() => { setScreen({ kind: "loading" }); void load(); }}>Try again</Button>
          </div>
        )}
        {screen.kind === "done" && (
          <Message title={screen.how === "ended" ? "Interview ended" : "Interview complete"}>
            Thank you. Your responses have been saved for the recruiting team. A person reviews every interview and makes every decision. You can close this page.
          </Message>
        )}

        {screen.kind === "consent" && (
          <section className="card animate-rise p-6 sm:p-8" aria-labelledby="lobby-h">
            <p className="text-sm font-medium text-brand-600">Your interview</p>
            <h1 id="lobby-h" className="mt-1 text-2xl">{screen.details.role}</h1>
            <p className="mt-1 text-ink-500">About {fmtMinutes(screen.details.duration_s)} · spoken, one question at a time</p>

            <h2 className="mt-7 text-base">Before you begin</h2>
            <ul className="mt-3 space-y-3">
              {screen.details.disclosure.map((line) => (
                <li key={line} className="flex gap-3 text-sm text-ink-700">
                  <svg className="mt-0.5 h-4 w-4 shrink-0 text-brand-600" viewBox="0 0 16 16" fill="none" aria-hidden><path d="M3 8.5l3 3 7-7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" /></svg>
                  <span>{line}</span>
                </li>
              ))}
            </ul>
            <p className="mt-4 text-sm text-ink-500">Find a quiet place and use headphones if you can. Your browser will ask for microphone access only after you agree below and your agreement is saved.</p>

            <label className="mt-6 flex cursor-pointer items-start gap-3 rounded-xl border border-ink-200 bg-surface p-4">
              <input type="checkbox" checked={agreed} disabled={consentSaved} onChange={(e) => setAgreed(e.target.checked)} className="mt-0.5 h-5 w-5 shrink-0 cursor-pointer accent-brand-600" />
              <span className="text-sm text-ink-900">I have read this, and I agree to take this interview with an AI interviewer and to have my spoken answers processed and stored as a transcript as described.</span>
            </label>

            {problem && <div className="mt-4"><Notice>{problem}</Notice></div>}

            <div className="mt-6 flex flex-col gap-3 sm:flex-row">
              <Button className="flex-1" disabled={!agreed || step !== null} loading={step !== null} onClick={() => start(screen.details)}>
                {step === "mic" ? "Waiting for microphone permission" : step === "join" ? "Joining" : consentSaved ? "Allow microphone and try again" : "I agree, start the interview"}
              </Button>
              {!consentSaved && <Button variant="secondary" disabled={step !== null} onClick={decline}>Decline</Button>}
            </div>
          </section>
        )}

        {screen.kind === "live" && secret && (
          <LiveInterview secret={secret} details={screen.details} initial={screen.join} onFinished={onFinished} />
        )}
      </div>
    </div>
  );
}

function Message({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="card animate-rise p-8 text-center" role="status">
      <h1 className="text-xl">{title}</h1>
      <p className="mx-auto mt-2 max-w-sm text-ink-500">{children}</p>
    </section>
  );
}
