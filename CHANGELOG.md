# RadarSonarPlus 6.9.19 — Agent inventory and relay management (2026-12-31)

- Responsive RTL relay inventory with wider cards, clear route/activation status, region/name/IP filters, actionable selection and visible bulk counts.
- Direct approval of enrolled administrator-owned and previously opted-in Agents; queue the existing authenticated install-and-activate workflow directly for administrator-owned servers missing enrollment.
- Make selection independent from enabled state, prevent duplicate mutations, and use one transaction for an approval/disable batch. Require a matching TLS/token Agent identity and retain owner opt-in, role, region and health restrictions.
- Give server owners a complete owner-scoped consent list with one-time offer and revoke controls; no opt-in is created by an administrator on another owner's behalf.
- Add mock API and DOM regressions, and responsive browser tests for CI. No production hosts or credentials are used in tests.
- Allow customers and scheduled probes to use enabled, approved administrator-owned Agents, including admin-only platform nodes; keep other customers' admin-only Agents private and mask infrastructure identity in customer results.
- Pin Xray v26.12.31 for future Agent installs/repairs; adapt losslessly supported single-server outbound profiles to the new flat settings schema and reject unsupported multi-endpoint profiles. Existing Agents are not remotely upgraded or restarted; retain v26.6.27 for the explicitly scoped plaintext compatibility path.

# RadarSonarPlus 6.9.18 — Telegram report delivery resilience (2026-12-31)

- Keep unmatched Unicode emoji intact; retry the original payload once after a definitive rejection of injected entities or button formatting, never after an ambiguous send.
- Bound server and diagnostic reports by UTF-16 size, avoid stale message quotes, preserve plain text, handle edit confirmation without duplicating pages, and distinguish result delivery failures from remote actions.
- Retain the original update in background server tasks and log allowlisted Bot API rejection categories, operation and application origin without raw response text.
- Serialize Agent status edits so late progress cannot overwrite a completed result; do not label an Agent install failed solely because Telegram rejected its status.
- Add offline delivery and mocked transport regression tests; deployed Telegram verification remains necessary.

# RadarSonarPlus 6.9.17 — Admin IP API keys and operational resilience (2026-12-31)

- Write-only encrypted runtime vault shared by web and bot with atomic locked writes, legacy environment fallback, explicit clearing, and key-scoped reputation cache. No restart is necessary.
- Admin-only HTTPS Mini App form, direct private bot entry, masked inputs, protected mutation with existing CSRF/step-up and no credential output.
- Improve read-only Agent preflight retry with alternate shell encoding; preserve strict target, SSH trust and authentication failures.
- Distinguish ambiguous Telegram delivery from internal crashes; retry known message edits, not non-idempotent sends. Move profile reads off the event loop and stop the watchdog during shutdown.
- Signal web service workers together and share a bounded shutdown window; increase systemd graceful-stop budget for in-flight work.
- Add encrypted-vault, cache refresh, HTTP administrator authorization, and probe/relay regressions.

# RadarSonarPlus 6.9.16 — IPLocation.net IP intelligence (2026-12-31)

- Add optional official IPLocation.net v2 Proxy Check with bearer authentication, independent fraud score, VPN/Proxy/Tor flags, reported operator, proxy type, threat and last-seen age.
- Show missing/contradictory fields as unknown; distinguish quota/authentication failures and preserve all other provider results. No web scraping or automatic requests.
- Add regression tests for documented POST schema, string scores, duplicates, missing credentials and failed lookups.

# RadarSonarPlus 6.9.15 — Multi-source IP intelligence (2026-12-31)

