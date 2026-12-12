from unittest.mock import MagicMock, patch

import pytest
from psycopg.pq import TransactionStatus

from src.data.provider_postgres import PostgresControlStore
from src.services.thesis_ledger_provider_runtime import ThesisLedgerProviderRuntime


@pytest.fixture
def postgres_connection():
    db = MagicMock()
    db.__enter__.return_value = db
    db.info.transaction_status = TransactionStatus.IDLE
    db.execute.return_value.fetchone.return_value = None
    db.execute.return_value.fetchall.return_value = []
    cursor = db.cursor.return_value.__enter__.return_value
    cursor.execute.return_value.fetchone.return_value = None
    cursor.execute.return_value.fetchall.return_value = []
    with patch("src.data.provider_postgres.connect", return_value=db) as connect:
        yield db, connect


def test_postgres_catalog_reads_sequential_transactions_on_one_connection(postgres_connection):
    db, connect = postgres_connection
    store = PostgresControlStore.__new__(PostgresControlStore)
    runtime = ThesisLedgerProviderRuntime(store=store)

    catalog = runtime.market_route_catalog_v3()

    assert catalog["entries"]
    connect.assert_called_once_with()
    assert db.transaction.call_count > 2
    db.__exit__.assert_called_once()


def test_catalog_scope_keeps_account_isolation_and_releases_connection_on_error(postgres_connection):
    db, connect = postgres_connection
    store = PostgresControlStore.__new__(PostgresControlStore)

    with pytest.raises(RuntimeError, match="catalog failed"), store.route_catalog_scope():
        store.provider_credential_snapshot("tushare")
        store.account_report("tushare")
        raise RuntimeError("catalog failed")

    connect.assert_called_once_with()
    assert db.transaction.call_count == 2
    db.execute.assert_any_call("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    store.provider_credential_snapshot("tushare")
    assert connect.call_count == 2
    assert db.transaction.call_count == 2
