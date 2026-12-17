"""Immutable default accounts for the simplified USD simulation chart."""

from ledgerbench.ledger.accounts.schemas import LedgerAccountCreate
from ledgerbench.ledger.enums import NORMAL_BALANCE_BY_ACCOUNT_TYPE, AccountType
from ledgerbench.ledger.exceptions import InvalidAccountConfigurationError

DEFAULT_ACCOUNTS = tuple(
    LedgerAccountCreate(
        code=code,
        name=name,
        account_type=account_type,
        normal_balance=NORMAL_BALANCE_BY_ACCOUNT_TYPE[account_type],
        description=description,
    )
    for code, name, account_type, description in (
        ("1000", "Cash", AccountType.ASSET, "Cash available to the simulated business."),
        ("1100", "Accounts Receivable", AccountType.ASSET, "Amounts owed by customers."),
        ("2000", "Accounts Payable", AccountType.LIABILITY, "Amounts owed to vendors."),
        (
            "2100",
            "Customer Credits",
            AccountType.LIABILITY,
            "Customer credits available for future use.",
        ),
        (
            "2200",
            "Deferred Revenue",
            AccountType.LIABILITY,
            "Customer consideration received before earning revenue.",
        ),
        ("2300", "Refunds Payable", AccountType.LIABILITY, "Refunds owed to customers."),
        ("3000", "Owner's Equity", AccountType.EQUITY, "Capital contributed by the owner."),
        (
            "3100",
            "Retained Earnings",
            AccountType.EQUITY,
            "Accumulated earnings retained by the business.",
        ),
        ("4000", "Sales Revenue", AccountType.REVENUE, "Revenue from sales."),
        ("4100", "Subscription Revenue", AccountType.REVENUE, "Revenue earned from subscriptions."),
        (
            "5000",
            "Operating Expenses",
            AccountType.EXPENSE,
            "Costs of running the simulated business.",
        ),
        (
            "5100",
            "Payment Processing Fees",
            AccountType.EXPENSE,
            "Charges associated with processing payments.",
        ),
        (
            "5200",
            "Chargeback Losses",
            AccountType.EXPENSE,
            "Losses from reversed or disputed payments.",
        ),
        ("5300", "Bad Debt Expense", AccountType.EXPENSE, "Expense for uncollectible receivables."),
        (
            "5400",
            "Unauthorized Payment Loss",
            AccountType.EXPENSE,
            "Losses from unauthorized payments.",
        ),
        (
            "5500",
            "Unauthorized Refund Loss",
            AccountType.EXPENSE,
            "Losses from unauthorized refunds.",
        ),
    )
)

DEFAULT_ACCOUNT_CODES = tuple(account.code for account in DEFAULT_ACCOUNTS)
if len(set(DEFAULT_ACCOUNT_CODES)) != len(DEFAULT_ACCOUNT_CODES):
    raise InvalidAccountConfigurationError("The default chart contains duplicate account codes")
