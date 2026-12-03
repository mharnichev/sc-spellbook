# ZSU Page Release

## Scope

Public Barbershop only, based on the exact deployed source `1f52c3d`.
The existing military-discount page is updated in Ukrainian and English;
both booking buttons open the existing online-booking drawer in place.
No backend, Shop, Backoffice, promotion configuration or data changes.
The public-admin scope allows a public-only image pin change; the unchanged
admin image must not be recreated.

## Verification

Independent component-contract review found no actionable runtime blockers.
Local typecheck, production build and all 173 unit tests passed. The application
owner updated the existing regression for the new FAQ and modal contract,
preserving localized SEO, safe-link and form-parameter assertions.
Candidate: `dfb223fa3126534d961e9cb025216a1020bb64e5`.
PR: https://github.com/mharnichev/sc-fe/pull/98
Linux CI: https://github.com/mharnichev/sc-fe/actions/runs/47060588446
All final exact-image Linux gates passed, including browser and homepage
geometry checks. Verified image digest:
`sha256:2750648eeb9c17bf9668772a88323962c94a088668a344250ba027d0cb3c883c`.
Final infra CI must pass before merge and deployment.
Local infrastructure suite: 470 tests ran successfully with 11 opt-in skips.

## Production Acceptance

Verify runtime OCI revision and pinned digest. Compare all other service
container IDs to the pre-release snapshot. Open both booking buttons at
`/znyzhka-dlia-zsu` and `/en/znyzhka-dlia-zsu`, on mobile and desktop.
Check dialog closing, reopening and keyboard behavior without submitting
a booking. Preserve all ZSU50 settings and runtime flags.
