#!/usr/bin/env python3
"""M13.6: map a private native Docs metadata projection to explicit per-tab exports, locally only."""
import argparse
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import zipfile

from tools.prepare_private_package import (
    FORMAT, FORMAT_V2, MAX_ARCHIVE, MAX_FILES, MAX_MANIFEST, MAX_MEDIA, MAX_TEXT, MAX_UNITS,
    PATH, SHA, UNIT, SOURCES, PackageDiagnostic, digest, json_bytes, prepare, require, unique_object,
)
from tools.prepare_private_docx import KEY, MIMES
from tools.private_typed_package import TYPED_TARGETS

POLICY = 'logos-offline-native-tabs/1'
MAPPING = 'logos-native-docs-tab-selection-v1'
MAX_DEPTH = 8
MAX_DOCX = 8 * 1024 * 1024
NOTE_LIMIT = 128 * 1024
EXCLUSIONS = {'not_needed', 'already_imported', 'no_separate_export', 'unsupported_layout', 'pending_author_review'}
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}')


def keys(value, required, optional=()):
    return isinstance(value, dict) and set(required) <= set(value) <= set(required) | set(optional)


def native_id(value, size=160):
    return isinstance(value, str) and len(value) <= size and KEY.fullmatch(value)


def label(value):
    return isinstance(value, str) and len(value) <= 255 and not any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in value)


def read_json(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
            require(stat.S_ISREG(os.fstat(f.fileno()).st_mode), 'input_not_regular_file')
            raw = f.read(MAX_MANIFEST + 1)
        require(0 < len(raw) <= MAX_MANIFEST, 'metadata_size')
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object,
                           parse_constant=lambda _: (_ for _ in ()).throw(PackageDiagnostic('invalid_metadata')))
        return raw, value
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise PackageDiagnostic('invalid_metadata_file') from None


def inventory(metadata):
    # Deliberately only a metadata field projection: never accept a complete
    # Google Docs body, permissions or unrelated metadata by accident.
    require(keys(metadata, ('documentId', 'revisionId', 'title', 'tabs')) and
            native_id(metadata['documentId']) and native_id(metadata['revisionId']) and
            label(metadata['title']), 'invalid_native_document_identity')
    rows = []; seen = set()

    def walk(tabs, parent, depth):
        require(isinstance(tabs, list) and depth <= MAX_DEPTH and len(tabs) <= MAX_UNITS,
                'unsupported_native_tab_tree')
        siblings = []
        for tab in tabs:
            require(keys(tab, ('tabProperties',), ('childTabs',)), 'unsupported_native_tab_metadata')
            p = tab['tabProperties']
            require(keys(p, ('tabId', 'title'), ('index', 'nestingLevel')) and
                    native_id(p['tabId']) and label(p['title']) and p['tabId'] not in seen,
                    'invalid_or_duplicate_native_tab')
            # Native JSON may omit zero-valued fields. No inference of IDs,
            # export roles or content. Ordered sibling array must agree.
            idx, level = p.get('index', 0), p.get('nestingLevel', 0)
            require(type(idx) is int and idx >= 0 and type(level) is int and level == depth,
                    'invalid_native_tab_position')
            children = tab.get('childTabs', [])
            require(isinstance(children, list), 'unsupported_native_tab_tree')
            seen.add(p['tabId']); siblings.append((idx, p, children))
            require(len(seen) <= MAX_UNITS, 'native_tab_count')
        require([i for i, _, _ in siblings] == list(range(len(siblings))), 'invalid_native_tab_position')
        for idx, p, children in siblings:
            rows.append({'tab_id': p['tabId'], 'parent_tab_id': parent, 'index': idx,
                         'nesting_level': depth, 'title': p['title']})
            if children:
                walk(children, p['tabId'], depth + 1)

    walk(metadata['tabs'], None, 0)
    require(rows, 'native_tabs_required')
    return rows


