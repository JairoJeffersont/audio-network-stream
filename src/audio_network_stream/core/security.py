"""Senhas (PBKDF2) e tokens de sessão HMAC — apenas biblioteca padrão."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

PBKDF2_ITERATIONS = 310_000
PBKDF2_ALGORITHM = "sha256"


def hash_password(password: str) -> str:
    """Gera ``pbkdf2_sha256$iterações$salt$hash`` (salt e hash em base64url)."""
    if not isinstance(password, str) or not password:
        raise ValueError("A senha não pode ser vazia.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        PBKDF2_ALGORITHM, password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return "pbkdf2_sha256${}${}${}".format(
        PBKDF2_ITERATIONS,
        base64.urlsafe_b64encode(salt).decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="),
    )


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def verify_password(password: str, stored: str) -> bool:
    """Verifica uma senha contra o hash armazenado, em tempo constante."""
    if not stored or not isinstance(password, str):
        return False
    try:
        scheme, iterations_raw, salt_raw, digest_raw = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iterations_raw)
        salt = _b64decode(salt_raw)
        expected = _b64decode(digest_raw)
    except Exception:  # noqa: BLE001
        return False
    candidate = hashlib.pbkdf2_hmac(
        PBKDF2_ALGORITHM, password.encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(candidate, expected)


class TokenManager:
    """Emite e valida tokens de sessão para clientes quando a senha está ativa.

    O segredo fica em ``config_dir/secret.key`` (permissão 600). Tokens continuam
    válidos após reinícios do servidor até expirarem.
    """

    def __init__(self, secret_path: Path | str, ttl_seconds: int) -> None:
        self.secret_path = Path(secret_path)
        self.ttl_seconds = int(ttl_seconds)
        self._lock = threading.Lock()
        self._secret = self._load_or_create_secret()

    def _load_or_create_secret(self) -> bytes:
        try:
            raw = self.secret_path.read_text(encoding="ascii").strip()
            secret = base64.urlsafe_b64decode(raw.encode("ascii"))
            if len(secret) >= 32:
                return secret
        except (OSError, ValueError):
            pass
        return self._write_new_secret()

    def rotate_secret(self) -> None:
        """Gera um novo segredo (invalida imediatamente todos os tokens emitidos)."""
        with self._lock:
            self._secret = self._write_new_secret()

    def _write_new_secret(self) -> bytes:
        secret = secrets.token_bytes(32)
        self.secret_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.secret_path.with_name(self.secret_path.name + ".tmp")
        tmp_path.write_text(base64.urlsafe_b64encode(secret).decode("ascii"), encoding="ascii")
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, self.secret_path)
        return secret

    def issue(self, now: float | None = None) -> str:
        current = time.time() if now is None else now
        payload = {"exp": int(current + self.ttl_seconds), "nonce": secrets.token_hex(8)}
        body = base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":")).encode("utf-8")
        ).decode("ascii").rstrip("=")
        signature = hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{body}.{signature}"

    def verify(self, token: str | None, now: float | None = None) -> bool:
        if not token or "." not in token or len(token) > 512:
            return False
        body, _, signature = token.partition(".")
        expected = hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            return False
        try:
            payload = json.loads(_b64decode(body))
            return int(payload["exp"]) > int(time.time() if now is None else now)
        except Exception:  # noqa: BLE001
            return False
