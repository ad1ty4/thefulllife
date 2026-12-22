import { fetchAuthSession } from 'aws-amplify/auth';

// Base URL of the Humsafar API, e.g. https://app.thefulllife.in/api (CloudFront → Lambda Function URL).
// Contract: POST {base}/chat
//   headers: x-humsafar-token:     <Cognito access token>
//            x-amz-content-sha256: <hex SHA-256 of the exact body bytes>  (required by CloudFront OAC → Lambda)
//   body:    { message: string, conversation_id?: string, name?: string }
//   200:     text/event-stream of AG-UI events, as defined in docs/humsafar-stream-contract.md:
//            RUN_STARTED, TEXT_MESSAGE_START/CONTENT/END, REASONING_START/END,
//            TOOL_CALL_START/END, ACTIVITY_SNAPSHOT, CUSTOM (humsafar.retract),
//            then RUN_FINISHED or RUN_ERROR. Unknown events are ignored.
const API = (import.meta.env.VITE_HUMSAFAR_API_URL || '').replace(/\/+$/, '');

export const humsafarConnected = Boolean(API);

const EXPIRED = 'Your session has expired. Please sign in again.';
const UNAVAILABLE = 'Humsafar couldn’t respond just now.';
const NOT_FOUND = 'This conversation is no longer available. Your next message will start a new one.';
const INVALID = 'Humsafar couldn’t take that message. Please change it and send it again.';

const FINISHES = new Set(['complete', 'declined', 'truncated']);

// An error the UI can show as is. `retryable`: sending the same message again may work.
// `code`: 'expired' | 'not_found' | 'invalid_input' | 'unavailable' | 'internal' (RUN_ERROR codes too).
export class HumsafarError extends Error {
  constructor(message, { code = 'unavailable', retryable = true } = {}) {
    super(message);
    this.name = 'HumsafarError';
    this.code = code;
    this.retryable = retryable;
  }
}

const REFLECTING = 'Reflecting…';
const TOOL_LABELS = {
  list_conversations: 'Looking through your conversations…',
  search_conversations: 'Searching your past conversations…',
  get_conversation: 'Reading that conversation…',
};
const toolLabel = (name) => TOOL_LABELS[name] || 'Working on it…';

async function sha256Hex(text) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

// Reads an SSE body and yields { event, data } for each frame.
async function* readSSE(body) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value.replace(/\r\n?/g, '\n');
    let end;
    while ((end = buffer.indexOf('\n\n')) !== -1) {
      const frame = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let event = 'message';
      const data = [];
      for (const line of frame.split('\n')) {
        if (line.startsWith(':')) continue; // SSE comment
        const colon = line.indexOf(':');
        const field = colon === -1 ? line : line.slice(0, colon);
        const val = colon === -1 ? '' : line.slice(colon + 1).replace(/^ /, '');
        if (field === 'event') event = val;
        else if (field === 'data') data.push(val);
      }
      if (data.length) yield { event, data: data.join('\n') };
    }
  }
}

/**
 * Sends one message and streams the reply.
 *
 * onConversation(id)  the conversation this reply belongs to (store it, send it next time)
 * onText(text)        the whole reply so far, every time it changes (a retract can shorten it)
 * onStatus(label)     what Humsafar is doing ("Searching…"), or null when it stops
 *
 * Resolves with { conversationId, text, finish, title } on RUN_FINISHED.
 * Throws a HumsafarError on RUN_ERROR, on HTTP errors, and if the stream ends without either.
 */
export async function streamHumsafar({
  message, conversationId, name, onConversation = () => {}, onText = () => {}, onStatus = () => {}, signal,
}) {
  if (!API) {
    const reply = "I'm not connected yet — my backend is still being set up. Check back soon.";
    let text = '';
    for (const word of reply.split(/(?=\s)/)) {
      await new Promise((r) => setTimeout(r, 40));
      onText((text += word));
    }
    return { conversationId: conversationId ?? null, text: reply, finish: 'complete', title: null };
  }

  const { tokens } = await fetchAuthSession();
  if (!tokens?.accessToken) throw new HumsafarError(EXPIRED, { code: 'expired', retryable: false });

  const body = JSON.stringify({
    message,
    ...(conversationId ? { conversation_id: conversationId } : {}),
    ...(name ? { name } : {}), // display name, so Humsafar can address the person
  });

  const res = await fetch(`${API}/chat`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      'x-humsafar-token': tokens.accessToken.toString(),
      'x-amz-content-sha256': await sha256Hex(body),
    },
    body, // must be exactly the bytes that were hashed
    signal,
  });

  if (res.status === 401) throw new HumsafarError(EXPIRED, { code: 'expired', retryable: false });
  if (res.status === 404) throw new HumsafarError(NOT_FOUND, { code: 'not_found', retryable: false });
  if (res.status === 422) throw new HumsafarError(INVALID, { code: 'invalid_input', retryable: false });
  if (!res.ok || !res.body) throw new HumsafarError(UNAVAILABLE);

  // The reply is an ordered list of text messages; blank lines between them.
  const order = [];
  const parts = new Map();
  const replyText = () => order.filter((id) => parts.get(id)).map((id) => parts.get(id)).join('\n\n');
  let threadId = conversationId ?? null;

  for await (const { data } of readSSE(res.body)) {
    let ev;
    try {
      ev = JSON.parse(data);
    } catch {
      continue;
    }
    switch (ev.type) {
      case 'RUN_STARTED':
        threadId = ev.threadId;
        onConversation(threadId);
        break;
      case 'TEXT_MESSAGE_START':
        if (!parts.has(ev.messageId)) order.push(ev.messageId);
        parts.set(ev.messageId, '');
        onStatus(null);
        break;
      case 'TEXT_MESSAGE_CONTENT':
        if (parts.has(ev.messageId) && ev.delta) {
          parts.set(ev.messageId, parts.get(ev.messageId) + ev.delta);
          onText(replyText());
        }
        break;
      case 'REASONING_START':
        onStatus(REFLECTING);
        break;
      case 'TOOL_CALL_START':
        onStatus(toolLabel(ev.toolCallName));
        break;
      case 'REASONING_END':
      case 'TOOL_CALL_END':
        onStatus(null);
        break;
      case 'CUSTOM':
        if (ev.name === 'humsafar.retract' && parts.has(ev.value?.messageId)) {
          parts.delete(ev.value.messageId);
          onText(replyText());
        }
        break;
      case 'RUN_FINISHED':
        onStatus(null);
        return {
          conversationId: ev.threadId ?? threadId,
          text: replyText(),
          finish: FINISHES.has(ev.result?.finish) ? ev.result.finish : 'complete', // unknown → complete
          title: ev.result?.title ?? null,
        };
      case 'RUN_ERROR':
        onStatus(null);
        // invalid_input: the same message would fail again (contract); anything else may work on retry.
        throw new HumsafarError(ev.message || UNAVAILABLE, {
          code: ev.code || 'internal', retryable: ev.code !== 'invalid_input',
        });
      default: // ACTIVITY_SNAPSHOT (no components rendered yet) and anything unknown
    }
  }

  // Stream closed without RUN_FINISHED / RUN_ERROR: the connection dropped mid-reply.
  throw new HumsafarError(UNAVAILABLE);
}
