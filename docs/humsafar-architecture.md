# Humsafar agent architecture

Status: **proposed**, partly built. Implemented so far: the UI stream contract
([humsafar-stream-contract.md](humsafar-stream-contract.md), `events.py`); in `backend_01`, the
layer-1 agent framework (`app/agent/core`: `Agent`, `RunContext`, `AgentResult`, `ModelAgent`,
delegate and handoff tools, `run_turn`) with Humsafar as one agent, and the layer-2 router with
Claude API and Bedrock adapters (`app/models`). Not yet: budget, parallel delegation (the sync
backend runs delegate calls one after another), the hold-back window. Names in code blocks are
the intended interfaces; the code may differ in detail (sync generators instead of async).

## Goals

1. **Provider independence.** Changing model provider (Anthropic, Bedrock, …) or model never
   changes the UI and rarely changes agent code.
2. **Real subagents.** A base agent can answer, delegate to subagents, or hand the conversation
   off, including parallel subagents.
3. **Resilience.** A model or provider outage is handled automatically when possible, and is
   visible to the user only when output they already saw has to change.
4. **Cost control.** Each turn has a budget, and every model call counts against it.
5. **One place per concern.** Each decision (persona, routing, failover, rendering) is made in
   exactly one layer.

## Layers

```
UI (React)
 │  stream contract: AG-UI events over SSE
 ▼
Layer 1: agents        base agent, subagents; later LangGraph graphs or Temporal workflows
 │  ModelRequest (task attributes)  →  ModelEvent stream (provider-neutral)
 ▼
Layer 2: model router  candidate choice, failover, circuit breaker, stickiness, budget
 │  provider-neutral request
 ▼
Layer 3: adapters      AnthropicModel, BedrockModel, …  (one provider's API ↔ neutral events)
```

| Layer | Owns | Must not know |
|---|---|---|
| UI | Rendering contract events | Agents, models, providers |
| 1: agents | Persona, delegation between subagents, tool loop, conversation persistence, UI events | Provider names, model IDs, retries, which models are up |
| 2: router | Which model serves a call, failover, circuit breaker, stickiness, budget enforcement | Persona, what tools mean, conversation storage, UI events |
| 3: adapters | One provider's API, auth and streaming format | Other providers, routing policy |

## Entry points

Humsafar has two kinds of front door. Both sit on the same layer-1 agents and domain services
(`Store`, goals, …) and the same per-user isolation, so neither duplicates business logic.

```
Web app ─────────┐
Chrome extension ┤
Obsidian plugin ─┼── Humsafar API (/api/chat SSE + REST) ──┐
VS Code plugin ──┘                                          ├──▶ Layer 1: agents + domain services ──▶ Layer 2 …
Claude / ChatGPT / Copilot ── MCP server (/mcp) ───────────┘
```

### Which one a new client uses

The deciding question is **whose chat interface and whose model the person is using**.

| | Humsafar API | MCP server |
|---|---|---|
| For | Clients we build: web app, Chrome extension, Obsidian and VS Code plugins, mobile | Third-party AI apps: Claude, ChatGPT, Copilot agent mode, other agents |
| Who renders the chat | Our client | The host app |
| Whose model answers | Humsafar (persona, safety, router) | The host's model; Humsafar supplies tools and data |
| Streaming | Stream contract, token by token | Tool results returned whole |
| Control over experience and safety | Full | Limited to what our tools return |

Default for any client we build is the **Humsafar API**. An MCP server is added only when people
want to reach Humsafar from inside another assistant.

### Humsafar API: our own clients

- **Shared client package.** API calls, SSE parsing and stream-contract handling (today in
  `frontend/src/humsafar.js`) move into one small package imported by every client.
- **Client identification.** Every request sends `X-Humsafar-Client: <client>/<version>`
  (for example `chrome-ext/1.3.0`) for logs, metrics and gradual rollouts.
