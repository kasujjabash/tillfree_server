# 10 — Roadmap, Risks and Open Decisions

## 1. Phased roadmap

Each phase ends with its exit criteria met, tests passing in CI, and documentation updated. A phase is not done because endpoints return 200.

### Phase 1 — Foundation ✅ implemented 2026-11-09
**Builds:** `pyproject.toml` + `uv.lock`; settings split (`base/development/testing/production`) with environment validation; Dockerfile (multi-stage, non-root) and Compose (postgres with RLS roles, redis, migrate, api, worker, beat); Celery app; `common/` (UUIDv7, `TimeStampedModel`, `TenantModel` + `TenantManager` + `tenant_context` + RLS migration operation + `TenantTask` + deploy checks, minimal `Organisation` tenant root, problem+json exception handler, cursor pagination, request-ID + structlog, health endpoints); custom `User` model (email login, phone, Argon2id); Ruff, mypy, import-linter, pytest config; CI pipeline; README with setup/run/test instructions.
**Removed:** the original MVP apps. They remain in git history at commit `69fdfdb` for the Phase 4 port ([ADR-0006](adr/0006-existing-mvp-disposition.md)).
**Deferred:** `RequestContext` and the tenant base view move to Phase 2, where memberships exist to build them from.
**Exit:** `docker compose up` gives a running API with `/health/ready/` green; the test suite proves RLS fails closed on a sample tenant table and that tenant context does not survive connection reuse; CI green.

### Phase 2 — Identity, organisations, access, audit ✅ implemented 2026-11-09
**Builds:** registration, email verification, login/refresh/logout, sessions list/revoke, password reset, TOTP MFA, throttling; organisations, settings, branches, departments, memberships, invitations; permissions registry, role templates, custom roles, branch-scoped assignments, `authorize()`; platform staff + support-access grants; audit log.
**Exit:** cross-tenant, IDOR, privilege-escalation, branch-restriction and token (expired/revoked/reused) security suites pass; OpenAPI documents permissions per endpoint.
**Delivered:** everything listed, plus email change, time-boxed owner-approved support access, and the architecture checks in CI. 222 tests (security suites for cross-tenant access, IDOR, privilege escalation, branch scope, token reuse/expiry/revocation, brute force), 91% coverage, OpenAPI schema with zero warnings.
**Decided while building:** sensitive role grants are audited and emailed to all Owners (no second approver); web clients keep the refresh token in an HttpOnly cookie, mobile clients in the body; rate limits fail closed when Redis is down (the readiness probe then takes the instance out of rotation).

### Phase 3 — Platform services ✅ implemented 2026-11-10
**Builds:** localisation reference data and country configuration (seeded for UG, KE, TZ, RW as a start); `Money`; modules, plans, subscriptions, entitlements, usage limits (entitlement enforcement in `authorize()`); notifications (email adapter, one SMS adapter, in-app, templates, preferences, retries); documents (presigned upload/download, scan status); transactional outbox.
**Exit:** a module can be enabled/disabled per organisation and the backend enforces it; notifications deliver with retries and tenant isolation; file access security tests pass.
**Delivered:** as listed. 314 tests at 91% coverage; schema with zero warnings; end-to-end journey verified on a live server under the restricted database role.
**Decided while building:** organisation/branch country and currency are validated against reference data in services rather than by cross-domain foreign keys; plan limits count pending invitations as seats; the outbox is outside RLS (ADR-0007); organisation-written notification templates are placeholders-only; production requires a malware scanner and persistent storage.
**Needs a decision from you:** plan prices per currency and final limits (seeded values are placeholders); tax rates confirmed by a tax adviser; the SMS sender ID; which S3-compatible provider and region (ties to data residency).

### Phase 4 — Shared operational capabilities ✅ implemented 2026-11-10
**Builds:** people/workforce (staff profiles linked to memberships), customers, inventory (porting the existing FEFO batch and stock movement logic), procurement/suppliers, billing foundations (tenant invoices, payments, one mobile-money provider adapter), reporting foundations (async exports, daily aggregates), workflows only if two concrete use cases need them.
**Exit:** load tests meet targets on inventory and billing endpoints; idempotency on money/stock operations.
**Delivered:** people (staff profiles with encrypted personal details), customers, inventory (products, categories, suppliers, FEFO batches, append-only stock movements, receive/write-off/count/transfer, purchase orders, daily stock alerts, valuation), billing (VAT-aware invoices and counter sales, payments, voids and refunds that return stock, MTN MoMo request-to-pay), finance (daily sales and payment aggregates fed by billing events, sales and top-product reports, CSV exports through documents). 427 tests at 91% coverage; schema with zero warnings; a pharmacy's full day verified end to end on a live server under the restricted database role. Workflows were not built (no two concrete use cases yet).
**Not yet done:** load tests against the targets. Idempotency is in place (sales by `client_reference`, payments by `Idempotency-Key`, stock by row locks), but throughput has only been checked functionally.
**Decided while building:** VAT is charged only when the business is VAT-registered, at the branch country's rate, with tax-inclusive or tax-exclusive prices per organisation; cost of goods is captured per sale from the FEFO batches consumed; mobile-money results are confirmed by asking MTN, never by trusting the callback; reports read daily aggregates (rebuildable from invoices) instead of scanning invoices; money is always serialised as strings.
**Fixed while building:** work scheduled with `on_commit` inside a tenant transaction could see a tenant marker whose database setting had already ended, so its queries returned nothing. `tenant_context` now clears the marker before commit, and two regression tests cover it.

