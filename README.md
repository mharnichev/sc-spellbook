# Soulcuts Infrastructure

Production infrastructure for the Soulcuts project on a single Hetzner VPS.

The [Shop release runbook](docs/shop-pilot-release.md) describes server-side
acceptance and recovery for the closed Shop pilot.

This repo intentionally keeps the first deployment stage simple:

- Docker Compose runs production services on one VPS.
- Caddy terminates HTTPS and routes by hostname.
- GitHub Actions deploys only after changes are merged into this infra repo `main`.
- Frontend/backend repos build images and open PRs here to update versions.
- Ansible is used only for first server bootstrap.

## Repositories

- Frontend: `https://github.com/mharnichev/sc-fe`
- Backend: `https://github.com/mharnichev/sc-be`
- Domain: `soulcuts.com.ua`
- DNS provider: Cloudflare

## Routing

| Host | Service |
| --- | --- |
| `soulcuts.com.ua` | Nuxt public barbershop site |
| `www.soulcuts.com.ua` | Nuxt public barbershop site |
| `soulcuts.com.ua/blog` | Nuxt blog app |
| `admin.soulcuts.com.ua` | Nuxt admin/backoffice app |
| `api.soulcuts.com.ua` | FastAPI backend |

The admin app is not routed from the main domain. Caddy only sends `admin.soulcuts.com.ua` to the admin service.

## What Was Inspected

The frontend repo is a pnpm monorepo:

- `apps/barbershop` is the public Nuxt app.
- `apps/blog` is the Nuxt blog app served under `/blog`.
- `apps/backoffice` is the admin Nuxt app.
- The Nuxt apps already have separate Dockerfiles.
- The Nuxt apps read `NUXT_PUBLIC_API_BASE` through Nuxt runtime config.

The backend repo is FastAPI:

- The API listens on port `8000`.
- It uses PostgreSQL and Alembic.
- It exposes health at `/api/v1/public/health`.
- The current backend Dockerfile is development-oriented because it installs dev requirements and starts Uvicorn with `--reload`.

## Production Assumptions

Use Ubuntu 24.04 LTS or Debian 12 on the Hetzner VPS. Ubuntu 22.04 should also work.

Image names used by this repo:

```env
PUBLIC_SITE_IMAGE=ghcr.io/mharnichev/sc-fe/public-site:<tag>
BLOG_IMAGE=ghcr.io/mharnichev/sc-fe/blog:<tag>
ADMIN_APP_IMAGE=ghcr.io/mharnichev/sc-fe/admin:<tag>
BACKEND_IMAGE=ghcr.io/mharnichev/sc-be/api:<tag>
```

The example workflows in `examples/github-actions/` create PRs that update `versions/production.env`.

The app repositories should eventually adopt the production Dockerfile examples in `examples/frontend/` and `examples/backend/`. The current frontend Dockerfiles are usable as a starting point, but they do not use `pnpm install --frozen-lockfile`. The current backend image starts with `--reload`; this infra overrides the backend command in Compose, but the backend repo should still move to a production Dockerfile.

## Repository Layout

```text
.
├── .github/workflows/
│   ├── deploy-production.yml
│   └── validate.yml
├── ansible/
│   ├── inventory.example.ini
│   └── provision.yml
├── caddy/
│   └── Caddyfile
├── env/
│   ├── admin-app.env.example
│   ├── blog.env.example
│   ├── backend.env.example
│   ├── caddy.env.example
│   ├── postgres.env.example
│   └── public-site.env.example
├── examples/
│   ├── backend/
│   ├── frontend/
│   └── github-actions/
├── scripts/
│   ├── backup-db.sh
│   ├── deploy.sh
│   ├── restore-db.sh
│   └── rollback.sh
├── versions/
│   └── production.env
└── docker-compose.prod.yml
```

## Required GitHub Secrets

Create these secrets in this infra repository:

