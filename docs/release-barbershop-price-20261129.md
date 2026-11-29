# Barbershop Price Override Release

## Scope

Backend and Backoffice only, from the exact previously deployed source bases.
The nullable override is administrator-only and applies to both POS roles before
existing promotions. Clearing it restores automatic pricing. Shop prices, runtime
flags, session protections and all other services remain unchanged.

- Backend: `82b663222141336ca8474c456ea4f598c90f9d8f`, based on `e70f9e5`.
- Backoffice: `bc2d636beed1490918b1b517be6d0590cf04b948`, based on `06ab049`.
- Backend CI: https://github.com/mharnichev/sc-be/actions/runs/46287311325
- Backoffice CI: https://github.com/mharnichev/sc-fe/actions/runs/46286567745
- Migration: `0168_supplier_purchase_price` to `0169_barbershop_price_override`.

## Verification

Local backend checks: 53 focused unit tests and 9 PostgreSQL HTTP integration
tests passed. Backoffice: 727 unit tests, typecheck and production build passed.
Independent review confirmed the corrected submission harness, strict additive
migration snapshot and exact schema-pair change. Local infrastructure tests:
470 run successfully, including 11 opt-in integration skips. Backoffice Linux exact-image
browser, POS and PWA gates passed. Backend Linux PostgreSQL contracts, migration,
protected history and API gates passed on the final SHA. Both verified images
are pinned by digest; the final infrastructure CI must pass before merge.

## Production Acceptance

Use the standard backend-admin deployment, paired database/files backup,
migration readiness and dispatch recovery gates. No manual environment changes.
Verify OCI source revisions, schema head, service health, scheduler ownership,
and that Shop/public/blog/Caddy/PostgreSQL container IDs are unchanged.

Do not edit product 260 on production: no requested price was supplied. Baseline:
price 383.00, Shop price 539.00, stock 1, reserved 0, active true. Product count 560.
The new override must remain null for existing products. Save/clear operations
are exercised only against disposable test data. Production checks are read-only;
no orders, payments, fiscal receipts or notifications are generated.
