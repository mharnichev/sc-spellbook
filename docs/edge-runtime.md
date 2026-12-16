# Edge and API runtime

## First rollout

Use `versions/deploy.scope = edge-runtime` only with the exact deployed
`versions/production.env`. Keep frontend image upgrades in later releases.
Change the scope explicitly for those releases. The first rollout recreates
frontends, Caddy and the API. Expect a short interruption. It does not
restart PostgreSQL or reminders and does not run migrations.

- Verify free memory for two API processes and their separate SQL pools.
  Check the combined connection budget against PostgreSQL. API_METRICS_PORT
  must be unset. The current Prometheus listener is single process.
- Confirm one running scheduler owner and one standby. Check the owner lock
  and logs after restart. A standby does not take over a lost lease by itself.
  Process-local rate limits for feedback, reviews, funnel events and tracking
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
  The existing frontend rollback does not revert API_WORKERS. To revert
  the worker count, verify identical image pins and schema, then use the
  previous release's Compose file and env with up -d --no-deps --wait backend.
  Verify readiness, ownership and the running image again.

## Proposed blue/green rollout on one VPS

This section is a design. The current rollout does not implement these steps.

1. Keep Caddy, PostgreSQL, uploads and persistent queues outside the two slots.
   Keep the private API ingress and trusted Caddy address. Give blue and green
   distinct service names, internal Nuxt API URLs and public asset volumes.
   Separate scheduled jobs from HTTP workers before overlapping API versions.
   Run one scheduler owner and one reminder service across both slots.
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
