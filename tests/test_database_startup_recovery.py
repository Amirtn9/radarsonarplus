import threading

import pytest


def test_database_retries_core_schema_after_transient_pool_failure(monkeypatch):
    psycopg2 = pytest.importorskip("psycopg2")
    import database

    created = {"count": 0}
    initialized = {"count": 0}

    class Cursor:
        def execute(self, *args, **kwargs):
            return None
        def close(self):
            return None

    class Connection:
        def cursor(self, **kwargs):
            return Cursor()
        def rollback(self):
            return None

    class Pool:
        def getconn(self):
            return Connection()
        def putconn(self, conn):
            return None
        def closeall(self):
            return None

    def factory(*args, **kwargs):
        created["count"] += 1
        if created["count"] == 1:
            raise psycopg2.OperationalError("PostgreSQL is still starting")
        return Pool()

    monkeypatch.setattr(database.psycopg2.pool, "ThreadedConnectionPool", factory)
    monkeypatch.setattr("time.sleep", lambda *_: None)

    db = object.__new__(database.Database)
    db.db_config = {}
    db.lock = threading.RLock()
    db.pool = None
    db._pool_error = None
    db._schema_initialized = False
    db._schema_initializing = False
    db._initialized = True

    def initialize_schema():
        initialized["count"] += 1

    db.init_db = initialize_schema

    with db.get_connection() as (conn, cur):
        assert conn is not None
        assert cur is not None

    assert created["count"] == 2
    assert initialized["count"] == 1
    assert db._schema_initialized is True


def _checkout_fixture(monkeypatch, side_effect):
    from unittest.mock import Mock
    from database import Database

    db=object.__new__(Database)
    db.pool=Mock()
    db.pool.getconn.side_effect=side_effect
    db._schema_initialized=True
    db._schema_initializing=False
    db._ensure_pool=Mock()
    monkeypatch.setattr("database.time.sleep", lambda *_: None)
    return db


def test_checkout_retries_only_before_first_query(monkeypatch):
    from unittest.mock import Mock
    import psycopg2
    from workspace_service import ACTOR_ID
    connection=Mock()
    db=_checkout_fixture(monkeypatch, [psycopg2.OperationalError("fixture"),connection])
    token=ACTOR_ID.set(None)
    try:
        with db.get_connection() as (conn,cur):
            assert conn is connection
            cur.execute("SELECT 1")
    finally:
        ACTOR_ID.reset(token)
    assert db.pool.getconn.call_count==2
    connection.cursor.return_value.execute.assert_called_once_with("SELECT 1")
    db.pool.putconn.assert_called_once_with(connection)


def test_checkout_does_not_loop_forever_or_replay_query(monkeypatch):
    from unittest.mock import Mock
    import psycopg2
    from psycopg2.pool import PoolError
    from workspace_service import ACTOR_ID
    db=_checkout_fixture(monkeypatch,psycopg2.OperationalError("fixture"))
    with pytest.raises(psycopg2.OperationalError):
        with db.get_connection():
            pytest.fail("No transaction should start")
    assert db.pool.getconn.call_count==2
    db.pool.putconn.assert_not_called()
    exhausted=_checkout_fixture(monkeypatch,PoolError("fixture"))
    with pytest.raises(PoolError):
        with exhausted.get_connection():
            pytest.fail("Pool exhaustion is not a connection retry")
    assert exhausted.pool.getconn.call_count==1

    conn=Mock()
    db=_checkout_fixture(monkeypatch,[conn])
    token=ACTOR_ID.set(None)
    try:
        with pytest.raises(psycopg2.OperationalError):
            with db.get_connection():
                raise psycopg2.OperationalError("synthetic transaction failure")
    finally:
        ACTOR_ID.reset(token)
    assert db.pool.getconn.call_count==1
    conn.rollback.assert_called_once()
    db.pool.putconn.assert_called_once_with(conn)
