"""Line and invoice arithmetic. Pure functions: no database, easy to test.

- Amounts are Decimal and rounded per line to the currency's minor units (half-up).
- Tax-inclusive prices (usual on shelves in East Africa): tax = total x rate / (100 + rate).
- Tax-exclusive prices: tax = subtotal x rate / 100.
- Organisations that are not VAT-registered charge no tax at all.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

HUNDRED = Decimal(100)


def round_money(amount: Decimal, minor_units: int) -> Decimal:
    return amount.quantize(Decimal(1).scaleb(-minor_units), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class LineAmounts:
    subtotal: Decimal  # excluding tax, after discount
    tax: Decimal
    total: Decimal  # what the customer pays for the line
    discount: Decimal


def line_amounts(
    *,
    quantity: Decimal,
    unit_price: Decimal,
    discount: Decimal,
    tax_rate: Decimal,
    prices_include_tax: bool,
    charge_tax: bool,
    minor_units: int,
) -> LineAmounts:
    if quantity <= 0:
        raise ValueError("Quantity must be positive.")
    if unit_price < 0 or discount < 0:
        raise ValueError("Prices and discounts cannot be negative.")
    gross = quantity * unit_price
    if discount > gross:
        raise ValueError("The discount cannot exceed the line amount.")
    net = round_money(gross - discount, minor_units)
    discount = round_money(discount, minor_units)
    if not charge_tax or tax_rate == 0:
        return LineAmounts(subtotal=net, tax=Decimal(0), total=net, discount=discount)
    if prices_include_tax:
        tax = round_money(net * tax_rate / (HUNDRED + tax_rate), minor_units)
        return LineAmounts(subtotal=net - tax, tax=tax, total=net, discount=discount)
    tax = round_money(net * tax_rate / HUNDRED, minor_units)
    return LineAmounts(subtotal=net, tax=tax, total=net + tax, discount=discount)
