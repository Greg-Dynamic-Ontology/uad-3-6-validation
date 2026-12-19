"""IT-83R1S1 RED proposal. Pure valuation after authorization and eligibility.

The caller supplies trusted historical USD purchase snapshots keyed by payment
and already eligible lots. No provider operation, reservation or catalog update.
"""
import pytest

from app.services import validation_credits as credits


@pytest.mark.parametrize(
    "issued, paid, unused, expected",
    [(100, 50000, 100, 50000), (500, 210000, 10, 4200),
     (1000, 400000, 10, 4000), (500, 190000, 10, 3800)],
    ids=["full", "partial-500", "partial-1000", "prior-price-500"],
)
def test_original_payment_determines_refundable_cents(issued, paid, unused, expected):
    # The same 500-credit package has two historical prices across the cases.
    paid_lot = credits.ValidationCreditLot("paid", "acct", "pay-1", unused)
    grant = credits.ValidationCreditLot("grant", "acct", "signup:user-1", 7)
    purchases = {"pay-1": dict(customer_account_id="acct", quantity=issued,
                               price_cents=paid, currency="USD")}
    value = getattr(credits, "refundable_value_cents", None)
    assert callable(value), "IT-83R1S1 requires refundable_value_cents"
    for lots, cents in [((paid_lot,), expected), ((grant, paid_lot), expected),
                        ((grant,), 0)]:
        actual = value(eligible_lots=lots, purchases_by_payment=purchases)
        assert type(actual) is int
        assert actual == cents
