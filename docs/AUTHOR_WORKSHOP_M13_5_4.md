# M13.5.4 — закрытый оригинал DOCX статьи в неизменном L07

Backend stage после M13.5.2/#65 и M13.5.3/#64 UI, single Alembic `logos_0035_article_docx_origin` parent0034. Предыдущие TXT/HTML/Markdown данные, source quota и ordinary L07 unchanged; новый format docx policy3. Не generic ZIP upload, не второй importer, не publish, не работа с реальным архивом.

## Передача и проверка

Строгий M13.3 OOXML Converter повторно используется без ослабления. `defusedxml==0.7.1` — небольшой pinned runtime parser dependency, та же версия offline; никаких удалённых загрузок/моделей. Абсолютный raw DOCX≤8MiB (даже при том что локальная офлайн подготовка допускает16MiB); one declared native OOXML layer, strict existing 32MiB expanded/XML/depth/entry/ratio/media limits, no symlinks/traversal/macros/DTD/entities/external images, explicit unsupported diagnostic. Канонический HTML≤512KiB, conversion manifest≤2MiB.

Все новые routes только в existing authenticated admin-only L07, same-origin and frozen `X-Logos-Import-Actor`, проверка права до body. `POST /api/editor/article-imports/docx-preview` body raw bytes, exact MIME application/vnd.openxmlformats-officedocument.wordprocessingml.document. Auth, Content-Length/stream cap, 30s bounded body, one process-local slot for body/parse/download, per actor6 / total12 raw parser attempts/min process-local with Retry-After; separate download allowance. Ранний rate/slot, before parser; additionally real transaction-scoped PostgreSQL try-advisory-lock (one parser across workers sharing DB), no waiting/widening. Temporary memory bounded, no external requests. Result canonical_html, source_sha256, original_size, canonical_sha256, conversion_sha256 (sorted JSON manifest digest), manifest exact native conversion. Dry read-only, no cleanup/mutation. Parser errors return safe code `import_docx_unsupported` and only the fixed parser diagnostic token (no raw XML/path leakage in HTTP).

Existing origin-preview receives normal L07 JSON plus docx metadata instead of original text:

```json
{
  "provider": "google_docs_export",
  "document_key": "synthetic-document",
  "tab_key": "chapter",
  "logical_role": "publication",
  "source_revision": "r1",
  "format": "docx",
  "original_size": 1234,
  "source_sha256": "<64 lowercase hex>",
  "canonical_sha256": "<64 lowercase hex>",
  "conversion_sha256": "<64 lowercase hex>"
}
```

Source metadata, canonical and manifest digest frozen in existing request/preview fingerprint. The raw dry preview is the separate preflight; skipping it cannot create an article, because actual stage upload independently recomputes canonical/manifest and media mapping before accepting bytes. On explicit confirmation only, existing begin same UID reserves expected exact original_size inside same global/owner quota (8MiB per-owner, 32MiB global, 32/128 receipt+pending counts unchanged). Pending reservations count binary declared size, not small JSON metadata. Legacy initial draft and L07 JSON/body/image limit not enlarged.

`PUT /api/editor/article-imports/{uid}/docx-original` same MIME raw bytes after begin. Owner/stage/expiry/hash/size verified before parser; then exact native canonical, manifest digest, and all referenced media keys/raw SHA/size/MIME/native basename verified against frozen L07 payload; final actor/owner/stage check and existing L07 media-reference lock before save. Idempotent exact raw repeat; no new UID or unbounded duplicate storage. One FK-cascade resource table keyed to existing stage avoids reading up to8MiB on ordinary image/status queries. State returns docx_ready bool, docx_sha256 only on this source type. If binary not ready, complete rejected; no partial media/public draft.

Existing L07 image transport unchanged, explicit original key→normalized asset mapping. Original DOCX contains all original embedded media including unused native parts; only referenced images become editor assets, originals exact retained in the source receipt. On complete recheck exact staged original bytes/size/hash and preserved verified conversion manifest digest without expensive reparsing under media lock; original+manifest move to one durable receipt in same transaction as media and private revision1, raw stage row removed. Cancel/TTL cascade discards only pending stage, previous completed origin unaffected. Mismatch/lost ACK/concurrent parser separate, no auto publication or overwrite.

Owner/current article ownership gated metadata through existing `GET .../origins/{uid}/original` returns source metadata, conversion digest and original=null for binary (not raw JSON). `GET .../origins/{uid}/docx-original` exact bytes, verified SHA and length, DOCX MIME, no-store, Content-Disposition generic generated file name, SHA header. One raw slot/rate cap, frozen actor preflight, read ACL and current owner lock. Durable same-origin repeat by metadata after 24h pending receipt TTL still resolves correct historic v1, current state separately. Context actor switch cannot access other owner's source. No every-status bulk byte fetch; raw only on explicit download and atomic completion.

Migration protected downgrade refuses any durable DOCX receipt, staged binary or pending DOCX metadata; earlier text receipts survive clean downgrade/re-upgrade. Actual PG16/HTTPS test native OOXML source and repeated media, exact original byte recovery, unsafe ZIP diagnosis, withheld body actor/oversize refusal, before-write dry preview, incomplete/forged canonical rejected, source quota and binary pending reservation release, parser lock and per-actor rate cap, cancel and expiry, historical origin idempotency, exact backup/restore. Previous M13.5.2 and L07 actual suites and offline regression retained.

Frontend binary selection, explicit raw dry preview & upload/retry/download using existing ArticleImportDialog are next M13.5.5, note DOCX stays independently deferred. Native Docs tabs and other typed target mappings follow; M13 not closed, M14 not started. Production deployment not performed: exact HTTPS proxy route needs a separate approved preflight for 8MiB only on these authenticated DOCX upload paths, no broad client_max_body_size increase; production actual Nginx current cap not verified.
