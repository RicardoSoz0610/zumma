"""Commands our team runs to manage clients. They connect as the owner of the tables.

python -m app.admin create-company --name Acme --webhook-url https://acme.example/webhooks
python -m app.admin create-key --company-id <uuid>
python -m app.admin revoke-key --key-id <uuid>
"""

import argparse
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import Connection, create_engine, func, insert, update

from app.common.config import get_settings
from app.common.credentials import encrypt, hash_api_key, new_api_key, new_webhook_secret
from app.common.tables import api_keys, companies


def check_webhook_url(url: str) -> None:
    parts = urlsplit(url)
    allowed = {"https", "http"} if get_settings().allow_local_webhooks else {"https"}
    if parts.scheme not in allowed or not parts.hostname or parts.username:
        raise ValueError("The webhook URL must be HTTPS, with a host and without credentials")


def create_company(connection: Connection, name: str, webhook_url: str | None) -> dict[str, str]:
    if webhook_url:
        check_webhook_url(webhook_url)
    company_id = uuid4()
    webhook_secret = new_webhook_secret()
    connection.execute(
        insert(companies).values(
            id=company_id,
            name=name,
            webhook_url=webhook_url,
            webhook_secret_encrypted=encrypt(webhook_secret),
        )
    )
    return {
        "company_id": str(company_id),
        "webhook_secret": webhook_secret,
        **create_key(connection, company_id),
    }


def create_key(connection: Connection, company_id: UUID) -> dict[str, str]:
    key_id, key = uuid4(), new_api_key()
    connection.execute(
        insert(api_keys).values(id=key_id, company_id=company_id, key_hash=hash_api_key(key))
    )
    return {"key_id": str(key_id), "api_key": key}


def revoke_key(connection: Connection, key_id: UUID) -> dict[str, str]:
    result = connection.execute(
        update(api_keys)
        .where(api_keys.c.id == key_id, api_keys.c.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )
    if result.rowcount == 0:
        raise ValueError("There is no active key with that ID")
    return {"revoked": str(key_id)}


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.admin")
    commands = parser.add_subparsers(dest="command", required=True)
    company = commands.add_parser("create-company")
    company.add_argument("--name", required=True)
    company.add_argument("--webhook-url")
    commands.add_parser("create-key").add_argument("--company-id", type=UUID, required=True)
    commands.add_parser("revoke-key").add_argument("--key-id", type=UUID, required=True)
    options = parser.parse_args()

    engine = create_engine(get_settings().database_url)
    try:
        with engine.begin() as connection:
            match options.command:
                case "create-company":
                    result = create_company(connection, options.name, options.webhook_url or None)
                case "create-key":
                    result = create_key(connection, options.company_id)
                case "revoke-key":
                    result = revoke_key(connection, options.key_id)
    except ValueError as error:
        parser.error(str(error))
    finally:
        engine.dispose()

    # Keys and secrets are shown only here, once.
    for name, value in result.items():
        print(f"{name}={value}")


if __name__ == "__main__":
    main()