| Secret | Purpose |
| --- | --- |
| `PRODUCTION_HOST` | VPS public IP or hostname |
| `PRODUCTION_PORT` | SSH port, usually `22` |
| `PRODUCTION_USER` | Deploy user, default from Ansible is `deploy` |
| `PRODUCTION_SSH_KEY` | Private SSH key for the deploy user |
| `PRODUCTION_KNOWN_HOSTS` | Output of `ssh-keyscan -p <port> <host>` |
| `GHCR_USERNAME` | GitHub username allowed to pull packages |
| `GHCR_READ_TOKEN` | GitHub token with `read:packages` |

Create this secret in `sc-fe` and `sc-be`:

| Secret | Purpose |
| --- | --- |
| `INFRA_REPO_PAT` | Fine-grained PAT that can push branches and open PRs in this infra repo |

## Server Bootstrap

Install Ansible on your local machine:

```bash
python3 -m pip install --user ansible
ansible-galaxy collection install ansible.posix community.general
```

Copy the inventory example:

```bash
cp ansible/inventory.example.ini ansible/inventory.ini
```

Edit `ansible/inventory.ini` and set the VPS IP. Then run:

```bash
ansible-playbook -i ansible/inventory.ini ansible/provision.yml \
  --user root \
  --extra-vars "deploy_ssh_public_key='$(cat ~/.ssh/id_ed25519.pub)'"
```

The playbook installs Docker, Docker Compose plugin, UFW, fail2ban, creates the `deploy` user, creates `/opt/soulcuts`, and hardens basic SSH settings.

Before closing your root SSH session, verify that deploy login works:

```bash
ssh deploy@<server-ip>
docker compose version
```

## Server Environment Files

Secrets are not committed. On the server, create:

```text
/opt/soulcuts/env/caddy.env
/opt/soulcuts/env/postgres.env
/opt/soulcuts/env/backend.env
/opt/soulcuts/env/public-site.env
/opt/soulcuts/env/blog.env
/opt/soulcuts/env/admin-app.env
/opt/soulcuts/env/shop.env
```

Use the files in `env/*.example` as templates.

From your local infra repo checkout, copy the templates to the server:

```bash
scp -P <ssh-port> env/*.example deploy@<server-ip>:/tmp/
ssh -p <ssh-port> deploy@<server-ip>
install -m 0600 /tmp/caddy.env.example /opt/soulcuts/env/caddy.env
install -m 0600 /tmp/postgres.env.example /opt/soulcuts/env/postgres.env
install -m 0600 /tmp/backend.env.example /opt/soulcuts/env/backend.env
install -m 0600 /tmp/public-site.env.example /opt/soulcuts/env/public-site.env
install -m 0600 /tmp/blog.env.example /opt/soulcuts/env/blog.env
install -m 0600 /tmp/admin-app.env.example /opt/soulcuts/env/admin-app.env
install -m 0600 /tmp/shop.env.example /opt/soulcuts/env/shop.env
rm /tmp/*.env.example
```

Then edit the values:

```bash
sudo nano /opt/soulcuts/env/postgres.env
sudo nano /opt/soulcuts/env/backend.env
sudo nano /opt/soulcuts/env/caddy.env
```

Use a long random `SECRET_KEY` and strong `POSTGRES_PASSWORD`.

For backend email notifications, set these values in `/opt/soulcuts/env/backend.env` using real SMTP credentials from the selected mail provider:

```env
EMAIL_NOTIFICATIONS_ENABLED=true
SMTP_HOST=<provider-smtp-host>
SMTP_PORT=587
SMTP_USERNAME=<provider-smtp-login>
SMTP_PASSWORD=<provider-smtp-password>
SMTP_FROM_EMAIL=bookings@your-domain.com
SMTP_FROM_NAME=Soulcuts
SMTP_USE_TLS=true
SMTP_TIMEOUT_SECONDS=10
```

After changing backend environment values, restart the backend service:

