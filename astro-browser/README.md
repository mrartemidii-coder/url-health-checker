# ASTRO Browser — Render Free candidate

Prepared, NOT DEPLOYED. A Render connection and a connected source repository or approved image are still required. This is not proven to work on Render yet: Chromium sandbox support and 512 MB memory must be checked on the real host. Do not disable Chromium sandboxing to fix a failed deployment.

The container runs as pwuser, exposes only an HTTP health/wake listener, and launches the existing private ASTRO polling agent. It never takes the Telegram bot token. ASTRO_BROWSER_CONFIG must be a Render secret containing the Agent JSON from the private ASTRO HOST console. Do not commit that JSON.

Use only the Free compute plan and a free workspace. No database, volume or paid worker is declared. Do not add a payment method if an absolute no-charge limit is required; Render can bill excess bandwidth/build usage when a payment method is present.

Free web services sleep after 15 minutes without inbound traffic. Browser tabs/cookies disappear on sleep or restart. Requests can wake the web service, usually with about a minute's cold-start delay. The ASTRO gateway does not yet call this container's authenticated /wake endpoint: automatic wake integration remains pending until a real service URL exists. /health means HTTP is available, not that Chromium is ready. The existing ASTRO browser heartbeat remains the readiness check.

Complete deployment verification: successful build; nonroot sandboxed browser launch; confirmed heartbeat; owner-only Telegram screenshot; click/type/scroll; MP4 recording; sleep and wake test. This kit has only passed Python and shell-independent syntax checks locally, not these end-to-end checks.