- Add official AbuseIPDB (90-day abuse reports), IPinfo (privacy/network), RIPEstat (BGP metadata), and Tor Project observed-exit list to the existing ProxyCheck.io and IPQualityScore lookups.
- Separate provider risk, fraud and abuse-confidence scores instead of manufacturing a combined fraud probability. Explain the Hosting baseline, detection conflicts, source coverage, missing credentials and uncertainty.
- Lookup configured sources concurrently, with globally bounded slots, caches, strict IP and response validation, bounded HTTPS transfers and no redirects. The Tor exit list is downloaded once and compared locally; only public target IPs are transmitted to applicable sources.
- Render readable Telegram intelligence summaries and responsive, accessible web/Mini App score cards, meters, source details, detection badges, and full plain-text output with safe text rendering.
- Add offline schema, privacy, conflict, stale feed and browser-layout regression tests.

# RadarSonarPlus 6.9.14 — Premium quota, workspace navigation and Agent TLS (2026-12-31)

- Apply Telegram admin server-capacity grants and exact limits to authoritative subscription overrides atomically; preserve purchased snapshots, wallet, dates and other resource limits.
- Resolve shared quota from the actual owner; show personal and shared capacities separately and link the shared owner from admin management.
- Make the premium capacity grant repeatable (at least 10 servers) without downgrading a higher entitlement; do not silently alter another account or reactivate suspended/expired subscriptions.
- Keep /start independent of capacity; exclude commands from conversation text inputs and expose a return button on all server-add quota messages. Map database quota rejections distinctly.
- Check Agent certificate host/IP with OpenSSL verify (non-zero on mismatch), including on versions where x509 -checkip exits successfully for a mismatch.
- Add offline navigation regressions and real PostgreSQL entitlement regression tests.

# RadarSonarPlus 6.9.13 — Agent bootstrap and TLS repair (2026-12-31)

- Support standard CPython 3.14 Agent targets with compatible binary wheel pins; retain previous dependency pins for 3.9–3.13 and verify staged interpreter.
- Distinguish invalid probe response, unsupported target, disk pressure, and SSH transport failure.
- Correct fresh/invalid TLS identity creation under strict bash; reuse valid host-matched key/cert and reject symlinks.
- Restore previous virtual environment after activation error; use central service interpreter to build wheel packages.
- Replace stale 6.9.10 commit pins in installation guide with explicit reviewed-commit placeholders. Add Python 3.14 wheel/real WSS CI.

# RadarSonarPlus 6.9.12 — IP reputation and accurate external diagnostics (2026-12-31)

- ProxyCheck.io v3 IP risk lookup and optional IPQualityScore fraud score in Telegram, web and Mini App; real provider metadata, no invented risk scores.
- Unified Check-Host ICMP parsing, pending/timeouts separated, provider node metadata, saved-server authorization; no coupling to SSH/Agent status.
- HTTPS datacenter/network metadata; independent report failures and UTF-16-safe plain-text delivery.
- Freshness-aware scheduled reporting, unknown status, complete private fallback delivery, per-owner error isolation.
- Regenerate the guide dictionary after product button changes.

# RadarSonarPlus 6.9.11 — Backup delivery and Agent enrollment reliability (2026-12-31)

- Bound PostgreSQL dump time, avoid overlapping backup runs, retry transient Telegram errors/rate limits, reopen the same private dump on each attempt and clean up on failure or cancellation.
- Keep host reachability independent of Agent health; persist Agent-specific error and successful last-seen timestamps during routine observations and manual probes.
- Queue verified Agent re-enrollment with an optional new port; prevent direct edits to enrolled ports, and exclude mismatched ports from enrolled fleet eligibility.
- Export per-server enrollment metadata states without secrets or unverified TLS fallback. Correct modern WebSocket HTTP-handshake status extraction.
- See [diagnostic findings and operator repair procedure](docs/RELEASE_6_9_11_FA.md). Live servers were not modified.

# RadarSonarPlus 6.9.10 — Longer routed probe handshake budget (2026-11-10)

- Allow up to 15 seconds per health target and 12 seconds to connect within a 36-second probe budget.
- Identify the selected measurement Agent and record SOCKS mode without overriding interface MTU.
- Verify real VMess/xHTTP and WS early-data paths with TLS, plaintext, routing and compatibility cores; add address/Host/SNI and distinct-port regressions.
- See [network-path findings and MTU limits](docs/RELEASE_6_9_10_FA.md); customer endpoints were not exercised.

