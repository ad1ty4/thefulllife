import { useEffect, useRef, useState } from 'react';

// Signs the user out after a period with no interaction.
//
// Cognito has no idle timeout: its tokens have fixed lifetimes and Amplify refreshes
// them silently, so without this a session lasts as long as the refresh token (days).
//
// Activity is stored in localStorage so all open tabs share one clock: using the app
// in one tab keeps the others signed in, and idling in all of them signs out everywhere.
// The check also runs when a tab becomes visible again, so a laptop that slept past
// the limit is signed out on wake.

const KEY = 'tfl:lastActivity';
const EVENTS = ['pointerdown', 'pointermove', 'keydown', 'scroll', 'touchstart', 'wheel'];
const THROTTLE_MS = 5_000;
const CHECK_MS = 10_000;

export const IDLE_TIMEOUT_MINUTES = Number(import.meta.env.VITE_IDLE_TIMEOUT_MINUTES) || 30;

export function useIdleTimeout({ timeoutMs, warnMs, onIdle }) {
  const [warning, setWarning] = useState(false);
  const onIdleRef = useRef(onIdle);
  onIdleRef.current = onIdle;
  const markRef = useRef(() => {});

  useEffect(() => {
    let lastWrite = 0;
    let fired = false;

    const mark = () => {
      lastWrite = Date.now();
      localStorage.setItem(KEY, String(lastWrite));
      setWarning(false);
    };
    markRef.current = mark;

    const onActivity = () => {
      if (Date.now() - lastWrite > THROTTLE_MS) mark();
    };

    const check = () => {
      if (fired) return;
      const last = Number(localStorage.getItem(KEY)) || Date.now();
      const idle = Date.now() - last;
      if (idle >= timeoutMs) {
        fired = true;
        onIdleRef.current();
      } else {
        setWarning(idle >= timeoutMs - warnMs);
      }
    };

    const onVisible = () => { if (document.visibilityState === 'visible') check(); };
    const onStorage = (e) => { if (e.key === KEY) setWarning(false); };

    mark(); // a fresh sign-in or page load counts as activity
    EVENTS.forEach((e) => window.addEventListener(e, onActivity, { passive: true }));
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('storage', onStorage);
    const id = setInterval(check, CHECK_MS);

    return () => {
      EVENTS.forEach((e) => window.removeEventListener(e, onActivity));
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('storage', onStorage);
      clearInterval(id);
    };
  }, [timeoutMs, warnMs]);

  return { warning, stayActive: () => markRef.current() };
}
