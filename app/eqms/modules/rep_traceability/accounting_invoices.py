"""Load the accounting invoice CSV onto sales orders.

Replaces the invoice rows as a set. Does not delete sales orders and does not
write quote-history totals into sales_orders.order_amount.
"""

from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from app.eqms.modules.rep_traceability.models import AccountingInvoice, AccountingInvoiceGroup
from app.eqms.modules.rep_traceability.service import find_sales_order_by_normalized_number

ORDER_STATUSES = frozenset(
    {"No Invoice", "Partly invoiced", "Open", "Paid", "No sales order"}
)

# National Institutes of Health grant orders and their invoices stay out of eQMS.
EXCLUDED_ORDER_NUMBERS = frozenset({"0000437", "0000446"})
EXCLUDED_INVOICE_NUMBERS = frozenset({"0000462", "0000463"})


class AccountingInvoiceLoadError(RuntimeError):
    pass


def _money(value: str | None) -> Decimal | None:
    text = (value or "").strip()
    if not text:
        return None
    return Decimal(text).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _invoice_date(value: str | None) -> date | None:
    text = (value or "").strip()
    if not text:
        return None
    return date.fromisoformat(text)


def load_accounting_invoices(session, csv_path: str | Path) -> None:
    path = Path(csv_path)
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    session.query(AccountingInvoice).delete(synchronize_session=False)
    session.query(AccountingInvoiceGroup).delete(synchronize_session=False)
    session.flush()

    grouped: dict[str, list[dict]] = {}
    unlinked: list[dict] = []
    for row in rows:
        order_number = (row.get("order_number") or "").strip()
        invoice_number = (row.get("invoice_number") or "").strip()
        if order_number in EXCLUDED_ORDER_NUMBERS or invoice_number in EXCLUDED_INVOICE_NUMBERS:
            continue
        status = (row.get("status") or "").strip()
        if status not in ORDER_STATUSES:
            raise AccountingInvoiceLoadError(f"Unknown status {status!r} on {order_number or row.get('invoice_number')}")
        if order_number:
            grouped.setdefault(order_number, []).append(row)
        else:
            unlinked.append(row)

    for order_number, order_rows in grouped.items():
        sales_order = find_sales_order_by_normalized_number(session, order_number)
        if sales_order is None:
            raise AccountingInvoiceLoadError(f"No sales order for {order_number}")
        statuses = {(row.get("status") or "").strip() for row in order_rows}
        if len(statuses) != 1:
            raise AccountingInvoiceLoadError(f"{order_number} has more than one status: {sorted(statuses)}")
        group = AccountingInvoiceGroup(
            sales_order_id=sales_order.id,
            order_number=order_number,
            status=statuses.pop(),
            quote_history_order_total=_money(order_rows[0].get("quote_history_order_total")),
        )
        session.add(group)
        session.flush()
        for row in order_rows:
            invoice_number = (row.get("invoice_number") or "").strip()
            if not invoice_number:
                continue
            session.add(
                AccountingInvoice(
                    group_id=group.id,
                    invoice_number=invoice_number,
                    invoice_date=_invoice_date(row.get("invoice_date")),
                    invoice_total=_money(row.get("invoice_total")),
                    payment=(row.get("payment") or "").strip(),
                    open_balance=_money(row.get("open_balance")),
                )
            )

    for row in unlinked:
        invoice_number = (row.get("invoice_number") or "").strip()
        if not invoice_number:
            raise AccountingInvoiceLoadError("A row has no order number and no invoice number.")
        group = AccountingInvoiceGroup(
            sales_order_id=None,
            order_number=None,
            status=(row.get("status") or "").strip(),
            quote_history_order_total=None,
        )
        session.add(group)
        session.flush()
        session.add(
            AccountingInvoice(
                group_id=group.id,
                invoice_number=invoice_number,
                invoice_date=_invoice_date(row.get("invoice_date")),
                invoice_total=_money(row.get("invoice_total")),
                payment=(row.get("payment") or "").strip(),
                open_balance=_money(row.get("open_balance")),
            )
        )
    session.flush()


def record_accounting_invoice(
    session,
    *,
    invoice_number: str,
    invoice_date: date | None,
    invoice_total: Decimal,
    order_number: str | None = None,
    payment: str = "Open",
    open_balance: Decimal | None = None,
) -> dict:
    """Add one invoice, or update its total when the same number is already recorded.

    Does not delete other invoices. An invoice already tied to a sales order
    stays on that order. A new invoice is tied to ``order_number`` when given.
    """
    number = (invoice_number or "").strip()
    if not number:
        raise AccountingInvoiceLoadError("Invoice number is required.")
    total = Decimal(invoice_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    existing = (
        session.query(AccountingInvoice)
        .filter(AccountingInvoice.invoice_number == number)
        .one_or_none()
    )
    if existing is not None:
        previous = existing.invoice_total
        changed = previous != total
        if changed:
            existing.invoice_total = total
        group = existing.group
        linked = group.order_number if group is not None else None
        if (
            (order_number or "").strip()
            and group is not None
            and group.sales_order_id is None
        ):
            sales_order = find_sales_order_by_normalized_number(session, order_number)
            if sales_order is None:
                raise AccountingInvoiceLoadError(f"No sales order for {order_number}")
            target = sales_order.accounting_invoice_group
            if target is None:
                group.sales_order_id = sales_order.id
                group.order_number = sales_order.order_number
                if group.status == "No Invoice":
                    group.status = "Open"
            else:
                existing.group_id = target.id
                session.flush()
            linked = sales_order.order_number
            changed = True
        return {
            "action": "updated" if changed else "unchanged",
            "invoice_number": number,
            "previous_total": previous,
            "invoice_total": existing.invoice_total,
            "order_number": linked,
        }

    sales_order = None
    if (order_number or "").strip():
        sales_order = find_sales_order_by_normalized_number(session, order_number)
        if sales_order is None:
            raise AccountingInvoiceLoadError(f"No sales order for {order_number}")
    if sales_order is not None:
        group = sales_order.accounting_invoice_group
        if group is None:
            group = AccountingInvoiceGroup(
                sales_order_id=sales_order.id,
                order_number=sales_order.order_number,
                status="Open",
                quote_history_order_total=None,
            )
            session.add(group)
            session.flush()
        elif group.status == "No Invoice":
            group.status = "Open"
        linked_number = sales_order.order_number
    else:
        group = AccountingInvoiceGroup(
            sales_order_id=None,
            order_number=None,
            status="Open",
            quote_history_order_total=None,
        )
        session.add(group)
        session.flush()
        linked_number = None
    balance = None if open_balance is None else Decimal(open_balance).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    session.add(
        AccountingInvoice(
            group_id=group.id,
            invoice_number=number,
            invoice_date=invoice_date,
            invoice_total=total,
            payment=(payment or "Open").strip() or "Open",
            open_balance=balance,
        )
    )
    session.flush()
    return {
        "action": "created",
        "invoice_number": number,
        "previous_total": None,
        "invoice_total": total,
        "order_number": linked_number,
    }