```bash
docker compose --project-name soulcuts --env-file versions/production.env -f docker-compose.prod.yml restart backend
```

Redis is not included because the inspected backend does not currently require it. Add it later only if the backend gets a real Redis dependency such as queues, caching, or rate limiting.

## Cloudflare DNS

Create these records:

| Type | Name | Value |
| --- | --- | --- |
| `A` | `@` | VPS IPv4 |
| `A` | `www` | VPS IPv4 |
| `A` | `admin` | VPS IPv4 |
| `A` | `api` | VPS IPv4 |

For the first deploy, use DNS only mode so Caddy can obtain Let's Encrypt certificates directly. After certificates are issued, you can enable Cloudflare proxy and set SSL/TLS mode to `Full (strict)`.

The firewall must allow ports `22`, `80`, and `443`.

### Compression and response headers

Cloudflare negotiates compression with visitors. Caddy forwards the `Accept-Encoding` it receives, including an absent header. It neither requests gzip on its own nor compresses responses. An application can still send an encoded response. See [Caddy HTTP transport](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy#the-http-transport) and [Cloudflare compression](https://developers.cloudflare.com/speed/optimization/content/compression/).

Applications own public cache headers, including the absence of a cache directive. This includes Shop assets and anonymous GET/HEAD requests for products, brands and categories on the site and API hosts. Caddy keeps the trusted proxy boundary and security headers. It enforces `no-store, private` and `no-referrer` for private Shop routes and other direct API traffic, including requests with credentials and all admin API requests. Keep the private Shop paths aligned with `apps/shop/utils/shopPaths.ts` in sc-fe.

## First Deploy

1. Push this repo to GitHub.
2. Confirm `versions/production.env` points at existing GHCR images.
3. Configure all infra repo secrets listed above.
4. Merge a PR into this repo `main`, or run `Deploy production` manually from GitHub Actions.

The deployment workflow:

1. Validates Compose and Caddy config.
2. Copies the repository to `/opt/soulcuts/releases/<timestamp>-<sha>`.
3. Logs the server into GHCR.
4. Runs `scripts/deploy.sh` on the server.
5. Updates `/opt/soulcuts/current` only after services become healthy.

## Normal Release Flow

Frontend/backend repos do not deploy production directly.

1. Merge app code into `sc-fe/main` or `sc-be/main`.
2. That app repo builds and pushes Docker images to GHCR.
3. That app repo opens a PR in this infra repo updating `versions/production.env`.
4. Review the infra PR.
5. Merge the infra PR into `main`.
6. The infra deploy workflow updates production.

This keeps production deployment controlled by the infra repo.

## Graphify Context Graphs

Graphify is installed locally through `uv tool install 'graphifyy[all]'`. The CLI binary is available at `/Users/markgarnicev/.local/bin/graphify`.

The project-scoped Codex skill is installed in `sc-fe`, `sc-be`, and this repo under `.codex/skills/graphify/`. Each repo also has `AGENTS.md` instructions telling Codex to query the graph before broad source searches.

Update all local graphs after releases or broad cross-repo changes:

```bash
/Users/markgarnicev/sc/sc-spellbook/scripts/graphify-sync.sh release
```

Use the same script for normal local refreshes:

```bash
/Users/markgarnicev/sc/sc-spellbook/scripts/graphify-sync.sh auto
/Users/markgarnicev/sc/sc-spellbook/scripts/graphify-sync.sh update
/Users/markgarnicev/sc/sc-spellbook/scripts/graphify-sync.sh status
```

Run `auto` once on a machine to install project-scoped Codex Graphify config and local git hooks for `sc-fe`, `sc-be`, and `sc-spellbook`. The hooks rebuild the code graph in the background after commits and branch checkouts. Hook output is written to `~/.cache/graphify-rebuild.log`.

Open these folders as Obsidian vaults:

- `/Users/markgarnicev/sc/sc-fe/graphify-out/obsidian/`
- `/Users/markgarnicev/sc/sc-be/graphify-out/obsidian/`
- `/Users/markgarnicev/sc/sc-spellbook/graphify-out/obsidian/`

During development, use focused graph queries before wide source searches:

```bash
graphify query "booking flow" --graph /Users/markgarnicev/sc/sc-be/graphify-out/graph.json
graphify query "public booking form" --graph /Users/markgarnicev/sc/sc-fe/graphify-out/graph.json
graphify explain "Booking" --graph /Users/markgarnicev/sc/sc-be/graphify-out/graph.json
```

## Updating Versions Manually

Edit `versions/production.env`:

```env
PUBLIC_SITE_IMAGE=ghcr.io/mharnichev/sc-fe/public-site:<new-tag>
BLOG_IMAGE=ghcr.io/mharnichev/sc-fe/blog:<new-tag>
ADMIN_APP_IMAGE=ghcr.io/mharnichev/sc-fe/admin:<new-tag>
BACKEND_IMAGE=ghcr.io/mharnichev/sc-be/api:<new-tag>
```

Open a PR and merge it into `main`.

## Rollback

An `admin-app` value in `versions/deploy.scope` requires a backoffice-only
deployment: only its image pin may change, shared Compose/Caddy bytes must match,
and all usual acceptance gates still apply. No other service is pulled or
recreated. Remove this release intent explicitly when preparing a broader
release. Caddy can retain a mount from the previous identical release; do not
delete a release directory still mounted by a running container.

SSH to the server:

```bash
ssh deploy@<server-ip>
cd /opt/soulcuts/current
./scripts/rollback.sh /opt/soulcuts/releases/<explicit-frontend-target>
```

For this pilot, `rollback.sh <explicit-target>` permits only frontend rollback
with an identical backend pin and passing read-only schema/owner/health gates.
Backend-changing rollback requires an operator-reviewed recovery procedure.
Do not run older release scripts to bypass the recovery marker or lock.

## Database Backup And Restore

Every backend-changing pilot deployment creates a database dump and file archive after
stopping both writers. Unchanged-backend frontend releases leave writers running,
do not migrate/back up/create a critical marker, and complete normally after health
and owner verification. Files are archived
from `/opt/soulcuts/data/uploads` and, when
present, `/opt/soulcuts/data/imports` by `bash scripts/backup-files.sh`. Archives
are private and stored in `/opt/soulcuts/backups`; this is not an off-server backup
or a scheduled backup policy. Application uploads use the host bind mount;
`data/imports` is not mounted into the backend container.

Test database restoration in an isolated PostgreSQL instance before relying on a
dump. `pg_restore --list` alone does not verify all archived data. Production
restore validates the archive, stops the running API and reminder writers, and
resumes only those services after a successful transactional restore. On failure,
writers remain stopped until an operator verifies the database. Image rollback
does not undo schema migrations. Never restore a file archive over live uploads
without a separate, verified recovery plan.

Backend releases stop API/reminder writers before backups and migration startup.
If backend replacement fails, `backend-recovery-required` in `/opt/soulcuts`
blocks later deployments as well. Inspect the applied schema and recover with a
compatible release before an operator removes this marker; do not remove it just
to retry a failed deployment.
If backend replacement fails, deployment leaves these writers stopped rather
than automatically starting an older backend against a potentially newer schema.
Inspect the database version and recovery options before restarting services.
After backend startup, the same deploy command verifies and resumes the writer
pair, checks the release on the server, then updates `current` and clears the
marker. Use the recovery runbook if it fails.

Backup:

```bash
ssh deploy@<server-ip>
cd /opt/soulcuts/current
./scripts/backup-db.sh
```

Restore:

```bash
ssh deploy@<server-ip>
cd /opt/soulcuts/current
CONFIRM_RESTORE=production ./scripts/restore-db.sh /opt/soulcuts/backups/<backup-file>.dump
```

Restore stops the backend, recreates the database from the dump, and starts the backend again.

## Frontend Repo Setup

Copy `examples/github-actions/frontend-build-and-pr.yml` to:

```text
sc-fe/.github/workflows/build-images-and-update-infra.yml
```

Recommended Dockerfile replacements:

```text
examples/frontend/Dockerfile.public-site -> sc-fe/apps/barbershop/Dockerfile
examples/frontend/Dockerfile.blog -> sc-fe/apps/blog/Dockerfile
examples/frontend/Dockerfile.admin-app -> sc-fe/apps/backoffice/Dockerfile
examples/frontend/.dockerignore -> sc-fe/.dockerignore
```

The workflow builds:

- `ghcr.io/mharnichev/sc-fe/public-site:<sha>`
- `ghcr.io/mharnichev/sc-fe/blog:<sha>`
- `ghcr.io/mharnichev/sc-fe/admin:<sha>`

All frontend apps should use:

```env
NUXT_PUBLIC_API_BASE=https://api.soulcuts.com.ua/api/v1
```

All three public Nuxt apps share the origin root. Keep `NUXT_APP_BASE_URL=/` at build time and runtime. The routes use `/`, `/blog/` and `/shop/` for Ukrainian, and `/en/`, `/en/blog/` and `/en/shop/` for English. Caddy forwards the full path, including the language. Release the matching images and Caddy routes together. Keep the blog's public URL scoped to its section.

```env
NUXT_APP_BASE_URL=/
NUXT_PUBLIC_BLOG_SITE_URL=https://soulcuts.com.ua/blog
```

## Backend Repo Setup

Copy `examples/github-actions/backend-build-and-pr.yml` to:

```text
sc-be/.github/workflows/build-image-and-update-infra.yml
```

Recommended Dockerfile replacement:

```text
examples/backend/Dockerfile.production -> sc-be/Dockerfile
examples/backend/start.sh -> sc-be/scripts/start.sh
examples/backend/.dockerignore -> sc-be/.dockerignore
```

The workflow builds:

```text
ghcr.io/mharnichev/sc-be/api:<sha>
```

## Useful Server Commands

Inspect services:

```bash
cd /opt/soulcuts/current
docker compose --project-name soulcuts --env-file versions/production.env -f docker-compose.prod.yml ps
```

View logs:

```bash
docker compose --project-name soulcuts --env-file versions/production.env -f docker-compose.prod.yml logs -f backend
docker compose --project-name soulcuts --env-file versions/production.env -f docker-compose.prod.yml logs -f caddy
```

Restart one service:

```bash
docker compose --project-name soulcuts --env-file versions/production.env -f docker-compose.prod.yml up -d backend
```

## Public SEO checks

Dobrodesk support is isolated at `https://www.soulcuts.com.ua/support-widget`.
Only this exact www path bypasses the canonical redirect; the apex path returns
404. The document is noindex/no-store and may be framed only by the public site.
The public site's sandboxed iframe accepts presentation commands only and loads
after an explicit support click. Never move the provider loader into the host
document or point `NUXT_PUBLIC_DOBRODESK_FRAME_URL` at the site's own origin.

Run the read-only release/monitoring probe after deploying the public apps:

```bash
python3 -B scripts/check-public-seo.py
```

The production workflow runs this probe after deployment. It checks permanent canonical redirects with the path and query preserved, the root sitemap declaration in robots.txt, every advertised XML response, canonical origins, unique URLs and private-route exclusion. Exit 1 means a broken check. Exit 2 means a sitemap is serving its last-known-good snapshot after an upstream failure. A failing probe marks the workflow failed without rolling back the release.

The barbershop generates `robots.txt`, the root index at `/sitemap.xml` and its own XML under `/sitemap/`. The root index combines its local leaves with the section manifests listed in `NUXT_SITEMAP_SECTION_MANIFESTS` in `docker-compose.prod.yml`. Compose reaches the private blog and shop endpoints at `http://blog:3000/blog/sitemap-manifest.json` and `http://shop:3000/shop/sitemap-manifest.json`. Each section may register only its own `/<section>/sitemap[-slug].xml` leaves. Every leaf must return a same-origin XML `urlset` with public canonical URLs. Register another deployed section by adding its full internal manifest URL to the Compose list. Roll out the new public-site, blog and shop images with the Compose and Caddy updates so the root index can reach both JSON manifests.

#### Barbershop rendering and editorial publishing

The public-site build prerenders only `/about`, `/blog-faq`, `/terms` and their `/en/` versions. These are source-owned pages. Their generated HTML embeds the build's canonical origin (`NUXT_PUBLIC_SITE_URL`) and the public DobroDesk configuration (`NUXT_PUBLIC_DOBRODESK_ENABLED`, `NUXT_PUBLIC_DOBRODESK_INTEGRATION_ID`); changing those values or the page source requires rebuilding the public-site image. Their HTTP `Last-Modified`, `X-Content-Updated-At`, sitemap `<lastmod>` and WebPage JSON-LD `dateModified` use the source-maintained editorial date. The backend/CMS does not own these three pages.

`/barbershop-odesa` and `/locations/<slug>` are server-rendered from the public local-editorial API. Odesa is now a database-owned location. Publishing or editing these records in the CMS takes effect without a frontend image build or deployment. The HTML response reports the record's `content_updated_at` as `X-Content-Updated-At` and `Last-Modified`; the corresponding sitemap `<lastmod>` uses that same database revision. Check the custom header against the saved record and the matching sitemap URL when reviewing a publication; for example, request the canonical page with `curl -fsS -D - -o /dev/null https://soulcuts.com.ua/barbershop-odesa` and inspect `X-Content-Updated-At`, `Last-Modified` and `Cache-Control`. Do not substitute deploy, cache-refresh or request time for that revision. For source-owned pages, compare `X-Content-Updated-At` and sitemap `<lastmod>` with `apps/barbershop/data/pageEditorialLastmod.ts`. `ETag`/`If-None-Match` validates sitemap bytes; `X-Content-Updated-At` identifies the editorial timestamp.

From the `sc-fe` checkout, run `pnpm --filter @apps/barbershop test` and `pnpm --filter @apps/barbershop build` to verify the route, sitemap/cache tests and the six prerendered code-owned paths. From `sc-spellbook`, run `python3 -B scripts/check-public-seo.py --expect-shop-indexing disabled` before Shop launch, or pass `enabled` after launch to check the public sitemap tree and Shop indexing state. For a live DB-owned page, inspect `X-Content-Updated-At`, `Last-Modified` and `Cache-Control` on the canonical HTML response, then compare the record timestamp with its sitemap entry.

URL-level `lastmod` is included only when a source provides a known published-content date, file date or catalogue change time. The root index reports known database change times for each catalogue shard, including URL removals. Unknown dates are omitted. Build, cache refresh and request times do not set URL-level `lastmod`.

The editorial release upgrades `0182_master_public_lastmod` to `0188_catalog_attributes` through the same migration owner and writer fence. Revision 0183 adds a nullable product revision, a trigger for public availability and barcode changes, and a partial index for sitemap reads. Revisions 0184–0186 add Shop, Blog and Barbershop editorial data. Revision 0187 enables `pg_trgm` and builds the public catalog GIN index inside the migration transaction while writers are stopped. Preflight checks that the migration role can use the extension before stopping writers. Revision 0188 migrates existing product facet values into indexed catalog tables using the existing product IDs. Keep catalog writers fenced until the new backend is running. Use the full release scope to deploy compatible backend, Backoffice, Barbershop, Blog and Shop images together. Check the live source revision through the normal release preflight before backups and migration.

If the upgrade transaction fails, PostgreSQL keeps the pre-release schema at `0182`. The release script retains the recovery marker when writers have already stopped. The `0188` downgrade checks that the original product JSON can represent the current attribute definitions and assignments. After attribute edits that exist only in the normalized tables, Alembic blocks the downgrade to protect those records. If a rollback requires the older schema, follow the restore procedure and account for changes made since the backup.

A published product keeps its canonical URL and sitemap entry when the last unit sells. Positive-to-zero and zero-to-positive available stock transitions set the sitemap date for the product and its public variant pages. Ordinary quantity changes within the same availability state do not. Backorder policy, visible product edits, gallery changes and review edits use the public content revision. Staff can remove an item from the sitemap by unpublishing it or turning off search visibility.

Shop product HTML has an in-process cache for anonymous Ukrainian and English requests on the canonical origin. It stores up to 64 pages for at most five minutes. Each cache lookup compares the current public product projection before reusing HTML. The ETag changes with price, stock state, rating, a new Shop build or a switch in the global indexing setting. Scheduled product price changes appear in the HTML and ETag, while the product sitemap date follows the stored public content revision.

Background warming is off by default. When `NUXT_PRODUCT_CACHE_WARMUP_ENABLED=true`, the Shop process polls `/public/seo/sitemap/shop/recent-products` on the configured API every 30 seconds and warms Ukrainian product pages. It considers the newest public product edits and availability transitions from the past five minutes and warms at most eight pages per pass. It runs one pass at a time and skips revisions it already handled. New requests still validate the current product data, including after a bulk import or an upstream failure. Personalized responses bypass this cache.

Anonymous Shop home, catalog and product responses use `private, no-cache`. Browsers can store a copy and must validate it before reuse. Catalog requests still read current data and render the requested filters before comparing `If-None-Match`. Barbershop home and Shop information pages use `public, no-cache`. Private pages retain `no-store`.

Nuxt can serve gzip with `Vary: Accept-Encoding`. Caddy passes responses through and serves static HTML without its own encoder. Allow [Cloudflare compression](https://developers.cloudflare.com/speed/optimization/content/compression/) for HTML. Verify the encoding, validators and a conditional request through Cloudflare after rollout. A matching weak ETag returns 304 without a body. Keep [email obfuscation](https://developers.cloudflare.com/waf/tools/scrape-shield/email-address-obfuscation/) enabled. Public contact links become clickable on hydration. Check the delivered HTML for injected email protection links after changes to contact or legal pages. Do not apply a blanket Cache Everything rule to `/shop/*`. Verify that Cloudflare respects the application cache policy and that private pages are never cached.

The root index and the barbershop, blog and shop sitemap XML use weak ETags based on their XML content. The same tag remains valid across compressed and uncompressed responses. A matching `If-None-Match` receives HTTP 304.

The production flag `NUXT_PUBLIC_SEARCH_INDEXING_ENABLED` is set to `true` in `versions/production.env`. The Shop publishes eligible sitemap leaves and pages can be indexed according to their individual settings. To close indexing, set the flag to `false` and run the release without a narrow `versions/deploy.scope`. This applies the setting at runtime using the same Shop image. In closed mode, Shop HTML carries `noindex` and the root sitemap omits the Shop leaves. The production SEO check verifies the configured mode against the live response. The root sitemap refreshes its section manifests within a minute at the origin.

While the flag is `false`, the entire Shop stays `noindex` regardless of individual settings. With it enabled, use these controls in Backoffice:

- **Товари** → **Видимість у пошуку** → **Показувати сторінку в пошуку**.
- **Категорії**, **Бренди**, **Сторінки магазину** (including campaigns) → **Дозволити індексацію пошуковими системами**. Publication and content requirements still apply.
- **Статті** → **Пошукова оптимізація** → **Не додавати матеріал до індексу пошукових систем**. **Локації**, **Майстри** and **Базові послуги** also have their own indexing controls. The Shop flag applies only to Shop URLs.

For a new root category, select the root option in the category editor. The public catalog tree and sitemap list it when its branch contains an active product. The category XML keeps the canonical route and saved revision date from the catalog snapshot. It uses the public tree to exclude empty branches. This tree is cached for up to 60 seconds. Turning off indexing for a published page keeps the URL available and removes it from the sitemap. To withdraw public content, change its publication or visibility status. When enabling the Shop, verify the home page and one product in each indexing state. Allow previously cached sitemap responses to expire or purge those URLs if Cloudflare cached them under older rules.

Run `python3 scripts/check-public-seo.py --expect-shop-indexing disabled` for the prelaunch release and `python3 scripts/check-public-seo.py --expect-shop-indexing enabled` when Shop indexing is enabled.

Shop uses dedicated canonical pages for brands, selected filter combinations and seasonal campaigns. The editor can retain a campaign on its existing URL after it ends. The Blog and Shop create permanent redirects when a published editorial URL changes. Staff can review automatic redirects and add a replacement URL for a withdrawn page in Backoffice under **Перенаправлення**.

Public pages permit indexing and real-time retrieval for AI search. Model training is disallowed. Keep Search and Agents allowed in [Cloudflare crawler policies](https://developers.cloudflare.com/bots/additional-configurations/block-ai-bots/). Review mixed-use crawlers before enabling a blanket block. For [Google-Extended](https://developers.google.com/crawling/docs/google-extended), opting out of training also limits grounding outside Google Search. With Bot Preference Sync, inspect the combined public robots.txt after each policy change.

At launch, verify Cloudflare allows verified Googlebot, Bingbot, OAI-SearchBot, Claude-SearchBot and PerplexityBot to access public pages and sitemaps. Review WAF challenges and bot policies separately from the origin robots.txt. Restrict any rule to verified crawler identities and the public paths they need. Check the same SSR HTML, canonical URL and status as for anonymous visitors.

Build and verify the corresponding Nuxt apps before shipping new sitemap registrations. Use the blog's production base URL (`NUXT_APP_BASE_URL=/`, `NUXT_PUBLIC_BLOG_SITE_URL=https://soulcuts.com.ua/blog`) and verify each URL listed by the root index against the canonical host.

Each public-site process shares concurrent sitemap refreshes. The root index caches successful XML for one minute and can serve its last successful snapshot for up to one hour. Each section manifest has a six-second timeout. The barbershop leaf refreshes successful XML every 60 seconds. Fresh responses use `Cache-Control: public, max-age=<remaining>, must-revalidate`; after an upstream failure it can serve the last successful snapshot for at most 24 hours, with `Cache-Control: no-store`. Public API calls time out after five seconds. Snapshots are kept in process memory. If no usable snapshot exists or the last one exceeds the 24-hour limit, the response is HTTP 502. Check `X-Sitemap-Freshness` on both endpoints. The barbershop leaf also reports `X-Sitemap-Age-Seconds` and `X-Sitemap-Last-Success`. Odesa and other published location URLs are read from the database-backed sitemap feed; each listed `<lastmod>` comes from its record's editorial revision. Unpublished records leave the sitemap, changing the XML ETag; refresh time does not set `lastmod`.

The public-site application sets `Cache-Control: no-store` on the canonical robots.txt response. Caddy forwards it unchanged. Cloudflare otherwise caches robots.txt by default. When introducing this header, purge the already cached exact `https://soulcuts.com.ua/robots.txt` URL once. New origin headers take effect after existing fresh CDN entries expire or are purged. The origin allows crawling Shop URLs in both indexing modes so crawlers can see their HTTP robots directives. The retired `/review` route can also be crawled so its redirect is visible. The SEO probe checks the root sitemap declaration and the no-store policy. See [Cloudflare default cache behavior](https://developers.cloudflare.com/cache/concepts/default-cache-behavior/).
