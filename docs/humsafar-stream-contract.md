# Humsafar chat stream contract (v1, AG-UI events)

The events `POST /api/chat` streams to the UI. They are a subset of the
[AG-UI protocol](https://docs.ag-ui.com/concepts/events)'s events, with AG-UI's event types and
field names, plus two Humsafar `CUSTOM` events. Anthropic, Bedrock or any other model provider
is translated into these events on the server, and nothing in them names a provider, a model or
a provider's own event types. Switching providers must not change a single line of UI code.

Python definitions: `backend/humsafar-ai/src/app/modules/agent/events.py`.

## Transport

- Response: `200`, `Content-Type: text/event-stream`, `Cache-Control: no-cache`,
  `X-Humsafar-Contract: 1`.
- Each event is one SSE frame with a single `data:` line of JSON, as AG-UI's own encoder writes
  it. Field names are camelCase.

  ```
  data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"m_3f9a","delta":"Hello","timestamp":1797148800123}

  ```

- Keep-alive is an SSE comment line (`: ping`), sent after 15 seconds without an event (the
  model thinking, a slow tool), and again every 15 seconds while the silence lasts. That keeps
  CloudFront (30-second origin response timeout by default) from cutting the stream. SSE parsers
  drop comment lines, so it never reaches UI code.
- Errors found **before** streaming starts are ordinary HTTP errors with a JSON body:
  `401` (not signed in), `404` (conversation not found), `422` (invalid request). Once the `200`
  is sent, every problem is reported **inside** the stream as `RUN_ERROR`.

## Base fields (every event)

| Field | Required | Meaning |
|---|---|---|
| `type` | yes | Event type, below. |
| `timestamp` | yes here (optional in AG-UI) | Milliseconds since the Unix epoch. |

## Events

| Humsafar meaning | AG-UI event |
|---|---|
| reply starts | `RUN_STARTED` |
| a paragraph of reply text | `TEXT_MESSAGE_START` → `TEXT_MESSAGE_CONTENT`* → `TEXT_MESSAGE_END` |
| "Reflecting…" | `REASONING_START` → `REASONING_END` |
| "Searching your past conversations…" | `TOOL_CALL_START` → `TOOL_CALL_END` |
| a component inside the reply | `ACTIVITY_SNAPSHOT` |
| discard something already shown | `CUSTOM` `humsafar.retract` |
| reply ends normally | `RUN_FINISHED` |
| reply ends with an error | `RUN_ERROR` |

### `RUN_STARTED`: always first, exactly once

```json
{"type":"RUN_STARTED","threadId":"c1a2448a838b9f3a1c7e","runId":"r_8c41d2e07b5a","timestamp":1797148800001}
```

| Field | Meaning |
|---|---|
| `threadId` | The conversation ID. For a new conversation the UI stores it and sends it with the next message. |
| `runId` | A new ID for this reply. Used only for logs and support. |

### `TEXT_MESSAGE_START` / `TEXT_MESSAGE_CONTENT` / `TEXT_MESSAGE_END`: reply text

```json
{"type":"TEXT_MESSAGE_START","messageId":"m_3f9a","role":"assistant","timestamp":…}
{"type":"TEXT_MESSAGE_CONTENT","messageId":"m_3f9a","delta":"That sounds like","timestamp":…}
{"type":"TEXT_MESSAGE_CONTENT","messageId":"m_3f9a","delta":" a lot to carry.","timestamp":…}
{"type":"TEXT_MESSAGE_END","messageId":"m_3f9a","timestamp":…}
```

| Field | Meaning |
|---|---|
| `messageId` | Identifies one paragraph (block) of the reply. |
| `role` | Always `"assistant"`. |
| `delta` | Text to **append**. Never empty. Markdown. |

One reply can contain several text messages, for example text before and after a tool call. The
server never adds `"\n\n"` separators.

### `REASONING_START` / `REASONING_END`: Humsafar is thinking

```json
{"type":"REASONING_START","messageId":"m_77b0","timestamp":…}
{"type":"REASONING_END","messageId":"m_77b0","timestamp":…}
```

The UI shows its own indicator ("Reflecting…") between the two. Humsafar never sends reasoning
text, so `REASONING_MESSAGE_*` events are not used.

### `TOOL_CALL_START` / `TOOL_CALL_END`: Humsafar is using a tool

```json
{"type":"TOOL_CALL_START","toolCallId":"t_51ce","toolCallName":"search_conversations","timestamp":…}
{"type":"TOOL_CALL_END","toolCallId":"t_51ce","timestamp":…}
```

The UI shows a label for `toolCallName` until `TOOL_CALL_END`:

| `toolCallName` | Label |
|---|---|
| `list_conversations` | Looking through your conversations… |
| `search_conversations` | Searching your past conversations… |
| `get_conversation` | Reading that conversation… |
| anything else | Working on it… |

Tool arguments and raw tool results stay on the server, so `TOOL_CALL_ARGS` and
`TOOL_CALL_RESULT` are not sent. What the person should see arrives as an `ACTIVITY_SNAPSHOT`.

### `ACTIVITY_SNAPSHOT`: a component inside the reply

```json
{"type":"ACTIVITY_SNAPSHOT","messageId":"m_a102","activityType":"conversation_list",
 "content":{"heading":"Your recent conversations","conversations":[…]},"timestamp":…}
```

| Field | Meaning |
|---|---|
| `messageId` | Its place in the reply, like a text message. |
| `activityType` | Component name (list below). |
| `content` | Props for that component. |

| `activityType` | `content` |
|---|---|
| `conversation_list` | `{heading: string, conversations: [{id, title, created_at, updated_at, message_count, snippet?}]}` |

The UI ignores activity types it doesn't know.

### `CUSTOM` `humsafar.retract`: discard a message already shown

```json
{"type":"CUSTOM","name":"humsafar.retract","value":{"messageId":"m_c9e1"},"timestamp":…}
```

The UI removes everything it rendered for `messageId`. Used when the model declines partway
through a reply or the server falls back to another model, so text that was streamed but will
not be saved disappears. What replaces it arrives as a new message. AG-UI has no event for this,
so it is a `CUSTOM` event.

### `SUBAGENT_STARTED` / `SUBAGENT_FINISHED` / `SUBAGENT_ERROR`: a subagent's progress

```json
{"type":"SUBAGENT_STARTED","subagentRunId":"r_5d1e","name":"memory",
 "description":"Finds what the person said in past conversations.","parentToolCallId":"t_01","timestamp":…}
{"type":"SUBAGENT_FINISHED","subagentRunId":"r_5d1e","outcome":{"type":"success"},"timestamp":…}
{"type":"SUBAGENT_ERROR","subagentRunId":"r_5d1e","message":"memory could not finish","code":"unavailable","timestamp":…}
```

AG-UI's subagent events (documented as `SubagentStarted`, `SubagentFinished`, `SubagentError`;
the wire names here follow AG-UI's SCREAMING_CASE convention, to be checked against the AG-UI
SDK's `EventType` before a client depends on them).

| Field | Meaning |
|---|---|
| `subagentRunId` | The subagent's run. |
| `name`, `description` | Which subagent; the UI may show it ("Looking through your past conversations…"). |
| `parentToolCallId` | The `TOOL_CALL_START` that started it (delegation). |
| `parentSubagentRunId` | Set when a subagent started another subagent. |

- **Delegation:** `SUBAGENT_STARTED` … `SUBAGENT_FINISHED` or `SUBAGENT_ERROR` arrive inside
  the parent's tool call. The subagent sends no text to the UI; the parent writes the reply.
  After `SUBAGENT_ERROR` the parent carries on without that subagent.
- **Handoff:** the subagent replies to the person. Its events carry `subagentRunId`; an event
  without it belongs to Humsafar.
- `SUBAGENT_FINISHED` never carries `result`: what a subagent found goes to the parent agent.

### `RUN_FINISHED`: the reply ended, last event

```json
{"type":"RUN_FINISHED","threadId":"c1a2448a838b9f3a1c7e","runId":"r_8c41d2e07b5a",
 "result":{"finish":"complete","title":"Feeling stuck at work"},"timestamp":…}
```

| Field | Meaning |
|---|---|
| `threadId`, `runId` | Same as in `RUN_STARTED`. |
| `result.finish` | `"complete"`, `"declined"` or `"truncated"`, below. |
| `result.title` | New conversation title if this turn set one, otherwise `null`. |

| `finish` | Meaning |
|---|---|
| `complete` | Reply finished normally. |
| `declined` | Humsafar would not answer (safety). The decline text is in the last text message. |
| `truncated` | Cut short by a length or tool-step limit. What was shown is saved. |

### `RUN_ERROR`: the reply failed, last event

```json
{"type":"RUN_ERROR","message":"Humsafar couldn’t respond just now. Please try again.","code":"unavailable","timestamp":…}
```

| Field | Meaning |
|---|---|
| `message` | Safe to show to the person. Never contains provider or stack details. |
| `code` | `"unavailable"` (provider down, rate-limited or timed out: retrying may work), `"invalid_input"` (retrying the same message won't help), or `"internal"`. |

Text may already have arrived before the error. The UI discards that partial reply, which is
not saved either, so "Try again" starts clean.

**Retrying.** A failed turn leaves the person's message saved without a reply. "Try again" sends
the same message with the same `conversation_id`; the server sees that it is the unanswered
message at the end of the conversation and reuses it instead of saving it twice. Retrying makes
sense for `unavailable` and `internal`, not for `invalid_input`.

## Ordering guarantees

```
RUN_STARTED  (TEXT_MESSAGE_* | REASONING_* | TOOL_CALL_* | ACTIVITY_SNAPSHOT | CUSTOM | SUBAGENT_*)*  (RUN_FINISHED | RUN_ERROR)
```

`SUBAGENT_*` events are not START/END pairs in the sense of rule 2: during delegation they arrive
between a tool call's `TOOL_CALL_START` and `TOOL_CALL_END`. An `ACTIVITY_SNAPSHOT` a tool produces
also arrives there, before `TOOL_CALL_END`.

1. `RUN_STARTED` is first. Exactly one of `RUN_FINISHED` or `RUN_ERROR` is last, and nothing
   follows it.
2. Messages, reasoning and tool calls do not overlap: each `…_START` is closed by its `…_END`
   before the next one starts. The reply is the messages in the order they started.
3. A retracted message never receives more events.
4. A stream that ends with neither `RUN_FINISHED` nor `RUN_ERROR` (network drop) counts as
   `RUN_ERROR` with code `unavailable`: the partial reply is discarded (it was not saved) and the
   UI offers a retry.

## Versioning

- The contract version is the `X-Humsafar-Contract` response header.
- **Additive changes keep version 1**: more AG-UI event types, new optional fields, new
  `activityType` or `CUSTOM` names, new `finish` or `code` values. The UI must therefore ignore
  unknown event types, unknown fields, unknown activity types and unknown `CUSTOM` names, and
  treat an unknown `finish` as `complete`.
- **Breaking changes bump the version**: renaming or removing a field or event, or changing a
  meaning. The server serves the old version until the UI has moved.

## Not used from AG-UI (yet)

`TEXT_MESSAGE_CHUNK`, `TOOL_CALL_ARGS`, `TOOL_CALL_RESULT`, `TOOL_CALL_CHUNK`,
`REASONING_MESSAGE_*`, `REASONING_ENCRYPTED_VALUE`, `STEP_*`, `STATE_SNAPSHOT`, `STATE_DELTA`,
`MESSAGES_SNAPSHOT`, `ACTIVITY_DELTA`, `RAW`, and interrupts
(`RUN_FINISHED.outcome`). The request body is also Humsafar's own (`{message, conversation_id,
name}`), not AG-UI's `RunAgentInput`, so a stock AG-UI client can read this stream but can't
start it without a small adapter.

## Provider mapping (server side only)

How each backend is translated. The UI never sees the left-hand columns.

| Humsafar event | Anthropic Messages streaming | Bedrock `ConverseStream` |
|---|---|---|
| `RUN_STARTED` | before the first model call | same |
| `REASONING_START` / `END` | `thinking` block start / stop | `reasoningContent` deltas begin / end |
| `TOOL_CALL_START` / `END` | around the server running a `tool_use` block | around the server running a `toolUse` block |
| `TEXT_MESSAGE_*` | `text` block start, `text_delta`, block stop | `contentBlockDelta.delta.text`, block stop |
| `ACTIVITY_SNAPSHOT` | built from a tool the server ran | same |
| `humsafar.retract` | `stop_reason: "refusal"` / server-side fallback | `stopReason: "guardrail_intervened"` / `"content_filtered"` |
| `: ping` | server timer (Anthropic `ping` is **not** forwarded) | server timer |
| `RUN_ERROR` | `APIError`, overloaded, rate limit | `ThrottlingException`, `ModelStreamErrorException`, … |
| `RUN_FINISHED.result.finish` | `end_turn` → complete, `refusal` → declined, `max_tokens` → truncated | `end_turn` → complete, `guardrail_intervened` / `content_filtered` → declined, `max_tokens` → truncated |

Provider events with no Humsafar meaning (`message_start`, `message_delta` usage, `metadata`)
are consumed by the server and not forwarded. Token usage is logged on the server, not sent to
the UI.

## Example: a full turn with one tool call

```
RUN_STARTED           {threadId: "c19a…", runId: "r_8c41…"}
REASONING_START       {messageId: "m_1"}
REASONING_END         {messageId: "m_1"}
TEXT_MESSAGE_START    {messageId: "m_2", role: "assistant"}
TEXT_MESSAGE_CONTENT  {messageId: "m_2", delta: "Let me look back at what we talked about."}
TEXT_MESSAGE_END      {messageId: "m_2"}
TOOL_CALL_START       {toolCallId: "t_1", toolCallName: "search_conversations"}
ACTIVITY_SNAPSHOT     {messageId: "m_3", activityType: "conversation_list", content: {...}}
TOOL_CALL_END         {toolCallId: "t_1"}
TEXT_MESSAGE_START    {messageId: "m_4", role: "assistant"}
TEXT_MESSAGE_CONTENT  {messageId: "m_4", delta: "Last week you mentioned "}
TEXT_MESSAGE_CONTENT  {messageId: "m_4", delta: "feeling stretched thin at work."}
TEXT_MESSAGE_END      {messageId: "m_4"}
RUN_FINISHED          {threadId: "c19a…", runId: "r_8c41…", result: {finish: "complete", title: null}}
```
