"""An immutable, explicitly configured set of synchronous policy callbacks."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from inspect import iscoroutinefunction
from typing import Annotated

from pydantic import Field, StringConstraints

from ledgerbench.agent_tools.contracts import ToolModel
from ledgerbench.agent_tools.gateway_types import ToolName
from ledgerbench.guardrails.contracts import (
    MAX_POLICIES,
    PolicyContext,
    PolicyDecision,
    PolicyFinancialState,
    PolicyIdentity,
    _Contract,
)

type Policy = Callable[[PolicyContext, ToolModel, PolicyFinancialState], PolicyDecision]
ActionName = Annotated[ToolName, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


class PolicyRegistration(_Contract):
    identity: PolicyIdentity
    tools: Annotated[frozenset[ActionName], Field(min_length=1, max_length=64)]
    evaluate: Policy = Field(exclude=True, repr=False)


@dataclass(frozen=True, slots=True, init=False)
class PolicyRegistry:
    _registrations: tuple[PolicyRegistration, ...]

    def __init__(self, registrations: Iterable[PolicyRegistration] = ()) -> None:
        by_key = {}
        for entry in registrations:
            snapshot = PolicyRegistration.model_validate(entry)
            if snapshot.identity.key in by_key:
                raise ValueError("Duplicate policy identity")
            if len(by_key) >= MAX_POLICIES:
                raise ValueError("Policy registry exceeds its size limit")
            if iscoroutinefunction(snapshot.evaluate) or iscoroutinefunction(
                snapshot.evaluate.__call__
            ):
                raise ValueError("Policies must be synchronous")
            by_key[snapshot.identity.key] = snapshot
        object.__setattr__(self, "_registrations", tuple(by_key[key] for key in sorted(by_key)))

    def applicable_to(self, tool_name: str) -> tuple[PolicyRegistration, ...]:
        return tuple(entry for entry in self._registrations if tool_name in entry.tools)
