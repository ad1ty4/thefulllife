"""Layer 3: one provider's API <-> the neutral types. Adapters know nothing about routing or the UI."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from ..types import DataClass, ModelDelta, ModelRequest, ModelTurn, Need


class ModelAdapter(ABC):
    provider: str  # "anthropic", "bedrock", ...
    family: str  # message format of `ModelTurn.native`; adapters sharing it can reuse each other's

    def __init__(
        self,
        model_id: str,
        model_family: str,
        capabilities: frozenset[Need],
        data_classes: frozenset[DataClass],
    ):
        self.model_id = model_id
        self.model_family = (
            model_family  # e.g. "claude", matched against ModelRequest.prefer_family
        )
        self.capabilities = capabilities  # what this model supports
        self.data_classes = data_classes  # what this provider is approved for

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.model_id}"

    @abstractmethod
    def stream(self, request: ModelRequest) -> AsyncIterator[ModelDelta | ModelTurn]:
        """Yield deltas while the model streams, then the finished ModelTurn as the last item.
        Raises ProviderError on failure."""

    @abstractmethod
    async def complete(self, request: ModelRequest) -> ModelTurn:
        """One non-streaming call. Raises ProviderError on failure."""
