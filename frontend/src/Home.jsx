export default function Home({ user, onSignOut }) {
  return (
    <div className="page">
      <div className="card">
        <h1>Welcome, {user.name}</h1>
        <p className="muted">Signed in as {user.email}</p>
        <button className="btn outline" onClick={onSignOut}>Sign out</button>
      </div>
    </div>
  );
}
