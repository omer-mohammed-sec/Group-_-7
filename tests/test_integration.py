import os
import sqlite3
import sys
from unittest.mock import MagicMock
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from payment_router import DatabaseRepository, PaymentGatewayClient, PaymentRouter


class SQLiteDatabaseRepository(DatabaseRepository):
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._init_db()

    def _init_db(self):
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS transactions (
                        tx_id TEXT PRIMARY KEY,
                        amount REAL NOT NULL,
                        recipient TEXT NOT NULL,
                        status TEXT NOT NULL,
                        gateway TEXT NOT NULL
                    )
                """
                )
        finally:
            conn.close()

    def get_transaction(self, tx_id: str) -> dict:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT tx_id, amount, recipient, status, gateway FROM transactions WHERE tx_id = ?",
                (tx_id,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def record_transaction(self, tx_id: str, amount: float, recipient: str, status: str, gateway: str):
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO transactions (tx_id, amount, recipient, status, gateway) VALUES (?, ?, ?, ?, ?)",
                    (tx_id, amount, recipient, status, gateway),
                )
        finally:
            conn.close()


class BrokenSQLiteDatabaseRepository(DatabaseRepository):
    def __init__(self, db_path: str):
        self.db_path = db_path

    def get_transaction(self, tx_id: str) -> dict:
        return None

    def record_transaction(self, tx_id: str, amount: float, recipient: str, status: str, gateway: str):
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO tx_history (tx_id, amount, recipient, status, gateway) VALUES (?, ?, ?, ?, ?)",
                    (tx_id, amount, recipient, status, gateway),
                )
        finally:
            conn.close()


@pytest.fixture(scope="function")
def sqlite_repo(tmp_path):
    db_file = tmp_path / "test_payments.db"
    repo = SQLiteDatabaseRepository(str(db_file))
    yield repo
    if os.path.exists(str(db_file)):
        try:
            os.remove(str(db_file))
        except OSError:
            pass


def test_real_database_end_to_end_primary_success(sqlite_repo, monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "PROD_SECRET_KEY")
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.return_value = True
    backup_gw = MagicMock(spec=PaymentGatewayClient)

    router = PaymentRouter(sqlite_repo, primary_gw, backup_gw)
    result = router.execute_transaction("tx_100", 250.0, "+1234567890")

    assert result == "COMPLETED_PRIMARY"
    saved_tx = sqlite_repo.get_transaction("tx_100")
    assert saved_tx is not None
    assert saved_tx["tx_id"] == "tx_100"
    assert saved_tx["amount"] == 250.0
    assert saved_tx["recipient"] == "+1234567890"
    assert saved_tx["status"] == "SUCCESS"
    assert saved_tx["gateway"] == "PRIMARY"


def test_real_database_end_to_end_backup_success(sqlite_repo, monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "PROD_SECRET_KEY")
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.side_effect = Exception("Primary Down")
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw.process_payment.return_value = True

    router = PaymentRouter(sqlite_repo, primary_gw, backup_gw)
    result = router.execute_transaction("tx_101", 150.0, "+1987654321")

    assert result == "COMPLETED_BACKUP"
    saved_tx = sqlite_repo.get_transaction("tx_101")
    assert saved_tx is not None
    assert saved_tx["status"] == "SUCCESS"
    assert saved_tx["gateway"] == "BACKUP"


def test_real_database_failure_logging(sqlite_repo, monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "PROD_SECRET_KEY")
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.side_effect = Exception("Primary Down")
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw.process_payment.side_effect = Exception("Backup Down")

    router = PaymentRouter(sqlite_repo, primary_gw, backup_gw)
    with pytest.raises(RuntimeError, match="Payment routing failed across all gateways"):
        router.execute_transaction("tx_102", 50.0, "+1122334455")

    saved_tx = sqlite_repo.get_transaction("tx_102")
    assert saved_tx is not None
    assert saved_tx["status"] == "FAILED"
    assert saved_tx["gateway"] == "NONE"


def test_concurrency_and_idempotency(sqlite_repo, monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "PROD_SECRET_KEY")
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.return_value = True
    backup_gw = MagicMock(spec=PaymentGatewayClient)

    router = PaymentRouter(sqlite_repo, primary_gw, backup_gw)

    first_call = router.execute_transaction("tx_200", 99.99, "+1234567890")
    assert first_call == "COMPLETED_PRIMARY"

    second_call = router.execute_transaction("tx_200", 99.99, "+1234567890")
    assert second_call == "ALREADY_PROCESSED"
    assert primary_gw.process_payment.call_count == 1

    with pytest.raises(sqlite3.IntegrityError):
        sqlite_repo.record_transaction("tx_200", 99.99, "+1234567890", "SUCCESS", "PRIMARY")


"""
MOCK LIE DEMONSTRATION & PROOF:
Unit tests mock out the database layer (e.g. using MagicMock or in-memory dicts).
Because unit tests do not execute real SQL queries against a real database engine,
they will happily pass 100% of the time even if the underlying repository code contains
invalid SQL statements (such as referencing a non-existent table 'tx_history').

In contrast, physical integration tests execute actual SQL statements against SQLite.
When BrokenSQLiteDatabaseRepository attempts to execute the invalid SQL query,
SQLite raises a real sqlite3.OperationalError ('no such table: tx_history'),
proving that unit test mocks lie about database validity and integration tests are essential.
"""


def test_mock_lie_demonstration(tmp_path, monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "PROD_SECRET_KEY")
    db_file = tmp_path / "broken_payments.db"
    broken_repo = BrokenSQLiteDatabaseRepository(str(db_file))

    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.return_value = True
    backup_gw = MagicMock(spec=PaymentGatewayClient)

    mocked_repo = MagicMock(spec=DatabaseRepository)
    mocked_repo.get_transaction.return_value = None
    unit_router = PaymentRouter(mocked_repo, primary_gw, backup_gw)
    assert unit_router.execute_transaction("tx_mock_lie", 100.0, "+1234567890") == "COMPLETED_PRIMARY"

    integration_router = PaymentRouter(broken_repo, primary_gw, backup_gw)
    with pytest.raises(sqlite3.OperationalError, match="no such table: tx_history"):
        integration_router.execute_transaction("tx_mock_lie", 100.0, "+1234567890")


def test_sqlite_get_nonexistent_transaction(sqlite_repo):
    result = sqlite_repo.get_transaction("non_existent_tx_id")
    assert result is None


def test_sqlite_database_persistence_across_instances(tmp_path):
    db_file = str(tmp_path / "persistent_payments.db")
    repo1 = SQLiteDatabaseRepository(db_file)
    repo1.record_transaction("tx_persist", 300.0, "+1122334455", "SUCCESS", "PRIMARY")

    repo2 = SQLiteDatabaseRepository(db_file)
    saved_tx = repo2.get_transaction("tx_persist")
    assert saved_tx is not None
    assert saved_tx["tx_id"] == "tx_persist"
    assert saved_tx["amount"] == 300.0
    assert saved_tx["recipient"] == "+1122334455"
    assert saved_tx["status"] == "SUCCESS"
    assert saved_tx["gateway"] == "PRIMARY"

