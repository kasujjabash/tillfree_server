"""Envelope encryption: each organisation's data key encrypts its data, and a master key
from the environment (later a KMS) encrypts the data keys.

Everything runs inside ``tenant_context`` and uses that organisation's key.
"""

from functools import lru_cache
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, transaction

from common.tenancy.context import get_current_organisation_id
from common.tenancy.exceptions import TenantContextMissing

from .crypto import DecryptionError, keyed_hash, new_key, seal, unseal
from .models import DataKey

PREFIX = "v1"


def _organisation_id() -> UUID:
    organisation_id = get_current_organisation_id()
    if organisation_id is None:
        raise TenantContextMissing("Encryption needs tenant_context() to choose the key.")
    return organisation_id


# ------------------------------------------------------------------ data keys
def _wrap(key: bytes, organisation_id: UUID) -> str:
    master_id, master = next(iter(settings.DATA_MASTER_KEYS.items()))
    return f"{master_id}:{seal(master, key, context=f'data-key|{organisation_id}')}"


def _unwrap(wrapped: str, organisation_id: UUID) -> bytes:
    master_id, _sep, sealed = wrapped.partition(":")
    master = settings.DATA_MASTER_KEYS.get(master_id)
    if master is None:
        raise DecryptionError("The master key for this data key is not configured.")
    return unseal(master, sealed, context=f"data-key|{organisation_id}")


@lru_cache(maxsize=512)
def _data_key(organisation_id: UUID, key_id: UUID) -> bytes:
    # Cached by the row's id, never "the active key of organisation X": a key created in a
    # transaction that rolls back can then never be used to encrypt later data.
    row = DataKey.objects.filter(pk=key_id).first()
    if row is None:
        raise DecryptionError("Unknown data key.")
    return _unwrap(row.wrapped_key, organisation_id)


def _active_key_id(organisation_id: UUID) -> UUID:
    active = DataKey.objects.filter(is_active=True).values_list("id", flat=True)
    if (key_id := active.first()) is not None:
        return key_id
    try:
        with transaction.atomic():
            return DataKey.objects.create(wrapped_key=_wrap(new_key(), organisation_id)).id
    except IntegrityError:  # created by a concurrent request
        return active.get()


# ------------------------------------------------------------------ values
def encrypt_value(plaintext: str, *, label: str) -> str:
    """``label`` names where the value lives (table.column) and is needed to decrypt it."""
    organisation_id = _organisation_id()
    key_id = _active_key_id(organisation_id)
    key = _data_key(organisation_id, key_id)
    sealed = seal(key, plaintext.encode(), context=f"{organisation_id}|{label}")
    return f"{PREFIX}.{key_id.hex}.{sealed}"


def decrypt_value(ciphertext: str, *, label: str) -> str:
    organisation_id = _organisation_id()
    prefix, _sep, rest = ciphertext.partition(".")
    key_hex, _sep, sealed = rest.partition(".")
    if prefix != PREFIX or not sealed:
        raise DecryptionError("Not an encrypted value.")
    key = _data_key(organisation_id, UUID(hex=key_hex))
    return unseal(key, sealed, context=f"{organisation_id}|{label}").decode()


def blind_index(value: str, *, label: str) -> str:
    """Keyed hash for exact-match lookups on an encrypted column. Equal values in different
    organisations or columns give unrelated hashes. Normalise ``value`` first."""
    if not value:
        return ""
    return keyed_hash(settings.LOOKUP_HASH_KEY, f"{_organisation_id()}|{label}|{value}")
