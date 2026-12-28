# -*- coding: utf-8 -*-
"""Admin endpoints for managing authorized accounts and raw plain-text account list."""

from __future__ import annotations

import logging
from typing import List, Literal, Optional
from urllib.parse import unquote

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from api.deps import require_admin
from src.account_store import (
    AccountVersionConflictError,
    compute_account_counts,
    get_account_store,
)

logger = logging.getLogger(__name__)

router = APIRouter()

_ACTION_TO_STATUS = {
    "approve": "approved",
    "reject": "rejected",
    "disable": "disabled",
}


class UpsertAccountRequest(BaseModel):
    """Create or update a single account record."""

    email: str = Field(..., min_length=3, max_length=255)
    role: Literal["admin", "user"] = "user"
    status: Literal["approved", "pending", "rejected", "disabled"] = "approved"
    name: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=300)


class PatchAccountRequest(BaseModel):
    """Update fields on an existing account record."""

    role: Optional[Literal["admin", "user"]] = None
    status: Optional[Literal["approved", "pending", "rejected", "disabled"]] = None
    name: Optional[str] = Field(default=None, max_length=120)
    note: Optional[str] = Field(default=None, max_length=300)


class BatchDecisionRequest(BaseModel):
    """Approve, reject, or disable multiple selected accounts at once."""

    emails: List[str] = Field(default_factory=list)
    action: Literal["approve", "reject", "disable"]


class RawAccountsUpdateRequest(BaseModel):
    """Overwrite the raw plain-text account file with optional optimistic version check."""

    content: str
    version: Optional[str] = None


def _build_accounts_payload() -> dict:
    store = get_account_store()
    accounts = store.list_accounts()
    return {
        "accounts": [rec.to_dict() for rec in accounts],
        "counts": compute_account_counts(accounts),
        "filePath": str(store.file_path),
    }


@router.get(
    "/accounts",
    summary="List authorized and pending accounts",
    dependencies=[Depends(require_admin)],
)
def list_accounts():
    """Return all accounts, summary counts, and backing text file path."""
    return _build_accounts_payload()


@router.post(
    "/accounts",
    summary="Create or update an account",
    dependencies=[Depends(require_admin)],
)
def upsert_account(body: UpsertAccountRequest):
    """Create a new account or update an existing account entry."""
    store = get_account_store()
    try:
        account = store.upsert_account(
            email=body.email,
            role=body.role,
            status=body.status,
            name=body.name,
            note=body.note,
        )
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"error": "invalid_account", "message": str(exc)},
        )
    payload = _build_accounts_payload()
    payload["account"] = account.to_dict()
    return payload


@router.post(
    "/accounts/batch-decision",
    summary="Batch approve, reject, or disable accounts",
    dependencies=[Depends(require_admin)],
)
def batch_decision(body: BatchDecisionRequest):
    """Apply a status decision to multiple selected accounts."""
    if not body.emails:
        return JSONResponse(
            status_code=400,
            content={"error": "empty_selection", "message": "Select at least one account."},
        )
    target_status = _ACTION_TO_STATUS[body.action]
    store = get_account_store()
    try:
        updated = store.batch_update_status(body.emails, target_status)
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"error": "invalid_operation", "message": str(exc)},
        )
    payload = _build_accounts_payload()
    payload["updatedCount"] = len(updated)
    return payload


@router.get(
    "/accounts/raw",
    summary="Read raw plain-text account file",
    dependencies=[Depends(require_admin)],
)
def get_raw_accounts():
    """Return raw plain-text contents and version hash of the account file."""
    content, version, file_path = get_account_store().read_raw_text()
    return {
        "content": content,
        "version": version,
        "filePath": file_path,
    }


@router.put(
    "/accounts/raw",
    summary="Validate and overwrite raw plain-text account file",
    dependencies=[Depends(require_admin)],
)
def update_raw_accounts(body: RawAccountsUpdateRequest):
    """Validate syntax & admin invariant, then atomically save the raw account file."""
    store = get_account_store()
    try:
        accounts, new_version = store.write_raw_text(
            body.content,
            expected_version=body.version,
        )
    except AccountVersionConflictError as exc:
        return JSONResponse(
            status_code=409,
            content={"error": "version_conflict", "message": str(exc)},
        )
    except ValueError as exc:
        lines = [line for line in str(exc).splitlines() if line.strip()]
        return JSONResponse(
            status_code=400,
            content={
                "error": "validation_failed",
                "message": "Account file validation failed.",
                "errors": lines,
            },
        )
    return {
        "version": new_version,
        "accounts": [rec.to_dict() for rec in accounts],
        "counts": compute_account_counts(accounts),
        "filePath": str(store.file_path),
    }


@router.patch(
    "/accounts/{email:path}",
    summary="Update a single account",
    dependencies=[Depends(require_admin)],
)
def patch_account(email: str, body: PatchAccountRequest):
    """Update role, status, name, or note for a single account."""
    target = unquote(email).strip().lower()
    store = get_account_store()
    existing = store.get_account(target)
    if existing is None:
        return JSONResponse(
            status_code=404,
            content={"error": "account_not_found", "message": f"Account not found: {target}"},
        )
    try:
        account = store.upsert_account(
            email=target,
            role=body.role if body.role is not None else existing.role,
            status=body.status if body.status is not None else existing.status,
            name=body.name if body.name is not None else existing.name,
            note=body.note if body.note is not None else existing.note,
        )
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"error": "invalid_operation", "message": str(exc)},
        )
    payload = _build_accounts_payload()
    payload["account"] = account.to_dict()
    return payload


@router.delete(
    "/accounts/{email:path}",
    summary="Delete an account",
    dependencies=[Depends(require_admin)],
)
def delete_account(email: str):
    """Remove an account from the plain-text list while protecting the last admin."""
    target = unquote(email).strip().lower()
    store = get_account_store()
    try:
        deleted = store.delete_account(target)
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"error": "invalid_operation", "message": str(exc)},
        )
    if not deleted:
        return JSONResponse(
            status_code=404,
            content={"error": "account_not_found", "message": f"Account not found: {target}"},
        )
    return _build_accounts_payload()
