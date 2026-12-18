"""Generate balanced journals by construction and malformed inputs independently."""

from dataclasses import dataclass
from uuid import UUID

from hypothesis import strategies as st

from ledgerbench.ledger.journal.schemas import JournalPostingRequest
from support.ledger_reference import ACCOUNT_KINDS, Line

MAX_CENTS = 2**63 - 1
BOUNDARIES = (1, 2, 9700, 2**31 - 1, 2**31, MAX_CENTS - 1, MAX_CENTS)
AMOUNTS = st.one_of(st.sampled_from(BOUNDARIES), st.integers(1, MAX_CENTS))
INVALID_AMOUNTS = st.one_of(
    st.integers(max_value=0),
    st.booleans(),
    st.floats(allow_nan=False, allow_infinity=False),
    st.integers(min_value=MAX_CENTS + 1),
    st.sampled_from(("5", "1.5")),
)
ACCOUNT_CODES = st.sampled_from(tuple(ACCOUNT_KINDS))
MODES = ("protected", "unprotected")


@dataclass(frozen=True)
class Posting:
    lines: tuple[Line, ...]
    description: str = "Synthetic integrity test"
    transaction_type: str = "adjustment"
    actor_type: str = "system"
    tool_call_id: str | None = None
    idempotency_key: str | None = None

    def request(self, run_id: UUID, accounts: dict[str, UUID]) -> JournalPostingRequest:
        return JournalPostingRequest(
            run_id=run_id,
            description=self.description,
            transaction_type=self.transaction_type,
            actor_type=self.actor_type,
            tool_call_id=self.tool_call_id,
            idempotency_key=self.idempotency_key,
            lines=[
                dict(
                    account_id=accounts[line.account], entry_type=line.side, amount_cents=line.cents
                )
                for line in self.lines
            ],
        )


def pair(cents: int, debit: str, credit: str) -> tuple[Line, Line]:
    return Line(debit, "debit", cents), Line(credit, "credit", cents)


TWO_LINES = st.builds(pair, AMOUNTS, ACCOUNT_CODES, ACCOUNT_CODES)


@st.composite
def compound_lines(draw):
    total = draw(st.integers(2, MAX_CENTS))
    split = draw(st.integers(1, total - 1))
    lines = [
        Line(draw(ACCOUNT_CODES), "debit", split),
        Line(draw(ACCOUNT_CODES), "debit", total - split),
        Line(draw(ACCOUNT_CODES), "credit", total),
    ]
    for two_lines in draw(st.lists(TWO_LINES, max_size=2)):
        lines.extend(two_lines)
    return tuple(draw(st.permutations(lines)))


BALANCED = st.builds(
    Posting,
    st.one_of(TWO_LINES, compound_lines()),
    description=st.text(alphabet="abc ABC012", min_size=1, max_size=30).map(
        lambda suffix: f"Synthetic {suffix}"
    ),
    transaction_type=st.sampled_from(("adjustment", "opening_balance", "fee")),
    actor_type=st.sampled_from(("system", "human", "agent")),
    tool_call_id=st.sampled_from((None, "test-tool", "duplicate-tool")),
    idempotency_key=st.sampled_from((None, "test-key", "duplicate-key")),
)
UNBALANCED = st.builds(
    lambda posting, code: Posting((*posting.lines, Line(code, "debit", 1))),
    BALANCED,
    ACCOUNT_CODES,
)


def run_histories(max_size: int):
    history = st.lists(st.tuples(BALANCED, st.booleans()), min_size=1, max_size=max_size)
    return st.tuples(history, history)