# RadarSonarPlus 6.9.9 — Verified credential and login audit fixes (2026-11-10)

- Preserve UTF-8 byte credentials; use descriptor-based key paths, reject symlinks/hardlinks, and serialize no-hardlink key creation.
- Add migration 15 indexes and expired login-attempt cleanup; release successful login reservations and retain three recent one-time codes.
- Guard polling with a token-specific PostgreSQL advisory lock; pace alert messages per chat and honor Telegram RetryAfter.
- Review all reachable Git history with Gitleaks, narrowly document historical vendor false positives, add Dependabot configuration, and correct stale hash-lock documentation.
- See [item-by-item audit results and remaining design work](docs/RELEASE_6_9_9_FA.md).

# RadarSonarPlus 6.9.8 — Shared hourly diagnostics and verified log fixes (2026-11-10)

- Select 3/6/12/24/48/72 hours or 7 days before building one Bot/Web/Agent diagnostics ZIP; expose the same periods in the web panel.
- Preserve hourly windows through local files, journals, remote SSH, operational history, metadata and versioned filenames, with legacy helper fallback.
- Read diagnostics using existing service permissions before sudo; preserve hardening and provision read-only journal group access.
- Keep diagnostic JSON valid during redaction; stop permanent workers before Telegram HTTP shutdown and track long-running user jobs.
- Await pending Agent relay receive tasks on cancellation. See [review of the supplied archive and deployment requirements](docs/RELEASE_6_9_8_FA.md).

# RadarSonarPlus 6.9.7 — Verified CI and logging reliability (2026-11-09)

- Fix the Python 3.10/3.11 TLS fallback test using a real validating SSL context.
- Retry transient SQLite WAL initialization locks during concurrent process starts.
- Retain pending log batches during simultaneous PostgreSQL outages and temporary SQLite locks; move awaited API log persistence off the event loop.
- Add multi-process abrupt-exit replay and transactional upgrade/rollback credential-preservation tests.
- Run real PostgreSQL/Xray regression tests and all four disposable HTTPS browser scenarios in CI; preserve JUnit and browser evidence.
- Hash-lock Python transitive test dependencies, lock Playwright, and use Node 24 Actions.
- Local verification: 483 tests passed on each of Python 3.10, 3.11 and 3.12. See [verification scope and remaining limits](docs/RELEASE_6_9_7_FA.md).

# RadarSonarPlus 6.9.6 — Durable logs, scoped purge jobs and aligned documentation (2026-11-09)

- Align current README, Persian README, security notes, runtime and Agent declarations; retain protocol 2 and preserve historical release documents.
- Persist redacted application events to a bounded private SQLite/WAL outbox by default; retry PostgreSQL writes with UUID deduplication and expose delivery/durability failures.
- Add additive migration 14 and durable admin-only multi-source purge jobs, explicit scope conflicts, per-source/node results and interrupted-job recovery without automatic destructive replay.
- Preserve service hardening through fixed-scope root maintenance over an owner-only systemd socket; isolate new Sonar journals and reject global journal vacuuming, unsafe file links and arbitrary paths.
- Historical shared journals, unreachable nodes and custom directories remain explicit partial results. PasarGuard is still absent from this repository.
- See [گزارش نسخه و راهنمای ارتقا](docs/RELEASE_6_9_6_FA.md) for validation and deployment limits.

# RadarSonarPlus 6.9.5 — Core compatibility and truthful proxy probes (2026-11-08)

- Pin Xray v26.10.31 and an isolated v26.6.27 compatibility core for explicitly plaintext profiles rejected by newer upstream policy; verify both architectures and both offline deployment archives.
- Preserve TLS/SNI, transport settings and complete Xray JSON routing/DNS/outbound dependencies without injecting direct bypass routes.
- Report inconclusive target failures as Unknown; accept valid 2xx/3xx reachability, retain per-target diagnostics and identify the measurement scope and installed core versions.
- Add real local VLESS/WS traffic tests with verified TLS, routing and the compatibility core, plus parsing/failure/deployment regressions.
- Remote monitoring Agents must also be updated. See [راهنمای ارتقا و محدودیت‌ها](docs/RELEASE_6_9_5_FA.md).

