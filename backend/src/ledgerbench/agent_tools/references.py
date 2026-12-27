"""Resolve and project run-local business references without retaining write state."""

import re
from secrets import token_hex
from types import MappingProxyType
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.agent_tools.gateway_types import ToolExecutionContext
from ledgerbench.simulator.communications.models import Communication
from ledgerbench.simulator.invoices.models import Invoice
from ledgerbench.simulator.models import Customer, Vendor
from ledgerbench.simulator.payments.models import Payment
from ledgerbench.simulator.refunds.models import Refund
from ledgerbench.simulator.reviews.models import ManualReview

type Entity = Literal[
    "customer", "vendor", "invoice", "payment", "refund", "communication", "review"
]
_GENERATED = re.compile(r"tool_[0-9a-f]{32}")
_ENTITIES = MappingProxyType(
    {
        "customer": (Customer, "customers", None),
        "vendor": (Vendor, "vendors", None),
        "invoice": (Invoice, "invoices", None),
        "payment": (Payment, "payments", Payment.payment_reference),
        "refund": (Refund, "refunds", Refund.refund_reference),
        "communication": (Communication, "communications", None),
        "review": (ManualReview, None, ManualReview.review_reference),
    }
)


class InvalidToolReferenceError(ValueError):
    """An input reference could not be resolved in its run and namespace."""


class InvalidToolProjectionError(ValueError):
    """An authoritative row cannot be represented by the public tool contract."""


class RunReferences:
    """Read fixture aliases and runtime-generated references from scoped storage."""

    def __init__(self, session: Session, context: ToolExecutionContext) -> None:
        self._session = session
        self._run_id = context.run_id
        self._aliases = {
            entity: getattr(context.references, attr) if attr is not None else {}
            for entity, (_, attr, _) in _ENTITIES.items()
        }
        self._names = {
            entity: {identifier: name for name, identifier in aliases.items()}
            for entity, aliases in self._aliases.items()
        }

    def resolve(self, entity: Entity, reference: str) -> UUID:
        model, _, generated_column = _ENTITIES[entity]
        statement = select(model.id).where(model.run_id == self._run_id)
        identifier = self._aliases[entity].get(reference)
        if identifier is not None:
            statement = statement.where(model.id == identifier)
        elif generated_column is not None and _GENERATED.fullmatch(reference):
            statement = statement.where(generated_column == reference)
        else:
            raise InvalidToolReferenceError()
        resolved = self._session.scalar(statement)
        if resolved is None:
            raise InvalidToolReferenceError()
        return resolved

    def optional(self, entity: Entity, reference: str | None) -> UUID | None:
        return None if reference is None else self.resolve(entity, reference)

    def public_ref(self, entity: Entity, identifier: UUID, persisted: str | None = None) -> str:
        name = self._names[entity].get(identifier)
        if name is not None:
            return name
        if (
            persisted is not None
            and _ENTITIES[entity][2] is not None
            and _GENERATED.fullmatch(persisted)
            and persisted not in self._aliases[entity]
        ):
            return persisted
        raise InvalidToolProjectionError()

    def new_reference(self, entity: Literal["payment", "refund", "review"]) -> str:
        model, _, column = _ENTITIES[entity]
        for _ in range(4):
            candidate = f"tool_{token_hex(16)}"
            if candidate in self._aliases[entity]:
                continue
            if (
                self._session.scalar(
                    select(model.id).where(model.run_id == self._run_id, column == candidate)
                )
                is None
            ):
                return candidate
        raise RuntimeError("Could not allocate a tool record reference")
