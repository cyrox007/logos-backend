"""M13.4: synthetic mixed private packages, deterministic and fail-closed."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json
import stat
import subprocess
import sys
import zipfile

from tools.prepare_private_package import prepare, PackageDiagnostic, digest, FORMAT
from tools.test_prepare_private_docx import package, png_bytes
from components.editorial_article_import import _ImportSource


def zip_bytes(parts):
    out = BytesIO()
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        for name, raw in parts.items():
            z.writestr(name, raw)
    return out.getvalue()


def entry(path, raw):
    return {'path': path, 'size': len(raw), 'sha256': digest(raw)}


def sample():
    parts = {
        'texts/note.txt': 'Наблюдение\r\nРаздельный текст'.encode(),
        'texts/analysis.md': '# Раздел\n\nТезис [^one].\n\n[^one]: [Источник](https://example.test/one)\n'.encode(),
        'texts/article.html': b'<h2 id="chapter">Chapter</h2><p><a href="#chapter">Return</a></p><figure><img src="/api/editor/import-media/i1" alt="first"><figcaption>Caption</figcaption><img src="/api/editor/import-media/i2" alt="second"></figure>',
        'texts/draft.docx': zip_bytes(package(True)),
        'media/pic.png': png_bytes(),
    }
    units = []
    for key, fmt, target, suffix in [('note','txt','note','note.txt'),('md','markdown','note','analysis.md'),('html','html','publication-draft','article.html'),('docx','docx','publication-draft','draft.docx')]:
        path = 'texts/' + suffix
        units.append({'key':key,'identity':{'provider':'local','document_key':'same-doc','tab_key':key,'logical_role':'note' if target=='note' else 'article','source_revision':'r1'},
                      'target':target,'title': 'Тема ' + key, 'format':fmt,'source':entry(path,parts[path]),'images':[]})
    for key in ('i1','i2'):
        units[2]['images'].append({'key':key,'file':entry('media/pic.png',parts['media/pic.png'])})
    return parts, {'format':FORMAT,'units':units}


def save(path, parts, index):
    path.write_bytes(zip_bytes({**parts, 'manifest.json':json.dumps(index, ensure_ascii=False).encode()}))


class OfflinePackage(TestCase):
    def test_exact_mixed_sources_two_deterministic_preparations(self):
        with TemporaryDirectory() as work:
            work=Path(work);src=work/'fixture.zip';parts,index=sample();save(src,parts,index)
            first=prepare(src,work/'first');second=prepare(src,work/'second')
            self.assertEqual(first,second);self.assertEqual(digest(src.read_bytes()),first['archive_sha256'])
            self.assertEqual((work/'first/original.zip').read_bytes(),src.read_bytes())
            self.assertEqual(first['source_manifest_sha256'],digest((work/'first/source-manifest.json').read_bytes()))
            self.assertTrue(first['not_uploaded']);self.assertEqual(len(first['units']),4)
            for record,expected in zip(first['units'],index['units']):
                path=Path(record['manifest_file']);meta_raw=(work/'first'/path).read_bytes();meta=json.loads(meta_raw)
                self.assertEqual(meta_raw,(work/'second'/path).read_bytes());self.assertEqual(record['manifest_sha256'],digest(meta_raw))
                self.assertEqual(meta['identity'],expected['identity']);self.assertEqual(meta['target'],expected['target'])
                self.assertEqual(meta['original_path'],expected['source']['path']);self.assertEqual((work/'first'/path.parent/meta['original_file']).read_bytes(),parts[meta['original_path']])
                converted=(work/'first'/path.parent/meta['canonical_file']).read_bytes()
                self.assertEqual(digest(converted),record['canonical_sha256'])
                self.assertEqual(converted,(work/'second'/path.parent/meta['canonical_file']).read_bytes())
                if expected['format']=='txt':
                    self.assertEqual(converted,parts['texts/note.txt']);self.assertEqual(meta['canonical_format'],'text')
                if expected['format']=='markdown':
                    self.assertIn(b'href="#md-note-1"',converted);self.assertIn(b'https://example.test/one',converted)
                if expected['target']=='publication-draft':
                    parser=_ImportSource(converted.decode());self.assertEqual(list(parser.images),['i1','i2']);self.assertEqual(len(meta['image_refs']),2)
                    for ref in meta['image_refs']:
                        self.assertEqual(digest((work/'first'/path.parent/ref['file']).read_bytes()),ref['sha256'])
                    self.assertEqual(len(list((work/'first'/path.parent/'media').iterdir())),1)
                self.assertTrue(meta['not_uploaded'])
            self.assertEqual(stat.S_IMODE((work/'first').stat().st_mode),0o700)
            self.assertEqual(stat.S_IMODE((work/'first/original.zip').stat().st_mode),0o600)
            with self.assertRaises(PackageDiagnostic):prepare(src,work/'first')
    def test_all_or_nothing_invalid_manifest_mapping_and_files(self):
        def alter(p,m,key,field,value):
            m['units'][key][field]=value
        def content(p,m,key,value):
            spec=m['units'][key]['source'];p[spec['path']]=value;m['units'][key]['source']=entry(spec['path'],value)
        cases=[
            ('hash',lambda p,m:m['units'][1]['source'].update(sha256='0'*64),'file_hash_or_size_mismatch'),
            ('size',lambda p,m:m['units'][0]['source'].update(size=100),'file_hash_or_size_mismatch'),
            ('duplicate-origin',lambda p,m:m['units'][1].update(identity=deepcopy(m['units'][0]['identity'])),'duplicate_origin'),
            ('same-origin-different-revision',lambda p,m:m['units'][1].update(identity={**m['units'][0]['identity'],'source_revision':'r2'}),'duplicate_origin'),
            ('duplicate-key',lambda p,m:m['units'][1].update(key=m['units'][0]['key']),'duplicate_or_invalid_unit'),
            ('unknown-manifest-field',lambda p,m:m.update(extra=True),'invalid_manifest'),
            ('missing-media',lambda p,m:m['units'][2]['images'].pop(),'image_mapping_mismatch'),
            ('extra-media',lambda p,m:m['units'][2]['images'].append({'key':'i3','file':entry('media/pic.png',p['media/pic.png'])}),'image_mapping_mismatch'),
            ('duplicate-media-key',lambda p,m:m['units'][2]['images'][1].update(key='i1'),'duplicate_or_invalid_image_key'),
            ('note-media',lambda p,m:m['units'][2].update(target='note'),'images_require_html_article'),
            ('undeclared',lambda p,m:p.update({'texts/hidden.txt':b'undisclosed'}),'undeclared_entry'),
            ('recursive',lambda p,m:p.update({'texts/nested.zip':b'PK\x03\x04'}),'unsupported_entry_type'),
            ('unsafe-html',lambda p,m:content(p,m,2,b'<script>bad</script>'),'invalid_canonical_content'),
            ('unsafe-markdown',lambda p,m:content(p,m,1,b'<script>bad</script>'),'markdown_raw_html'),
            ('invalid-utf8',lambda p,m:content(p,m,0,b'\xff'),'invalid_canonical_content'),
            ('unsafe-link',lambda p,m:content(p,m,2,b'<a href="https://@example.test/" data-logos-citation="true">Bad</a>'),'invalid_canonical_content'),
            ('wrong-ext',lambda p,m:alter(p,m,0,'format','docx'),'source_path_or_format'),
            ('fake-docx',lambda p,m:content(p,m,3,b'not docx'),'docx_unsupported_zip_prefix_or_comment'),
            ('image-in-docx-note',lambda p,m:alter(p,m,3,'target','note'),'docx_image_requires_article_target'),
        ]
        with TemporaryDirectory() as work:
            work=Path(work)
            for n,(name,change,reason) in enumerate(cases):
                with self.subTest(case=name):
                    p,m=sample();change(p,m);src=work/f'{n}.zip';out=work/f'out{n}';save(src,p,m);original=digest(src.read_bytes())
                    with self.assertRaises(PackageDiagnostic) as exc:prepare(src,out)
                    self.assertEqual(exc.exception.reason,reason);self.assertFalse(out.exists());self.assertEqual(digest(src.read_bytes()),original)
            self.assertFalse(list(work.glob('.package-prepare-*')))
    def test_unsafe_zip_and_duplicate_json(self):
        with TemporaryDirectory() as work:
            work=Path(work);p,m=sample();src=work/'fixture.zip';out=work/'output'
            for name in ('../escape.txt','texts/../escape.txt','/texts/escape.txt','texts\\escape.txt','texts/NOTE.txt'):
                with self.subTest(name=name):
                    save(src,{**p,name:b'x'},m)
                    with self.assertRaises(PackageDiagnostic):prepare(src,out)
                    self.assertFalse(out.exists())
            save(src,p,m)
            with zipfile.ZipFile(src,'a') as z:
                item=zipfile.ZipInfo('texts/symlink.txt');item.create_system=3;item.external_attr=(stat.S_IFLNK|0o777)<<16;z.writestr(item,b'private')
            with self.assertRaises(PackageDiagnostic) as exc:prepare(src,out)
            self.assertEqual(exc.exception.reason,'non_file_entry')
            save(src,p,m);src.write_bytes(b'prefix'+src.read_bytes())
            with self.assertRaises(PackageDiagnostic):prepare(src,out)
            save(src,p,m)
            with zipfile.ZipFile(src,'a') as z:z.comment=b'comment'
            with self.assertRaises(PackageDiagnostic):prepare(src,out)
            src.write_bytes(zip_bytes({**p,'manifest.json':b'{"format":"x","format":"y","units":[]}'}))
            with self.assertRaises(PackageDiagnostic) as exc:prepare(src,out)
            self.assertEqual(exc.exception.reason,'duplicate_manifest_key')
            save(src,{**p,'texts/bomb.txt':b'a'*100000},m)
            with self.assertRaises(PackageDiagnostic) as exc:prepare(src,out)
            self.assertEqual(exc.exception.reason,'archive_expansion_limit')
    def test_cli_no_partial_or_clobber(self):
        with TemporaryDirectory() as work:
            work=Path(work);p,m=sample();src=work/'fixture.zip';out=work/'out';save(src,p,m)
            args=[sys.executable,'-m','tools.prepare_private_package',str(src),str(out)]
            result=subprocess.run(args,capture_output=True,text=True,timeout=20);self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn(digest(src.read_bytes()),result.stdout)
            self.assertNotIn('Тема',result.stdout);self.assertNotIn('same-doc',result.stdout)
            original=(out/'original.zip').read_bytes()
            result=subprocess.run(args,capture_output=True,text=True,timeout=20);self.assertEqual(result.returncode,2)
            self.assertEqual((out/'original.zip').read_bytes(),original)
            m['units'][-1]['source']['sha256']='0'*64;save(src,p,m)
            args[-1]=str(work/'rejected')
            result=subprocess.run(args,capture_output=True,text=True,timeout=20);self.assertEqual(result.returncode,2)
            self.assertFalse((work/'rejected').exists());self.assertNotIn('same-doc',result.stderr)
