# Deploy notes — audit hardening (branch `audit/hardening-2026-12`)

Steps needed when this branch is deployed. Each entry names the finding ID from `AUDIT_REPORT.md`.

## H1 — `TRUSTED_PROXY_COUNT` (new env var, optional)

Rate limits and audit-log IPs now use the client address that sits `TRUSTED_PROXY_COUNT` entries from the right of
`X-Forwarded-For` (DRF `NUM_PROXIES`). Anything a client writes further left is ignored. **Default: 1**, which is
correct for Cloud Run reached directly at its `run.app` URL: Google's front end appends the real client address as the
last entry.

**Verify in production before relying on the default.** No secret is involved, and this needs no code change:

1. Temporarily log the raw header for one request, or read it from a request log: in Cloud Logging, open any
   request to the service. `httpRequest.remoteIp` is the address Google saw.
2. Alternatively, from your own machine, call a staging copy with a forged header and compare the audit IP:
   `curl -H "X-Forwarded-For: 198.51.100.1" -X POST https://<staging>/api/v1/auth/password/forgot -H 'Content-Type: application/json' -d '{"email":"<staging-test-account-email>"}'`
   then check the newest `AuditEvent` rows in the admin audit log. Forgot-password only writes an audit row for a
   real account, so use a staging test account's email. The stored IP must be **your** public address, never
   `198.51.100.1`.
3. If a Google external HTTPS load balancer or another proxy sits in front of Cloud Run, the load balancer adds its
   own hop. Set `TRUSTED_PROXY_COUNT=2` on both services (`halqa` and `halqa-admin`):
   `gcloud run services update halqa --region europe-west1 --update-env-vars TRUSTED_PROXY_COUNT=2` (and the same for `halqa-admin`).

**Warning: the value must change whenever the network path changes.** Set it from the real path, never from a guess:

- **Cloudflare (proxied, orange cloud), a custom domain behind a load balancer, or any CDN or reverse proxy in front of
  Cloud Run** adds a hop. Each added proxy that appends to `X-Forwarded-For` raises the count by one. With the count
  too low, every client shares the proxy's address, so one attacker can lock everyone out of sign-in by tripping the
  rate limit. With the count too high, clients can forge their address again. Re-verify with step 2 after every change
  to DNS, domains or proxies.
- **Cloud Run domain mapping** (a custom domain mapped straight to the service, with no load balancer) adds no hop:
  keep `1`.
- **With `TRUSTED_PROXY_COUNT=2` the direct `run.app` URL must be blocked.** A request sent straight to
  `https://<service>-<number>.<region>.run.app` passes only one trusted hop. The entry the app then reads as "the
  client" is one the caller wrote, so every rate limit can be bypassed again. Close it with one of:
  - With a Google load balancer, restrict Cloud Run ingress:
    `gcloud run services update halqa --region europe-west1 --ingress internal-and-cloud-load-balancing`
    (and the same for `halqa-admin`). This option does not work with Cloudflare, which reaches the service over the
    public internet.
  - With Cloudflare, put a load balancer with Cloud Armor in front that allows only Cloudflare's address ranges, or
    require a secret header added by a Cloudflare rule and checked before the app. Cloudflare also sends
    `CF-Connecting-IP`; this app does not read it.
  - Check: `curl -s -o /dev/null -w "%{http_code}" https://<service>-<number>.<region>.run.app/api/ready` must not
    return 200.
  - Many parts of the current setup use the `run.app` address (`gcloud ... status.url`). These include the Cloud Tasks
    reminder target `REMINDER_TASKS_URL` (`deploy/gcp-reminders.sh`), the other `deploy/gcp-*.sh` scripts, and the
    `deploy-cloudrun.yml`, `ops.yml` and `load-test.yml` workflows. Move them to the public domain before closing
    `run.app`, or reminders, scheduled jobs and deploy checks will stop working.

**Rollback:** `TRUSTED_PROXY_COUNT=0` restores keying on `REMOTE_ADDR`. That value is safe but coarse, because every
client then shares the proxy's bucket.

## M5 (part a) — database migration `accounts.0020_login_failure`

Wrong fresh-MFA codes now count toward the sign-in lockout (`LOGIN_LOCKOUT_FAILURES`, default 10, and
`LOGIN_LOCKOUT_MINUTES`, default 15). No new settings.

The failure counter moved from the cache (`DatabaseCache` in production) to a new table, `accounts_login_failure`.
Each failure is one atomic `INSERT … ON CONFLICT DO UPDATE`, so concurrent guesses are all counted. The lock now lasts
the full `LOGIN_LOCKOUT_MINUTES` from the failure that reaches the limit. Before, each cache increment reset the expiry
to the cache's 5-minute default.

- **Deploy:** run migrations as usual (`python manage.py migrate`; the deploy pipeline already does). The migration
  creates one small table with no backfill, and is additive and reversible.
- **On deploy:** counters in progress in the cache are dropped. Any account locked at that moment is unlocked. Old
  `login-fail:*` cache rows expire by themselves.
- **Housekeeping:** rows are deleted on a successful sign-in, and rows whose window ended more than a day ago are
  deleted on each new failure. No job is needed.
- **Rollback:** redeploy the previous revision. Old code ignores the table, so it can stay, or it can be removed with
  `python manage.py migrate accounts 0019` before rolling back.

**Skipped by owner decision: M5b, TOTP replay protection.** Codes remain valid for their ±30 s window and may be reused
within it.
