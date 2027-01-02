#!/usr/bin/env python3
"""M13.4: validate an explicitly indexed private research ZIP, offline only."""
import argparse
from hashlib import sha256
from html import escape
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import zipfile

from components.editorial_article_import import _ImportSource, _KEY, _MAX_IMAGES
from components.editorial_drafts import _draft_content, _draft_title
from components.editorial_markdown import convert_markdown, MarkdownDiagnostic
from components.editorial_notes import _check
from tools.private_typed_package import TYPED_TARGETS,validate_typed_text
from tools.prepare_private_docx import (
    Converter, DocxDiagnostic, KEY, MIMES, image_info, read_archive,
)

FORMAT = 'logos-research-package-v1'
POLICY = 'logos-offline-package/1'
FORMAT_V2 = 'logos-research-package-v2'
POLICY_V2 = 'logos-offline-package/2'
MAX_ARCHIVE = 24 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
MAX_NESTED = 32 * 1024 * 1024
MAX_OUTPUT = 64 * 1024 * 1024
MAX_FILES = 256
MAX_UNITS = 32
MAX_MANIFEST = 256 * 1024
MAX_MEDIA = 4 * 1024 * 1024
MAX_DOCX = 16 * 1024 * 1024
MAX_TEXT = 512 * 1024
PATH = re.compile(r'(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,79}/){1,4}[A-Za-z0-9][A-Za-z0-9_.-]{0,79}')
SHA = re.compile(r'[0-9a-f]{64}')
UNIT = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
IDENTITY = {'provider', 'document_key', 'tab_key', 'logical_role', 'source_revision'}
SOURCES = {'txt': {'.txt'}, 'html': {'.html'}, 'markdown': {'.md'}, 'docx': {'.docx'}}


class PackageDiagnostic(ValueError):
    def __init__(self, reason, unit=None):
        self.reason, self.unit = reason, unit
        super().__init__(reason)


def require(condition, reason):
    if not condition:
        raise PackageDiagnostic(reason)


def digest(raw):
    return sha256(raw).hexdigest()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode()


def unique_object(items):
    result = {}
    for key, value in items:
        require(key not in result, 'duplicate_manifest_key')
        result[key] = value
    return result


