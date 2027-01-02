"""M13.6: synthetic native tabs metadata, explicit role map and actual M13.4 prepare."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json, os, stat, subprocess, sys
from tools.prepare_private_native_tabs import prepare_native, inventory, MAPPING
from tools.prepare_private_package import PackageDiagnostic, digest
from tools.test_prepare_private_package import zip_bytes, entry
from tools.test_prepare_private_docx import package


def write_json(path,value): raw=json.dumps(value,ensure_ascii=False,indent=2).encode();path.write_bytes(raw);return raw


def sample(work):
    meta={'documentId':'synthetic-doc_1','revisionId':'opaque-revision-7','title':'Fixture native document','tabs':[
        {'tabProperties':{'tabId':'t.parent','title':'Parent'},'childTabs':[
            {'tabProperties':{'tabId':'t.nested','title':'Nested observation','nestingLevel':1}},
            {'tabProperties':{'tabId':'t.skip','title':'Unexported','index':1,'nestingLevel':1}}]},
        {'tabProperties':{'tabId':'t.article','title':'Article','index':1}}]}
    files={'texts/first.txt':'Точный текст\r\nПеренос'.encode(),'texts/child.md':b'# Observation\n\nSource [^1].\n\n[^1]: [Link](https://example.test/one)\n','texts/article.docx':zip_bytes(package(True))}
    source=work/'exports';source.mkdir();(source/'texts').mkdir()
    for path,raw in files.items():(source/path).write_bytes(raw)
    metadata_path=work/'metadata.json';selection_path=work/'selection.json';metadata_raw=write_json(metadata_path,meta)
    items=[]
    for tab,key,role,target,fmt,path in [('t.parent','one','initial_intent','note','txt','texts/first.txt'),('t.nested','child','observation','note','markdown','texts/child.md'),('t.article','article','publication','publication-draft','docx','texts/article.docx')]:
        items.append({'tab_id':tab,'decision':'include','key':key,'logical_role':role,'target':target,'format':fmt,'title':'Explicit '+key,'source':entry(path,files[path]),'images':[],'source_assurance':'user_supplied_per_tab_export'})
    items.insert(1,{'tab_id':'t.skip','decision':'exclude','reason':'unsupported_layout'})
    selection={'format':MAPPING,'metadata_sha256':digest(metadata_raw),'document_id':meta['documentId'],'revision_id':meta['revisionId'],'tabs':items}
    write_json(selection_path,selection)
    return meta,selection,metadata_path,selection_path,source,files


class NativeTabPackage(TestCase):
    def test_exact_native_hierarchy_and_real_m13_4(self):
        with TemporaryDirectory() as temp:
            work=Path(temp);meta,selection,m,s,source,files=sample(work)
            before={p.relative_to(source):p.read_bytes() for p in source.rglob('*') if p.is_file()}
            one=prepare_native(m,s,source,work/'one');two=prepare_native(m,s,source,work/'two')
            self.assertEqual(one,two);self.assertEqual(one['tab_count'],4);self.assertEqual(one['included'],3);self.assertEqual(one['excluded'],1);self.assertEqual(one['native_content_equivalence'],'not_independently_verified')
            self.assertEqual([(t['tab_id'],t['parent_tab_id'],t['decision']) for t in one['tabs']],[('t.parent',None,'include'),('t.nested','t.parent','include'),('t.skip','t.parent','exclude'),('t.article',None,'include')])
            self.assertEqual((work/'one/metadata.original.json').read_bytes(),m.read_bytes());self.assertEqual((work/'one/selection.original.json').read_bytes(),s.read_bytes())
            self.assertEqual((work/'one/source.zip').read_bytes(),(work/'two/source.zip').read_bytes());self.assertEqual(digest((work/'one/source.zip').read_bytes()),one['source_archive_sha256'])
            kit=work/'one/kit';self.assertEqual((kit/'original.zip').read_bytes(),(work/'one/source.zip').read_bytes());manifest=json.loads((kit/'source-manifest.json').read_bytes());self.assertEqual([x['key'] for x in manifest['units']],['one','child','article'])
            for i,unit in enumerate(manifest['units']):
                ident=unit['identity'];self.assertEqual(ident['document_key'],meta['documentId']);self.assertEqual(ident['source_revision'],meta['revisionId']);self.assertEqual(ident['tab_key'],['t.parent','t.nested','t.article'][i]);self.assertEqual(ident['provider'],'google_docs_export')
                original=kit/'units'/unit['key']/('original.'+Path(unit['source']['path']).suffix[1:]);self.assertEqual(original.read_bytes(),files[unit['source']['path']])
            self.assertIn(b'href="#md-note-1"',(kit/'units/child/canonical.html').read_bytes());self.assertIn(b'<table data-logos-block="table">',(kit/'units/article/canonical.html').read_bytes());self.assertIn(b'/api/editor/import-media/i2',(kit/'units/article/canonical.html').read_bytes());self.assertIn(b'href="#docx-note-1"',(kit/'units/article/canonical.html').read_bytes())
            self.assertEqual(before,{p.relative_to(source):p.read_bytes() for p in source.rglob('*') if p.is_file()});self.assertEqual(stat.S_IMODE((work/'one').stat().st_mode),0o700)
            for item in (work/'one').rglob('*'):
                self.assertEqual(stat.S_IMODE(item.stat().st_mode),0o700 if item.is_dir() else 0o600)
            with self.assertRaises(PackageDiagnostic):prepare_native(m,s,source,work/'one')
            self.assertEqual((work/'one/source.zip').read_bytes(),(work/'two/source.zip').read_bytes())
            print('M13.6 deterministic real M13.4 package: exact native tree, explicit exclusion, original bytes, footnotes/table/images PASS')

    def test_identity_and_every_tab_decision_fail_closed(self):
        mutations=[
            ('metadata_body',lambda m,s:m['tabs'][0].update(documentTab={'body':{'content':[]}}),'unsupported_native_tab_metadata'),
            ('duplicate_id',lambda m,s:m['tabs'][1]['tabProperties'].update(tabId='t.parent'),'invalid_or_duplicate_native_tab'),
            ('nested_wrong_level',lambda m,s:m['tabs'][0]['childTabs'][0]['tabProperties'].update(nestingLevel=0),'invalid_native_tab_position'),
            ('index_gap',lambda m,s:m['tabs'][1]['tabProperties'].update(index=5),'invalid_native_tab_position'),
            ('missing_revision',lambda m,s:m.pop('revisionId'),'invalid_native_document_identity'),
            ('opaque_url',lambda m,s:m.update(documentId='https://private.example.test/doc'),'invalid_native_document_identity'),
            ('missing_mapping',lambda m,s:s['tabs'].pop(),'selection_identity_mismatch'),
            ('duplicate_mapping',lambda m,s:s['tabs'][-1].update(tab_id='t.parent'),'invalid_or_duplicate_tab_selection'),
            ('unknown_tab',lambda m,s:s['tabs'][0].update(tab_id='t.unknown'),'invalid_or_duplicate_tab_selection'),
            ('not_explicit',lambda m,s:s['tabs'][0].pop('source_assurance'),'explicit_tab_mapping_required'),
            ('bad_exclusion',lambda m,s:s['tabs'][1].update(reason=''),'explicit_exclusion_required'),
            ('duplicate_export',lambda m,s:s['tabs'][2].update(source=deepcopy(s['tabs'][0]['source']),format='txt'),'duplicate_tab_export'),
            ('empty_role',lambda m,s:s['tabs'][0].update(logical_role=''),'explicit_tab_mapping_required'),
            ('path_escape',lambda m,s:s['tabs'][0]['source'].update(path='../secret.txt'),'invalid_export_file_manifest'),
            ('remote_export',lambda m,s:s['tabs'][0]['source'].update(path='https://example.test/a.txt'),'invalid_export_file_manifest'),
            ('unsupported_target',lambda m,s:s['tabs'][0].update(target='research'),'explicit_tab_mapping_required'),
        ]
        for name,change,reason in mutations:
            with self.subTest(name=name), TemporaryDirectory() as temp:
                w=Path(temp);m,s,mp,sp,source,_=sample(w);change(m,s);raw=write_json(mp,m);s['metadata_sha256']=digest(raw);write_json(sp,s)
                with self.assertRaises(PackageDiagnostic) as ctx:prepare_native(mp,sp,source,w/'out')
                self.assertEqual(ctx.exception.reason,reason);self.assertFalse((w/'out').exists())
        with TemporaryDirectory() as temp:
            w=Path(temp);m,s,mp,sp,source,_=sample(w);s['metadata_sha256']='0'*64;write_json(sp,s)
            with self.assertRaisesRegex(PackageDiagnostic,'selection_identity_mismatch'):prepare_native(mp,sp,source,w/'out')
            self.assertFalse((w/'out').exists())
        print('M13.6 malformed metadata, tab hierarchy/identity, explicit role, unsupported target/remote path and exact mapping rejected PASS')

    def test_undeclared_symlink_and_corrupt_export_or_parser_failure_no_output(self):
        for case in ('extra','missing','symlink_file','symlink_dir','fifo','same_size','broken_docx','bad_note'):
            with self.subTest(case=case), TemporaryDirectory() as temp:
                w=Path(temp);m,s,mp,sp,source,files=sample(w);target=source/'texts/first.txt'
                if case=='extra':(source/'texts/extra.txt').write_bytes(b'extra')
                elif case=='missing':target.unlink()
                elif case=='symlink_file':target.unlink();(w/'outside').write_bytes(files['texts/first.txt']);target.symlink_to(w/'outside')
                elif case=='symlink_dir':(source/'texts').rename(w/'elsewhere');(source/'texts').symlink_to(w/'elsewhere',target_is_directory=True)
                elif case=='fifo':target.unlink();os.mkfifo(target)
                elif case=='same_size':target.write_bytes(b'x'*len(files['texts/first.txt']))
                elif case=='broken_docx':
                    raw=b'not an OOXML file';(source/'texts/article.docx').write_bytes(raw);s['tabs'][-1]['source']=entry('texts/article.docx',raw);write_json(sp,s)
                elif case=='bad_note':
                    raw=b'<script>alert(1)</script>';target.unlink();(source/'texts/first.html').write_bytes(raw);s['tabs'][0].update(format='html',source=entry('texts/first.html',raw));write_json(sp,s)
                with self.assertRaises(PackageDiagnostic):prepare_native(mp,sp,source,w/'out')
                self.assertFalse((w/'out').exists());self.assertFalse(list(w.glob('.native-tabs-*')))
        print('M13.6 undeclared/missing/corrupt/symlink/FIFO/unsupported canonical input atomic reject PASS')

    def test_private_inventory_template_never_selects_or_reads_exports(self):
        with TemporaryDirectory() as temp:
            w=Path(temp);m,s,mp,sp,source,_=sample(w)
            result=subprocess.run([sys.executable,'-m','tools.prepare_private_native_tabs','inventory',str(mp),str(w/'inventory')],capture_output=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stderr);self.assertEqual((w/'inventory/metadata.original.json').read_bytes(),mp.read_bytes());self.assertNotIn(b't.parent',result.stdout)
            template=json.loads((w/'inventory/selection.todo.json').read_bytes());self.assertEqual([x['decision'] for x in template['tabs']],['unassigned']*4);self.assertTrue(all(set(x)=={'tab_id','decision'} for x in template['tabs']))
            with self.assertRaises(PackageDiagnostic):prepare_native(mp,w/'inventory/selection.todo.json',source,w/'out')
            self.assertFalse((w/'out').exists());self.assertEqual(stat.S_IMODE((w/'inventory').stat().st_mode),0o700)
            with self.assertRaisesRegex(PackageDiagnostic,'output_inside_exports'):prepare_native(mp,sp,source,source/'out')
        print('M13.6 metadata-only private inventory and explicitly unassigned template PASS')

    def test_cli_no_native_text_or_ids_in_stdout_or_error(self):
        with TemporaryDirectory() as temp:
            w=Path(temp);m,s,mp,sp,source,_=sample(w)
            def run(out):return subprocess.run([sys.executable,'-m','tools.prepare_private_native_tabs','prepare',str(mp),str(sp),str(source),str(out)],capture_output=True,timeout=20)
            ok=run(w/'one');self.assertEqual(ok.returncode,0,ok.stderr);self.assertIn(b'included: 3',ok.stdout)
            (source/'texts/first.txt').write_bytes(b'changed');bad=run(w/'two');self.assertEqual(bad.returncode,2);self.assertFalse((w/'two').exists())
            for result in (ok,bad):
                combined=result.stdout+result.stderr
                for secret in (b'synthetic-doc_1',b'opaque-revision-7',b't.parent',b'Fixture native document',str(w).encode()):self.assertNotIn(secret,combined)
            print('M13.6 actual CLI, redacted success/error, no private paths/text/identity PASS')
