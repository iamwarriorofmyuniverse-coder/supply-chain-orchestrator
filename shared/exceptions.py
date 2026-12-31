"""Typed domain exceptions shared across database, MCP, and agent layers."""

from typing import Any


class OrchestratorError(Exception):
    """Base domain error carrying a stable machine code and structured details."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ORCHESTRATOR_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.details: dict[str, Any] = details or {}


class ValidationDomainError(OrchestratorError):
    """Raised when domain or identifier validation fails."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="VALIDATION_ERROR", details=details)


class RecordNotFoundError(OrchestratorError):
    """Raised when a requested SKU, supplier, or purchase order does not exist."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="RECORD_NOT_FOUND", details=details)


class InsufficientStockError(OrchestratorError):
    """Raised when available inventory cannot satisfy a reservation or fulfillment."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="INSUFFICIENT_STOCK", details=details)


class SupplierUnavailableError(OrchestratorError):
    """Raised when a supplier is blocked or fails minimum order constraints."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="SUPPLIER_UNAVAILABLE", details=details)


class PathTraversalError(OrchestratorError):
    """Raised when a requested SOP document path escapes SOP_BASE_DIR."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="PATH_TRAVERSAL_BLOCKED", details=details)


class DatabaseOperationError(OrchestratorError):
    """Raised when an unexpected SQLite persistence failure occurs."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="DATABASE_ERROR", details=details)


class LLMUnavailableError(OrchestratorError):
    """Raised when both primary local Ollama and Gemini fallback adapters fail."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="LLM_UNAVAILABLE", details=details)


class MCPToolExecutionError(OrchestratorError):
    """Raised when an MCP tool call returns an error response or fails transport."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="MCP_TOOL_ERROR", details=details)


class DuplicatePendingOrderError(OrchestratorError):
    """Raised when a PENDING_APPROVAL purchase order draft already exists for a SKU."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="DUPLICATE_PENDING_PO", details=details)


class ApprovalConflictError(OrchestratorError):
    """Raised when an approval decision targets an already processed approval or workflow."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="APPROVAL_ALREADY_PROCESSED", details=details)
