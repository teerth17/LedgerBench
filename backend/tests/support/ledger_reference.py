"""Independent integer-cent reference ledger for synthetic run histories."""

from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

Side = Literal["debit", "credit"]
ACCOUNT_KINDS = {
    "1000": "asset",
    "1100": "asset",
    "2000": "liability",
    "2100": "liability",
    "2200": "liability",
    "2300": "liability",
    "3000": "equity",
    "3100": "equity",
    "4000": "revenue",
    "4100": "revenue",
    "5000": "expense",
    "5100": "expense",
    "5200": "expense",
    "5300": "expense",
    "5400": "expense",
    "5500": "expense",
}
CATEGORIES = ("asset", "liability", "equity", "revenue", "expense")
DEBIT_NORMAL = {"asset", "expense"}


@dataclass(frozen=True)
class Line:
    account: str
    side: Side
    cents: int


@dataclass
class ReferenceRun:
    transactions: dict[UUID, tuple[Line, ...]] = field(default_factory=dict)
    reversals: dict[UUID, UUID] = field(default_factory=dict)

    def record(self, transaction_id: UUID, lines: tuple[Line, ...]) -> None:
        assert transaction_id not in self.transactions
        self.transactions[transaction_id] = lines

    def reverse(self, original_id: UUID, reversal_id: UUID) -> None:
        assert original_id not in self.reversals
        opposite = {"debit": "credit", "credit": "debit"}
        self.record(
            reversal_id,
            tuple(
                Line(line.account, opposite[line.side], line.cents)
                for line in self.transactions[original_id]
            ),
        )
        self.reversals[original_id] = reversal_id

    def activity(self) -> dict[str, tuple[int, int]]:
        debit = dict.fromkeys(ACCOUNT_KINDS, 0)
        credit = dict.fromkeys(ACCOUNT_KINDS, 0)
        for lines in self.transactions.values():
            for line in lines:
                totals = debit if line.side == "debit" else credit
                totals[line.account] += line.cents
        return {code: (debit[code], credit[code]) for code in ACCOUNT_KINDS}

    def balances(self) -> dict[str, int]:
        return {
            code: debit - credit if ACCOUNT_KINDS[code] in DEBIT_NORMAL else credit - debit
            for code, (debit, credit) in self.activity().items()
        }

    def trial_totals(self) -> tuple[int, int, int, int]:
        activity = self.activity()
        positions = [debit - credit for debit, credit in activity.values()]
        return (
            sum(net for net in positions if net > 0),
            -sum(net for net in positions if net < 0),
            sum(debit for debit, _ in activity.values()),
            sum(credit for _, credit in activity.values()),
        )

    def categories(self) -> dict[str, int]:
        totals = dict.fromkeys(CATEGORIES, 0)
        for code, balance in self.balances().items():
            totals[ACCOUNT_KINDS[code]] += balance
        return totals
