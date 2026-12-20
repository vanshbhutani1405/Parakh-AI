"use client";

import { useEffect, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { ApiError, errorMessage, recruiter } from "@/lib/api";
import { recruiterToken } from "@/lib/session";
import { Button, Logo, Notice } from "@/components/ui";

export default function SignIn() {
  const router = useRouter();
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (recruiterToken.get()) router.replace("/dashboard");
  }, [router]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const value = token.trim();
    if (!value) return;
    setBusy(true);
    setError(null);
    try {
      await recruiter.listInterviews(value); // the API is the only judge of the token
      recruiterToken.set(value);
      router.replace("/dashboard");
    } catch (err) {
      setError(err instanceof ApiError && err.status === 401 ? "That token was not accepted." : errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="relative grid min-h-screen place-items-center px-5 py-12">
      <div className="ambient" aria-hidden />
      <div className="w-full max-w-md animate-rise">
        <div className="mb-8 flex justify-center">
          <Logo href="/" />
        </div>
        <div className="card p-8">
          <h1 className="text-2xl">Recruiter sign in</h1>
          <p className="mt-2 text-ink-500">
            Enter your recruiter access token. It stays in this browser tab only and is cleared when you sign out or close the tab.
          </p>
          <form onSubmit={submit} className="mt-6 space-y-4">
            <div>
              <label htmlFor="token" className="mb-1.5 block text-sm font-medium text-ink-900">
                Access token
              </label>
              <input
                id="token"
                type="password"
                autoComplete="off"
                spellCheck={false}
                className="field"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                aria-invalid={!!error}
                aria-describedby={error ? "token-error" : undefined}
                required
              />
              <p className="mt-2 text-xs leading-relaxed text-ink-500">
                The backend is hosted on Render&apos;s free tier and may take a little time to wake up after inactivity. Please allow a few moments for the application to become ready.
              </p>
            </div>
            {error && (
              <div id="token-error">
                <Notice>{error}</Notice>
              </div>
            )}
            <Button type="submit" loading={busy} className="w-full" disabled={!token.trim()}>
              Sign in
            </Button>
          </form>
        </div>
        <p className="mt-6 text-center text-sm text-ink-500">Candidates join from the personal invite link they were sent.</p>
      </div>
    </div>
  );
}
