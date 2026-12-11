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

## H2 — Web Push fan-out (two optional env vars; Cloud Tasks mode is off until configured)

What changes with no configuration:

- One user's devices are now sent to in parallel, at most `PUSH_PARALLEL_DEVICES` at once (default 8; set 1 to go
  back to one at a time). Only the push-service calls run on worker threads; all database writes stay on the request
  thread.
- A bulk admin message («إرسال رسالة») still sends its pushes in the request, one user after another, but each user's
  devices go in parallel.

**Cloud Tasks mode (recommended before sending bulk messages to large groups).** With `PUSH_TASKS_URL` set, a bulk
message only creates the in-app notices. It then hands their pushes to Cloud Tasks, one task per 100 notices. Each task
calls `POST /api/v1/internal/push-dispatch`, which checks the existing `REMINDER_TASKS_SECRET` header. Each task stops
after 50 s and re-enqueues what is left, so it stays within Cloud Run's 120 s request timeout. If a task cannot be
created, its notices stay `pending`, and the hourly `push_retry` job (the `halqa-tasks` maintenance job) sends them.
Each notice is claimed before it is sent, so retried tasks never send it twice.

Prerequisite: `deploy/gcp-reminders.sh` has run (Cloud Tasks enabled, runtime account has `roles/cloudtasks.enqueuer`,
secret `halqa-reminder-task-secret` given to `halqa` and `halqa-admin`). Check: `/api/ready` reports
`"session_reminders":"alarm"`.

1. Create a queue of its own, so a large bulk message never delays session reminders, with limited concurrency so it
   never crowds out users on the 2 app instances:
   ```
   gcloud tasks queues create halqa-push --location europe-west1      --max-concurrent-dispatches 2 --max-attempts 5 --max-retry-duration 600s --min-backoff 10s --max-backoff 120s
   ```
2. Set the variables on **`halqa-admin`** (bulk messages are sent from the admin portal). Also set them on `halqa`:
   tasks re-enqueue from there. The target is the main app service, so the single admin instance is not loaded:
   ```
   URL="$(gcloud run services describe halqa --region europe-west1 --format 'value(status.url)')"
   for S in halqa halqa-admin; do
     gcloud run services update $S --region europe-west1        --update-env-vars "PUSH_TASKS_URL=$URL/api/v1/internal/push-dispatch,PUSH_TASKS_QUEUE=projects/$(gcloud config get-value project)/locations/europe-west1/queues/halqa-push"
   done
   ```
   `PUSH_TASKS_QUEUE` is optional and defaults to `REMINDER_TASKS_QUEUE`, but the separate queue is recommended.
3. Verify with a bulk message to two test accounts that have notifications turned on. The request returns at once.
   Cloud Console → Cloud Tasks → `halqa-push` shows the task, and logs show `push_tasks` followed by `push_dispatch`
   lines. Both phones receive it.

**Required: `halqa-admin` must be able to create Cloud Tasks.** Bulk messages are sent from the admin portal, so
`halqa-admin` creates the tasks. It must run as the same service account as `halqa` (`halqa-run@<project>`, which
`deploy/gcp-reminders.sh` gives `roles/cloudtasks.enqueuer` and access to the secret). Otherwise its own account
needs both. Whether it does is UNVERIFIED. Check:
```
gcloud run services describe halqa --region europe-west1 --format 'value(spec.template.spec.serviceAccountName)'
gcloud run services describe halqa-admin --region europe-west1 --format 'value(spec.template.spec.serviceAccountName)'
```
If the two differ (ADMIN_SA = the second value):
```
gcloud projects add-iam-policy-binding <project> --member "serviceAccount:$ADMIN_SA" --role roles/cloudtasks.enqueuer --condition None
gcloud secrets add-iam-policy-binding halqa-reminder-task-secret --member "serviceAccount:$ADMIN_SA" --role roles/secretmanager.secretAccessor
```
Without this, the log shows `push_task_failed`, and the hourly job sends those pushes up to an hour late. Nothing is
lost.

Note for H1: `PUSH_TASKS_URL` uses the `run.app` address like `REMINDER_TASKS_URL`. If the `run.app` URL is ever closed
(`TRUSTED_PROXY_COUNT=2`, see above), point both at the public domain first.

