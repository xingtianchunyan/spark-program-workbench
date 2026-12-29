# Spark Program Workbench · Security and Setup

## What changed

- API keys are no longer stored in `spark_task_data.json`.
- On the first launch, keys from an older JSON file are migrated automatically to `.env` and removed from JSON.
- Team login uses member-specific, single-use access codes. Talk passwords are required only for explicit forum publishing, are never saved, and never require a personal API key. Older versions may still have a plaintext `nervos_password` in `spark_task_data.json`; the workbench no longer uses it. See the browser README for migration.
- JSON saves use an in-process lock plus atomic file replacement to avoid partial writes.
- WebBridge is disabled by default and only accepts a fixed action allowlist from the workbench client.
- Historical synchronization jobs stay in the database for audit. Active tasks exclude obsolete synchronization steps. In-progress projects can still have a local contact follow-up.

## Local `.env`

The real `.env` stays on the computer running the workbench. Do not upload it. See `.env.example` for available settings.

The workbench creates `.env` automatically when it detects keys in an older JSON file. On Unix-like systems it applies mode `0600`; on Windows, keep the workbench folder inside the signed-in user's private profile and do not share the folder.

## Translation and WebBridge

The browser workbench does not use the old local WebBridge. Translation sends the current draft directly to the AI provider selected in Settings (Kimi or SiliconFlow), using its HTTPS API, and replaces the editor text only after a successful response. Nothing is sent to Immersive Translate.

## Archived Notion data

The workbench runs independently. The browser service and launcher ignore saved Notion tokens, automatic-write flags and legacy mode. Railway excludes the old adapters and workspace settings from its image. Never add credentials for a migration. Use a verified offline export on a copy of the data directory, then compare the archive and ledger checksums before switching. See [verification and rollback](docs/quality/standalone.md).

## Browser service

- The default listener is `127.0.0.1`. Keep it on loopback behind a private HTTPS reverse proxy for team login; direct LAN HTTP would expose access codes or Talk publishing passwords in transit.
- State-changing requests require a CSRF token.
- SQLite uses WAL and immediate transactions to prevent simultaneous browser requests from losing updates.
- Verification-gated tasks cannot be checked manually.
- Team mode admits only the four committee identities through four distinct access codes. Codes work once, last up to five days, and are revoked by a new batch. The database stores their HMAC-SHA256 hashes. Public quick tunnels require team mode. Local administrator sessions require a direct loopback connection.
- The server and tunnel must share a persistent random `SPARK_SESSION_SECRET` in `.env`. Code issuance is refused without it; this secret is never a member access code and must not be distributed.
- `current_access.txt` is the only plaintext distribution file. It is restricted to the current local user, excluded from Git, and must not be uploaded or forwarded as a whole.
- The local launcher displays the same domain and four codes only after validating a fresh, matching bundle. Its copy button puts exactly those five lines on the local clipboard; codes are never written to launcher or tunnel logs. Use the launcher only in a private Windows session.
- Full restart uses project paths, the service listener and identity-checked PID files. It must not terminate unrelated Python processes, Cloudflare tunnels or a different program occupying the port.
- Do not expose the development server directly to a LAN or the Internet. Team deployment requires TLS plus an authenticated private proxy.