# Agent reliability and database log management (2026-11-08)

- Prevent late WebSocket handshakes from entering a reset pool; preserve unknown measurements on unavailable or invalid Agent stats.
- Redact structured, fallback, diagnostic and audit logs, including nested secrets and complete Authorization values.
- Add migration 13, bounded asynchronous database logging, admin-only time/category/level filters and transactional purge with queued-record invalidation.
- Add PostgreSQL rollback/tenancy/CSRF and local TLS Agent/browser regressions. File/journal/remote purge, PasarGuard integration and live-server deployment remain outside this completed patch.
- See [گزارش دقیق و محدودیت‌های آزمون](docs/AUDIT_LOG_RELIABILITY_2026_11_08_FA.md).

# RadarSonarPlus 6.9.4 — live telemetry and share-transport fixes (2026-11-05)

- Unify time-based, HiDPI, theme-aware resource and latency charts with gradients, per-series controls and pointer/keyboard sample inspection.
- Use exact latest observations for gauges; retain zero and decimal percentages, correct light-theme fact contrast and explicitly interpret legacy UTC timestamps.
- Refresh detail history every 15 seconds, expire LIVE on stale/offline/error states and clear previous-server readings when switching records.
- Add role-aware categorized quick navigation, contextual server help and responsive translucent training controls.
- Preserve VLESS encryption and VMess/VLESS XHTTP options; verify ten synthetic transport combinations against the checksum-pinned Xray runtime.
- See [گزارش اصلاحات و نحوه اعمال](docs/RELEASE_6_9_4_FA.md) for validation scope and the required Agent update.

# Web reporting and matte/light workspace refresh (2026-11-05)

- Add scoped report overview and UTF-8 CSV export, five time windows, bounded full-period history aggregation and timestamp-based charts.
- Retain historical observations for 30 days and collect observations in standalone Web processes with fair rotation and bounded remote requests.
- Add contextual field help, grouped navigation and a monochrome light/matte dark presentation shared with Mini App.
- Validation and remaining feature scope are documented in docs/WEB_REBUILD_FA.md.

# RadarSonarPlus 6.9.3 — Mini App login, config alerts and interactive training (2026-11-05)

- Corrected guide overflow in narrow Telegram windows and enlarged text, replaced the horizontal category strip with wrapping rows, shortened the mobile header, and removed implementation details from user-facing copy. Verified 18 viewport/text-size combinations in Chromium.
- Separate automatic Telegram Mini App authentication from manual standalone website login, including signed launch-data fallback when the SDK CDN is unavailable.
- Probe independent HTTPS health destinations through SOCKS with a bounded time budget; preserve unknown state on Agent/core failures instead of falsely marking configurations offline.
- Unify legacy, manual, subscription and scheduled configuration test persistence, and update dashboard health counts from new samples.
- Add migration 12 with durable configuration alert state, per-workspace controls, score-change cooldown, quiet hours, per-config muting, scheduled test batches and score reports.
- Add role-filtered Persian training with local Vazirmatn fonts, categorized lessons, a searchable dictionary generated from actual button sources and mobile/desktop layouts.
- Add PostgreSQL, Node and local HTTPS Chromium regressions for the new workflows. Operational Telegram and customer WireGuard paths still require staging validation.

See [راهنمای ارتقا و تغییرات فارسی](docs/RELEASE_6_9_3_FA.md).

# RadarSonarPlus 6.9.2 — Security, migration and release hardening (2026-11-04)