### Phase 5 — Industry experiences
**Business:** products/services, sales/POS, invoicing, expenses, financial reports — on top of shared inventory, customers and billing. The current pharmacy retail behaviour (prescription-only items, FEFO, public catalogue) becomes a configuration of this module.
**Healthcare finance** (requested 2026-11-09): consultation, lab and procedure fees, pharmacy sales, patient bills and payments, insurance claims, daily cash-up and owner revenue reports, all built on the shared billing and finance domain (Phase 4) rather than separately. Owners and administrators see financial and operational figures by default, not clinical details.
**Healthcare, first slice** ✅ implemented 2026-12-27: patients with consent, care teams, access log, appointments, per-organisation encryption. Healthcare was moved ahead of Business by the product owner (`brief.md`). Next: home-care visits, then bedside care, scheduling, laboratory, medicine delivery, clinical records, QR codes.
**Onboarding** ✅ implemented 2026-12-27: every endpoint for the sign-in and onboarding designs (08-api §13). Plans, trials and limits are switched off while building (`PLANS_ENABLED=false`). Before switching them on: choose the default plan (`starter` has no healthcare), give existing organisations a subscription, and decide on read-only mode for lapsed subscriptions.
**Healthcare, clinical workflows:** only after a clinical advisory process: patient registration and consent, appointments, care-team assignment, then encounters, lab and pharmacy. Clinical workflows are specified and signed off by qualified healthcare professionals before they are built.

## 2. Requirements challenged

| Requirement | Concern | Recommendation |
|-------------|---------|----------------|
| Separate `memberships`, `permissions`, `countries`, `core` apps | Creates dependency cycles and a dumping-ground app | Merge as in [02](02-project-structure.md) |
| "Consistent response structures" interpreted as a success envelope | Duplicates HTTP status, adds noise to every client | No envelope; consistent pagination and problem+json errors |
| Generic workflow engine | Very costly to build well; usually wrong without real use cases | Explicit state machines per domain; extract a shared pattern only after two real cases |
| Kubernetes / microservices readiness from day one | Operational cost for a small team | Managed containers; import-linter boundaries make later extraction possible |
| ASGI deployment | Sync Django under ASGI can be slower | Deploy ASGI as asked, benchmark against WSGI in Phase 1 |
| Default organisation when user has one membership (existing code) | Behaviour changes silently when user joins a second organisation | Always require `X-Organisation-ID` |
| Server-side date/number formatting in API | Couples API to presentation, harder to cache | API returns raw values; server formats only documents and notifications |
| Healthcare in the initial scope | Regulatory, clinical-safety and data-residency obligations are heavy | Design boundaries now (done here); build only after clinical and legal sign-off |

## 3. Risks and gaps

| Risk / gap | Impact | Mitigation |
|-----------|--------|-----------|
| **Scope:** an "operating system for every industry" can absorb years of platform work before any customer gets value | High | Choose one launch vertical and let it pull platform features. Phases 1–3 are kept minimal for that reason. |
| **Data residency:** Uganda's DPPA restricts processing personal data outside Uganda without adequate protection or consent; health data is special personal data. Major cloud providers have no region in East Africa (nearest are in South Africa). | High | Legal advice before choosing hosting. The vendor-neutral container design allows a local data centre or regional provider. |
| **Offline operation:** shops and clinics in the target markets often have unreliable connectivity; a POS that stops when the network drops is not usable | High | Not in the spec. If required, it shapes the API now: client-generated UUIDv7 IDs, idempotent writes, sync endpoints with conflict rules. Decision needed before Phase 4. |
| RLS operational complexity (migrations role, debugging "missing rows") | Medium | Encapsulated in `common/tenancy`; clear errors when context missing; local dev uses same roles |
| Django admin bypasses tenant enforcement | High | Admin restricted to global/platform models; test asserts no tenant model is registered |
| Mobile money and fiscal invoicing integrations (e.g. MTN MoMo, Airtel Money, URA EFRIS) are country-specific and have their own certification processes | Medium | Provider interfaces; integration work scheduled per market |
| SMS costs and deliverability; OTP fraud | Medium | SMS as an optional channel, per-org quotas, rate limits |
| Right to erasure vs audit/financial retention | Medium | Pseudonymisation of personal fields; retention schedule per data category, agreed with legal |
| Reporting on the transactional database slows operations | Medium | Async reports, daily aggregates, read replica when needed |
| Small team, wide stack | Medium | Few moving parts, managed services, strong CI |

## 4. Open decisions for the product owner

1. ~~**Existing code and data.**~~ Resolved 2026-11-09: rewrite approved; migration history reset.
2. **Launch vertical and timeline.** Is pharmacy/retail POS (what the original MVP did) the first experience to ship? If so, Phase 4–5 business work can be pulled forward right after Phase 2.
3. **Hosting and data residency.** Which country/provider will host production data? Is legal advice available on the DPPA?
4. **Clients.** Which clients are planned (web app, Android POS, iOS)? Do any need to work offline?
5. ~~**Sensitive role grants.**~~ Resolved: audit + email to all Owners. A second-approver step can be added later without changing the model.
6. **Domain name** for public API documentation and error `type` URIs (currently `urn:tillfree:problem:<code>`). Product name resolved: **Tillfree**.
7. **Malware scanning** of uploads: run ClamAV ourselves, use a provider service, or restrict file types for now?
