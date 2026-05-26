# -*- coding: utf-8 -*-
"""Credential encryption helpers for locally stored integration secrets."""
import base64
import hashlib
import logging
import os
import threading

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

logger = logging.getLogger(__name__)

KEY_FILE = os.path.join("data", ".credential_key")
LEGACY_SALT_FILE = os.path.join("data", ".salt")
_crypto_instance = None
_crypto_lock = threading.Lock()


class CredentialCrypto:
    def __init__(self, key: bytes):
        self.cipher = Fernet(key)

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return plaintext
        return self.cipher.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext:
            return ciphertext
        return self.cipher.decrypt(ciphertext.encode("ascii")).decode("utf-8")


def _key_from_configured_secret(secret: str) -> bytes:
    """Turn an arbitrary high-entropy application secret into a Fernet key."""
    return base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())


def _load_or_generate_key() -> bytes:
    from config import settings

    configured_secret = settings.CREDENTIAL_ENCRYPTION_KEY.strip()
    if configured_secret:
        return _key_from_configured_secret(configured_secret)

    if os.path.exists(KEY_FILE):
        with open(KEY_FILE, "rb") as f:
            key = f.read().strip()
        Fernet(key)  # validate persisted key before using it
        return key

    os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
    key = Fernet.generate_key()
    temp_file = f"{KEY_FILE}.tmp"
    with open(temp_file, "wb") as f:
        f.write(key)
    os.replace(temp_file, KEY_FILE)
    logger.info("已生成本机凭据加密主密钥: %s", KEY_FILE)
    return key


def get_default_crypto() -> CredentialCrypto:
    global _crypto_instance
    if _crypto_instance is None:
        with _crypto_lock:
            if _crypto_instance is None:
                _crypto_instance = CredentialCrypto(_load_or_generate_key())
    return _crypto_instance


def _decrypt_with_local_key_file(ciphertext: str) -> str:
    if not os.path.exists(KEY_FILE):
        raise InvalidToken
    with open(KEY_FILE, "rb") as f:
        local_key = f.read().strip()
    return CredentialCrypto(local_key).decrypt(ciphertext)


def _decrypt_legacy_token(ciphertext: str) -> str:
    """Read tokens encrypted by the previous ADMIN_KEY-derived scheme."""
    from config import settings

    if not os.path.exists(LEGACY_SALT_FILE):
        raise InvalidToken
    with open(LEGACY_SALT_FILE, "rb") as f:
        salt = f.read()
    password = (settings.ADMIN_KEY or "shopify_translator_default_secret").encode("utf-8")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=100000,
    )
    key = base64.urlsafe_b64encode(kdf.derive(password))
    legacy_cipher = Fernet(key)
    decoded = base64.urlsafe_b64decode(ciphertext.encode("ascii"))
    return legacy_cipher.decrypt(decoded).decode("utf-8")


def encrypt_token(token: str) -> str:
    return get_default_crypto().encrypt(token)


def decrypt_token(encrypted_token: str) -> str:
    try:
        return get_default_crypto().decrypt(encrypted_token)
    except (InvalidToken, ValueError):
        try:
            return _decrypt_with_local_key_file(encrypted_token)
        except (InvalidToken, ValueError):
            pass
        try:
            return _decrypt_legacy_token(encrypted_token)
        except Exception as exc:
            raise ValueError("无法解密店铺凭据，请重新保存该店铺 token") from exc