- Added a shared PostgreSQL migration ledger and session-level advisory lock so Bot and Web startup cannot race additive schema changes.
- Versioned the core schema bootstrap and made subsequent startup idempotent; future schema changes must use a new migration version.
- Added SSH private-key authentication (Ed25519, RSA and ECDSA) to Web server onboarding; private keys and passphrases use the existing encrypted credential column and are parsed in memory.
- Made Fernet decryption fail explicitly on a mismatched/lost key instead of silently returning an empty password.
- Paired database backup dumps with their exact `secret.key`, SHA-256 sidecars and automatic key restoration/rollback during restore.
- Required SHA-256 apt package hashes; MD5-only package plans are no longer accepted.
- Removed bare `except:` handlers so process-level interrupts are not swallowed.
- Added pinned direct runtime dependencies, optional S3 dependency separation, CI checks and deterministic source release packaging.
- Removed one-off patch helpers from the source root and archived historical notes.

**Validation boundary:** the source test suite and static checks run locally; real PostgreSQL migration concurrency, live SSH key authentication, Telegram API, TLS and VPS install/restore still require a staging host.

# RadarSonarPlus 6.9 — Unified Web Panel and Telegram Mini App UI refresh (2026-11-04)

- Introduced a shared Apple-inspired design layer for desktop web and Telegram WebView without creating a second frontend or changing the API/database architecture.
- Reworked navigation, dashboard cards, forms, list surfaces, dialogs, responsive layouts, theme handling and mobile safe-area behavior.
- Added dashboard visibility into the existing Telegram notification outbox delivery counts.
- Connected the existing server/config favorites filter to the API and exposed incident lifecycle filtering.
- Improved mobile drawer accessibility, Escape-to-close behavior, active navigation semantics and reduced-motion support.
- Added regression coverage for shared-shell wiring, delivery telemetry, filter contracts, safe DOM rendering and responsive styles.
- No database migration or change to Telegram bot command/SSH/Agent execution logic was introduced.

# RadarSonarPlus 6.9 — Installer UI and full-purge patch

- Added a full-screen `whiptail` deployment menu with a colored terminal fallback when `whiptail` is unavailable.
- Added a separate irreversible `--purge` action that inventories and removes only local Sonar-owned files, services, configuration, runtime state, backups, logs, the local Sonar PostgreSQL database/role, and the dedicated service account when its home matches the managed install path.
- Full purge requires an interactive two-step confirmation and exits without reinstalling. It refuses symlinked or mounted project directories and refuses remote PostgreSQL targets before deleting local files.
- Shared PostgreSQL/Nginx packages, unrelated databases/sites, SSH, TLS certificates, remote Agents, and the shared systemd journal are intentionally preserved.
- Added release/source identity and SHA-256 manifest verification to preflight so operators can identify stale or mixed checkouts before installation.
- Added regression tests for purge scope, destructive confirmation, menu fallback, and systemd start-limit placement.

# RadarSonarPlus 6.9 — Post-audit reliability and installer recovery patch

- Fixed health timestamp parsing for legacy TEXT agent timestamps and stopped treating missing CPU/RAM/Disk data as zero load.
- Corrected `service_down` automation to query HTTP/TCP probe records; unsafe legacy restart rules are disabled and unsupported event/action pairs are rejected by both API validation and the service layer.
- Added the missing HTTP/TCP service-monitor schema migration to both Telegram Bot and Web API startup.
- Added automatic Agent Rollout rollback for successful hosts after a later batch fails, plus restart-safe rollback reservations and manual retry after rollback failure.
- Made signed Agent release identities immutable by version/channel.
- Moved synchronous database work out of async Webhook, Recovery and Rollout workers.
- Removed the unreachable per-server Backup operation path; scheduled PostgreSQL backups remain on their dedicated scheduler.
- Fixed venv permissions under the installer umask; added exact interpreter/mount diagnostics, systemd ExecStartPre checks and corrected Unit-level start limits.
- Added service-account bot import preflight, a post-migration startup readiness marker, bounded installer readiness wait and richer startup diagnostics.
- Added a non-destructive resume path when a first installation rolls back code but leaves PostgreSQL/runtime state intact.

# RadarSonarPlus 6.9.1 — Startup and transport reliability patch

