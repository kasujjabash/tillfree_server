import pytest
from django.db import transaction

from apps.encryption.crypto import DecryptionError
from apps.encryption.models import DataKey
from apps.encryption.services import blind_index, decrypt_value, encrypt_value
from common.tenancy.context import tenant_context
from common.tenancy.exceptions import TenantContextMissing

pytestmark = [pytest.mark.security, pytest.mark.django_db]


def test_round_trip_never_repeats_a_ciphertext(org_a):
    with tenant_context(org_a.id):
        first = encrypt_value("penicillin", label="t.c")
        second = encrypt_value("penicillin", label="t.c")
        assert first != second and "penicillin" not in first
        assert decrypt_value(first, label="t.c") == "penicillin"
        assert DataKey.objects.count() == 1


def test_ciphertext_cannot_move_to_another_column_or_organisation(org_a, org_b):
    with tenant_context(org_a.id):
        value = encrypt_value("x", label="t.c")
        with pytest.raises(DecryptionError):
            decrypt_value(value, label="t.other")
    with tenant_context(org_b.id), pytest.raises(DecryptionError):
        decrypt_value(value, label="t.c")


def test_altered_ciphertext_is_refused(org_a):
    with tenant_context(org_a.id):
        value = encrypt_value("x" * 30, label="t.c")
        flipped = value[:-10] + ("A" if value[-10] != "A" else "B") + value[-9:]
        with pytest.raises(DecryptionError):
            decrypt_value(flipped, label="t.c")


def test_organisations_have_different_keys_stored_wrapped(org_a, org_b):
    wrapped = []
    for org in (org_a, org_b):
        with tenant_context(org.id):
            encrypt_value("x", label="t.c")
            wrapped.append(DataKey.objects.get().wrapped_key)
    assert wrapped[0] != wrapped[1] and all(w.startswith("dev:") for w in wrapped)


def test_a_key_from_a_rolled_back_transaction_is_never_reused(org_a):
    with tenant_context(org_a.id):
        with pytest.raises(RuntimeError), transaction.atomic():  # noqa: PT012
            encrypt_value("lost", label="t.c")
            raise RuntimeError
        kept = encrypt_value("kept", label="t.c")
        assert DataKey.objects.get().id.hex in kept
        assert decrypt_value(kept, label="t.c") == "kept"


def test_old_master_key_still_opens_data_after_rotation(org_a, settings):
    with tenant_context(org_a.id):
        value = encrypt_value("x", label="t.c")
        settings.DATA_MASTER_KEYS = {"new": b"n" * 32, **settings.DATA_MASTER_KEYS}
        assert decrypt_value(value, label="t.c") == "x"


def test_blind_index_matches_only_within_one_organisation_and_column(org_a, org_b):
    with tenant_context(org_a.id):
        a = blind_index("+256712345678", label="t.phone")
        assert a == blind_index("+256712345678", label="t.phone")
        assert a != blind_index("+256712345678", label="t.other")
        assert blind_index("", label="t.phone") == ""
    with tenant_context(org_b.id):
        assert a != blind_index("+256712345678", label="t.phone")


def test_encryption_without_a_tenant_is_refused(db):
    with pytest.raises(TenantContextMissing):
        encrypt_value("x", label="t.c")
