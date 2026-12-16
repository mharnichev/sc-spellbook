# Edge and API runtime

## First rollout

First ship a backend image containing `app.scheduler` with the previous
Compose configuration. Verify that release before changing roles. The old
entry points remain usable for this intermediate release. Do not combine a
new image pin with the `edge-runtime` transition.

Use `versions/deploy.scope = edge-runtime` with the exact deployed
`versions/production.env`. The preflight checks the running backend for the
scheduler entry point before replacing services. Change scope for later
image upgrades. The first rollout can interrupt service. It recreates the
API with scheduling disabled, then replaces the old reminder loop with a
single supervised process. No PostgreSQL restart or migration is involved.

- Verify free memory for two API processes and their separate SQL pools.
  Check the combined connection budget against PostgreSQL. API_METRICS_PORT
  must be unset. The current Prometheus listener is single process.
- Both Uvicorn processes serve HTTP only. Keep exactly one
  `booking-sms-reminders` service outside the API slots. It runs all enabled
  jobs including booking reminders. Keep its existing writer name in the
  migration, backup and recovery scripts. Confirm one owner log and one
  advisory lock using `scripts/verify-background-owner.sh`.
- On TERM the process drains the active reminder batch before releasing the
  lease. On unexpected task exit or lease loss it exits so Docker can restart
  it. A duplicate cannot start jobs. Allow time for imports and schema checks
  after a restart. Never start overlapping copies deliberately. A lost DB
  connection is detected on the next heartbeat, not synchronously. Review
  ambiguous provider results before retrying external operations.
- Process-local rate limits for feedback, reviews, funnel events and tracking
  can admit up to twice the per-process threshold. Check shared ingress limits.
- Check that uploads/products and uploads/images contain only public media.
  They must not contain symlinks. Caddy reads these trees read-only.
  Master photo transformations and protected routes stay upstream.
- Frontend containers copy only .output/public to their own volume on startup.
  Keep a single writer per volume. The current symlink changes atomically.
  Only fingerprinted Nuxt assets can be read from the previous generation.
  HTML and payloads revalidate. Stable asset URLs get one hour. Never reuse
  a digest URL for different bytes. Check Caddy HTML route lists, CSP and
  permissions against Nuxt whenever prerender routes or policies change.
  Caddy uses file modification dates for Last-Modified. It does not emit
  Nuxt's custom X-Content-Updated-At on prerendered pages.
- Check both locales, conditional GET, range responses and a known product
  image. Validate API readiness and scheduler ownership before acceptance.
  Frontend rollback does not change API or job roles. For role rollback,
  verify identical pins and schema, stop the dedicated scheduler first,
  then recreate both backend and reminders from the previous release under
  the release lock. Verify API readiness, ownership and image identities.

## Proposed blue/green rollout on one VPS

This section is a design. The current rollout does not implement these steps.

1. Keep Caddy, PostgreSQL, uploads and persistent queues outside the two slots.
   Keep the private API ingress and trusted Caddy address. Give blue and green
   distinct service names, internal Nuxt API URLs and public asset volumes.
   Keep the shared job process running throughout API-only switches.
   Upgrade it separately when its contracts are compatible with both slots.
2. Keep the release lock. Check memory and DB pool headroom for the overlap.
   Start only changed services in the inactive slot. Pin the others to the
   active services. Use additive schema changes with bounded lock waits.
   Backfill separately and remove old fields only after rollback expires.
   Retain the existing controlled cutover for incompatible migrations.
3. Require healthy processes, DB readiness, the expected schema, scheduler
   ownership, real HTML, sitemap and asset checks via the candidate network.
   Only the active slot can publish canonical responses.
4. Configure Caddy once with two routes. Bind a small control directory
   read-only. A file matcher checks for a green marker once per request.
   The deployer creates it by atomic rename on the same filesystem or
   unlinks it to select blue. Keep admin off. Do not mount the marker file
   itself. Persist the selected slot across restarts. Serialize switches.
5. Check public responses, 5xx and latency after switching. Keep the old
   slot alive until accepted and in-flight requests have drained. Keep old
   hashed assets for existing tabs. On failure restore the previous marker
   before stopping the candidate. Never replay a payment or booking POST.
   Reconcile the marker with the release pointer after interruption.

This only addresses application releases. Host, database and ingress failures
still affect both slots. Provisioning the initial Caddy routes requires a
separate cutover.
