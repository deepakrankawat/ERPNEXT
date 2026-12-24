# Security & Compliance rollout

This release adds a restricted Desk workspace, six DocTypes and a review page at `/app/security-compliance`. Open **Security & Compliance Workspace** as a System Manager or Lexocrates Compliance Officer. The 15 controls start Pending. Assign an owner and add dated evidence and a review date to verify one. Overdue reviews show as expired on the page.

## Release order

1. Take a protected pre-release backup and test a restore. Use the same versions of Frappe, ERPNext and Lex in staging. Include the framework changes in this repository when rebuilding the web and worker images. Recheck these hooks on framework upgrades.
2. Confirm the ERPNext and website TLS configurations. Install ClamAV signatures and verify a clean file and scanner failure. Keep the portal in maintenance during migration and the legacy file review.
3. Run `bench --site SITE migrate` in the bench container. Check the workspace, all 15 controls, the audit verification menu and the scheduler. Existing hash discrepancies require investigation before signing off.
4. Review old attachments in batches, collect client AI authorizations and test isolation. Publish the separate estimator change with the website release.
5. Test MFA enrollment, mandatory session checks and company device certificates with synthetic accounts. Enable enforcement after confirming access for two distinct administrators and arranging console recovery. Record the activation time and evidence. Recheck mobile, integrations and scheduled jobs.
6. Activate encrypted storage checks, the backup timer and failure alerts. Run an isolated restore drill. Keep each production control pending until its evidence is available.

Use the bench CLI inside the appropriate container. For example, replace SITE with the actual site name in the commands below.

## Sign-in and access

| Setting | Effect |
| --- | --- |
| System Settings → Enable Two Factor Auth, or site key `lex_require_staff_mfa` | Requires a second factor for all System Users including Administrator. Applies even when a trusted IP would skip the standard role rule. |
| Site key `lex_staff_mfa_pilot_users` | Optional list of staff accounts to enroll and test before requiring MFA for all staff. |
| Site key `lex_require_client_mfa` | Requires a second factor for every linked client portal member. |
| Customer → Require MFA for all portal members, or portal member → MFA Required | Enables narrower enforcement. Existing Frappe role requirements still apply. |
| Site key `lex_require_clearance` | Requires current Lex Staff Clearance for every staff account including administrators. With HRMS installed, the clearance must match an active Employee linked to the account. |
| Site key `lex_staff_clearance_pilot_users` | JSON list of staff User IDs to require clearance from while piloting the policy. Other accounts follow the global setting. |
| Site key `lex_require_device` | Checks a registered, unexpired company certificate on every staff request. Requires a correctly configured trusted proxy. |
| Site key `lex_staff_device_pilot_users` | Optional list of staff accounts subject to the same certificate checks before enabling the global staff policy. |

Configure the OTP App method and the issuer in System Settings. Verify actual enrollment delivery to the Administrator email and each account type before rollout. The initial challenge and reauthentication require working Redis and the site encryption key. Example activation commands follow.

```sh
bench --site SITE set-config lex_require_staff_mfa 1 --parse
bench --site SITE set-config lex_require_client_mfa 1 --parse
bench --site SITE clear-cache
```

Restart web workers after changing site configuration. Existing sessions without verified MFA and API tokens without a matching verified session will be rejected for affected accounts. Inventory OAuth, API keys, service accounts and email links first. A password reset for an MFA account leads back to sign-in. Test expiry, logout, disabled accounts and loss of a device. Limit emergency recovery to authorized console administrators and record its use. These keys are opt-in on an existing deployment. Changing a key to 0 does not disable another applicable rule.

**Assisted authenticator enrollment.** A System Manager who has signed in with MFA can open Security & Compliance → Setup MFA and select an enabled portal or staff account. With that user present, display the QR on a private screen. Have the user scan it using their own authenticator and enter the six-digit code to complete enrollment. No enrollment email is sent. The QR expires after five minutes and five failed attempts invalidate it. Existing authenticator enrollments can be replaced using Security & Compliance → Change MFA. The current authenticator remains valid until a code from the new QR has been verified. The replacement is bound to the manager session and the current enrollment state. Successful replacement invalidates previous codes and revokes earlier sessions. Successful enrollment requires authenticator MFA for that account and revokes its earlier sessions. Only Administrator can provision another System Manager.

