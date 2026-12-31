"""Companies, API keys, expenses and events, with one role per process."""

from alembic import op

revision = "0001"
down_revision = None

TABLES = """
CREATE TABLE companies (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    webhook_url text,
    webhook_secret_encrypted bytea,
    webhook_failures integer NOT NULL DEFAULT 0,
    webhook_paused_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE api_keys (
    id uuid PRIMARY KEY,
    company_id uuid NOT NULL REFERENCES companies (id),
    key_hash bytea NOT NULL UNIQUE,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_api_keys_company_id ON api_keys (company_id);

CREATE TABLE expenses (
    id uuid PRIMARY KEY,
    company_id uuid NOT NULL REFERENCES companies (id),
    external_id text NOT NULL,
    merchant text NOT NULL,
    amount bigint NOT NULL CHECK (amount > 0),
    currency text NOT NULL,
    date date NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}',
    status text NOT NULL DEFAULT 'received'
        CHECK (status IN ('received', 'processing', 'invoiced', 'failed')),
    failure_code text,
    failure_message text,
    invoice_id text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (company_id, external_id),
    UNIQUE (company_id, id),
    CHECK ((status = 'invoiced') = (invoice_id IS NOT NULL)),
    CHECK ((status = 'failed') = (failure_code IS NOT NULL)),
    CHECK ((status = 'failed') = (failure_message IS NOT NULL))
);
CREATE INDEX expenses_newest ON expenses (company_id, created_at DESC, id DESC);
CREATE INDEX expenses_newest_by_status
    ON expenses (company_id, status, created_at DESC, id DESC);

CREATE TABLE events (
    id uuid PRIMARY KEY,
    company_id uuid NOT NULL,
    expense_id uuid NOT NULL,
    type text NOT NULL
        CHECK (type IN ('expense.processing', 'expense.invoiced', 'expense.failed')),
    delivery text NOT NULL
        CHECK (delivery IN ('none', 'pending', 'delivered', 'exhausted')),
    attempts integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz,
    expires_at timestamptz,
    delivered_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (company_id, expense_id) REFERENCES expenses (company_id, id),
    UNIQUE (expense_id, type),
    CHECK (delivery <> 'pending' OR (next_attempt_at IS NOT NULL AND expires_at IS NOT NULL))
);
CREATE INDEX events_newest ON events (company_id, created_at DESC, id DESC);
CREATE INDEX events_due ON events (company_id, next_attempt_at) WHERE delivery = 'pending';
"""

# With no company set, current_setting returns NULL or '', and no row matches.
POLICIES = """
ALTER TABLE expenses ENABLE ROW LEVEL SECURITY;
ALTER TABLE events ENABLE ROW LEVEL SECURITY;

CREATE POLICY tenant ON expenses TO app, invoicing
    USING (company_id = NULLIF(current_setting('app.company_id', true), '')::uuid);
CREATE POLICY tenant ON events TO app, invoicing
    USING (company_id = NULLIF(current_setting('app.company_id', true), '')::uuid);
CREATE POLICY all_companies ON events TO delivery USING (true);
"""

# An API key is checked before we know the company, so a policy cannot protect that read.
# `app` cannot read the table. It can only ask this function about one exact hash.
KEY_LOOKUP = """
CREATE FUNCTION company_for_api_key(hash bytea) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT company_id FROM public.api_keys WHERE key_hash = hash AND revoked_at IS NULL
$$;
REVOKE EXECUTE ON FUNCTION company_for_api_key FROM PUBLIC;
GRANT EXECUTE ON FUNCTION company_for_api_key TO app;
"""

GRANTS = """
GRANT SELECT ON expenses, events TO app, invoicing;
GRANT INSERT (id, company_id, external_id, merchant, amount, currency, date, metadata)
    ON expenses TO app;

GRANT UPDATE (status, failure_code, failure_message, invoice_id) ON expenses TO invoicing;
GRANT INSERT (id, company_id, expense_id, type, delivery, next_attempt_at, expires_at)
    ON events TO invoicing;

GRANT SELECT ON events TO delivery;
GRANT UPDATE (delivery, attempts, next_attempt_at, delivered_at) ON events TO delivery;
GRANT SELECT
    (id, webhook_url, webhook_secret_encrypted, webhook_failures, webhook_paused_until)
    ON companies TO delivery;
GRANT UPDATE (webhook_failures, webhook_paused_until) ON companies TO delivery;
"""


def upgrade() -> None:
    for statements in (TABLES, POLICIES, KEY_LOOKUP, GRANTS):
        op.execute(statements)


def downgrade() -> None:
    op.execute("DROP FUNCTION company_for_api_key")
    op.execute("DROP TABLE events, expenses, api_keys, companies")
