"use client";

// Tokens live in sessionStorage only: they die with the tab and are never written to localStorage.
// Recruiter and candidate credentials use separate keys and are never mixed.

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ApiError } from "./api";

const RECRUITER_KEY = "parakh.recruiter";
const INVITE_KEY = "parakh.invite";

const read = (key: string): string | null => {
  try {
    return window.sessionStorage.getItem(key);
  } catch {
    return null;
  }
};
const write = (key: string, value: string) => {
  try {
    window.sessionStorage.setItem(key, value);
  } catch {
    /* storage unavailable: the session simply will not survive a refresh */
  }
};
const remove = (key: string) => {
  try {
    window.sessionStorage.removeItem(key);
  } catch {
    /* ignore */
  }
};

export const recruiterToken = { get: () => read(RECRUITER_KEY), set: (v: string) => write(RECRUITER_KEY, v), clear: () => remove(RECRUITER_KEY) };
export const inviteSecret = { get: () => read(INVITE_KEY), set: (v: string) => write(INVITE_KEY, v), clear: () => remove(INVITE_KEY) };

/** Recruiter pages: returns the token once known, or sends the visitor to the sign-in page. */
export function useRecruiter() {
  const router = useRouter();
  const [token, setToken] = useState<string | null>(null);

  useEffect(() => {
    const t = recruiterToken.get();
    if (!t) router.replace("/");
    else setToken(t);
  }, [router]);

  const signOut = useCallback(() => {
    recruiterToken.clear();
    router.replace("/");
  }, [router]);

  /** True when the error was a rejected token, in which case the visitor has been signed out. */
  const handleAuthError = useCallback(
    (e: unknown) => {
      if (e instanceof ApiError && e.status === 401) {
        signOut();
        return true;
      }
      return false;
    },
    [signOut],
  );

  return { token, signOut, handleAuthError };
}
