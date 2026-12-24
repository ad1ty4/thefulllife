"""Layer 2: the model router (docs/humsafar-architecture.md, "Layer 2" and "Failure handling").

Layer 1 describes the call (ModelRequest); the router picks a candidate for the tier and
handles what it can fix without anyone noticing:

- filters candidates by hard constraints (`needs`, `data_class`);
- orders them by health (circuit breaker), stickiness and `prefer_family`;
- fails over to the next candidate on a retryable error. Before the first token nobody
  notices; after it, the router yields `Restarted("unavailable")` so layer 1 can retract what was
  shown. The router never re-runs tools: it retries only the one model call.

Only neutral events cross to layer 1 (TextDelta, ReasoningStarted, Restarted, Served) plus the
ModelTurn as the stream's last item, or ModelError. Provider errors, retries and breaker state
stay here and go to logs. Not yet implemented: budget (`BudgetExceeded`, max_tokens from budget,
`allow_downgrade`) and the hold-back window.

Breaker and stickiness state is per process (one Lambda execution environment), which is enough
to stop hammering a failing provider; it is not shared across environments.
"""

import logging
import time
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from typing import cast, get_args

from opentelemetry import trace

from app.core.tracing import traced

from .adapters.base import ModelAdapter
from .types import (
    DataClass,
    ModelError,
    ModelEvent,
    ModelRequest,
    ModelTurn,
    ModelUnavailable,
    ProviderError,
    Restarted,
    Served,
    TextDelta,
    Tier,
)

log = logging.getLogger("humsafar.router")

COOLDOWN_SECONDS = (
    45.0  # circuit breaker: skip a failed candidate this long (doc: 30-60 s)
)


def _route_span_name(router: "ModelRouter", request: ModelRequest) -> str:
    return f"model.route {request.tier}"