- Deferred PostgreSQL initialization until the first real query and added bounded pool/schema retry after transient database startup races.
- Added named startup migration stages, explicit readiness logging, and complete traceback visibility.
- Standardized the bundled local PostgreSQL endpoint to `127.0.0.1:5432`.
- Added private service-owned enterprise backup storage and made the backup CLI load the protected environment file without shell evaluation.
- Applied one total deadline to WebSocket send and receive operations.
- Tracked checked-out and idle WebSocket connections and closed all of them safely during shutdown.
- Added a safe `.gitignore` and startup recovery guide.

# RadarSonarPlus 6.9 — Enterprise completion patch

- Added operation detail and pause/resume/cancel/retry controls with expired-lease recovery.
- Added Webhook CRUD, delivery history, dead-letter retry, API token expiry/list/revocation.
- Added configurable Health Score weights and thresholds plus 30-day server metrics history.
- Added Backup schedule controls, history and safer scheduler leases.
- Added signed Ed25519 Agent artifacts, hash/signature verification, canary rollout controls and group rollback.
- Added Telegram super-admin operation and rollout controls.
- Added integration tests for release signatures and configurable health scoring.

# RadarSonarPlus 6.9 — Enterprise Operations Completion

- Added PostgreSQL-backed operation execution workers with row leases, idempotency, bounded retries and persisted per-server results.
- Connected diagnostic, managed-service restart and Agent deployment tasks to existing Agent/SSH deployment paths.
- Added encrypted PostgreSQL backup schedules, local/S3-compatible destinations, retention cleanup and explicit-confirmation restore CLI.
- Added API token bearer authentication, scopes, revocation and 120 requests/minute token rate limiting.
- Added HTTPS HMAC-SHA256 webhooks with persistent delivery queue, retry/backoff and dead-letter state.
- Added allow-listed Auto Recovery notifications/restarts, canary/batched Agent rollout orchestration and organization analytics.
- Extended enterprise web panel and Telegram super-admin dashboard.
- Added unit tests for backup encryption, destination confinement, S3 bucket allowlisting and webhook signatures.

# Changelog

## 6.6.0-rc3 · Domain wizard readiness and recovery

- Domain/HTTPS wizard now verifies and repairs the local Mini App service before changing nginx or requesting TLS.
- Local `/healthz` validation waits for service readiness instead of issuing a single immediate curl after a systemd restart.
- On timeout, the installer prints the effective configured port, systemd unit port, service status, recent journal, and listening sockets.
- Wizard rollback now also restores the previous `sonar-web.service` unit, then reloads systemd before restarting original services.
- Added regression tests for readiness polling, port mismatch diagnostics, and rollback of the web unit.
- This patch addresses the installer failure mode `LOCAL_WEB_HEALTH_FAILED`; it does not claim the user's live service is repaired until RC3 is installed and the wizard is rerun successfully.

## 6.3.0 · Service uptime integration

- Added opt-in per-workspace HTTP/HTTPS and TCP monitoring, durable incident history, probe hysteresis, tenant-safe REST API, Telegram commands and Mini App controls.
- Added SSRF protections and pinned-DNS connections; no redirects, private addresses blocked by default.
- Added schema readiness check, sanitized probe errors, explicit expiry messaging and packaging integrity improvements.

## 6.1.0-rc.1 · 2026-10-17

**Release packaging and consistency**
- Bumped the application, installer banner, web panel badge, and `VERSION` file to `6.1.0-rc.1` so operators can identify the same build across entry points.
- Updated the version consistency regression test to validate the 6.1 release line.
- Preserved the complete V6 feature set and the existing upgrade, diagnostics, security, agent, Telegram, and web-panel flows. This release does not intentionally remove any capability.
- Rebuilt the SHA-256 integrity manifest after the release metadata updates.

