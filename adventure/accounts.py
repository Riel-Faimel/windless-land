"""Account records and credential helpers.

Accounts are persisted inside each world save.  Passwords are stored only as
salted PBKDF2-HMAC-SHA256 verifiers; resume tokens are random opaque bearer
secrets and only their SHA-256 digests are persisted.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from .actors import (
    normalize_actor_id,
    normalize_actor_kind,
    normalize_actor_name,
)

ACCOUNT_STORE_VERSION = 1
PASSWORD_SCHEME = "pbkdf2_sha256"
PASSWORD_ITERATIONS = 240_000
PASSWORD_SALT_BYTES = 16
MIN_PASSWORD_LENGTH = 4
MAX_PASSWORD_LENGTH = 256
RESUME_TOKEN_BYTES = 32


class AccountError(Exception):
    """An account operation was rejected with a stable API error."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _normalize_account_name(name: Any) -> str:
    return normalize_actor_name(name, "account")


def _password_bytes(password: Any) -> bytes:
    if not isinstance(password, str):
        raise ValueError("password must be a string")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")
    return password.encode("utf-8")


def _encode_password_hash(password: str, *, salt: bytes, iterations: int) -> str:
    digest = hashlib.pbkdf2_hmac(
        "sha256", _password_bytes(password), salt, iterations
    )
    return "$".join(
        (
            PASSWORD_SCHEME,
            str(iterations),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        )
    )


def _parse_password_hash(encoded: Any) -> tuple[int, bytes, bytes]:
    if not isinstance(encoded, str):
        raise ValueError("password hash must be a string")
    parts = encoded.split("$")
    if len(parts) != 4 or parts[0] != PASSWORD_SCHEME:
        raise ValueError("unsupported password hash")
    try:
        iterations = int(parts[1])
        salt = base64.b64decode(parts[2], validate=True)
        digest = base64.b64decode(parts[3], validate=True)
    except (ValueError, TypeError) as error:
        raise ValueError("malformed password hash") from error
    if iterations < 1 or not salt or not digest:
        raise ValueError("malformed password hash")
    return iterations, salt, digest


def hash_password(password: str) -> str:
    """Return a fresh salted verifier suitable for storage."""
    _password_bytes(password)
    return _encode_password_hash(
        password,
        salt=secrets.token_bytes(PASSWORD_SALT_BYTES),
        iterations=PASSWORD_ITERATIONS,
    )


def validate_password(password: Any) -> None:
    """Validate a plaintext password before creating an account."""
    _password_bytes(password)


def verify_password(password: str, encoded: str) -> bool:
    """Check *password* against a stored verifier without timing leaks."""
    try:
        candidate = _password_bytes(password)
        iterations, salt, expected = _parse_password_hash(encoded)
    except (TypeError, ValueError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", candidate, salt, iterations)
    return hmac.compare_digest(actual, expected)


def _hash_resume_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_resume_token() -> str:
    return secrets.token_urlsafe(RESUME_TOKEN_BYTES)


@dataclass(slots=True)
class Account:
    """One persistent account and its sole actor in this world."""

    name: str
    kind: str
    actor_id: str
    password_hash: str
    resume_revision: int = 0
    resume_token_hash: str | None = None
    #: Runtime-only presence timestamp; never serialized.
    last_seen: float | None = None

    def __post_init__(self) -> None:
        self.name = _normalize_account_name(self.name)
        self.kind = normalize_actor_kind(self.kind)
        self.actor_id = normalize_actor_id(self.actor_id)
        if not isinstance(self.password_hash, str):
            raise ValueError("passwordHash must be a string")
        _parse_password_hash(self.password_hash)
        if isinstance(self.resume_revision, bool) or not isinstance(
            self.resume_revision, int
        ) or self.resume_revision < 0:
            raise ValueError("resumeRevision must be a non-negative integer")
        if self.resume_token_hash is not None and not isinstance(
            self.resume_token_hash, str
        ):
            raise ValueError("resumeTokenHash must be a string or null")
        if self.resume_token_hash == "":
            raise ValueError("resumeTokenHash must not be empty")

    def to_payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "actorId": self.actor_id,
            "passwordHash": self.password_hash,
            "resumeRevision": self.resume_revision,
            "resumeTokenHash": self.resume_token_hash,
        }

    @classmethod
    def from_payload(cls, payload: Any) -> "Account":
        if not isinstance(payload, Mapping):
            raise ValueError("account entry must be an object")
        required = (
            "name",
            "kind",
            "actorId",
            "passwordHash",
            "resumeRevision",
            "resumeTokenHash",
        )
        missing = [key for key in required if key not in payload]
        if missing:
            raise ValueError(f"account is missing fields: {', '.join(missing)}")
        return cls(
            name=payload["name"],
            kind=payload["kind"],
            actor_id=payload["actorId"],
            password_hash=payload["passwordHash"],
            resume_revision=payload["resumeRevision"],
            resume_token_hash=payload["resumeTokenHash"],
        )