- **Contract versions.** Extensions and plugins update slowly, so a breaking contract change
  ships as a new version and the server keeps serving the old one until clients have moved
  (see the stream contract's versioning rules).
- **One Cognito app client per platform**, each with its own redirect URIs, so a platform can be
  rate-limited or revoked on its own.

| Client | Auth | Notes |
|---|---|---|
| Web app | Cognito via Amplify | CORS must allow `x-humsafar-token` and `x-amz-content-sha256` |
| Chrome extension | Cognito Hosted UI with PKCE via `chrome.identity.launchWebAuthFlow`; tokens in `chrome.storage.session` where possible | CORS origin `chrome-extension://<extension-id>` |
| VS Code plugin | VS Code `AuthenticationProvider` plus a URI handler for the OAuth redirect | Webview panel or a chat participant (`@humsafar`); webviews have their own origin for CORS |
| Obsidian plugin | Cognito Hosted UI with PKCE, redirect back through an `obsidian://` protocol handler | Streaming needs `fetch`, so CORS must allow the Obsidian origin; see Connection modes |

### MCP server: third-party AI apps

Exposes Humsafar to MCP-capable assistants over Streamable HTTP, built with the official Python
SDK and calling the same domain services as the API.

| MCP primitive | Examples |
|---|---|
| Tools | `search_my_conversations(query)`, `get_conversation(id)`, `list_goals()`, `add_journal_entry(text)` |
| Resources | A person's conversations and goals as readable documents |
| Prompts | "Weekly reflection", "Prepare for a hard conversation" |

Two designs, which can coexist:

1. **Data and actions only.** The host's model does the thinking; Humsafar supplies context.
2. **`ask_humsafar(message)` tool.** Runs the layer-1 agent and returns its final reply, so
   Humsafar's persona and safety rules apply inside the host app. The reply is returned whole,
   not streamed.

Requirements:

- **Auth:** MCP uses OAuth 2.1. The MCP server is the resource server and Cognito the
  authorization server. MCP clients expect discovery metadata and a way to register or identify
  themselves that Cognito may not provide out of the box, which may need a thin auth layer in
  front. To be confirmed against the current MCP authorization spec before building.
- **User isolation:** the token's `sub` maps to `USER#<sub>` exactly as in the API.
- **No token passthrough:** the incoming token is verified and never forwarded downstream.
- **Scopes:** start read-only (`conversations:read`); write scopes (`journal:write`) are added
  deliberately and separately.
- **Consent and control:** a consent screen naming the app and its access, a list of connected
  apps, and revocation.
- **Audit log** of every MCP access to a person's data, and **rate limits** per connected client.

Data read through MCP leaves Humsafar and falls under the host app's data terms. That makes
exposing conversations a product and privacy decision, not only a technical one.

(Humsafar *calling* external MCP servers, for example a calendar, is a different feature: an MCP
client inside layer 1's tool registry, not an entry point.)

## Layer 1: agents

### Interface

Every agent, base or sub, implements the same interface, so agents compose: a subagent can
itself delegate, which gives a tree or DAG of work.

```python
@dataclass
class RunContext:
    user: User                  # the signed-in person; subagents only ever see this user's data
    thread_id: str              # conversation ID
    run_id: str
    parent_run_id: str | None   # set for subagents
    depth: int                  # recursion guard
    budget: Budget              # shared by the whole turn (see Budget)
    trace_id: str

@dataclass
class AgentResult:              # what a subagent hands back to its parent
    text: str
    data: dict | None = None
    outcome: Literal["success", "declined", "error", "truncated"] = "success"

class Agent(ABC):
    name: str
    description: str            # the parent's model reads this to decide routing

    @abstractmethod
    def run(self, task: str, ctx: RunContext) -> AsyncIterator[dict | AgentResult]:
        """Yield contract events while working; the last item is the AgentResult."""
```

The API route runs the top-level agent and passes its events through `events.to_sse()`. Which
agent is top-level is one line in the route.

### Delegation patterns

| | Orchestrator (delegate) | Handoff |
|---|---|---|
| Flow | Base agent delegates tasks, collects results, writes the reply | Base agent transfers control; the subagent replies to the user |
| Who streams text to the UI | Only the base agent | The subagent |
| Parallel | Yes | No (one owner at a time) |
| Humsafar examples | `memory` (search past conversations), `goals` (read or update goals) | `crisis` (strict, mostly scripted support with helplines) |

**How the base agent decides.** Each subagent is exposed to the base agent's model as a tool
built from its `name` and `description`:

| Tool | Effect |
|---|---|
| `delegate_<name>(task)` | Run the subagent; its `AgentResult` becomes the tool result; the base agent continues |
| `handoff_<name>(task)` | The base agent stops; the subagent streams the rest of the reply |
| no tool call | The base agent answers itself |

Several `delegate_*` calls in one model turn run in parallel (`asyncio.TaskGroup`). Fixed
multi-step workflows with dependencies can use a planner that outputs
`[{id, agent, task, depends_on}]` and an executor that runs it in dependency order. Start with
model-driven delegation and add explicit plans only for repeatable workflows.

### What the UI sees

Subagent progress uses AG-UI's subagent events (`SubagentStarted`, `SubagentFinished`,
`SubagentError`, with `subagentRunId`, `name`, `parentToolCallId`).

- **Orchestrator mode:** subagents send no text to the UI, only subagent progress events. The
  stream contract's rule that messages never overlap still holds with parallel subagents.
- **Handoff mode:** the subagent's text messages go to the UI, tagged with its `subagentRunId`.

Adding these events to the stream contract is an additive change (contract version stays 1).

### Persistence

Only the user-facing transcript is stored in the conversation `Store` (plain user and assistant
text, plus which model served each reply). Subagent tasks, results and tool calls go to traces
and logs, not conversation history, so the next turn's history contains only what the person saw.

A neutral, provider-free transcript is what lets any model continue any conversation (see
Failover).

### LangGraph and Temporal

Both are implementations inside layer 1, behind the same `Agent` interface.

- **LangGraph** when an agent's flow needs branching, pauses for user input or multi-agent
  patterns. Its streamed output is translated into contract events. Model calls from graph nodes
  must go through the router (wrap the router as a LangChain chat model, or call it directly),
  not through LangChain's own provider wrappers, so failover and policy stay in one place.
- **Temporal** (or AWS Step Functions) when runs are long, scheduled or must survive crashes:
  multi-day programs, scheduled check-ins, background jobs. The orchestrator becomes a workflow,
  subagents become child workflows, and model and tool calls become activities. Temporal does
  not stream tokens: activities publish contract events to a channel (for example Redis or
  AppSync) that the SSE endpoint relays.
- If both are used, Temporal is the outer business process and LangGraph an inner step. Don't
  let both own the same run's state.

## Layer 2: model router

### Request: describe the task, don't name a model

Layer 1 never names a model. It describes what the call needs, and the router chooses.

```python
@dataclass
class ModelRequest:
    system: list
    messages: list                     # neutral format
    tools: list | None = None
    # hard constraints: never broken
    tier: Literal["deep", "standard", "light"] = "standard"
    needs: set[str] = field(default_factory=set)        # "tools", "thinking", "vision", "long_context"
    data_class: Literal["sensitive", "general"] = "sensitive"   # which providers are allowed
    # preferences: followed when possible
    prefer_family: str | None = None   # e.g. "claude", to keep the persona consistent
    max_latency_ms: int | None = None
    sticky_key: str | None = None      # conversation ID: stickiness and prompt-cache reuse
    allow_downgrade: bool = False      # may a cheaper tier be used when the budget is low
```

| Caller | Typical request |
|---|---|
| Main chat | `tier="deep", prefer_family="claude", sticky_key=conversation_id` |
| Conversation title | `tier="light"` |
| `memory` subagent | `tier="standard"` |

### Policy

The router owns a policy table mapping tiers to ordered candidates. Changing or upgrading a
model is a config change.

```python
POLICY = {
    "deep":     ["anthropic:opus",   "bedrock:opus",   "anthropic:sonnet"],
    "standard": ["anthropic:sonnet", "bedrock:sonnet", "anthropic:haiku"],
    "light":    ["anthropic:haiku",  "bedrock:haiku"],
}
```

For each call the router:

1. filters candidates by hard constraints (`needs`, `data_class`);
2. orders them by health (circuit breaker), stickiness, preference and cost;
3. sets `max_tokens` from the remaining budget;
4. tries them in order, as described under Failure handling.

### Response: neutral events

```python
ModelEvent = (
    TextDelta | ReasoningStarted | ToolUse | Declined
    | Finished(reason)       # "complete" | "length" | "budget"
    | Restarted(reason)      # switched model after output began: discard this attempt's text
    | Served(model_id)       # which model answered: for logs and storage, never the UI
)
# errors: ModelUnavailable (all candidates failed), BudgetExceeded (refused before calling)
```

Only these events and errors cross from the router to layer 1. Retries, circuit-breaker state,
provider error codes and which candidate failed stay in the router and go to logs and traces.

### Switching models within a conversation

Model APIs are stateless: every call already sends the system prompt and history. Switching
model between calls therefore costs no extra transfer. What it does cost:

- a prompt-cache miss on the new model;
- possibly different context limits, so history may need trimming differently;
- provider-specific content (signed thinking blocks, fallback blocks, tool-call ID formats)
  can't be sent across providers, which is why the stored transcript is neutral;
- a possible change in tone, so fallback models are tested with the same persona prompt.

So routing is **per model call**, not per conversation, and a failure never restarts the
conversation. To limit back-and-forth switching:

- **Circuit breaker:** after a candidate fails, skip it for a cooldown (30–60 s).
- **Sticky per conversation:** a conversation that failed over stays on the fallback until the
  cooldown ends, then returns to the primary at a turn boundary.

### Two kinds of routing

| | Availability failover | Capability or cost routing |
|---|---|---|
| Question | Who is up? | Who fits this task? |
| Decided by | Router (health) | Request attributes (`tier`, `needs`) plus router policy |
| Example | Anthropic down → Claude on Bedrock | Titles on a light model, chat on a deep one |

Provider-side mechanisms are used as well: Anthropic's server-side fallback for declined
requests, and Bedrock cross-region inference profiles for regional capacity.

## Failure handling

**Rule:** the router handles what it can fix without anyone noticing. Anything that changes
what the agent or the person has already seen, or what the agent should do next, goes to layer 1
as a typed event or error. Layer 1 decides what the person experiences.

### Availability

| When it fails | Handled by | What happens |
|---|---|---|
| Before the first token (connect error, 429, overloaded, timeout) | Router only | Next candidate; layer 1 sees a normal stream plus `Served` |
| After tokens were streamed | Router retries, layer 1 cleans up | Router restarts on the next candidate and emits `Restarted`; layer 1 drops that attempt's text and sends `humsafar.retract`; new text streams as a new message |
| All candidates failed | Layer 1 | Router raises `ModelUnavailable`. Base agent: `RUN_ERROR(code="unavailable")`. Subagent: `outcome="error"`, and the orchestrator carries on without it |
| During a tool loop | Router, for that call only | Completed rounds and executed tools are kept. Only the failed model call is retried. **The router never re-runs tools** |

Example, provider fails mid-reply:

```
Adapter(opus) ── tokens ──▶ Router ── TextDelta ──▶ Agent ── TEXT_MESSAGE_CONTENT ──▶ UI
Adapter(opus) ✗ connection reset
Router: open circuit for opus, call bedrock:opus with the same request
Router ── Restarted("unavailable") ──▶ Agent: drop partial text ── CUSTOM humsafar.retract ──▶ UI
Router ── Served("bedrock:opus"), TextDelta… ──▶ Agent ── TEXT_MESSAGE_START (new message)… ──▶ UI
```

Optional mitigation: a **hold-back window**, where the router buffers the first ~300 ms or ~20
tokens before passing them on, so most early failures stay invisible, at the cost of a slightly
later first word. Continuing a partial reply on a different model is avoided, because the
change of voice partway through a message is noticeable.

### Budget

Budget is policy, not a fault. The router never silently switches to a cheaper model partway
through a message, and never retries after a budget stop.

| When | Handled by | What happens |
|---|---|---|
| Before the call, budget nearly used | Router, within the request's limits | `allow_downgrade=True`: a cheaper candidate is used. Otherwise `BudgetExceeded` is raised before calling |
| During the stream | Prevented upfront | Remaining budget becomes the call's `max_tokens`, so the provider stops cleanly |
| Limit reached | Layer 1 | Router emits `Finished("budget")`. Base agent: `RUN_FINISHED` with `finish: "truncated"`. Orchestrator: composes a reply from the subagent results it has |

## Plans, quotas and connection modes

Humsafar is **freemium**: a free tier that costs us a known, bounded amount per user, and paid
tiers that unlock depth. Rule behind the design: **anything a free user can get without us,
they won't pay us for.** So the agent runs on our server for every tier, and plans gate what only
the server can do.

### Connection modes

How a client reaches a model. This decides who pays for the model, who enforces safety, and
whether there is anything left to sell.

| Mode | What it is | Fit for freemium |
|---|---|---|
| **Hosted API** | Client is a thin UI over `/api/chat`: web, mobile, Chrome, Obsidian and VS Code plugins | **Core.** We control cost, quotas, safety and features; upgrades ship in one place |
| User's Claude via MCP / skill | Claude Code or Claude Desktop runs the loop; Humsafar supplies persona and tools | **Funnel only.** Requires a Humsafar account; memory and insights stay behind paid plans |
| BYOK (harness inside the plugin) | Plugin runs the agent loop with the user's own API key | **Not offered.** Free forever for the user, persona prompt ships in the bundle, safety rules unenforceable |
| Plugin driving the user's Claude Code (e.g. via ACP) | Our UI, their local Claude Code and subscription | **Not offered** for distribution until Anthropic's terms on third-party use of subscriptions are confirmed |

Plugins for apps with no Claude support of their own (Obsidian, Chrome) are therefore thin
clients of the hosted API: same login, same quota, same stream contract, same shared client
package as the web app.

Obsidian notes:

- A plugin is TypeScript running in Obsidian (desktop and mobile).
- `requestUrl` bypasses CORS but doesn't stream; streaming needs `fetch`, so the API's CORS must
  allow the Obsidian origin (`app://obsidian.md`, plus mobile origins, to be confirmed).
- Optional, later: write a conversation or reflection into the vault as a markdown note, so the
  person keeps their own copy.

### Plans

Illustrative limits; final numbers come from measured cost per message (open question 8).

| | Free | Plus | Pro |
|---|---|---|---|
| Messages per day | ~10 | ~100 | Generous, with a hidden fair-use cap |
| Router tier for main chat | `standard` | `standard`, `deep` on request | `deep` |
| Memory | Recent conversations only (e.g. 7 days) | Full history and search | Full history and search |
| Weekly reflection, insights | Teaser | ✓ | ✓ |
| Plugins (Obsidian, VS Code, Chrome) | With the free daily limit | ✓ | ✓ |
| Voice | — | Limited | ✓ |
| Crisis support | **Always available, never blocked, never counted** | Same | Same |

Plans gate **depth** (memory, insights, voice, model tier) more than message count: people
upgrade because Humsafar knows them better, not because they hit a wall mid-conversation.

Users see messages per day, never credits or tokens. Cost is controlled internally (below).

### Where plans live

```
PK=USER#<sub>  SK=PLAN                plan, status, renews_at, provider_ref
PK=USER#<sub>  SK=USAGE#<yyyy-mm-dd>  messages, cost_micros               TTL ~35 days
PK=USER#<sub>  SK=LEDGER#<iso>#<id>   model, tokens_in, tokens_out, cost   internal metering
```

- **Payment provider** (Stripe, or Razorpay for UPI in India) is the source of truth. Its
  webhook updates the `PLAN` item; the API only ever reads `PLAN`, so it never knows the provider.
  Webhooks are verified by signature and applied idempotently.
- **Mobile app stores** need in-app purchases for digital subscriptions; the store's server
  notifications update the same `PLAN` item.
- A missing or lapsed `PLAN` means **free**.

### Enforcement per turn

1. **Abuse limit first** (per IP, per device, per account, short window), separate from quotas.
   It protects the service, not the business model, and applies to every plan.
2. **Crisis check.** If the message looks like a crisis, skip quota checks entirely.
3. **Reserve quota:** atomic `ADD messages 1` on today's `USAGE` item, conditional on
   `messages < limit`. If the condition fails, end the run with a friendly
   `RUN_FINISHED` (`finish: "declined"`, a quota reason) rather than `RUN_ERROR`.
4. **Run the turn.** `RunContext` carries the plan; the top-level agent turns it into the per-turn
   budget and router tier. The router enforces the budget as described under Budget.
5. **Settle:** add actual cost to `USAGE` and write a `LEDGER` entry from `Served` and token counts.
   If the turn failed with `RUN_ERROR`, **refund** the reserved message.

The quota-reached reply is gentle and gives the choice ("We can pick this up tomorrow, or
upgrade to keep going"), and is never shown in response to a crisis message.

### Keeping the free tier cheap

| Control | Where |
|---|---|
| Free plan maps to a cheaper router tier, shorter history window and lower output cap | Layer 1 sets `ModelRequest` from the plan; router policy |
| Per-message cost ceiling, so the worst case per day is known | Per-turn budget, enforced by the router |
| Prompt caching of persona and system prompt (identical for every user) | Layer 3 adapter |
| Abuse limits, verified email, device limits on sign-up | API and Cognito |
| Daily spend cap on the whole free pool: over it, free users move to a lighter tier before anything is refused | Router policy, alarm on `USAGE` totals |
| Fair-use cap on the top plan, invisible to normal use | Same `USAGE` check with a higher limit |

### Upgrade moments

- Daily limit reached (never on a crisis message).
- Asking about something older than the free memory window: answer from what is available and
  mention that Plus keeps everything.
- The weekly reflection, shown to free users as a short teaser.

## Cross-cutting concerns

| Concern | Where it lives |
|---|---|
| **Tracing** | One `trace_id` per turn, from the API request through agents, subagents, router and adapter |
| **Budget** | Created per turn by the top-level agent, shared by all subagents, enforced by the router on every call |
| **Safety** | Layer 1 decides what to tell the person after a refusal; providers' own safety features stay in layer 3; every subagent carries safety instructions, not only the base agent |
| **Data handling** | Layer 1 sets `data_class`; the router only sends sensitive content to providers covered by the same data-processing terms, retention settings and privacy policy |
| **Limits** | Maximum subagent depth and fan-out per turn, plus per-call timeouts |
| **User isolation** | `RunContext.user` is passed down unchanged; no agent or tool reads another user's data |

## Decisions

| Decision | Choice | Reason |
|---|---|---|
| UI contract | AG-UI events subset | Provider-neutral, open protocol, room for subagents and voice later |
| Agent framework | Hand-written `Agent` classes first | The current flow is a simple tool loop; LangGraph adds value only with branching, pauses or multiple agents |
| Durable execution | None yet | Turns take seconds and the user can retry; add Temporal or Step Functions for long-running or scheduled work |
| Routing granularity | Per model call, sticky per conversation | History is resent on every call anyway; no restarts on failure |
| Model selection | Task attributes, never model names, in agent code | Upgrades and failover without changing agents |
| Clients we build (web, extension, VS Code) | Humsafar API, not MCP | Our persona, safety and streaming experience; one shared client package |
| Third-party AI apps | MCP server, later and only on demand | Their model answers; exposing personal data needs consent, scopes and audit |
| Business model | Freemium; agent hosted for every plan | Plans gate depth (memory, insights, voice, model tier); bounded cost per free user |
| Apps without Claude support (Obsidian, Chrome) | Thin client of the hosted API | Same quota, safety and contract everywhere; no BYOK, which would leave nothing to sell |
| Crisis messages | Never blocked, never counted against quota | Safety outranks the business model |

## Open questions

1. Which fallback providers are approved for sensitive conversations (data terms, retention, region)?
2. Budget sizes per turn and per user per day, and whether downgrading is ever acceptable for the main chat.
3. Hold-back window: is a slightly later first word worth fewer visible retractions?
4. Should subagents be visible to the person ("Looking through your past conversations…") or only as a generic status?
5. Where circuit-breaker state lives across Lambda instances: per instance, or shared (for example DynamoDB or ElastiCache)?
6. Can Cognito meet MCP's OAuth requirements directly, or does the MCP server need an auth layer in front?
7. Which data, if any, should third-party AI apps be able to read through MCP?
8. Plan limits and prices: measured cost per message on each tier, free daily limit, free memory window.
9. Payment providers: Stripe, Razorpay or both; app-store purchases for mobile.
10. How crisis messages are detected before the quota check (classifier, rules, or both), and how often it misses.
11. Is a subscription-backed mode (user's own Claude Code via ACP) allowed under Anthropic's terms, and is it ever worth offering?

## Build order

1. `Agent`, `RunContext`, `AgentResult`; move the mock onto them.
2. Layer 3 adapter for Anthropic and layer 2 router with one candidate per tier, plus `Served` and
   `Finished` events.
3. `HumsafarAgent` with the tool loop on top of the router; persistence through `Store`.
4. Failover: second candidate, circuit breaker, `Restarted` → `humsafar.retract`.
5. Budget: per-turn budget, `max_tokens` from remaining budget, `BudgetExceeded`.
6. Subagents: delegate tools, `SUBAGENT_*` events in the contract, parallel execution.
7. Bedrock adapter as the second provider.
8. Plans: `PLAN` and `USAGE` items, abuse limit, quota reserve/settle/refund, plan → tier and budget.
9. Payments: provider webhook → `PLAN`, upgrade screens in the web app.
10. Obsidian plugin as a thin client using the shared client package.