def zip_parts(raw):
    require(0 < len(raw) <= MAX_ARCHIVE, 'archive_size')
    require(raw.startswith(b'PK\x03\x04') and len(raw) >= 22
            and raw[-22:-18] == b'PK\x05\x06' and raw[-2:] == b'\x00\x00',
            'unsupported_zip_prefix_or_comment')
    try:
        archive = zipfile.ZipFile(BytesIO(raw))
    except zipfile.BadZipFile:
        raise PackageDiagnostic('invalid_zip') from None
    parts, seen, size = {}, set(), 0
    with archive:
        entries = archive.infolist()
        require(1 <= len(entries) <= MAX_FILES, 'entry_count')
        for entry in entries:
            name = entry.filename
            require(name == entry.orig_filename and len(name) <= 240
                    and (name == 'manifest.json' or PATH.fullmatch(name)),
                    'unsafe_entry_path')
            require(name.casefold() not in seen, 'duplicate_entry')
            seen.add(name.casefold())
            mode = stat.S_IFMT(entry.external_attr >> 16)
            require(not entry.is_dir() and mode in (0, stat.S_IFREG),
                    'non_file_entry')
            require(not entry.flag_bits & 1 and entry.compress_type in
                    (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                    'unsupported_zip_encoding')
            suffix = Path(name).suffix.lower()
            if name == 'manifest.json':
                limit = MAX_MANIFEST
            elif suffix == '.docx':
                limit = MAX_DOCX
            elif suffix[1:] in MIMES:
                limit = MAX_MEDIA
            elif suffix in {'.txt', '.html', '.md'}:
                limit = MAX_TEXT
            else:
                raise PackageDiagnostic('unsupported_entry_type')
            require(0 < entry.file_size <= limit and size + entry.file_size <= MAX_TOTAL
                    and entry.compress_size > 0
                    and entry.file_size <= max(128, entry.compress_size * 100),
                    'archive_expansion_limit')
            try:
                with archive.open(entry) as stream:
                    data = stream.read(limit + 1)
                    require(len(data) == entry.file_size and not stream.read(1),
                            'entry_size_mismatch')
            except (zipfile.BadZipFile, RuntimeError, EOFError, NotImplementedError):
                raise PackageDiagnostic('invalid_zip_entry') from None
            parts[name] = data
            size += len(data)
    require('manifest.json' in parts, 'missing_manifest')
    return parts


def manifest(parts):
    try:
        data = json.loads(parts['manifest.json'].decode('utf-8'), object_pairs_hook=unique_object,
                          parse_constant=lambda _: (_ for _ in ()).throw(PackageDiagnostic('invalid_manifest')))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise PackageDiagnostic('invalid_manifest') from None
    require(isinstance(data, dict) and set(data) == {'format', 'units'} and data['format'] in (FORMAT,FORMAT_V2),
            'invalid_manifest')
    require(isinstance(data['units'], list) and 1 <= len(data['units']) <= MAX_UNITS, 'unit_count')
    if data['format']==FORMAT_V2:
        require(any(isinstance(unit,dict) and unit.get('target') in TYPED_TARGETS for unit in data['units']), 'v2_typed_unit_required')
    return data['format'],data['units']


def source_file(spec, parts):
    require(isinstance(spec, dict) and set(spec) == {'path', 'size', 'sha256'}, 'invalid_file_manifest')
    path, size, hash_value = spec['path'], spec['size'], spec['sha256']
    require(isinstance(path, str) and PATH.fullmatch(path) and path in parts
            and type(size) is int and size == len(parts[path])
            and isinstance(hash_value, str) and SHA.fullmatch(hash_value)
            and digest(parts[path]) == hash_value, 'file_hash_or_size_mismatch')
    return path, parts[path]


def prepare_units(parts,format_version,declared_units):
    units, inputs, source_paths, ids, origins = [], {'manifest.json'}, set(), set(), set()
    nested_total = output_size = 0
    for unit in declared_units:
        uid = None
        try:
            typed=isinstance(unit,dict) and unit.get('target') in TYPED_TARGETS
            base_fields={'key','identity','target','title','format','source','images'}
            require(isinstance(unit,dict) and set(unit)==(base_fields|{'target_metadata'} if typed and format_version==FORMAT_V2 else base_fields), 'invalid_unit_manifest')
            require(not typed or format_version==FORMAT_V2,'v2_typed_unit_required')
            uid = unit['key']
            require(isinstance(uid, str) and UNIT.fullmatch(uid) and uid not in ids, 'duplicate_or_invalid_unit')
            ids.add(uid)
            ident = unit['identity']
            require(isinstance(ident, dict) and set(ident) == IDENTITY
                    and ident['provider'] in ('local', 'google_docs_export')
                    and all(isinstance(v, str) and KEY.fullmatch(v)
                            and (k != 'logical_role' or len(v) <= 80)
                            for k, v in ident.items() if k != 'provider'),
                    'invalid_identity')
            origin = tuple(ident[k] for k in sorted(IDENTITY - {'source_revision'}))
            require(origin not in origins, 'duplicate_origin')
            origins.add(origin)
            target, fmt, title = unit['target'], unit['format'], unit['title']
            require(target in ('note', 'publication-draft')+TYPED_TARGETS and isinstance(fmt, str) and fmt in SOURCES
                    and isinstance(title, str) and len(title) <= 255
                    and not any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in title),
                    'invalid_unit_target')
            path, raw = source_file(unit['source'], parts)
            require(path not in source_paths and Path(path).suffix.lower() in SOURCES[fmt], 'source_path_or_format')
            source_paths.add(path)
            inputs.add(path)
            require(isinstance(unit['images'], list) and len(unit['images']) <= _MAX_IMAGES,
                    'image_count')
            require(not unit['images'] or (target == 'publication-draft' and fmt == 'html'),
                    'images_require_html_article')
            require(not typed or (fmt=='txt' and not unit['images']),'typed_txt_required')
            media, refs, conversion, images = {}, [], None, []
            if fmt == 'docx':
                inner = read_archive(raw)
                nested_total += sum(len(x) for x in inner.values())
                require(nested_total <= MAX_NESTED, 'inner_expansion_limit')
                canonical, conversion = Converter(inner, target).convert()
                # Exact one declared OOXML layer only; original bytes stay intact.
                for item in conversion['media']:
                    media[item['file']] = inner[item['path']]
                refs = conversion['image_refs']
                images = conversion['media']
                canonical_format = 'html'
            else:
                text = raw.decode('utf-8')
                require(text.strip() and '\0' not in text, 'empty_or_invalid_text')
                if typed:
                    try:canonical=validate_typed_text(target,title,text,unit['target_metadata'])
                    except (ValueError,TypeError,UnicodeError,RecursionError):raise PackageDiagnostic('invalid_typed_metadata') from None
                    canonical_format='text'
                elif fmt == 'markdown':
                    canonical, conversion = convert_markdown(text)
                    canonical_format = 'html'
                elif fmt == 'html':
                    canonical, canonical_format = text, 'html'
                elif target == 'note':
                    canonical, canonical_format = text, 'text'
                else:
                    canonical, canonical_format = '<p>' + escape(text.replace('\r\n', '\n').replace('\r', '\n')).replace('\n', '<br>') + '</p>', 'html'
                for img in unit['images']:
                    require(isinstance(img, dict) and set(img) == {'key', 'file'}, 'invalid_image_manifest')
                    key = img['key']
                    require(isinstance(key, str) and _KEY.fullmatch(key) and key not in [r['key'] for r in refs],
                            'duplicate_or_invalid_image_key')
                    image_path, image_raw = source_file(img['file'], parts)
                    require(Path(image_path).suffix[1:].lower() in MIMES, 'invalid_image_extension')
                    info = image_info(image_path, image_raw)
                    info['file'] = 'media/' + info['sha256'] + '.' + info['extension']
                    info['referenced'] = True
                    media[info['file']] = image_raw
                    inputs.add(image_path)
                    refs.append({'key': key, 'sha256': info['sha256'], 'file': info['file']})
                    if not any(x['path'] == image_path for x in images):
                        images.append(info)
            if typed:
                require(not refs and not media and canonical_format=='text' and canonical.encode('utf-8')==raw,'typed_original_mismatch')
            elif target == 'note':
                require(not refs and not media, 'note_images_unsupported')
                _check({'title': title, 'content': canonical, 'content_format': canonical_format,
                        'provenance_kind': 'unknown', 'provenance_detail': '', 'observed_at': None})
            else:
                _draft_title(title)
                _draft_content(canonical)
                parser = _ImportSource(canonical)
                require(set(parser.images) == {x['key'] for x in refs}, 'image_mapping_mismatch')
                # L07 UUID insertion must also satisfy the existing content limit.
                parser.mapped({k: '00000000-0000-0000-0000-000000000000' for k in parser.images})
                for ref in refs:
                    require(ref['file'] in media and digest(media[ref['file']]) == ref['sha256'],
                            'image_mapping_mismatch')
                    ref['alt'] = parser.images[ref['key']][2]
            canonical_raw = canonical.encode('utf-8')
            conversion_manifest = {'key': uid, 'identity': ident, 'target': target, 'title': title,
                'source_format': fmt, 'original_file': 'original.' + Path(path).suffix[1:],
                'original_path': path, 'original_sha256': digest(raw), 'original_size': len(raw),
                'canonical_format': canonical_format, 'canonical_file': 'canonical.html' if canonical_format == 'html' else 'canonical.txt',
                'canonical_sha256': digest(canonical_raw), 'canonical_size': len(canonical_raw),
                'conversion': conversion, 'media': images, 'image_refs': refs, 'not_uploaded': True,
                **({'target_metadata':unit['target_metadata']} if typed else {})}
            metadata = json_bytes(conversion_manifest)
            output_size += len(raw) + len(canonical_raw) + len(metadata) + sum(map(len, media.values()))
            require(output_size <= MAX_OUTPUT, 'output_size')
            units.append((conversion_manifest, metadata, raw, canonical_raw, media))
        except PackageDiagnostic as exc:
            # Never include an unvalidated caller-supplied key or raw input in diagnostics.
            raise PackageDiagnostic(exc.reason, uid if isinstance(uid, str) and UNIT.fullmatch(uid) else None) from None
        except DocxDiagnostic as exc:
            raise PackageDiagnostic('docx_' + exc.reason, uid) from None
        except MarkdownDiagnostic as exc:
            raise PackageDiagnostic('markdown_' + exc.reason, uid) from None
        except (ValueError, UnicodeError, RecursionError):
            raise PackageDiagnostic('invalid_canonical_content', uid) from None
    require(set(parts) == inputs, 'undeclared_entry')
    return units