**Rollback:** remove `PUSH_TASKS_URL` (`--remove-env-vars PUSH_TASKS_URL,PUSH_TASKS_QUEUE`) to go back to sending in
the request. Set `PUSH_PARALLEL_DEVICES=1` to restore one-device-at-a-time sending. No migration is involved.

## M3 — `/api/ready` shows no error details (no deploy step)

The anonymous readiness page keeps `status`, `checks` and every `features` value that the deploy scripts, workflows
and e2e tests read (`configured`, `ready`, `imported`, `alarm`, `smtp`, `quran_foundation_<env>`, …). These changed:

- `media_storage` is now `error`, never `error: <diagnosis>`. The diagnosis (it can name buckets and settings) is
  written to the log as `storage_check_failed` (`jsonPayload.detail`), at most once a minute per instance.
  `deploy/gcp-r2.sh` now points there.
- `checks.database` and `checks.cache` are now `unavailable`. The category ("wrong password or user in DATABASE_URL",
  "run createcachetable") is in the `ready_check_failed` log line under `detail`.
- The migration plan is computed at most once a minute per process once everything is applied. Pending migrations are
  re-checked on every call.

**Rollback:** revert the commit. There is no data or configuration change.

## M4 — push subscriptions: allowlisted services and a device cap (three optional env vars)

Rules for new registrations (`POST /api/v1/push/subscriptions`):

- The endpoint is https on the default port, on a host in `PUSH_ALLOWED_HOSTS`. The default is
  `fcm.googleapis.com,*.push.services.mozilla.com,web.push.apple.com,*.notify.windows.com`: Chrome, Edge, Samsung
  Internet and Opera on Android use FCM; Firefox uses Mozilla; Safari and iOS home-screen apps use Apple; Edge on
  Windows uses WNS. Otherwise the answer is 400 `push_service_not_allowed`, and the app shows the Arabic reason under
  the button.
- At most `PUSH_MAX_DEVICES_PER_USER` (default 10) **active** devices per account. A new device is always accepted.
  When the account is at the limit, the device used longest ago is switched off: its last successful push, or its
  registration date if it was never used. It shows in the admin device list as «أُوقف: حلّ محله جهاز أحدث», and it
  comes back if that browser registers again. Re-registering a device the account already has switches nothing off.
- Registering or removing a device is throttled per user: `THROTTLE_PUSH_SUBSCRIBE`, default `30/hour`.

Existing subscriptions are not touched. A device on a service outside the list keeps working until it re-registers.

UNVERIFIED: browsers outside that list. If users report «خدمة الإشعارات في هذا المتصفح غير مدعومة», look for
`push_service_not_allowed` in the request logs. The endpoint host is not logged, so ask which browser the user has, and
add its push host to `PUSH_ALLOWED_HOSTS` (comma-separated; `*.example.com` covers subdomains).

**Rollback:** set `PUSH_MAX_DEVICES_PER_USER` high and add hosts to `PUSH_ALLOWED_HOSTS`, or revert the commit.

## M6, M7, M8, M9 — no deploy step

Query and lock changes only; no settings and no migrations.
- **M7:** the app stops polling `/notifications/unread` while it is hidden. The first poll after it becomes visible
  happens at once.


## Batch 4 — L1, L2, L3, L5 and the adhkar encoding fix (no deploy step)

No settings and no migrations.
- **L1:** `GET /assignments?student=…` and `GET /submissions?assignment=…` with a non-numeric id answer 400 `invalid`
  instead of 500. Expect `unhandled_error` log lines for these URLs to stop.
- **L2:** after a password change in the admin portal, the admin stays signed in to the portal. A student signed in
  to the learner app on the same device stays signed in too. Other devices are still signed out, as before.
- **L3:** support screenshots over 16.8 M pixels (4096 × 4096) are refused before decoding. The limit is unchanged;
  before, it only took effect from twice that size.
- **L5:** no behaviour change.
- **Skipped:** L4, L6 and L7. See section 4 of `AUDIT_REPORT.md`.
