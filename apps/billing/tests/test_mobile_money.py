import io
import json
from decimal import Decimal
from uuid import uuid4

import pytest

from apps.billing import providers
from apps.billing.models import Payment, PaymentProviderAccount
from apps.billing.providers import MomoCredentials, MtnMomoClient, PaymentStatus
from apps.billing.tasks import check_mobile_money
from common.tenancy.context import tenant_context
from tests.commerce import branch, product, sale, stock

pytestmark = pytest.mark.django_db

CREDENTIALS = {
    "environment": "sandbox",
    "api_user": "user-1",
    "api_key": "secret-key",
    "subscription_key": "sub-key",
    "target_environment": "sandbox",
}


class FakeResponse(io.BytesIO):
    status = 202

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_client_gets_token_then_requests_payment(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request.full_url, dict(request.headers), request.data))
        if request.full_url.endswith("/collection/token/"):
            return FakeResponse(json.dumps({"access_token": "T", "expires_in": 3600}).encode())
        return FakeResponse(b"")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = MtnMomoClient(MomoCredentials("u", "k", "s", "sandbox"), environment="sandbox")
    reference = uuid4()
    client.request_to_pay(
        reference=reference,
        amount=Decimal("5000.0000"),
        currency="UGX",
        msisdn="256772000000",
        external_id="INV-2026-000001",
        note="Payment",
    )
    token_call, pay_call = calls
    assert token_call[1]["Authorization"].startswith("Basic ")
    assert pay_call[0] == "https://sandbox.momodeveloper.mtn.com/collection/v1_0/requesttopay"
    assert (
        pay_call[1]["X-reference-id"] == str(reference)
        and pay_call[1]["Authorization"] == "Bearer T"
    )
    body = json.loads(pay_call[2])
    assert body["currency"] == "EUR"  # the MTN sandbox only accepts EUR
    assert body["payer"] == {"partyIdType": "MSISDN", "partyId": "256772000000"}


@pytest.mark.parametrize(
    ("reply", "state"),
    [
        ({"status": "SUCCESSFUL", "financialTransactionId": "F1"}, "successful"),
        ({"status": "FAILED", "reason": "PAYER_NOT_FOUND"}, "failed"),
        ({"status": "PENDING"}, "pending"),
    ],
)
def test_status_mapping(monkeypatch, reply, state):
    monkeypatch.setattr(MtnMomoClient, "_token", lambda self: "T")
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda request, timeout: FakeResponse(json.dumps(reply).encode())
    )
    client = MtnMomoClient(MomoCredentials("u", "k", "s", "sandbox"), environment="sandbox")
    assert client.status(uuid4()).state == state


def _setup(new_org, client_for, django_capture_on_commit_callbacks):
    org, owner = new_org()
    shop = branch(org)
    item = product(org, price="5000")
    stock(org, item, shop, 5, 1000)
    client = client_for(owner, org)
    assert (
        client.put(
            "/api/v1/billing/payment-providers/mtn-momo/", CREDENTIALS, format="json"
        ).status_code
        == 200
    )
    invoice = sale(client, shop, [(item, 1)]).json()
    return org, client, invoice


def test_credentials_are_encrypted_and_never_returned(
    new_org, client_for, django_capture_on_commit_callbacks
):
    org, client, _invoice = _setup(new_org, client_for, django_capture_on_commit_callbacks)
    shown = client.get("/api/v1/billing/payment-providers/mtn-momo/").json()
    assert shown == {"configured": True, "environment": "sandbox"}
    with tenant_context(org.id):
        assert "secret-key" not in PaymentProviderAccount.objects.get().encrypted_credentials