def prepare(source, output):
    source, output = Path(source), Path(output)
    require(not source.is_symlink() and source.is_file() and source.suffix.lower() == '.zip', 'input_not_zip')
    require(not output.exists() and not output.is_symlink() and output.parent.is_dir(), 'output_must_be_new_directory')
    with os.fdopen(os.open(source, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)), 'rb') as f:
        require(stat.S_ISREG(os.fstat(f.fileno()).st_mode), 'input_not_zip')
        raw = f.read(MAX_ARCHIVE + 1)
    parts = zip_parts(raw)
    version,declared=manifest(parts);units=prepare_units(parts,version,declared)
    index = {'parser': POLICY if version==FORMAT else POLICY_V2, 'archive_size': len(raw), 'archive_sha256': digest(raw),
             'archive_file': 'original.zip', 'source_manifest_sha256': digest(parts['manifest.json']),
             'units': [{'key': m['key'], 'manifest_file': 'units/' + m['key'] + '/manifest.json',
                        'manifest_sha256': digest(meta), 'original_sha256': m['original_sha256'],
                        'canonical_sha256': m['canonical_sha256']} for m, meta, _, _, _ in units],
             'not_uploaded': True}
    temp = Path(tempfile.mkdtemp(prefix='.package-prepare-', dir=output.parent))
    try:
        def write(path, data):
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
                f.write(data)
        write(temp / 'original.zip', raw)
        write(temp / 'source-manifest.json', parts['manifest.json'])
        write(temp / 'manifest.json', json_bytes(index))
        (temp / 'units').mkdir(mode=0o700)
        for data, meta, original, canonical, media in units:
            unit = temp / 'units' / data['key']
            unit.mkdir(mode=0o700)
            write(unit / data['original_file'], original)
            write(unit / data['canonical_file'], canonical)
            write(unit / 'manifest.json', meta)
            if media:
                (unit / 'media').mkdir(mode=0o700)
                for name, image in media.items():
                    write(unit / name, image)
        try:
            output.mkdir(mode=0o700)
        except FileExistsError:
            raise PackageDiagnostic('output_must_be_new_directory') from None
        reserved = output.stat().st_ino
        try:
            os.rename(temp, output)
        except BaseException:
            try:
                if output.stat().st_ino == reserved:
                    output.rmdir()
            except OSError:
                pass
            raise
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    try:
        report = prepare(args.source, args.output)
    except PackageDiagnostic as exc:
        # CLI deliberately does not log titles, contents, URLs or origins.
        parser.exit(2, 'Package rejected: ' + exc.reason + '; no output written.\n')
    print('Package prepared offline; units:', len(report['units']), 'sha256:', report['archive_sha256'])


if __name__ == '__main__':
    main()