class AccountStore:
    """World-scoped accounts with case-insensitive unique nicknames."""

    def __init__(self, accounts: Iterable[Account] = ()) -> None:
        self._by_name: dict[str, Account] = {}
        self._by_actor: dict[str, Account] = {}
        for account in accounts:
            if not isinstance(account, Account):
                raise TypeError("accounts must contain Account instances")
            name_key = account.name.casefold()
            if name_key in self._by_name:
                raise ValueError(f"duplicate account name {account.name!r}")
            if account.actor_id in self._by_actor:
                raise ValueError(f"duplicate account actor {account.actor_id!r}")
            self._by_name[name_key] = account
            self._by_actor[account.actor_id] = account

    def __len__(self) -> int:
        return len(self._by_name)

    def __iter__(self) -> Iterator[Account]:
        return iter(self._by_name.values())

    @property
    def accounts(self) -> tuple[Account, ...]:
        return tuple(self._by_name.values())

    def by_name(self, name: str) -> Account | None:
        try:
            clean = _normalize_account_name(name)
        except (TypeError, ValueError):
            return None
        return self._by_name.get(clean.casefold())

    def by_actor(self, actor_id: str) -> Account | None:
        return self._by_actor.get(actor_id)

    def register(
        self,
        name: str,
        password: str,
        kind: str,
        actor_id: str,
    ) -> tuple[Account, str]:
        clean_name = _normalize_account_name(name)
        clean_kind = normalize_actor_kind(kind)
        clean_actor_id = normalize_actor_id(actor_id)
        if clean_name.casefold() in self._by_name:
            raise AccountError(409, "ACCOUNT_EXISTS", f"Account {clean_name!r} already exists.")
        if clean_actor_id in self._by_actor:
            raise AccountError(409, "ACTOR_ALREADY_LINKED", "Actor is already linked to an account.")
        token = _new_resume_token()
        account = Account(
            name=clean_name,
            kind=clean_kind,
            actor_id=clean_actor_id,
            password_hash=hash_password(password),
            resume_revision=1,
            resume_token_hash=_hash_resume_token(token),
        )
        self._by_name[clean_name.casefold()] = account
        self._by_actor[clean_actor_id] = account
        return account, token

    def verify_credentials(self, name: str, password: str) -> Account:
        account = self.by_name(name)
        if account is None or not verify_password(password, account.password_hash):
            raise AccountError(401, "INVALID_CREDENTIALS", "Invalid account name or password.")
        return account

    def rotate_resume_token(self, account: Account) -> str:
        token = _new_resume_token()
        account.resume_revision += 1
        account.resume_token_hash = _hash_resume_token(token)
        return token

    def find_by_resume_token(self, resume_token: str) -> Account | None:
        if not isinstance(resume_token, str) or not resume_token:
            return None
        digest = _hash_resume_token(resume_token)
        for account in self._by_name.values():
            stored = account.resume_token_hash
            if stored is not None and hmac.compare_digest(stored, digest):
                return account
        return None

    def revoke_resume_token(self, account: Account) -> None:
        account.resume_revision += 1
        account.resume_token_hash = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "version": ACCOUNT_STORE_VERSION,
            "accounts": [account.to_payload() for account in self._by_name.values()],
        }

    @classmethod
    def from_payload(cls, payload: Any) -> "AccountStore":
        if not isinstance(payload, Mapping):
            raise ValueError("accounts payload must be an object")
        if payload.get("version") != ACCOUNT_STORE_VERSION:
            raise ValueError(
                f"unsupported accounts version {payload.get('version')!r}; "
                f"supported is {ACCOUNT_STORE_VERSION}"
            )
        if "accounts" not in payload or not isinstance(payload["accounts"], list):
            raise ValueError("accounts payload must contain a list")
        return cls(Account.from_payload(item) for item in payload["accounts"])


__all__ = [
    "ACCOUNT_STORE_VERSION",
    "Account",
    "AccountError",
    "AccountStore",
    "hash_password",
    "validate_password",
    "verify_password",
]