def test_mobile_money_payment_completes_only_when_mtn_confirms(
    new_org, client_for, django_capture_on_commit_callbacks, monkeypatch, api
):
    org, client, invoice = _setup(new_org, client_for, django_capture_on_commit_callbacks)
    requested: list[object] = []
    outcome = {"state": PaymentStatus("pending")}
    monkeypatch.setattr(MtnMomoClient, "request_to_pay", lambda self, **kw: requested.append(kw))
    monkeypatch.setattr(MtnMomoClient, "status", lambda self, ref: outcome["state"])
    monkeypatch.setattr(
        check_mobile_money, "apply_async", lambda *a, **k: None
    )  # drive checks by hand

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            f"/api/v1/invoices/{invoice['id']}/mobile-money/",
            {"phone": "+256772123456", "amount": "5000"},
            format="json",
        )
    assert response.status_code == 202 and response.json()["status"] == "pending"
    payment_id = response.json()["id"]
    assert requested and requested[0]["msisdn"] == "256772123456"  # type: ignore[index]

    # A forged callback cannot mark it paid: it only triggers a check, and MTN says pending.
    from celery.exceptions import Retry

    monkeypatch.setattr(check_mobile_money, "delay", lambda **kw: requested.append(("check", kw)))
    forged = api.post(
        f"/api/v1/payments/callbacks/mtn-momo/{org.id}/{payment_id}/",
        {"status": "SUCCESSFUL"},
        format="json",
    )
    assert forged.status_code == 202
    with pytest.raises(Retry):
        check_mobile_money.run(payment_id=payment_id, organisation_id=str(org.id))
    assert client.get(f"/api/v1/payments/{payment_id}/").json()["status"] == "pending"

    outcome["state"] = PaymentStatus("successful", provider_transaction_id="MTN-123")
    with django_capture_on_commit_callbacks(execute=True):
        assert (
            check_mobile_money.run(payment_id=payment_id, organisation_id=str(org.id))
            == "successful"
        )
    detail = client.get(f"/api/v1/invoices/{invoice['id']}/").json()
    assert detail["status"] == "paid" and detail["payments"][0]["reference"] == "MTN-123"
    assert (
        check_mobile_money.run(payment_id=payment_id, organisation_id=str(org.id)) == "settled"
    )  # idempotent


def test_declined_mobile_money_marks_payment_failed(
    new_org, client_for, django_capture_on_commit_callbacks, monkeypatch
):
    org, client, invoice = _setup(new_org, client_for, django_capture_on_commit_callbacks)
    monkeypatch.setattr(MtnMomoClient, "request_to_pay", lambda self, **kw: None)
    monkeypatch.setattr(
        MtnMomoClient, "status", lambda self, ref: PaymentStatus("failed", reason="PAYER_NOT_FOUND")
    )
    monkeypatch.setattr(check_mobile_money, "apply_async", lambda *a, **k: None)
    with django_capture_on_commit_callbacks(execute=True):
        payment_id = client.post(
            f"/api/v1/invoices/{invoice['id']}/mobile-money/",
            {"phone": "+256772123456", "amount": "5000"},
            format="json",
        ).json()["id"]
    check_mobile_money.run(payment_id=payment_id, organisation_id=str(org.id))
    with tenant_context(org.id):
        payment = Payment.objects.get(pk=payment_id)
    assert (payment.status, payment.failure_reason) == ("failed", "PAYER_NOT_FOUND")
    assert client.get(f"/api/v1/invoices/{invoice['id']}/").json()["status"] == "issued"


def test_callback_for_another_organisation_changes_nothing(
    new_org, client_for, django_capture_on_commit_callbacks, monkeypatch
):
    _org, client, invoice = _setup(new_org, client_for, django_capture_on_commit_callbacks)
    other, _ = new_org("Other", "other@example.com")
    monkeypatch.setattr(MtnMomoClient, "request_to_pay", lambda self, **kw: None)
    monkeypatch.setattr(check_mobile_money, "apply_async", lambda *a, **k: None)
    with django_capture_on_commit_callbacks(execute=True):
        payment_id = client.post(
            f"/api/v1/invoices/{invoice['id']}/mobile-money/",
            {"phone": "+256772123456", "amount": "5000"},
            format="json",
        ).json()["id"]
    # Wrong organisation in the URL: row-level security hides the payment.
    assert check_mobile_money.run(payment_id=payment_id, organisation_id=str(other.id)) == "settled"


def test_mobile_money_needs_configuration(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    item = product(org)
    stock(org, item, shop, 5, 1)
    client = client_for(owner, org)
    invoice = sale(client, shop, [(item, 1)]).json()
    response = client.post(
        f"/api/v1/invoices/{invoice['id']}/mobile-money/",
        {"phone": "+256772123456", "amount": "100"},
        format="json",
    )
    assert response.status_code == 400 and response.json()["code"] == "provider_not_configured"
    assert providers.msisdn("+256772123456") == "256772123456"
