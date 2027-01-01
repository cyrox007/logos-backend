# Logos L06 — frontend-only delivery (sealed)

Owner-approved #35–38: public image viewer, compact article header/actions, nested TOC, quote typography. No backend change. Existing accepted L05 backend `41821bc09a93c39387004df5ec50fce8c53909ea`, PostgreSQL `logos_0021_initial_draft`, old static/venv paths, current dynamic editor entry, user sessions and publications remain untouched. Existing counter configuration (including disabled value) is not read or altered.

## Release behavior

- Exact final frontend build is prepared in cloud on pinned Node20 with clean `npm ci`; public and editor same origin. On production, only `git fetch` / pinned archives; no Node, package installation, backend checkout, DB upgrade, DB dump, DB restore, data seed or publication actions.
- Require exact frontend push CI success; exact backend approved-tree CI. Verify all 103 tracked installed backend source files against Git blobs and existing `WorkingDirectory`, backend/static/venv and service flags. PostgreSQL checks are only read-only revision / current authoritative dynamic entry. No credentials captured.
- Prepare new frontend release and complete old+new hashed asset union, verify previous entries and new manifest hashes and free disk/memory. Old release remains intact. Fresh root-only **scoped** backup: original two drop-ins, old current symlink, Nginx/env digests. Nothing in DB or user media is touched; existing backup timer remains unchanged. This is intentionally not another full database/static backup or migration.
- Only stop/start the two Logos services for atomic current asset symlink and two unit drop-in switches: each changes exactly one `LOGOS_FRONTEND_DIST` token. Backend working directories remain L05. No Nginx rewrite/reload, no changes to other services. Runtime verifies both active environments, new and retained old public/editor asset SHA256 over actual local HTTPS, public homepage/catalog/sitemap/robots/API and anonymous editor 200/401/403/404. Dynamic route is obtained from the existing DB and kept root-private; no path reset, no auth login, no analytics request.
- On failure after switching, restore original two frontend drop-ins and old current symlink, restart only Logos, verify readiness; preserve private backup/logs/new staged files. If rollback cannot be proved, report recovery required. No DB downgrade/restore. Before switching, failure leaves original services untouched.

## Actual local preparation

Expected combined frontend tree `a10906ffca381e8a3e68032bbe28d7f901d3bd12` built both modes, 83/83 tests and lint/format. Actual same-origin HTTPS tests on production bytes (synthetic fixtures) gallery, compact, reader/TOC and quote across public/editor 320/390/1280 PASS. 55 exact output files in stage; all 136 old immutable L01–L05 assets retained, 143 union. Tampered chunk, previous entry mismatch, traversal, immutable collision and wrong unit flags/port rejected. One-token transform, no backend staging/no credential capture, disk guard and rollback function mocked local cases verified. No production service/DB was accessed.

Final approved frontend merged SHA: e07a576487c49ddfefaa9992cce7732d4aa4f417; exact final push CI: 53170783802 (hard success guard). Approved #38 HEAD d223bb3255cc5db1558b46f579f5decac6014655, exact CI 53170007528 SUCCESS. Operator executes only the pinned Git delivery command after control CI success.