class ModelRouter:
    def __init__(
        self,
        policy: Mapping[Tier, Sequence[ModelAdapter]],
        cooldown: float = COOLDOWN_SECONDS,
        clock=time.monotonic,
    ):
        self.policy = dict(policy)
        self.cooldown = cooldown
        self._clock = clock
        self._open_until: dict[str, float] = {}  # adapter name -> circuit open until
        self._sticky: dict[
            str, tuple[str, float]
        ] = {}  # sticky_key -> (adapter name, until)

    # ---------- candidate choice ----------

    def candidates(self, request: ModelRequest) -> list[ModelAdapter]:
        needs = set(request.needs) | ({"tools"} if request.tools else set())
        eligible = [
            a
            for a in self.policy.get(request.tier, [])
            if needs <= a.capabilities and request.data_class in a.data_classes
        ]
        if not eligible:
            return []
        now = self._clock()
        sticky = None
        if request.sticky_key:
            name, until = self._sticky.get(request.sticky_key, (None, 0.0))
            if until > now:
                sticky = name
            else:
                self._sticky.pop(
                    request.sticky_key, None
                )  # cooldown over: back to the primary

        def rank(item: tuple[int, ModelAdapter]):
            index, a = item
            return (
                self._open_until.get(a.name, 0.0) > now,  # healthy first
                a.name != sticky,  # then this conversation's fallback
                request.prefer_family is not None
                and a.model_family != request.prefer_family,
                index,  # then policy order (cost)
            )

        # Candidates with an open circuit stay at the end: a last resort beats no answer.
        return [a for _, a in sorted(enumerate(eligible), key=rank)]

    # ---------- calls ----------

    @traced(_route_span_name)
    async def stream(
        self, request: ModelRequest
    ) -> AsyncIterator[ModelEvent | ModelTurn]:
        """Yield neutral events while the serving model streams, then its ModelTurn as the last item.
        Raises ModelError when no candidate can serve the call."""
        candidates = self._checked(request)
        primary = candidates[0].name
        last: ProviderError | None = None
        for adapter in candidates:
            shown = False  # did this attempt stream anything layer 1 may have shown?
            turn: ModelTurn | None = None
            try:
                yield Served(adapter.name)
                async for item in adapter.stream(request):
                    if isinstance(item, ModelTurn):
                        turn = item
                    else:
                        shown = shown or isinstance(item, TextDelta)
                        yield item
            except ProviderError as e:
                self._failed(adapter, e)
                if shown:
                    yield Restarted("unavailable")
                if not e.retryable:
                    raise ModelError(str(e)) from e
                last = e
                continue
            if turn is None:
                raise ModelError(f"{adapter.name} ended its stream without a result")
            self._served(adapter, request, primary)
            turn.served_by = adapter.name
            trace.get_current_span().set_attribute("humsafar.served_by", adapter.name)
            yield turn
            return
        raise ModelUnavailable(
            f"all candidates failed for tier {request.tier}"
        ) from last

    @traced(_route_span_name)
    async def complete(self, request: ModelRequest) -> ModelTurn:
        """One non-streaming call with the same candidate choice and failover."""
        candidates = self._checked(request)
        primary = candidates[0].name
        last: ProviderError | None = None
        for adapter in candidates:
            try:
                turn = await adapter.complete(request)
            except ProviderError as e:
                self._failed(adapter, e)
                if not e.retryable:
                    raise ModelError(str(e)) from e
                last = e
                continue
            self._served(adapter, request, primary)
            turn.served_by = adapter.name
            trace.get_current_span().set_attribute("humsafar.served_by", adapter.name)
            return turn
        raise ModelUnavailable(
            f"all candidates failed for tier {request.tier}"
        ) from last

    # ---------- health ----------

    def _checked(self, request: ModelRequest) -> list[ModelAdapter]:
        candidates = self.candidates(request)
        trace.get_current_span().set_attributes(
            {
                "humsafar.tier": request.tier,
                "humsafar.data_class": request.data_class,
                "humsafar.candidates": [a.name for a in candidates],
                "humsafar.circuit_open": [
                    a.name
                    for a in candidates
                    if self._open_until.get(a.name, 0.0) > self._clock()
                ],
            }
        )
        if not candidates:
            raise ModelError(
                f"no candidate for tier={request.tier} needs={sorted(request.needs)} "
                f"data_class={request.data_class}"
            )
        return candidates

    def _failed(self, adapter: ModelAdapter, e: ProviderError) -> None:
        trace.get_current_span().add_event(
            "candidate_failed",
            {"candidate": adapter.name, "error": str(e), "retryable": e.retryable},
        )
        if e.retryable:
            self._open_until[adapter.name] = self._clock() + self.cooldown
            log.warning(
                "model candidate failed, circuit open for %.0fs: %s", self.cooldown, e
            )
        else:
            log.error("model request rejected (not retried): %s", e)

    def _served(
        self, adapter: ModelAdapter, request: ModelRequest, primary: str
    ) -> None:
        self._open_until.pop(adapter.name, None)
        if request.sticky_key and adapter.name != primary:
            # Failed over: keep this conversation on the fallback until the cooldown ends, then
            # return to the primary at a turn boundary (no flapping between models).
            self._sticky[request.sticky_key] = (
                adapter.name,
                self._clock() + self.cooldown,
            )


def parse_candidates(spec: str) -> list[tuple[str, str]]:
    """ "anthropic:claude-opus-5-5,bedrock:anthropic.claude-opus-5-5" -> [(provider, model_id), ...]"""
    out = []
    for item in (s.strip() for s in spec.split(",")):
        if item:
            provider, _, model_id = item.partition(":")
            if not model_id:
                raise ValueError(
                    f"model candidate {item!r} must look like provider:model_id"
                )
            out.append((provider, model_id))
    return out


def build_router(
    tiers: Mapping[str, str], sensitive_providers: Iterable[str]
) -> ModelRouter:
    """Router from config: tier -> "provider:model,provider:model" in preference order."""
    from .adapters import BedrockAdapter, ClaudeAdapter

    kinds = {"anthropic": ClaudeAdapter, "bedrock": BedrockAdapter}
    sensitive = set(sensitive_providers)
    policy: dict[Tier, list[ModelAdapter]] = {}
    for name, spec in tiers.items():
        if name not in get_args(Tier):
            raise ValueError(
                f"unknown model tier {name!r} (known: {', '.join(get_args(Tier))})"
            )
        tier = cast(Tier, name)
        adapters: list[ModelAdapter] = []
        for provider, model_id in parse_candidates(spec):
            if provider not in kinds:
                raise ValueError(
                    f"unknown model provider {provider!r} (known: {', '.join(kinds)})"
                )
            data_classes: frozenset[DataClass] = frozenset(
                {"general", "sensitive"} if provider in sensitive else {"general"}
            )
            adapters.append(
                kinds[provider](
                    model_id,
                    refusal_fallback=tier != "light",
                    data_classes=data_classes,
                )
            )
        policy[tier] = adapters
    return ModelRouter(policy)
