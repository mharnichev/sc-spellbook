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
  Check the combined connection budget against PostgreSQL. With API_METRICS_PORT=9299
  the Uvicorn supervisor serves a single loopback endpoint. Each API slot has
  private worker metrics. Only the scheduler writes the shared job_metrics
  volume. Verify the combined series with monitoring/api_probe.py.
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
  Active master photos are published separately under `.published-media`.
  Passport images and other private uploads must never be published there.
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

## Image-only releases on one VPS

Use `versions/deploy.scope` = `blue-green` after the one-time `edge-runtime`
installation. Set immutable digests in `versions/production.env`. Keep Compose,
Caddy, engines, environment and database schema unchanged. Do not mix in
provider, permissions, queue format or other incompatible behaviour changes.
This path requires both application versions to tolerate the same requests,
data and sessions. Use the existing controlled cutover for schema changes.
Keep the same server environment files throughout the operation.

The host needs curl with working certificate trust for the public and admin
hostnames via loopback, and sufficient capacity for both generations. Budget
up to four HTTP workers plus the job owner, frontend copies and their pools.
The first installation must recreate the existing Caddy listener. Schedule a
maintenance window for this and the preceding legacy API update.

1. The release lock protects the entire operation. Validate the running
   release, local HTTPS and matching configuration. Check the incoming schema
   with the candidate image before starting a new API. Never apply migrations.
2. Start only changed services with the green profile, isolated frontend
   volumes and a separate ingress IP. For initial installation start all five.
   Docker checks readiness. Caddy probes the service three times. During
   installation the old proxy can only test the API until SSR routing exists.
3. Rename the host routing directory from pending to active. Caddy checks
   per-service files for browser traffic, SSR and sitemap manifests. The
   directory is read-only in Caddy. No administration listener or DNS switch
   is needed. The first rollout replaces the proxy at this point.
4. Probe local HTTPS, allow 15 seconds for requests to drain, then replace
   primary containers. The scheduler has no green copy. Replace it once for
   backend changes and verify its PostgreSQL lock. Jobs pause during restart.
   Check the eight running images and schema, switch back to primary, probe
   again, wait 15 seconds and retire green. Requests longer than the drain
   and container stop grace period can still be interrupted.
5. On rejection before primary replacement, return to the original containers.
   On subsequent releases, failed primary replacement restores previous image
   pins while green serves. After acceptance, a rollback is another image-only
   release with the previous compatible digests. Never replay a client write.

## Published media rollout

1. Ship the compatible backend image first with the existing Caddy and Compose
   configuration. The scheduler publishes active master images and backfills
   product variants incrementally. Originals remain available.
2. With the deployed image pins unchanged, use `caddy-only` for the Caddy
   configuration and the single read-only `.published-media` mount. The
   preflight publishes current master images before replacing Caddy. It rejects
   any other Compose changes. Verify originals, responsive widths and a private
   path on the public and admin hosts.
3. Ship the frontend images using `blue-green` with Caddy and Compose unchanged.
   The frontend requests only variants announced by the backend. Until a
   product's variants are published, it uses the original URL.

A replacement upload gets a new filename. The display URL includes the
encoder version and width in its path. Keep published filenames immutable.
When changing the encoder, publish a new version and update the Caddy path
and frontend together. Old pages can still request the original master
width URLs during rollout. Caddy serves the home revision marker on the
internal listener only. A changed marker bypasses the old home snapshot.
The catalogue checks the publication directory timestamp alongside its
database revision. Do not copy different bytes over an existing upload.

The existing scheduler owns backfill. It processes one new image at a time
with a one-second pause and checks again after five minutes. New uploads
publish their variants before returning. Publication writes files atomically
and publishes the manifest last. No database migration is required. Roll back
the frontend first, then Caddy, before rolling back the backend.

## Shop catalog reads

Roll out the API, then Caddy, then Shop. Roll back in reverse order.
No migration is required. Keep Shop and the Caddy port 8000 listener internal.
The public proxy overwrites X-Shop-Client-IP with its resolved client address.
Shop passes it only to internal catalog reads. The internal proxy uses that
address for X-Forwarded-For on those GETs. Direct API traffic still uses the
public proxy's client address. Never accept a browser-provided source header.

The API counts product detail GETs by slug separately from search and list
reads. The defaults are 480 and 180 requests per address respectively during
a rolling 60-second window (PRODUCT_DETAIL_SOURCE_LIMIT, SEARCH_SOURCE_LIMIT,
SOURCE_LIMIT_WINDOW_SECONDS). Both API workers share the PostgreSQL counters.
Check both languages with and without cookies. A rate-limited product page
must return 429 with Retry-After and no-store. Check API status and timing
before changing thresholds. A genuine upstream outage must remain a 503.

## Interrupted release

Stop further deployment attempts. Inspect the release lock PID, current link,
candidate directory, Docker service IDs, image digests, readiness and scheduler
ownership. A pending directory means primary is selected. An active directory
lists services routed to green. Neither directory alone establishes which
version is running. Preserve both generations until verified.

If primary is intact, verify it directly before moving active back to pending.
If primary is partially replaced, keep green serving while completing primary
with the intended pins. During the initial transition do not start a legacy
API with embedded jobs alongside the dedicated scheduler. Verify one owner,
schema, images and HTTPS before accepting the release. Retire only the listed
green containers after draining, reconcile current and clear pending under
exclusive operator control. Check for an interrupted current.next symlink.
Never remove a live lock or a backend recovery marker to force a release.
