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
   `curl -H "X-Forwarded-For: 198.51.100.1" -X POST https://<staging>/api/v1/auth/password/forgot -H 'Content-Type: application/json' -d '{"email":"nobody@example.invalid"}'`
   then check the newest `AuditEvent` rows in the admin audit log. Forgot-password only writes an audit row for a
   real account, so use a staging test account's email. The stored IP must be **your** public address, never
   `198.51.100.1`.
3. If a Google external HTTPS load balancer or another proxy sits in front of Cloud Run, the load balancer adds its
   own hop. Set `TRUSTED_PROXY_COUNT=2` on both services (`halqa` and `halqa-admin`):
   `gcloud run services update halqa --region europe-west1 --update-env-vars TRUSTED_PROXY_COUNT=2` (and the same for `halqa-admin`).

**Rollback:** `TRUSTED_PROXY_COUNT=0` restores keying on `REMOTE_ADDR`. That value is safe but coarse, because every
client then shares the proxy's bucket.

## M5 (part a) — no deploy step

Wrong fresh-MFA codes now count toward the existing sign-in lockout (`LOGIN_LOCKOUT_FAILURES`, `LOGIN_LOCKOUT_MINUTES`).
No new settings.

**Skipped by owner decision: M5b, TOTP replay protection.** Codes remain valid for their ±30 s window and may be reused
within it.
