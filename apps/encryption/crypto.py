"""AES-256-GCM primitives. No database access and no key storage here."""

import base64
import hashlib
import hmac
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12


class DecryptionError(Exception):
    """Wrong key, wrong context or altered data. Carries no detail on purpose."""


def new_key() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def seal(key: bytes, plaintext: bytes, *, context: str) -> str:
    """Encrypt and authenticate. ``context`` is not secret, but the same value is needed to
    open the result, so a ciphertext cannot be moved to another organisation or column."""
    nonce = os.urandom(NONCE_BYTES)
    sealed = nonce + AESGCM(key).encrypt(nonce, plaintext, context.encode())
    return base64.urlsafe_b64encode(sealed).decode()


def unseal(key: bytes, sealed: str, *, context: str) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(sealed)
        return AESGCM(key).decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], context.encode())
    except (InvalidTag, ValueError) as exc:
        raise DecryptionError("The value could not be decrypted.") from exc


def keyed_hash(key: bytes, message: str) -> str:
    return hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
