"""Payment provider adapters.

MTN Mobile Money (MoMo) Collections — "request to pay":
1. ``POST /collection/token/`` (Basic api_user:api_key) -> access token.
2. ``POST /collection/v1_0/requesttopay`` with our ``X-Reference-Id`` -> 202; the customer
   approves the payment on their phone.
3. ``GET /collection/v1_0/requesttopay/{reference}`` -> PENDING / SUCCESSFUL / FAILED.

Outcomes are always confirmed with step 3: a callback only tells us to check, its body is
never trusted. The URLs are fixed per environment (no user-supplied hosts).
"""

import base64
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.core.cache import cache

from common.crypto import decrypt

BASE_URLS = {
    "sandbox": "https://sandbox.momodeveloper.mtn.com",
    "production": "https://proxy.momoapi.mtn.com",
}


class ProviderError(Exception):
    pass


class TransientProviderError(ProviderError):
    """Retry later."""


class PermanentProviderError(ProviderError):
    """Will not succeed on retry (bad credentials, invalid number, rejected)."""


@dataclass(frozen=True)
class PaymentStatus:
    state: str  # "pending" | "successful" | "failed"
    reason: str = ""
    provider_transaction_id: str = ""


@dataclass(frozen=True)
class MomoCredentials:
    api_user: str
    api_key: str
    subscription_key: str
    target_environment: str  # "sandbox", or e.g. "mtnuganda" in production

    @classmethod
    def from_encrypted(cls, encrypted: str) -> MomoCredentials:
        data = json.loads(decrypt(encrypted))
        return cls(
            **{
                k: str(data[k])
                for k in ("api_user", "api_key", "subscription_key", "target_environment")
            }
        )


class MtnMomoClient:
    TIMEOUT = 15

    def __init__(self, credentials: MomoCredentials, *, environment: str) -> None:
        self.credentials = credentials
        self.environment = environment
        self.base = BASE_URLS[environment]

    def _request(
        self, method: str, path: str, *, headers: dict[str, str], body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        request = urllib.request.Request(  # noqa: S310 - fixed https base URL
            self.base + path,
            data=json.dumps(body).encode()
            if body is not None
            else (b"" if method == "POST" else None),
            headers={"Ocp-Apim-Subscription-Key": self.credentials.subscription_key, **headers},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.TIMEOUT) as response:  # noqa: S310
                raw = response.read()
                return response.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            if exc.code >= 500 or exc.code == 429:
                raise TransientProviderError(f"provider returned {exc.code}") from exc
            raise PermanentProviderError(f"provider rejected the request ({exc.code})") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TransientProviderError("provider unreachable") from exc

    def _token(self) -> str:
        key = f"momo-token:{self.environment}:{self.credentials.api_user}"
        token = cache.get(key)
        if token:
            return str(token)
        basic = base64.b64encode(
            f"{self.credentials.api_user}:{self.credentials.api_key}".encode()
        ).decode()
        _status, body = self._request(
            "POST", "/collection/token/", headers={"Authorization": f"Basic {basic}"}
        )
        token = str(body["access_token"])
        cache.set(key, token, max(int(body.get("expires_in", 3600)) - 60, 60))
        return token

    def _auth(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token()}",
            "X-Target-Environment": self.credentials.target_environment,
        }

    def request_to_pay(
        self,
        *,
        reference: UUID,
        amount: Decimal,
        currency: str,
        msisdn: str,
        external_id: str,
        note: str,
        callback_url: str = "",
    ) -> None:
        headers = {
            **self._auth(),
            "X-Reference-Id": str(reference),
            "Content-Type": "application/json",
        }
        if callback_url:
            headers["X-Callback-Url"] = callback_url
        self._request(
            "POST",
            "/collection/v1_0/requesttopay",
            headers=headers,
            body={
                "amount": str(amount.normalize()),
                # The MTN sandbox accepts EUR only; production uses the real currency.
                "currency": "EUR" if self.environment == "sandbox" else currency,
                "externalId": external_id[:50],
                "payer": {"partyIdType": "MSISDN", "partyId": msisdn},
                "payerMessage": note[:160],
                "payeeNote": note[:160],
            },
        )

    def status(self, reference: UUID) -> PaymentStatus:
        _code, body = self._request(
            "GET", f"/collection/v1_0/requesttopay/{reference}", headers=self._auth()
        )
        state = str((body or {}).get("status", "")).upper()
        if state == "SUCCESSFUL":
            return PaymentStatus(
                "successful", provider_transaction_id=str(body.get("financialTransactionId", ""))
            )
        if state in ("FAILED", "REJECTED", "TIMEOUT"):
            return PaymentStatus("failed", reason=str(body.get("reason", state))[:100])
        return PaymentStatus("pending")


def msisdn(e164_phone: str) -> str:
    """MoMo expects the number without "+", e.g. 256772123456."""
    return e164_phone.lstrip("+")
