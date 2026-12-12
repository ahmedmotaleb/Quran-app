/**
 * Session decisions shared by the learners' app and the admin portal (auth audit, 12 Dec 2026). Pure: unit tested by
 * e2e/auth-session.test.mjs.
 *
 * - restoreOutcome: at startup only a 401/403 means "signed out". A network error, a timeout or a server error (a
 *   server waking up from zero instances) must never send a signed-in person to the sign-in screen.
 * - signedOutGate: when a session ends while the app is open, every request in flight answers 401 at about the same
 *   time. The gate runs the sign-out handler exactly once, until the next sign-in arms it again.
 * - canAutoEnter: a session found late (slow start, back online) opens the app only if the person has not started
 *   signing in (C4): never while they type or while their own sign-in is on its way.
 */

export type RestoreOutcome = 'in' | 'out' | 'offline';

/** What a failed session check at startup means. */
export function restoreOutcome(status: number): Exclude<RestoreOutcome, 'in'> {
  return status === 401 || status === 403 ? 'out' : 'offline';
}

export interface SignedOutGate {
  /** A session is live: the next 401 signs out. */
  arm(): void;
  /** Signed out on purpose (or never signed in): 401s are expected and ignored. */
  disarm(): void;
  /** A request answered 401. Runs the handler once; true if it ran. */
  hit(): boolean;
  readonly armed: boolean;
}

export function signedOutGate(onSignedOut: () => void): SignedOutGate {
  let armed = false;
  return {
    arm() { armed = true; },
    disarm() { armed = false; },
    hit() {
      if (!armed) return false;
      armed = false;
      onSignedOut();
      return true;
    },
    get armed() { return armed; },
  };
}

/** Sign-in endpoints answer 401 as part of their normal flow (the admin's two-step code, an expired sign-out). */
export function isAuthPath(path: string): boolean {
  return /^\/?(api\/v1\/)?(admin\/)?auth\//.test(path.replace(/^\/+/, ''));
}

/** A session found late may open the app only from the start screens, before the person has typed anything. */
export function canAutoEnter(screen: string, form: { email: string; pw: string; loading: boolean }): boolean {
  return (screen === 'splash' || screen === 'intro' || screen === 'login') && !form.email && !form.pw && !form.loading;
}

/** Wait before the next session check while offline: 3 s, 6 s, 12 s … at most 60 s. */
export function retryDelay(attempt: number): number {
  return Math.min(60_000, 3_000 * 2 ** Math.max(0, attempt));
}
