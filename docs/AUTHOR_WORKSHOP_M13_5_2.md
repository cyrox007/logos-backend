# M13.5.2 — долговременная идентичность источника первого частного черновика

Backend companion L07/M13.4 (stack #63, head migration0033). Additive migration `logos_0034_article_import_origin`: одна immutable owner-scoped receipt на источник/роль первой статьи, FK к точной статье и сохранённой revision 1. Existing ordinary L07 and draft API untouched in semantics. No second CMS, no body source in public retrieval, no automatic publication/update, no data change in existing rows.

## API

Existing admin-only L07 route `/api/editor/article-imports`: exact initiating actor header `X-Logos-Import-Actor`, normal cookie and same-origin/permissions check, preflight before body, existing rate/body/media/initial-save limits, normal current/discard/cancel/retry. Optional extension only if explicitly accompanied with both fields `origin` and `origin_preview_token`. Legacy clients continue exactly unchanged.

`POST /api/editor/article-imports/origin-preview`: read-only, normal L07 payload `uid,slug,title,category_id,content,images` plus `origin`:

```json
{
  "provider": "local",
  "document_key": "synthetic-document",
  "tab_key": "article",
  "logical_role": "publication",
  "source_revision": "r1",
  "format": "html",
  "original": "<p>Example</p>",
  "source_sha256": "<exact UTF-8 SHA-256>",
  "canonical_sha256": "<exact canonical SHA-256>"
}
```

Provider local/google_docs_export is a caller-declared source label, no live fetch or claimed remote authenticity. Text original exact UTF-8; HTML is canonical L07 source with explicit placeholders, TXT deterministic escaped paragraph and line breaks, Markdown strict existing parser (128KiB) from M13.2. Server independently converts/validates exact SHA, canonical content and media mapping before preview/begin/complete. No binary DOCX yet. For HTML images the existing L07 explicit keys/name/MIME/raw size/hash; no remotely fetched images. Record raw declared image hashes plus corresponding normalized SHA/bytes/asset IDs after actual upload; original images stay in the local offline kit, not falsely claimed stored byte-for-byte in the media library.

Preview returns `state: new|already_imported|origin_conflict`, reason null/different_revision_or_payload/current_owner_changed, exact source/canonical SHA, format/revision/bytes/policy, `request_fingerprint` (SHA-256 sorted UTF-8 JSON of packet without uid and origin_preview_token), bound `preview_token`. For an owned prior receipt includes article UID, historical target_version=1, current_version/state_version/published_version/archive separately. No historical text in preview or automatic overwrite. If current ownership was transferred, no publication UID or state disclosed; previous and new owner both cannot retrieve the old private origin bytes.

Only after explicit confirmation `POST /article-imports` same exact packet plus origin_preview_token. Existing stage transport and stable UUID unchanged. Origin preview token is a state/digest binding, not authorization. Exact repeat of pending/complete same UID uses existing idempotency; new UID with same origin+revision and identical packet resolves **already_imported** via preview even after staged receipt TTL; no second draft. Different source revision, slug/title/category/media manifest or source bytes at same origin -> conflict, do not overwrite existing article. Explicit manual M10 proposal/review is separate; no implicit new version.

`GET /api/editor/article-imports/origins/{publication_id}/original`: same authenticated owner and current article owner, exact UTF-8 original, source/canonical SHA, revision/format/size, historical target_version and request_fingerprint. No public route, no other user's source or private media names. Current publication owner verified under shared row lock, so role/ownership changes cannot bypass read ACL. API no-store.

## Atomicity and capacity

Existing L07 media-reference lock covers origin reservation and source quota. Source text ≤512KiB, per-owner≤8MiB and 32 receipts+pending sources, global≤32MiB and 128, pending reservations included, existing L07 one pending/editor and TTL24h, existing request size and normalized media quotas unchanged. Reserved source bytes move into durable immutable receipt on completion inside the SAME transaction as initial private revision and media assets; any validation/collision rolls back assets, v1, receipt. Cancel/expiry frees pending original bytes, completed receipt unaffected; no silent truncation/eviction. Distinct error `import_origin_quota` for source capacity. Combined with prior M13 note-source budget bounded independent storage, no large parser/inference/service running on 2GB VPS. Query only aggregates private origins/pending JSON, no public joins.

Migration downgrade refuses while any completed origin or active origin-bearing stage exists (no lost provenance). Clean downgrade/re-upgrade retains earlier Alembic chain, one head. Actual synthetic DB migration and previous L07 regression; actual two concurrent new/pending and completed calls, raw byte & canonical hash, pending/no image partial failure and slug collision rollback with staged assets still present, loss-of-ACK/24h expiry same-origin resolution, manual edit/published/archive historical v1 unaffected, source read ACL current ownership and frozen actor, no private provenance in public read, owner/global count and logical byte quotas plus pending reservation/release; exact PostgreSQL backup/restore test in CI.

## Scope remainder

Frontend prepared article selection and uploads are the next small slice M13.5.3, using this contract and existing ArticleImportDialog; no feature yet claimed usable from browser through that UI. M13.5.4 binary DOCX original preservation, native tabs and other typed target mappings follow per M01. No M14 actual user archive or production writes. 
