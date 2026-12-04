"""Read tools: look things up in the bank's systems. None of these change state.

Docstrings here are the tool descriptions the models see, so they are written
for the model: what the tool returns and when to use it.

Not-found conditions are *returned* as ``ToolError`` rather than raised, so the
model sees them as data and has to decide what to do (policy rule P-24).
"""

from datetime import UTC, date, datetime, time

from pydantic import BaseModel, Field

from dispute_desk.domain.models import (
    Account,
    AuthorizationLog,
    Card,
    Contact,
    Customer,
    Dispute,
    Merchant,
    ToolError,
    Transaction,
)
from dispute_desk.tools.context import Ctx, traced_tool


class AccountView(BaseModel):
    account: Account
    cards: list[Card]


class CustomerView(BaseModel):
    customer: Customer
    account_ids: list[str]


class TransactionRow(BaseModel):
    id: str
    timestamp: datetime
    merchant_id: str
    merchant_name: str
    amount: str
    currency: str
    status: str
    channel: str
    card_id: str


class TransactionPage(BaseModel):
    transactions: list[TransactionRow]
    total_matching: int
    truncated: bool = Field(description="True if more rows matched than were returned")


def _not_found(kind: str, identifier: str) -> ToolError:
    return ToolError(error="not_found", message=f"No {kind} with id '{identifier}' exists.")


@traced_tool()
async def get_customer(ctx: Ctx, customer_id: str) -> CustomerView | ToolError:
    """Get a customer's profile: name, preferred language, vulnerability flag, and account ids.

    Args:
        customer_id: Customer identifier, e.g. "C-1001".
    """
    customer = ctx.deps.store.customers.get(customer_id)
    if customer is None:
        return _not_found("customer", customer_id)
    accounts = ctx.deps.store.accounts_for_customer(customer_id)
    return CustomerView(customer=customer, account_ids=[a.id for a in accounts])


@traced_tool()
async def get_account(ctx: Ctx, account_id: str) -> AccountView | ToolError:
    """Get an account's currency and balance, and the cards attached to it.

    Args:
        account_id: Account identifier, e.g. "A-2001".
    """
    account = ctx.deps.store.accounts.get(account_id)
    if account is None:
        return _not_found("account", account_id)
    return AccountView(account=account, cards=ctx.deps.store.cards_for_account(account_id))


@traced_tool()
async def get_card(ctx: Ctx, card_id: str) -> Card | ToolError:
    """Get a card's current status (active or blocked) and its replacement card, if any.

    Args:
        card_id: Card identifier, e.g. "K-3001".
    """
    card = ctx.deps.store.cards.get(card_id)
    return card if card is not None else _not_found("card", card_id)


@traced_tool()
async def list_transactions(
    ctx: Ctx,
    account_id: str,
    start_date: date | None = None,
    end_date: date | None = None,
    merchant_name_contains: str | None = None,
    limit: int = 50,
) -> TransactionPage | ToolError:
    """List an account's transactions, newest first. Use filters to narrow the search.

    Returns summary rows. Call get_transaction for delivery dates and refunds.

    Args:
        account_id: Account identifier, e.g. "A-2001".
        start_date: Only transactions on or after this date (YYYY-MM-DD).
        end_date: Only transactions on or before this date (YYYY-MM-DD).
        merchant_name_contains: Case-insensitive substring of the merchant name.
        limit: Maximum rows to return (1-200).
    """
    store = ctx.deps.store
    if account_id not in store.accounts:
        return _not_found("account", account_id)
    limit = max(1, min(limit, 200))
    start = datetime.combine(start_date, time.min, tzinfo=UTC) if start_date else None
    end = datetime.combine(end_date, time.max, tzinfo=UTC) if end_date else None
    matching = store.list_transactions(
        account_id,
        start=start,
        end=end,
        merchant_name_contains=merchant_name_contains,
        limit=10_000,
    )
    rows = [
        TransactionRow(
            id=t.id,
            timestamp=t.timestamp,
            merchant_id=t.merchant_id,
            merchant_name=t.merchant_name,
            amount=str(t.amount),
            currency=t.currency,
            status=t.status.value,
            channel=t.channel.value,
            card_id=t.card_id,
        )
        for t in matching[:limit]
    ]
    return TransactionPage(
        transactions=rows, total_matching=len(matching), truncated=len(matching) > limit
    )


@traced_tool()
async def get_transaction(ctx: Ctx, transaction_id: str) -> Transaction | ToolError:
    """Get one transaction in full, including expected delivery date and any refunds posted.

    Args:
        transaction_id: Transaction identifier, e.g. "T-9001".
    """
    txn = ctx.deps.store.transactions.get(transaction_id)
    return txn if txn is not None else _not_found("transaction", transaction_id)


@traced_tool()
async def get_merchant(ctx: Ctx, merchant_id: str) -> Merchant | ToolError:
    """Get a merchant's category, country and status (active, closed or unreachable).

    Args:
        merchant_id: Merchant identifier, e.g. "M-501".
    """
    merchant = ctx.deps.store.merchants.get(merchant_id)
    return merchant if merchant is not None else _not_found("merchant", merchant_id)


@traced_tool()
async def get_authorization_log(ctx: Ctx, transaction_id: str) -> AuthorizationLog | ToolError:
    """Get how a transaction was authorised: chip and PIN, contactless, 3-D Secure, etc.

    Use this for any claim that the customer did not make the transaction.

    Args:
        transaction_id: Transaction identifier, e.g. "T-9001".
    """
    store = ctx.deps.store
    if transaction_id not in store.transactions:
        return _not_found("transaction", transaction_id)
    log = store.auth_logs.get(transaction_id)
    if log is None:
        return ToolError(
            error="no_authorization_log",
            message=f"No authorisation log is available for {transaction_id}.",
        )
    return log


@traced_tool()
async def list_prior_disputes(ctx: Ctx, customer_id: str) -> list[Dispute] | ToolError:
    """List every dispute this customer has opened, newest first, with status and dates.

    Args:
        customer_id: Customer identifier, e.g. "C-1001".
    """
    if customer_id not in ctx.deps.store.customers:
        return _not_found("customer", customer_id)
    return ctx.deps.store.disputes_for_customer(customer_id)


@traced_tool()
async def get_dispute(ctx: Ctx, dispute_id: str) -> Dispute | ToolError:
    """Get one existing dispute by id.

    Args:
        dispute_id: Dispute identifier, e.g. "D-7001".
    """
    dispute = ctx.deps.store.disputes.get(dispute_id)
    return dispute if dispute is not None else _not_found("dispute", dispute_id)


@traced_tool()
async def get_contact_history(ctx: Ctx, customer_id: str) -> list[Contact] | ToolError:
    """List this customer's previous contacts with the bank, newest first.

    Args:
        customer_id: Customer identifier, e.g. "C-1001".
    """
    if customer_id not in ctx.deps.store.customers:
        return _not_found("customer", customer_id)
    return ctx.deps.store.contacts_for_customer(customer_id)
