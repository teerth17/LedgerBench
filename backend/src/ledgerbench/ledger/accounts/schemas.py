"""Internal account definition and ORM read schemas."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    StringConstraints,
    field_validator,
    model_validator,
)

from ledgerbench.ledger.enums import NORMAL_BALANCE_BY_ACCOUNT_TYPE, AccountType, NormalBalance
from ledgerbench.ledger.exceptions import InvalidAccountConfigurationError


class LedgerAccountCreate(BaseModel):
    """Account configuration to persist within an explicitly supplied run."""

    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    code: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=20)]
    name: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=150)]
    account_type: AccountType
    normal_balance: NormalBalance
    currency: Literal["USD"] = "USD"
    description: str | None = None

    @field_validator("code", "name", mode="before")
    @classmethod
    def normalize_identifier(cls, value: object) -> object:
        if isinstance(value, str):
            if "\x00" in value:
                raise InvalidAccountConfigurationError("account code and name cannot contain NUL")
            return value.strip()
        return value

    @model_validator(mode="after")
    def validate_normal_balance(self) -> Self:
        expected = NORMAL_BALANCE_BY_ACCOUNT_TYPE[self.account_type]
        if self.normal_balance != expected:
            raise InvalidAccountConfigurationError(
                f"{self.account_type} accounts require a {expected} normal balance"
            )
        return self


class LedgerAccountRead(LedgerAccountCreate):
    """Account configuration with its run ownership and creation metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    created_at: AwareDatetime
