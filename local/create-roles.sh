#!/bin/sh
# Runs once, when the local database is created. In production, OpenTofu creates these roles.
# Migrations decide what each role can do.
set -eu

psql --set ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set app="$APP_DB_PASSWORD" \
  --set invoicing="$INVOICING_DB_PASSWORD" \
  --set delivery="$DELIVERY_DB_PASSWORD" <<'SQL'
CREATE ROLE app LOGIN PASSWORD :'app';
CREATE ROLE invoicing LOGIN PASSWORD :'invoicing';
CREATE ROLE delivery LOGIN PASSWORD :'delivery';
SQL
