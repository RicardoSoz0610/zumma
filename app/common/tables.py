"""Tables, as the code sees them. Migrations create them, along with permissions and policies."""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()


def created_at() -> Column:
    return Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now())


companies = Table(
    "companies",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("name", Text, nullable=False),
    Column("webhook_url", Text),
    Column("webhook_secret_encrypted", LargeBinary),
    Column("webhook_failures", Integer, nullable=False, server_default=text("0")),
    Column("webhook_paused_until", DateTime(timezone=True)),
    created_at(),
)

api_keys = Table(
    "api_keys",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("company_id", Uuid, ForeignKey("companies.id"), nullable=False, index=True),
    Column("key_hash", LargeBinary, nullable=False, unique=True),
    Column("revoked_at", DateTime(timezone=True)),
    created_at(),
)

expenses = Table(
    "expenses",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("company_id", Uuid, ForeignKey("companies.id"), nullable=False),
    Column("external_id", Text, nullable=False),
    Column("merchant", Text, nullable=False),
    Column("amount", BigInteger, nullable=False),
    Column("currency", Text, nullable=False),
    Column("date", Date, nullable=False),
    Column("metadata", JSONB, nullable=False, server_default=text("'{}'")),
    Column("status", Text, nullable=False, server_default=text("'received'")),
    Column("failure_code", Text),
    Column("failure_message", Text),
    Column("invoice_id", Text),
    created_at(),
    UniqueConstraint("company_id", "external_id"),
    UniqueConstraint("company_id", "id"),  # Lets events reference an expense and its company.
    CheckConstraint("amount > 0"),
    CheckConstraint("status IN ('received', 'processing', 'invoiced', 'failed')"),
    CheckConstraint("(status = 'invoiced') = (invoice_id IS NOT NULL)"),
    CheckConstraint("(status = 'failed') = (failure_code IS NOT NULL)"),
    CheckConstraint("(status = 'failed') = (failure_message IS NOT NULL)"),
)
Index("expenses_newest", expenses.c.company_id, expenses.c.created_at.desc(), expenses.c.id.desc())
Index(
    "expenses_newest_by_status",
    expenses.c.company_id,
    expenses.c.status,
    expenses.c.created_at.desc(),
    expenses.c.id.desc(),
)

events = Table(
    "events",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("company_id", Uuid, nullable=False),
    Column("expense_id", Uuid, nullable=False),
    Column("type", Text, nullable=False),
    Column("delivery", Text, nullable=False),
    Column("attempts", Integer, nullable=False, server_default=text("0")),
    Column("next_attempt_at", DateTime(timezone=True)),
    Column("expires_at", DateTime(timezone=True)),
    Column("delivered_at", DateTime(timezone=True)),
    created_at(),
    ForeignKeyConstraint(["company_id", "expense_id"], ["expenses.company_id", "expenses.id"]),
    UniqueConstraint("expense_id", "type"),
    CheckConstraint("type IN ('expense.processing', 'expense.invoiced', 'expense.failed')"),
    CheckConstraint("delivery IN ('none', 'pending', 'delivered', 'exhausted')"),
    CheckConstraint(
        "delivery <> 'pending' OR (next_attempt_at IS NOT NULL AND expires_at IS NOT NULL)"
    ),
)
Index("events_newest", events.c.company_id, events.c.created_at.desc(), events.c.id.desc())
Index(
    "events_due",
    events.c.company_id,
    events.c.next_attempt_at,
    postgresql_where=text("delivery = 'pending'"),
)
