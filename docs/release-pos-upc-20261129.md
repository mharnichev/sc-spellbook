# POS UPC/EAN Search Release

## Scope

Backend-only code release from deployed source `82b6632`. No frontend images,
migrations, product data, barcode values, permissions or runtime flags change.
The backend-admin scope permits a backend-only pin change; the unchanged admin
image is not recreated. The reminder process follows the backend image as usual.

Candidate: `3f1163aae6a268f2c7ec75163327c27b7690f3fc`.
PR: https://github.com/mharnichev/sc-be/pull/48
Linux CI (passed): https://github.com/mharnichev/sc-be/actions/runs/46289388727
Verified image digest: `sha256:8e1dc6c595944654e35cbfb21d83c215c466d5bd6bbc6b41ebc0011c560fb6bf`.

Exact barcode matches remain first. Only after a miss, a valid checksum UPC-A
can resolve its EAN-13 representation with one leading zero, and conversely.
Arbitrary exact codes retain existing behavior. No normalized code is stored.

## Verification

Local focused unit tests: 19 passed. The owner ran two HTTP/PostgreSQL cases
with a master account covering both storage formats, both scan formats, original
barcode preservation and an invalid checksum. Linux CI passed all 436 catalog
and checkout contracts, including those HTTP cases, plus provider, cancellation
and exact-image API/migration gates. Independent review found no blocker.
Cutover tests: 37 passed; full local infrastructure suite: 470 run successfully
with 11 opt-in integration skips.

Production read-only baseline on product560: stored barcode738678003398,
price383.00, Shop547.00, stock1, reserved0, active, no manual price override.
Before rollout, service lookup resolves738678003398 to560 but0738678003398
returns404. After rollout, both must resolve560 with the stored barcode unchanged.

Schema stays `0169_barbershop_price_override`: source and target are equal.
All normal preflight, writer drain, paired backup, recovery and acceptance gates
remain enabled. Verify exact source/digest and unchanged frontend/PostgreSQL
container IDs after rollout. No sales, payments or production writes for smoke.