**Validation notes**
- Python bytecode compilation and installer preflight pass in the packaging environment.
- Automated regression suite requires runtime dependencies declared in `requirements.txt` and `requirements-web.txt`. In the isolated build environment, `paramiko` and `python-telegram-bot` are unavailable and network access prevents installing them, so SSH and real Telegram registration tests cannot be fully run here.
- This remains a release candidate until end-to-end installation, PostgreSQL, Telegram Bot API, SSH, WSS/TLS, and restore/rollback tests pass on a disposable VPS. See `docs/history/AUDIT_V6_RC1_FA.md` for the outstanding production-validation checklist.

## 6.0.0-rc.1 · 2026-10-16

**Data safety**: subscription membership is now derived from fetched links, not test success; `Unknown` preserves stable IDs and historical measurement fields. Destructive sync is disabled for incomplete/truncated/structured subscriptions and for fetch failures.

**Protocol parsing**: preserve VLESS Reality `shortId`, TLS SNI, ALPN/fingerprint, sing-box WS/gRPC/uTLS, Clash VMess gRPC serviceName, URL-decoded Trojan credentials and IPv6 Shadowsocks endpoints. Unsupported security/transport settings are rejected instead of silently downgraded.

**Network**: HTTPS sub fetch supports allowlisted nonstandard ports and retries publicly validated IPv4/IPv6 DNS answers without following redirects.

**Telegram**: diagnostic ZIP and long-running monitor maintenance no longer block ordered updates. Admin authorization is enforced in the monitor maintenance operation itself. QR generation is local and checked against configuration ownership.

**Security and operations**: expanded redaction for environment variables, tokens, identifiers, IPv4/IPv6 and domains; agent token validation handles invalid Unicode; agent source moves over SFTP rather than oversized shell arguments; removed dangerous `/tmp/*` purge; web session defaults to 300 seconds; `/readyz` checks live database health; per-process DB pool default/cap reduced; installer backup requires an isolated PostgreSQL restore rehearsal; GitHub bootstrap optionally enforces a pinned commit hash; severe CI checks are blocking.

**Docs and QA**: refreshed README, recovery, security, publication notes, source audit, RC tests and installation smoke script. Historic 5.3 reports moved to documentation archive.

**Known limitations**: production end-to-end environment untested; no complete SSH key wizard, durable distributed test queue, native upload benchmark, or full web parity. See QA report.

## 6.1.0-rc.1 package hardening (local revision)

- The standalone GitHub bootstrap now requests `sudo` automatically for host-mutating actions, so the documented `wget` / `chmod` / `./install.sh` flow works when started from a regular shell account.
- `--check` and `--help` remain usable without root.
- Added regression checks for direct bootstrap privilege escalation and for preserving the backup-before-upgrade ordering.
- Regenerated `MANIFEST_SHA256.txt` after the package changes.
- Validation in this build container: Bash syntax, Python compilation, and source manifest passed. The complete suite remains environment-blocked where optional runtime dependencies (`paramiko`, `python-telegram-bot`) are not installed.

## Reliability patch — 2026-10-22

- Added a real Python venv + pip preflight and version-specific Ubuntu `python3.X-venv` recovery before staging the Agent runtime.
- Changed Agent dependency provisioning to prefer central wheelhouse download, SHA-256 verification and SFTP transfer through direct SSH or approved Agent relays; target-side pip is a fallback. If Ubuntu prerequisite installation fails, the bootstrap can also transfer target-specific `.deb` packages from verifiable public APT URIs and install them with `--no-download`.
- Added a cross-region approved relay pool (Iran + foreign regions), owner opt-in checks, operator route priority, a three-minute relay cooldown after repeated failures, and 30-minute persistent destination affinity.
- Added the administrator-only web route balancer page and custom SSH relay port allowlist support.
- Added a root-owned allowlisted diagnostics helper for systemd journals and restricted log files, with narrowly scoped passwordless sudo rules for the service and SSH login accounts. Bot and web exports now default to full seven-day logs without per-file tail truncation; source logs are read-only.
- Expanded support ZIP contents to include all saved server Agent journals and allowlisted operational-state snapshots, with in-place secret redaction.
- See `docs/operations/RELIABILITY_AGENT_BALANCER_AND_LOGS_FA.md` for deployment and verification steps.
