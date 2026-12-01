import { fetchAuthSession } from 'aws-amplify/auth';

// Base URL of the Humsafar API (API Gateway), e.g. https://api.thefulllife.in
// Contract: POST {base}/chat
//   headers: Authorization: Bearer <Cognito access token>
//   body:    { messages: [{ role: 'user' | 'assistant', content: string }, ...] }
//   200:     { reply: string }
const API = (import.meta.env.VITE_HUMSAFAR_API_URL || '').replace(/\/+$/, '');

export const humsafarConnected = Boolean(API);

export async function askHumsafar(messages, signal) {
  if (!API) {
    await new Promise((r) => setTimeout(r, 700));
    return "I'm not connected yet — my backend is still being set up. Check back soon.";
  }

  const { tokens } = await fetchAuthSession();
  if (!tokens?.accessToken) throw new Error('Your session has expired. Please sign in again.');

  const res = await fetch(`${API}/chat`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${tokens.accessToken.toString()}`,
    },
    body: JSON.stringify({
      messages: messages.map(({ role, content }) => ({ role, content })),
    }),
    signal,
  });

  if (res.status === 401) throw new Error('Your session has expired. Please sign in again.');
  if (!res.ok) throw new Error('Humsafar couldn’t respond just now.');

  const data = await res.json();
  if (typeof data.reply !== 'string') throw new Error('Humsafar sent an unexpected response.');
  return data.reply;
}