def spec(value, limit, suffixes):
    require(keys(value, ('path','size','sha256')) and isinstance(value['path'], str) and
            PATH.fullmatch(value['path']) and len(value['path']) <= 240 and
            Path(value['path']).suffix.lower() in suffixes and type(value['size']) is int and
            0 < value['size'] <= limit and isinstance(value['sha256'], str) and SHA.fullmatch(value['sha256']),
            'invalid_export_file_manifest')
    return value['path']


def selections(metadata, metadata_sha, selection, rows):
    require(keys(selection, ('format','metadata_sha256','document_id','revision_id','tabs')) and
            selection['format'] == MAPPING and selection['metadata_sha256'] == metadata_sha and
            selection['document_id'] == metadata['documentId'] and selection['revision_id'] == metadata['revisionId'] and
            isinstance(selection['tabs'], list) and len(selection['tabs']) == len(rows), 'selection_identity_mismatch')
    by_id = {}; files = {}; used_sources = set(); unit_keys = set()
    known = {row['tab_id'] for row in rows}

    def declare(value, limit, suffixes):
        path = spec(value, limit, suffixes)
        prior = files.get(path)
        require(prior is None or prior == value, 'inconsistent_export_file_manifest')
        files[path] = value
        require(len(files) < MAX_FILES and sum(x['size'] for x in files.values()) + MAX_MANIFEST <= MAX_ARCHIVE,
                'export_bundle_size')
        return path

    for item in selection['tabs']:
        require(isinstance(item, dict) and isinstance(item.get('tab_id'), str) and
                item['tab_id'] in known and item['tab_id'] not in by_id, 'invalid_or_duplicate_tab_selection')
        tab_id = item['tab_id']; decision = item.get('decision')
        if decision == 'exclude':
            require(keys(item, ('tab_id','decision','reason')) and
                    isinstance(item['reason'], str) and item['reason'] in EXCLUSIONS,
                    'explicit_exclusion_required')
        else:
            typed=item.get('target') in TYPED_TARGETS
            required=('tab_id','decision','key','logical_role','target','format','title','source','images','source_assurance')
            require(decision == 'include' and keys(item, required+('target_metadata',) if typed else required) and
                    item['source_assurance'] == 'user_supplied_per_tab_export' and
                    isinstance(item['key'], str) and UNIT.fullmatch(item['key']) and item['key'] not in unit_keys and
                    native_id(item['logical_role'], 80) and item['target'] in ('note','publication-draft')+TYPED_TARGETS and
                    isinstance(item['format'], str) and item['format'] in SOURCES and label(item['title']) and
                    isinstance(item['images'], list) and len(item['images']) <= 48, 'explicit_tab_mapping_required')
            unit_keys.add(item['key']); fmt = item['format']; target = item['target']
            require(not typed or (fmt=='txt' and not item['images'] and isinstance(item['target_metadata'],dict)),'typed_txt_required')
            limit = 32768 if typed else MAX_DOCX if fmt == 'docx' else NOTE_LIMIT if target == 'note' else MAX_TEXT
            path = declare(item['source'], limit, SOURCES[fmt]); require(path not in used_sources, 'duplicate_tab_export')
            used_sources.add(path)
            require(not item['images'] or (target == 'publication-draft' and fmt == 'html'), 'images_require_html_article')
            image_keys = set()
            for image in item['images']:
                require(keys(image, ('key','file')) and isinstance(image['key'], str) and
                        re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,31}', image['key']) and image['key'] not in image_keys,
                        'invalid_tab_image_mapping')
                image_keys.add(image['key']); declare(image['file'], MAX_MEDIA, {'.'+suffix for suffix in MIMES})
        by_id[tab_id] = item
    require(set(by_id) == known, 'all_tabs_require_explicit_decision')
    require(unit_keys, 'no_selected_tabs')
    require(len({path.casefold() for path in files}) == len(files), 'duplicate_export_path')
    units = []
    for row in rows:
        item = by_id[row['tab_id']]
        if item['decision'] != 'include': continue
        units.append({'key':item['key'], 'identity':{'provider':'google_docs_export',
                      'document_key':metadata['documentId'], 'tab_key':row['tab_id'],
                      'logical_role':item['logical_role'], 'source_revision':metadata['revisionId']},
                      'target':item['target'], 'title':item['title'], 'format':item['format'],
                      'source':item['source'], 'images':item['images'],
                      **({'target_metadata':item['target_metadata']} if item['target'] in TYPED_TARGETS else {})})
    return units, files, by_id


