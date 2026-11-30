import { useEffect, useState } from 'react';
import { Hub } from 'aws-amplify/utils';
import { getCurrentUser, fetchUserAttributes, signOut } from 'aws-amplify/auth';
import Login from './Login';
import Home from './Home';

export default function App() {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  async function loadUser() {
    try {
      await getCurrentUser();
      const attrs = await fetchUserAttributes();
      setUser({ email: attrs.email, name: attrs.name || attrs.given_name || attrs.email });
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadUser();
    const stop = Hub.listen('auth', ({ payload }) => {
      switch (payload.event) {
        case 'signInWithRedirect':
          loadUser();
          break;
        case 'signInWithRedirect_failure':
          setError('Sign-in failed. Please try again.');
          break;
        case 'signedOut':
          setUser(null);
          break;
        default:
      }
    });
    return stop;
  }, []);

  if (loading) return <div className="page"><p className="muted">Loading…</p></div>;

  return user
    ? <Home user={user} onSignOut={() => signOut()} />
    : <Login error={error} />;
}
