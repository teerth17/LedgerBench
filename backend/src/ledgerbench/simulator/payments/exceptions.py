"""Domain errors for simulator payments."""


class PaymentNotFoundError(LookupError):
    """No payment has that identity in the requested run."""


class InvalidPaymentError(ValueError):
    """The request cannot be applied to the invoice."""


class InvalidPaymentRunStatusError(InvalidPaymentError):
    """The benchmark run does not accept payments."""


class DuplicatePaymentReferenceError(InvalidPaymentError):
    """The payment reference has already been used in the run."""
