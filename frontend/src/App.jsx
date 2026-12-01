import { useEffect, useState } from 'react';
import { Hub } from 'aws-amplify/utils';
import { fetchAuthSession, signOut } from 'aws-amplify/auth';
import Login from './Login';
import Home, { SIGNOUT_REASON_KEY } from './Home';

// Shown once on the login page after an automatic sign-out.
function takeSignOutNotice() {
  const reason = sessionStorage.getItem(SIGNOUT_REASON_KEY);
  sessionStorage.removeItem(SIGNOUT_REASON_KEY);
  return reason === 'idle' ? 'You were signed out after a period of inactivity.' : '';
}
// Read once per page load (not inside a component, where StrictMode would run it twice).
const signOutNotice = takeSignOutNotice();

const ROUTES = { login: '/login', home: '/home' };

// True while Cognito has just redirected back with ?code=… and Amplify is
// exchanging it for tokens. We keep showing the loader until that finishes,
// instead of flashing the login page.
const returningFromLogin = new URLSearchParams(window.location.search).has('code');

function usePath() {
  const [path, setPath] = useState(window.location.pathname);
  useEffect(() => {
    const onPop = () => setPath(window.location.pathname);
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);
  const replace = (to) => {
    if (window.location.pathname !== to) window.history.replaceState(null, '', to);
    setPath(to);
  };
  return [path, replace];
}

export default function App() {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [path, replacePath] = usePath();

  useEffect(() => {
    let waitingForRedirect = returningFromLogin;

    async function loadUser() {
      try {
        // Read the profile from the ID token Amplify already holds. (fetchUserAttributes
        // would call Cognito's GetUser API, which needs the extra
        // aws.cognito.signin.user.admin scope and fails without it.)
        const { tokens } = await fetchAuthSession();
        const claims = tokens?.idToken?.payload;
        if (!claims) throw new Error('No session');
        setUser({
          sub: claims.sub,
          email: claims.email,
          name: claims.name || claims.given_name || claims.email?.split('@')[0] || 'there',
        });
        waitingForRedirect = false;
        setLoading(false);
      } catch (e) {
        if (e?.message !== 'No session') console.warn('Could not load session:', e);
        setUser(null);
        if (!waitingForRedirect) setLoading(false);
      }
    }

    const stop = Hub.listen('auth', ({ payload }) => {
      switch (payload.event) {
        case 'signInWithRedirect':
          waitingForRedirect = false;
          loadUser();
          break;
        case 'signInWithRedirect_failure':
          waitingForRedirect = false;
          setError('Sign-in didn’t complete. Please try again.');
          setLoading(false);
          break;
        case 'signedOut':
          setUser(null);
          break;
        default:
      }
    });

    // Amplify starts the code→token exchange as soon as auth.js is imported, so its
    // Hub event can fire before this listener exists. While returning from login,
    // re-check the session briefly instead of relying only on the event.
    let tries = 0;
    const timer = waitingForRedirect
      ? setInterval(() => {
          tries += 1;
          if (!waitingForRedirect) return clearInterval(timer);
          if (tries >= 20) { waitingForRedirect = false; clearInterval(timer); }
          loadUser();
        }, 500)
      : null;

    loadUser();
    return () => { stop(); if (timer) clearInterval(timer); };
  }, []);

  // Keep the URL in step with auth state: signed out → /login, signed in → /home.
  useEffect(() => {
    if (loading) return;
    const target = user ? ROUTES.home : ROUTES.login;
    if (path !== target) replacePath(target);
  }, [loading, user, path]);

  if (loading) {
    return (
      <div className="center">
        <div className="loader" aria-label="Loading" />
      </div>
    );
  }

  return user
    ? <Home user={user} onSignOut={() => signOut()} />
    : <Login error={error} notice={signOutNotice} />;
}
