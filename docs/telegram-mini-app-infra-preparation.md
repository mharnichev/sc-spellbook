# Telegram Mini App Infrastructure Preparation

Draft only; do not merge or deploy before the paired backend candidate is verified.

This change allows framing only the HTML document at
/api/v1/public/telegram/booking-app on api.soulcuts.com.ua by
https://web.telegram.org. API and asset paths retain the existing frame policy.
No new routing, backend image, schema, URL environment variable, Widget setting,
pilot setting or authentication exception is introduced.

Backend contract checked in /private/tmp/mini43-current.patch: document and font
return 404 when telegram_booking_mini_app_url is unset; protected API verifies
signed X-Telegram-Init-Data, not browser cookies. Backend owner reports PostgreSQL
136+1 tests on schema 0203; independently verify the final published candidate.

Dependencies before release: current backend PR/source and immutable digest,
final CI and paired read-only document/API checks, explicit readiness of the
disabled-by-default URL setting. This PR does not enable that setting.
Never reuse the old #109 image a259f1bc or schema 0162.

Verification: isolated Docker Caddy integration 17/17, including exact document,
query string, trailing slash, asset, API, similarly named path and other host.
No production operations were performed.
