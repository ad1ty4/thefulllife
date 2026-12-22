import { useEffect, useRef, useState } from 'react';
import { streamHumsafar, humsafarConnected } from './humsafar';
import { useIdleTimeout, IDLE_TIMEOUT_MINUTES } from './useIdleTimeout';

export const SIGNOUT_REASON_KEY = 'tfl:signOutReason';

let nextId = 1;
const msg = (role, content) => ({ id: nextId++, role, content });

export default function Home({ user, onSignOut }) {
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState('');
  const [thinking, setThinking] = useState(false); // waiting for the first word
  const [busy, setBusy] = useState(false); // a reply is streaming
  const [error, setError] = useState(null); // { message, retryable }
  const [status, setStatus] = useState(null); // "Searching your past conversations…" etc.
  const conversationRef = useRef(null); // id of the conversation this chat is adding to
  const endRef = useRef(null);
  const inputRef = useRef(null);
  const abortRef = useRef(null);

  const firstName = user.name.split(' ')[0];

  const { warning, stayActive } = useIdleTimeout({
    timeoutMs: IDLE_TIMEOUT_MINUTES * 60_000,
    warnMs: 60_000,
    onIdle: () => {
      sessionStorage.setItem(SIGNOUT_REASON_KEY, 'idle');
      onSignOut();
    },
  });

  useEffect(() => () => abortRef.current?.abort(), []);
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }); }, [messages, thinking, error]);
  useEffect(() => { inputRef.current?.focus(); }, []);

  // Grow the textarea with its content, up to the CSS max-height.
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${el.scrollHeight}px`;
  }, [draft]);

  async function respond(history) {
    const lastUser = [...history].reverse().find((m) => m.role === 'user');
    if (!lastUser) return;
    setBusy(true);
    setThinking(true);
    setError(null);
    const controller = new AbortController();
    abortRef.current = controller;
    const reply = msg('assistant', '');
    let started = false;
    try {
      await streamHumsafar({
        message: lastUser.content,
        conversationId: conversationRef.current,
        name: user.name,
        signal: controller.signal,
        onConversation: (id) => { conversationRef.current = id; },
        onStatus: setStatus,
        onText: (text) => {
          if (!text) {
            // Everything shown so far was retracted (model switch, decline): back to the typing
            // dots until the replacement text arrives, instead of an empty bubble.
            if (started) {
              started = false;
              setMessages((m) => m.filter((x) => x.id !== reply.id));
              setThinking(true);
            }
            return;
          }
          if (!started) {
            started = true;
            setThinking(false); // swap the typing dots for the growing reply
            setMessages((m) => [...m, { ...reply, content: text }]);
          } else {
            setMessages((m) => m.map((x) => (x.id === reply.id ? { ...x, content: text } : x)));
          }
        },
      });
    } catch (e) {
      // Drop a half-finished reply so "Try again" starts clean.
      setMessages((m) => m.filter((x) => x.id !== reply.id));
      if (e.name !== 'AbortError') {
        // The conversation is gone: the next message starts a new one (the message says so).
        if (e.code === 'not_found') conversationRef.current = null;
        setError({ message: e.message || 'Something went wrong.', retryable: e.retryable !== false });
      }
    } finally {
      setThinking(false);
      setStatus(null);
      setBusy(false);
      inputRef.current?.focus();
    }
  }

  function send(e) {
    e?.preventDefault();
    const text = draft.trim();
    if (!text || busy) return;
    const history = [...messages, msg('user', text)];
    setMessages(history);
    setDraft('');
    respond(history);
  }

  function onKeyDown(e) {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) send(e);
  }

  const empty = messages.length === 0;

  return (
    <div className="home">
      <header className="topbar">
        <span className="brand">The Full Life</span>
        <div className="account">
          <span className="who" title={user.email}>{user.name}</span>
          <button className="link" onClick={onSignOut}>Sign out</button>
        </div>
      </header>

      {warning && (
        <div className="idle-banner" role="status">
          <span>You’ll be signed out in about a minute for inactivity.</span>
          <button className="link" onClick={stayActive}>Stay signed in</button>
        </div>
      )}

      <main className={`chat ${empty ? 'chat-empty' : ''}`}>
        {empty ? (
          <div className="welcome">
            <h1 className="display">Hello, {firstName}.</h1>
            <p className="lede">I’m Humsafar. What’s on your mind today?</p>
            {!humsafarConnected && <p className="notice">Preview mode — Humsafar isn’t connected yet.</p>}
          </div>
        ) : (
          <ol className="thread" aria-live="polite">
            {messages.map((m) => (
              <li key={m.id} className={`turn ${m.role}`}>
                {m.role === 'assistant' && <span className="speaker">Humsafar</span>}
                <div className="bubble">{m.content}</div>
              </li>
            ))}
            {(thinking || status) && (
              <li className="turn assistant">
                {thinking && <span className="speaker">Humsafar</span>}
                <div className="typing" aria-label={status || 'Humsafar is typing'}>
                  <i /><i /><i />
                  {status && <span className="typing-label">{status}</span>}
                </div>
              </li>
            )}
            {error && (
              <li className="turn-error" role="alert">
                {error.message}
                {error.retryable && (
                  <>{' '}<button className="link" onClick={() => respond(messages)}>Try again</button></>
                )}
              </li>
            )}
            <li ref={endRef} aria-hidden="true" />
          </ol>
        )}

        <form className="composer" onSubmit={send}>
          <textarea
            ref={inputRef}
            rows={1}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={onKeyDown}
            placeholder="Message Humsafar"
            aria-label="Message Humsafar"
            maxLength={4000}
          />
          <button className="send" type="submit" disabled={!draft.trim() || busy} aria-label="Send">
            <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
              <path d="M12 19V5M5 12l7-7 7 7" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
        </form>
        <p className="hint">Enter to send · Shift + Enter for a new line</p>
      </main>
    </div>
  );
}
