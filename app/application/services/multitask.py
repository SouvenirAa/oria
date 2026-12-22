"""Multitask application boundary backed by transactional PostgreSQL services."""
from app.infrastructure.persistence.multitask import PostgresMultitask

class MultitaskService(PostgresMultitask):
    """Shares the same engine and owner policy as the existing M2 services."""