def read_exports(folder, declared):
    # Descriptor-relative no-follow on every untrusted path component.
    # Never open a file not explicitly selected and hash-bound in the mapping.
    files = {}; seen_dirs = set(); expected_dirs = {str(parent) for path in declared for parent in Path(path).parents if str(parent) != '.'}
    def walk(fd, prefix, depth):
        require(depth <= 4, 'export_directory_depth')
        names = []
        with os.scandir(fd) as entries:
            for entry in entries:
                require(len(names)<MAX_FILES,'export_entry_count');names.append(entry.name)
        for name in sorted(names):
            require(NAME.fullmatch(name), 'unsafe_export_entry')
            path = prefix + name
            entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(entry.st_mode):
                require(path in expected_dirs and path not in seen_dirs, 'undeclared_export_directory')
                seen_dirs.add(path)
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try: walk(child, path + '/', depth + 1)
                finally: os.close(child)
            else:
                require(stat.S_ISREG(entry.st_mode) and path in declared and path not in files,
                        'undeclared_or_nonregular_export')
                expected = declared[path]
                require(entry.st_size == expected['size'], 'export_size_mismatch')
                with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as f:
                    require(stat.S_ISREG(os.fstat(f.fileno()).st_mode), 'nonregular_export')
                    value = f.read(expected['size'] + 1)
                require(len(value)==expected['size'] and digest(value)==expected['sha256'], 'export_hash_mismatch')
                files[path] = value
    try:
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try: walk(fd, '', 0)
        finally: os.close(fd)
    except OSError:
        raise PackageDiagnostic('invalid_export_directory') from None
    require(set(files) == set(declared) and seen_dirs == expected_dirs, 'missing_export_file')
    return files


