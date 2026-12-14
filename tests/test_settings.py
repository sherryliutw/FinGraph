"""Copying .env.example, as the README says, must give settings the app can load."""
from config.settings import Settings


def test_env_example_loads(monkeypatch):
    for name in ("NEO4J_URI", "NEO4J_PASSWORD"):   # conftest.py sets these
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=".env.example")
    assert s.neo4j_uri.startswith("neo4j+s://")
    assert s.neo4j_database == s.neo4j_username