**Staff screening and training.** HR holds the original screening decision and signed undertaking in restricted personnel records. The designated reviewer checks these against the staff account and records references and dates in Lex Staff Clearance. Confirm security, privacy and AI training against LexLearn or the training register and record its reference and completion date. Use the earliest expiry for the clearance. A second reviewer must clear the reviewer. Revoke on departure or a failed check. Enter references only. The app cannot independently validate external records or course attendance.

**TLS and device checks.** Use the host proxy in [DEPLOYMENT_VPS.md](../DEPLOYMENT_VPS.md). Keep ports 8000 and 9001 on loopback, deny public access to backups and never serve private files directly through an alias, CDN or public bucket. Start links on HTTPS. Redirect only safe GET and HEAD requests on port 80, reject other methods, and verify HSTS and secure cookies on the TLS listener. Check both website and ERP hostnames.

For managed devices, issue non-exportable client certificates through the company CA. Record the asset ID, staff user, SHA-256 certificate fingerprint and expiry. Configure the TLS listener with a trusted CA and a current revocation list. Use optional verification so clients can connect without a staff certificate.

```nginx
ssl_client_certificate /etc/nginx/lex/company-ca.pem;
ssl_crl /etc/nginx/lex/company-crl.pem;
ssl_verify_client optional;
```

In the nginx http context, map only verified certificates.

```nginx
map $ssl_client_verify $lex_verified_cert {
    default "";
    SUCCESS $ssl_client_escaped_cert;
}
```

Replace both empty device header directives in each applicable proxy location with the following. Keep the included file restricted to root. It must set the X-Lex-Device-Key header to the same high-entropy secret as `lex_device_proxy_key` in the site's private configuration. Use at least 32 random bytes. Do not pass the incoming headers through or log them.

```nginx
include /etc/nginx/lex/private-device-key.conf;
proxy_set_header X-Lex-Device-Cert $lex_verified_cert;
```

Test access with no certificate, wrong user, valid certificate and revoked certificate. Check Socket.IO and any other gateway separately. Activate `lex_require_device` and `lex_require_clearance` individually with the same set-config syntax above. Replacing or reassigning an asset requires revoking the old registration and issuing a new record.

## Client documents and AI

- Test two clients plus a restricted member of the same client. Verify permitted and denied reads through lists, direct URLs, download APIs, ZIP exports, chat and Job APIs. Retest after removing access. Record only synthetic IDs, response codes and redacted evidence.
- Standard ERP uploads require a clean ClamAV preflight. Intake uses private quarantine with a synchronous review. Quick estimates check the PDF before parsing. Failures block the submission or leave the private file quarantined. Verify freshclam updates, current signatures, file limits and worker capacity. The Desk executable indicator reports installation only.
- Existing private files missing a clean verdict or matching SHA-256 are withheld. Start with `bench --site SITE execute lex.file_quarantine.rescan_legacy_files`. Continue with `--kwargs '{"after":"LAST_FILE_ID","limit":25}'` until the returned cursor is empty. Investigate rejections and existing Clean rows without a checksum separately. Never set the verdict manually. Keep originals available for review.
- Private PDF downloads receive personalized watermarks. Generated PDFs are also processed for staff and active portal members. Test signed originals, encrypted PDFs and the delivery approval workflow. Protected copies do not replace the source file.
- Create a **Lex AI Approval** for the exact client, Job, provider and use. Examples include `Job Legal Copilot`, `Matter Job AI Review` and `AI Doc - <service name>`. Confirm the client signatory, approval, dates, processing locations, retention and deletion terms, contractual prohibition on training and terms reference. Verify vendor configuration and terms separately. Revoke and reissue when terms change. A client prohibition or disabled Job takes priority. Custom endpoints are blocked for client work.
- The mobile adapter now expects an active portal account, cookie-based authentication and the OTP challenge. Create an intake, accept the SLA and send the authorized intake ID to upload a document. Client-provided payment amounts, development wallet credit, URL reassignment and automatic posting as Administrator are excluded. Test the mobile client before release.
- The public website has its own release branch, codex/p0-lextimator, in the Lexocrates website Git repository. The release counts pages in a browser worker, rejects PDFs over 25 MB or 500 pages and sends only service, urgency, currency and page count to the estimator. The endpoint rejects multipart uploads and extra fields. It uses the website's existing local rates. Disable the old estimator webhook after rollout and review historical copies with its operator.

## Continuous checks

The scheduler checks the audit chain, ClamAV signature date and verified control review dates every hour. The Restic service submits only the outcome and snapshot ID to Desk after the restored archive hashes match. A successful audit, signature or review check becomes stale after three hours. Backup success becomes stale after 30 hours. Failed and overdue checks alert enabled System Managers and Compliance Officers once per day while unresolved. Monitor a missing heartbeat from outside the ERPNext host as well.

