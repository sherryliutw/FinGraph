"""Neo4j connection manager.

Usage as context manager:
    with Neo4jConnection() as conn:
        result = conn.query("RETURN 1 AS n")

Usage as long-lived object (e.g. inside Prefect flows):
    conn = Neo4jConnection()
    conn.query(...)
    conn.close()
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Generator

from neo4j import GraphDatabase, Driver, ManagedTransaction, Record
from neo4j.exceptions import ServiceUnavailable

from config.settings import settings

logger = logging.getLogger(__name__)


class Neo4jConnection:
    """Thin wrapper around the Neo4j Python driver."""

    def __init__(self) -> None:
        self._driver: Driver = GraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_username, settings.neo4j_password),
        )
        self._database: str = settings.neo4j_database

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def close(self) -> None:
        self._driver.close()

    def __enter__(self) -> "Neo4jConnection":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    # ── health check ──────────────────────────────────────────────────────────

    def is_healthy(self) -> bool:
        """Return True if Neo4j is reachable and the driver can open a session."""
        try:
            self._driver.verify_connectivity()
            return True
        except ServiceUnavailable as exc:
            logger.error("Neo4j health check failed: %s", exc)
            return False

    # ── query helpers ─────────────────────────────────────────────────────────

    def query(
        self,
        cypher: str,
        parameters: dict[str, Any] | None = None,
        *,
        database: str | None = None,
    ) -> list[Record]:
        """Run a read query and return all records."""
        with self._driver.session(database=database or self._database) as session:
            return list(session.run(cypher, parameters or {}))

    def write(
        self,
        cypher: str,
        parameters: dict[str, Any] | None = None,
        *,
        database: str | None = None,
    ) -> list[Record]:
        """Run a write query inside an explicit write transaction."""
        with self._driver.session(database=database or self._database) as session:
            return list(session.execute_write(_run_tx, cypher, parameters or {}))

    def write_many(
        self,
        cypher: str,
        rows: list[dict[str, Any]],
        *,
        database: str | None = None,
    ) -> None:
        """Batch-execute a parameterised write query for each row in rows."""
        with self._driver.session(database=database or self._database) as session:
            for row in rows:
                session.execute_write(_run_tx, cypher, row)

    @contextmanager
    def session(self, **kwargs) -> Generator:
        """Expose a raw neo4j Session for callers that need fine-grained control."""
        with self._driver.session(**kwargs) as s:
            yield s


def _run_tx(tx: ManagedTransaction, cypher: str, params: dict[str, Any]) -> list[Record]:
    return list(tx.run(cypher, params))


# Module-level singleton — import and reuse across the application.
# Call neo4j_conn.close() on shutdown if using the singleton directly.
neo4j_conn: Neo4jConnection | None = None


def get_connection() -> Neo4jConnection:
    """Return the module-level singleton, creating it on first call."""
    global neo4j_conn
    if neo4j_conn is None:
        neo4j_conn = Neo4jConnection()
    return neo4j_conn
