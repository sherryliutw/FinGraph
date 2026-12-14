"""
Root conftest.py — sets required environment variables before any module
imports config/settings.py, so tests run without a real .env file.
"""
import os

os.environ.setdefault("NEO4J_URI", "bolt+ssc://test.databases.neo4j.io")
os.environ.setdefault("NEO4J_PASSWORD", "test_password")
# ANTHROPIC_API_KEY is optional (query-time only); set a placeholder for tests
