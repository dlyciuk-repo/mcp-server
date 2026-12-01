"""Stable error codes from the PRD (section 4.6). A new code must be added to the PRD first."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    DOMAIN_NOT_FOUND = "DOMAIN_NOT_FOUND"
    CHANGE_NOT_FOUND = "CHANGE_NOT_FOUND"
    PROPOSAL_EXPIRED = "PROPOSAL_EXPIRED"
    ZONE_CHANGED = "ZONE_CHANGED"
    ROLLBACK_CONFLICT = "ROLLBACK_CONFLICT"
    INVALID_CHANGE_STATE = "INVALID_CHANGE_STATE"
    CONFIRMATION_DECLINED = "CONFIRMATION_DECLINED"
    CONFIRMATION_UNAVAILABLE = "CONFIRMATION_UNAVAILABLE"
    RATE_LIMITED = "RATE_LIMITED"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
    DOMAIN_NOT_REGISTERED = "DOMAIN_NOT_REGISTERED"
    RDAP_UNSUPPORTED_TLD = "RDAP_UNSUPPORTED_TLD"


DEFAULT_HINTS: dict[ErrorCode, str] = {
    ErrorCode.VALIDATION_ERROR: "Fix the field named in 'field' and try again.",
    ErrorCode.DOMAIN_NOT_FOUND: "Use list_my_domains to see the domains you can manage.",
    ErrorCode.CHANGE_NOT_FOUND: "Create a new proposal with propose_dns_change.",
    ErrorCode.PROPOSAL_EXPIRED: "Create a new proposal with propose_dns_change.",
    ErrorCode.ZONE_CHANGED: "Read the records again with list_dns_records and create a new proposal.",
    ErrorCode.ROLLBACK_CONFLICT: "Rollback is not possible; create a new change instead.",
    ErrorCode.INVALID_CHANGE_STATE: "Create a new proposal if a change is still needed.",
    ErrorCode.CONFIRMATION_DECLINED: "Do not retry without a new request from the user.",
    ErrorCode.CONFIRMATION_UNAVAILABLE: "The change requires an MCP client that supports confirmations.",
    ErrorCode.RATE_LIMITED: "Wait the number of seconds in 'retry_after_s' before trying again.",
    ErrorCode.UPSTREAM_UNAVAILABLE: "The registry or resolver did not respond; try again later.",
    ErrorCode.DOMAIN_NOT_REGISTERED: "The domain is not registered; there is nothing to look up.",
    ErrorCode.RDAP_UNSUPPORTED_TLD: (
        "Registration data is not available over RDAP for this TLD; for your own zones use list_dns_records."
    ),
}


class ErrorPayload(BaseModel):
    """Structured content of an error result."""

    model_config = ConfigDict(extra="forbid")

    code: ErrorCode
    message: str
    hint: str
    field: str | None = None
    retry_after_s: int | None = None
    current_status: str | None = None


class DomainError(Exception):
    """An anticipated failure that becomes an error result with a stable code."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        hint: str | None = None,
        field: str | None = None,
        retry_after_s: int | None = None,
        current_status: str | None = None,
    ) -> None:
        super().__init__(message)
        self.payload = ErrorPayload(
            code=code,
            message=message,
            hint=hint or DEFAULT_HINTS[code],
            field=field,
            retry_after_s=retry_after_s,
            current_status=current_status,
        )

    @property
    def code(self) -> ErrorCode:
        return self.payload.code


def validation_error(field: str, message: str, hint: str | None = None) -> DomainError:
    return DomainError(ErrorCode.VALIDATION_ERROR, message, field=field, hint=hint)
