"""Public service. The only one that clients can reach."""

from app.service import create_service

app = create_service("Expenses API")
