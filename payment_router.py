"""
Payment Routing Module

Handles payment gateway routing, retry policies, fallback logic, and idempotency checks.
"""

import os
import re
import time
from typing import Any, Dict, Optional

# Pre-compiled E.164 phone number pattern (1 to 15 digits starting with + and country code 1-9)
E164_PHONE_PATTERN = re.compile(r"^\+[1-9]\d{1,14}$")


class DatabaseRepository:
    """Interface for payment transaction records."""

    def get_transaction(self, tx_id: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def record_transaction(self, tx_id: str, amount: float, recipient: str, status: str, gateway: str) -> None:
        raise NotImplementedError


class PaymentGatewayClient:
    """Interface for third-party payment processors."""

    def process_payment(self, tx_id: str, amount: float, recipient: str) -> bool:
        raise NotImplementedError


class PaymentRouter:
    """Core Business Engine under verification.

    Routes transactions through primary and fallback payment gateways with
    security guardrails, input validation, and idempotency checking.
    """

    def __init__(self, repo: DatabaseRepository, primary_gw: PaymentGatewayClient, backup_gw: PaymentGatewayClient):
        self.repo = repo
        self.primary_gw = primary_gw
        self.backup_gw = backup_gw
        self.api_key = os.getenv("PAYMENT_GATEWAY_API_KEY")

    def _validate_inputs(self, tx_id: str, amount: float, recipient: str) -> None:
        """Validates transaction input parameters.

        Raises:
            ValueError: If tx_id is empty/invalid, amount is non-positive, or recipient phone format is invalid.
        """
        if not tx_id or not isinstance(tx_id, str) or not tx_id.strip():
            raise ValueError("Invalid transaction ID")

        if amount <= 0:
            raise ValueError("Invalid transaction amount")

        if not recipient or not E164_PHONE_PATTERN.match(recipient):
            raise ValueError("Invalid E.164 phone number format")

    def execute_transaction(self, tx_id: str, amount: float, recipient: str) -> str:
        """Executes a payment transaction through primary or fallback gateways.

        Args:
            tx_id: Unique transaction identifier.
            amount: Transaction monetary amount (must be positive).
            recipient: Recipient phone number in E.164 format.

        Returns:
            str: Transaction status ('ALREADY_PROCESSED', 'COMPLETED_PRIMARY', 'COMPLETED_BACKUP').

        Raises:
            PermissionError: If API key is missing or set to debug default.
            ValueError: If inputs fail validation rules.
            RuntimeError: If transaction fails across all payment gateways.
        """
        # Security Guardrail: Requires environment variable in execution environment
        if not self.api_key or self.api_key == "DEBUG_MODE_KEY":
            raise PermissionError("Unauthorized: Production API Key missing or set to insecure default.")

        # Input Validation Rule: Modularized validation for tx_id, amount, and recipient phone format
        self._validate_inputs(tx_id, amount, recipient)

        # Idempotency Guard
        existing = self.repo.get_transaction(tx_id)
        if existing and existing.get("status") == "SUCCESS":
            return "ALREADY_PROCESSED"

        # Execution Phase: Primary Gateway with Retry
        for attempt in range(2):
            try:
                if self.primary_gw.process_payment(tx_id, amount, recipient):
                    self.repo.record_transaction(tx_id, amount, recipient, "SUCCESS", "PRIMARY")
                    return "COMPLETED_PRIMARY"
            except Exception:
                time.sleep(0.1)  # Brief delay before retry

        # Execution Phase: Fallback Gateway
        try:
            if self.backup_gw.process_payment(tx_id, amount, recipient):
                self.repo.record_transaction(tx_id, amount, recipient, "SUCCESS", "BACKUP")
                return "COMPLETED_BACKUP"
        except Exception:
            pass

        # Final Failure Logging
        self.repo.record_transaction(tx_id, amount, recipient, "FAILED", "NONE")
        raise RuntimeError("Payment routing failed across all gateways")