def output_file(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
        f.write(data)


def install_directory(temp, output):
    try: output.mkdir(mode=0o700)
    except FileExistsError: raise PackageDiagnostic('output_must_be_new_directory') from None
    reserved=output.stat().st_ino
    try: os.rename(temp,output)
    except BaseException:
        try:
            if output.stat().st_ino==reserved: output.rmdir()
        except OSError: pass
        raise


def write_inventory(metadata_path, output):
    """Private template only: every tab intentionally unassigned until author choice."""
    output=Path(output)
    require(not output.exists() and not output.is_symlink() and output.parent.is_dir(), 'output_must_be_new_directory')
    raw,metadata=read_json(metadata_path);rows=inventory(metadata);metadata_sha=digest(raw)
    selection={'format':MAPPING,'metadata_sha256':metadata_sha,'document_id':metadata['documentId'],
               'revision_id':metadata['revisionId'],'tabs':[{'tab_id':row['tab_id'],'decision':'unassigned'} for row in rows]}
    report={'parser':POLICY,'metadata_sha256':metadata_sha,'tab_count':len(rows),'tabs':rows,'not_uploaded':True,
            'native_content_equivalence':'not_independently_verified'}
    temp=Path(tempfile.mkdtemp(prefix='.native-tabs-',dir=output.parent))
    try:
        output_file(temp/'metadata.original.json',raw);output_file(temp/'inventory.json',json_bytes(report))
        output_file(temp/'selection.todo.json',json_bytes(selection));install_directory(temp,output)
    except BaseException:
        shutil.rmtree(temp,ignore_errors=True);raise
    return report


def prepare_native(metadata_path, selection_path, source_folder, output):
    output = Path(output)
    try: nested=output.resolve().is_relative_to(Path(source_folder).resolve())
    except (OSError,RuntimeError): raise PackageDiagnostic('invalid_export_directory') from None
    require(not nested,'output_inside_exports')
    require(not output.exists() and not output.is_symlink() and output.parent.is_dir(), 'output_must_be_new_directory')
    metadata_raw, metadata = read_json(metadata_path); metadata_sha = digest(metadata_raw)
    selection_raw, selection = read_json(selection_path); rows = inventory(metadata)
    units, declared, by_id = selections(metadata, metadata_sha, selection, rows)
    files = read_exports(source_folder, declared)
    manifest = json_bytes({'format':FORMAT_V2 if any(unit['target'] in TYPED_TARGETS for unit in units) else FORMAT, 'units':units}); require(len(manifest)<=MAX_MANIFEST, 'export_manifest_size')
    # Fixed ZIP metadata, stored bytes only; same input yields identical package.
    stream = BytesIO()
    with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_STORED) as archive:
        for name, value in sorted({**files,'manifest.json':manifest}.items()):
            entry = zipfile.ZipInfo(name, date_time=(1980,1,1,0,0,0)); entry.external_attr = (stat.S_IFREG|0o600)<<16
            archive.writestr(entry, value)
    raw = stream.getvalue(); require(len(raw)<=MAX_ARCHIVE, 'export_bundle_size')
    report = {'parser':POLICY,'metadata_sha256':metadata_sha,'selection_sha256':digest(selection_raw),
              'source_archive_sha256':digest(raw),'source_manifest_sha256':digest(manifest),
              'tab_count':len(rows),'included':len(units),'excluded':len(rows)-len(units),'not_uploaded':True,
              'native_content_equivalence':'not_independently_verified',
              'tabs':[{**row,'decision':by_id[row['tab_id']]['decision'],
                       **({'key':by_id[row['tab_id']]['key'],'target':by_id[row['tab_id']]['target'],
                           'logical_role':by_id[row['tab_id']]['logical_role']} if by_id[row['tab_id']]['decision']=='include'
                          else {'reason':by_id[row['tab_id']]['reason']})} for row in rows]}
    temp = Path(tempfile.mkdtemp(prefix='.native-tabs-',dir=output.parent))
    try:
        output_file(temp/'metadata.original.json',metadata_raw);output_file(temp/'selection.original.json',selection_raw)
        output_file(temp/'source.zip',raw)
        # Do not duplicate validation logic for actual source representation.
        # Existing M13.4 strict native DOCX/HTML/Markdown/package parser must accept all units.
        prepared = prepare(temp/'source.zip',temp/'kit')
        require(prepared['archive_sha256']==report['source_archive_sha256'] and prepared['source_manifest_sha256']==report['source_manifest_sha256'], 'prepared_hash_mismatch')
        output_file(temp/'report.json',json_bytes(report))
        install_directory(temp,output)
    except BaseException:
        shutil.rmtree(temp,ignore_errors=True);raise
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__);commands=parser.add_subparsers(dest='command',required=True)
    inspect=commands.add_parser('inventory',help='write private metadata-only inventory and unassigned template')
    inspect.add_argument('metadata',type=Path);inspect.add_argument('output',type=Path)
    build=commands.add_parser('prepare',help='verify explicit mapping and prepare M13.4 package locally')
    build.add_argument('metadata',type=Path);build.add_argument('selection',type=Path);build.add_argument('exports',type=Path);build.add_argument('output',type=Path)
    args=parser.parse_args()
    try:
        if args.command=='inventory':
            value=write_inventory(args.metadata,args.output)
            print('Native tabs inventoried offline; tabs:',value['tab_count'],'metadata sha256:',value['metadata_sha256'])
            return
        result=prepare_native(args.metadata,args.selection,args.exports,args.output)
    except (PackageDiagnostic,OSError) as exc:
        # No private titles, ids, paths, XML, URLs, source content or error details.
        parser.exit(2,'Native tab preparation rejected: '+(exc.reason if isinstance(exc,PackageDiagnostic) else 'filesystem_error')+'; no output written.\n')
    print('Native tabs prepared offline; tabs:',result['tab_count'],'included:',result['included'],'excluded:',result['excluded'],'archive sha256:',result['source_archive_sha256'])


if __name__=='__main__': main()
