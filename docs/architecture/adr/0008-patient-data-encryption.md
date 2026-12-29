# ADR-0008: Patient data encrypted with a key per organisation

- Status: Accepted (2026-12-27, approved by the product owner)

## Context
Fernet with one platform key (`FIELD_ENCRYPTION_KEYS`) protects small secrets such as TOTP seeds. Patient data needs stronger separation: one organisation's key must not open another's data, and staff must still find patients by phone or NIN.

## Decision
- `apps.encryption` encrypts with AES-256-GCM. Each organisation has a random data key, stored only wrapped by a master key from the environment (`DATA_MASTER_KEYS`).
- The organisation and the column are authenticated with every value, so a ciphertext copied to another organisation or column does not open.
- Each value names its data key, and keys are cached by row id. A key created in a transaction that rolls back can never be used for later data.
- Phone and NIN have a keyed hash (HMAC-SHA256, `LOOKUP_HASH_KEY`) for exact-match search. Names stay readable so staff can search part of a name.
- Existing Fernet uses are unchanged.

## Consequences
- Losing the master key makes patient data unreadable; losing the lookup key makes it unsearchable. Back both up apart from the database.
- Master keys rotate by adding a new first key. Old ones must stay configured until data keys are re-wrapped; no command for that exists yet.
- Encrypted columns cannot be filtered or sorted; Django refuses such a query.
- Moving to a KMS changes only `_wrap` and `_unwrap`.
- A value swapped between two patients in the same column by someone with write access to the database would not be detected.
