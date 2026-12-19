"""Domain errors for simulator refunds."""


class RefundNotFoundError(LookupError):
    """No refund has that identity in the requested run."""


class InvalidRefundError(ValueError):
    """The refund does not apply to the selected payment."""


class InvalidRefundRunStatusError(InvalidRefundError):
    """The benchmark run does not accept refunds."""


class DuplicateRefundReferenceError(InvalidRefundError):
    """The reference already identifies a refund in this run."""
