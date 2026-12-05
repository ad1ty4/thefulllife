import { fetchAuthSession } from 'aws-amplify/auth';

// Base URL of the Humsafar API, e.g. https://app.thefulllife.in/api (CloudFront → Lambda Function URL).
// Contract: POST {base}/chat
//   headers: x-humsafar-token:     <Cognito access token>
//            x-amz-content-sha256: <hex SHA-256 of the exact body bytes>  (required by CloudFront OAC → Lambda)
//   body:    { message: string, conversation_id?: string }
//   200:     text/event-stream in the Anthropic Messages API event format:
//            message_start, content_block_start, content_block_delta (text_delta),
//            content_block_stop, message_delta, message_stop, ping, error
const API = (import.meta.env.VITE_HUMSAFAR_API_URL || '').replace(/\/+$/, '');

export const humsafarConnected = Boolean(API);

const EXPIRED = 'Your session has expired. Please sign in again.';
const UNAVAILABLE = 'Humsafar couldn’t respond just now.';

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
 * onText(chunk) is called for every text delta as it arrives.
 * Resolves with { text, stopReason } once message_stop arrives.
 */
export async function streamHumsafar({ message, conversationId, onText, signal }) {
  if (!API) {
    const reply = "I'm not connected yet — my backend is still being set up. Check back soon.";
    for (const word of reply.split(/(?=\s)/)) {
      await new Promise((r) => setTimeout(r, 40));
      onText(word);
    }
    return { text: reply, stopReason: 'end_turn' };
  }

  const { tokens } = await fetchAuthSession();
  if (!tokens?.accessToken) throw new Error(EXPIRED);

  const body = JSON.stringify({ message, ...(conversationId ? { conversation_id: conversationId } : {}) });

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

  if (res.status === 401) throw new Error(EXPIRED);
  if (!res.ok || !res.body) throw new Error(UNAVAILABLE);

  let text = '';
  let stopReason = null;

  for await (const { data } of readSSE(res.body)) {
    let ev;
    try {
      ev = JSON.parse(data);
    } catch {
      continue;
    }
    switch (ev.type) {
      case 'content_block_delta':
        if (ev.delta?.type === 'text_delta' && ev.delta.text) {
          text += ev.delta.text;
          onText(ev.delta.text);
        }
        break;
      case 'message_delta':
        stopReason = ev.delta?.stop_reason ?? stopReason;
        break;
      case 'message_stop':
        return { text, stopReason };
      case 'error':
        throw new Error(ev.error?.message || UNAVAILABLE);
      default: // message_start, content_block_start/stop, ping, other delta types
    }
  }

  // Stream closed without message_stop: the connection dropped mid-reply.
  throw new Error(UNAVAILABLE);
}