Realtime connections carry the device evidence from the trusted proxy to ERPNext. The service rechecks authenticated sessions every minute and disconnects a session on revocation, expiry or a failed policy check. Restart the Socket.IO service alongside web and worker services during rollout.

## Storage and recovery

The server team provisions encrypted volumes and controls keys. The software does not format disks, move existing databases or certify provider-managed encryption. On a Linux VPS use an encrypted block device for MariaDB and separate coverage for sites, logs and Redis. Include the Docker data root, host logs, swap, snapshots and replicas in the infrastructure review. For an existing deployment use a verified backup, maintenance window, offline migration preserving owners and modes, a boot-time mount dependency and a tested rollback. Retain the previous protected copy until restoration is confirmed.

Run `python3 ops/security_backup.py` on the Docker host as a privileged operator with Python 3.10+, findmnt, lsblk and Docker Compose. It checks the actual service mounts for dm-crypt and rejects unknown layouts. For an existing running installation set `LEX_REQUIRE_ENCRYPTED_STORAGE=1` in the deployment environment to enforce the check before and after deploy. A provider-managed encrypted disk can appear unverified. Obtain provider evidence separately. The check does not measure key custody.

1. Provision a dedicated remote Restic repository with separate administration, retention protection and recoverable keys. Install Restic on the Linux host. Keep its password file restricted to root and escrow a copy separately. Set `SITE_NAME`, `RESTIC_REPOSITORY`, `RESTIC_PASSWORD_FILE` and backend credentials in a root-only `/etc/lex-backup.env`. Initialize the repository once. Check available space for staging and a second restored copy.
2. Review the installation path in [lex-backup.service](lex-backup.service). Install the service and [timer](lex-backup.timer) into /etc/systemd/system and run the following.

```sh
systemctl daemon-reload
systemctl start lex-backup.service
journalctl -u lex-backup.service --no-pager
systemctl enable --now lex-backup.timer
systemctl list-timers lex-backup.timer
```

3. Monitor failures and a missing daily success from outside the VPS. The timer runs at 02:00 UTC with up to ten minutes of jitter. The script exports the database, public and private files, site configuration and an audit checkpoint. It runs Restic check, restores the same snapshot into encrypted staging and compares SHA-256 digests. Preserve the snapshot ID and UTC time. It does not prune snapshots, back up application code or perform a database import each night.
4. For a recovery drill restore a selected snapshot to an isolated encrypted host. Disable email, workers, webhooks and external traffic. Recreate the matching application versions and a disposable site. Import the database using `bench --site RECOVERY restore DATABASE --with-public-files PUBLIC --with-private-files PRIVATE`. Supply a backup decryption key if required. Restore the site's encryption key from protected escrow while retaining the recovery database settings. Verify controls, representative files, a test encrypted value, client permissions and the audit history against the independent checkpoint. Record snapshot, tester, timestamps, recovery point, duration, exceptions and approver.
5. The audit chain detects changed records and link mismatches. Separately retained checkpoints are needed for tail deletion or complete history replacement. Preserve any mismatch, restrict changes and investigate. Migrations do not reseal existing hashed records.

## Incident response and continuity

The security reviewer opens **Lex Security Incident** immediately on awareness. Record UTC and site-local times, affected clients, severity, evidence location, incident lead, client notifier, notification deadline and response log. Use a restricted offline register during outages and reconcile it after service returns. Assign a backup contact outside the affected system.

The lead contains the event, preserves evidence and coordinates technical recovery. The notifier verifies applicable contractual and regulatory deadlines with counsel and uses the earliest relevant deadline in the register. The hourly task alerts the lead and notifier within four hours of that deadline. Monitor urgent deadlines independently. The notifier uses an approved contact channel and records the time, decision, recipient and evidence. The system does not send client notices automatically. Record remediation, verification and the notification decision before closure.

Obtain the hosting provider's dated power and internet redundancy statement. Record the company's fallback connectivity, alternate workspace and a continuity exercise. The ERPNext policy at /privacy-policy contains the incident-response wording in section 7, Retention and security. Its effective and last updated date is 25 September 2026. The public website has a separate Privacy Policy last updated 5 November 2026 with a general security paragraph. File the approved production version, staff evidence, independent security assessment, remediation and retest reports against the matching controls. These remain organizational decisions and evidence requirements.
