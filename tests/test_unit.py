import os
import sys
from unittest.mock import MagicMock, patch
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from payment_router import DatabaseRepository, PaymentGatewayClient, PaymentRouter


def test_database_repository_abstract_methods():
    repo = DatabaseRepository()
    with pytest.raises(NotImplementedError):
        repo.get_transaction("tx_1")
    with pytest.raises(NotImplementedError):
        repo.record_transaction("tx_1", 100.0, "+1234567890", "SUCCESS", "PRIMARY")


def test_payment_gateway_client_abstract_method():
    client = PaymentGatewayClient()
    with pytest.raises(NotImplementedError):
        client.process_payment("tx_1", 100.0, "+1234567890")


def test_permission_error_when_api_key_missing(monkeypatch):
    monkeypatch.delenv("PAYMENT_GATEWAY_API_KEY", raising=False)
    repo = MagicMock(spec=DatabaseRepository)
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    with pytest.raises(PermissionError, match="Unauthorized"):
        router.execute_transaction("tx_1", 100.0, "+1234567890")


def test_permission_error_when_api_key_is_debug_mode(monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "DEBUG_MODE_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    with pytest.raises(PermissionError, match="Unauthorized"):
        router.execute_transaction("tx_1", 100.0, "+1234567890")


def test_invalid_transaction_amount(monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    with pytest.raises(ValueError, match="Invalid transaction amount"):
        router.execute_transaction("tx_1", 0, "+1234567890")

    with pytest.raises(ValueError, match="Invalid transaction amount"):
        router.execute_transaction("tx_1", -50.0, "+1234567890")


def test_invalid_transaction_id(monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    invalid_ids = ["", "   ", None]
    for tx_id in invalid_ids:
        with pytest.raises(ValueError, match="Invalid transaction ID"):
            router.execute_transaction(tx_id, 100.0, "+1234567890")



def test_invalid_phone_number_format(monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    invalid_numbers = ["1234567890", "+0123456789", "invalid", "+1234567890123456"]
    for num in invalid_numbers:
        with pytest.raises(ValueError, match="Invalid E.164 phone number format"):
            router.execute_transaction("tx_1", 100.0, num)


def test_idempotency_already_processed(monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    repo.get_transaction.return_value = {"status": "SUCCESS"}
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    result = router.execute_transaction("tx_1", 100.0, "+1234567890")

    assert result == "ALREADY_PROCESSED"
    primary_gw.process_payment.assert_not_called()
    backup_gw.process_payment.assert_not_called()


@patch("payment_router.time.sleep")
def test_primary_gateway_retry_success(mock_sleep, monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    repo.get_transaction.return_value = None
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.side_effect = [Exception("Network Timeout"), True]
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    result = router.execute_transaction("tx_1", 100.0, "+1234567890")

    assert result == "COMPLETED_PRIMARY"
    mock_sleep.assert_called_once_with(0.1)
    repo.record_transaction.assert_called_once_with("tx_1", 100.0, "+1234567890", "SUCCESS", "PRIMARY")
    backup_gw.process_payment.assert_not_called()


def test_primary_gateway_first_attempt_success(monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    repo.get_transaction.return_value = None
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.return_value = True
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    result = router.execute_transaction("tx_1", 100.0, "+1234567890")

    assert result == "COMPLETED_PRIMARY"
    repo.record_transaction.assert_called_once_with("tx_1", 100.0, "+1234567890", "SUCCESS", "PRIMARY")
    backup_gw.process_payment.assert_not_called()


@patch("payment_router.time.sleep")
def test_backup_gateway_success_after_primary_failure(mock_sleep, monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    repo.get_transaction.return_value = None
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.side_effect = [Exception("Primary Fail 1"), Exception("Primary Fail 2")]
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw.process_payment.return_value = True
    router = PaymentRouter(repo, primary_gw, backup_gw)

    result = router.execute_transaction("tx_1", 100.0, "+1234567890")

    assert result == "COMPLETED_BACKUP"
    assert mock_sleep.call_count == 2
    repo.record_transaction.assert_called_once_with("tx_1", 100.0, "+1234567890", "SUCCESS", "BACKUP")


@patch("payment_router.time.sleep")
def test_complete_system_circuit_break(mock_sleep, monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    repo.get_transaction.return_value = None
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.side_effect = Exception("HTTP 500 Error")
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw.process_payment.side_effect = Exception("HTTP 500 Error")
    router = PaymentRouter(repo, primary_gw, backup_gw)

    with pytest.raises(RuntimeError, match="Payment routing failed across all gateways"):
        router.execute_transaction("tx_1", 100.0, "+1234567890")

    assert mock_sleep.call_count == 2
    repo.record_transaction.assert_called_once_with("tx_1", 100.0, "+1234567890", "FAILED", "NONE")


def test_primary_gateway_returns_false_and_retries(monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    repo.get_transaction.return_value = None
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.side_effect = [False, True]
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    result = router.execute_transaction("tx_1", 100.0, "+1234567890")

    assert result == "COMPLETED_PRIMARY"
    assert primary_gw.process_payment.call_count == 2
    repo.record_transaction.assert_called_once_with("tx_1", 100.0, "+1234567890", "SUCCESS", "PRIMARY")
    backup_gw.process_payment.assert_not_called()


def test_backup_gateway_returns_false_triggers_failure(monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    repo.get_transaction.return_value = None
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.return_value = False
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    backup_gw.process_payment.return_value = False
    router = PaymentRouter(repo, primary_gw, backup_gw)

    with pytest.raises(RuntimeError, match="Payment routing failed across all gateways"):
        router.execute_transaction("tx_1", 100.0, "+1234567890")

    assert primary_gw.process_payment.call_count == 2
    assert backup_gw.process_payment.call_count == 1
    repo.record_transaction.assert_called_once_with("tx_1", 100.0, "+1234567890", "FAILED", "NONE")


def test_idempotency_non_success_status_reprocesses(monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    repo.get_transaction.return_value = {"status": "FAILED"}
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.return_value = True
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    result = router.execute_transaction("tx_1", 100.0, "+1234567890")

    assert result == "COMPLETED_PRIMARY"
    primary_gw.process_payment.assert_called_once()


def test_valid_e164_phone_number_edge_cases(monkeypatch):
    monkeypatch.setenv("PAYMENT_GATEWAY_API_KEY", "VALID_KEY")
    repo = MagicMock(spec=DatabaseRepository)
    repo.get_transaction.return_value = None
    primary_gw = MagicMock(spec=PaymentGatewayClient)
    primary_gw.process_payment.return_value = True
    backup_gw = MagicMock(spec=PaymentGatewayClient)
    router = PaymentRouter(repo, primary_gw, backup_gw)

    valid_numbers = ["+12", "+123456789012345"]
    for num in valid_numbers:
        result = router.execute_transaction("tx_edge", 50.0, num)
        assert result == "COMPLETED_PRIMARY"

