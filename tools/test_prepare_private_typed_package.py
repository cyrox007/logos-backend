"""M13.7.4: additive package v2 typed TXT sources; old v1 unchanged."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4
import json,subprocess,sys
from tools.prepare_private_package import prepare,PackageDiagnostic,FORMAT,FORMAT_V2,POLICY,POLICY_V2
from tools.prepare_private_native_tabs import prepare_native
from tools.test_prepare_private_package import sample,entry,save
from tools.test_prepare_private_native_tabs import sample as native_sample,write_json
from tools.private_typed_package import validate_typed_text


def typed_sample():
    files,manifest=sample();manifest['format']=FORMAT_V2
    typed=[('research','Research', '  Исходный замысел\r\nТочный текст 😀  ',{'title':'Research','type_id':str(uuid4()),'priority':None,'status':'idea'}),
           ('methodology','Method','Методика\r\nПервичный текст',{'kind':'criteria','title':'Method','checklist':['First\nline','Second'],'direction_id':str(uuid4()),'direction_version':1}),
           ('source','Source label','  Источник\r\nТочный оригинал  ',{'original_field':'receipt-only','description':'User selected title','url':'https://example.invalid/a?x=1','archive_reference':'Archive','work_title':'Work','edition':'First','kind':'game','provenance':'Author source','rights':'unknown','access_note':'Private note'})]
    for key,title,raw,metadata in typed:
        path='texts/private-'+key+'.txt';files[path]=raw.encode();manifest['units'].append({'key':key,'identity':{'provider':'google_docs_export','document_key':'typed-fixture','tab_key':'t.'+key,'logical_role':key,'source_revision':'r1'},'target':key,'title':title,'format':'txt','source':entry(path,files[path]),'images':[],'target_metadata':metadata})
    return files,manifest


class TypedPackage(TestCase):
    def test_exact_v2_and_legacy_units_have_no_new_metadata(self):
        files,model=typed_sample()
        with TemporaryDirectory() as temp:
            work=Path(temp);src=work/'fixture.zip';save(src,files,model);report=prepare(src,work/'one');again=prepare(src,work/'two');self.assertEqual(report,again);self.assertEqual(report['parser'],POLICY_V2);self.assertEqual(len(report['units']),7)
            for i,unit in enumerate(model['units']):
                path=work/'one/units'/unit['key'];metadata=json.loads((path/'manifest.json').read_bytes());self.assertEqual((path/'manifest.json').read_bytes(),(work/'two/units'/unit['key']/'manifest.json').read_bytes());self.assertEqual((path/metadata['original_file']).read_bytes(),files[unit['source']['path']]);self.assertEqual(metadata['identity'],unit['identity'])
                if i<4:self.assertNotIn('target_metadata',metadata)
                else:
                    self.assertEqual(metadata['target_metadata'],unit['target_metadata']);self.assertEqual(metadata['canonical_format'],'text');self.assertIsNone(metadata['conversion']);self.assertEqual(metadata['canonical_sha256'],metadata['original_sha256']);self.assertEqual((path/'canonical.txt').read_bytes(),files[unit['source']['path']]);self.assertEqual(metadata['image_refs'],[]);self.assertEqual(metadata['media'],[])
            # Native UUIDs in typed metadata are structurally valid but not
            # claims of existence/ACL or live direction pin: no DB access here.
            self.assertEqual(json.loads((work/'one/units/methodology/manifest.json').read_bytes())['target_metadata']['direction_version'],1)
            print('M13.7.4 mixed v2 exact TXT bytes, explicit typed metadata, legacy units unchanged PASS')

    def test_typed_v2_refusal_no_partial_output(self):
        changes=[
            ('typed_in_v1',lambda f,m:m.update(format=FORMAT),'invalid_unit_manifest'),
            ('v2_only_legacy',lambda f,m:m.update(units=m['units'][:4]),'v2_typed_unit_required'),
            ('legacy_metadata',lambda f,m:m['units'][0].update(target_metadata={}), 'invalid_unit_manifest'),
            ('typed_without_metadata',lambda f,m:m['units'][4].pop('target_metadata'),'invalid_unit_manifest'),
            ('guess_title',lambda f,m:m['units'][4].update(title='Falsely inferred'), 'invalid_typed_metadata'),
            ('bad_type_id',lambda f,m:m['units'][4]['target_metadata'].update(type_id='not-a-uuid'),'invalid_typed_metadata'),
            ('bad_status',lambda f,m:m['units'][4]['target_metadata'].update(status='archived'),'invalid_typed_metadata'),
            ('bad_checklist',lambda f,m:m['units'][5]['target_metadata'].update(checklist=['']),'invalid_typed_metadata'),
            ('bad_pin',lambda f,m:m['units'][5]['target_metadata'].update(direction_version=True),'invalid_typed_metadata'),
            ('bad_rights',lambda f,m:m['units'][6]['target_metadata'].update(rights='verified_by_ai'),'invalid_typed_metadata'),
            ('url_info',lambda f,m:m['units'][6]['target_metadata'].update(url='https://@example.invalid/'),'invalid_typed_metadata'),
            ('choose_field_but_duplicated',lambda f,m:m['units'][6]['target_metadata'].update(original_field='description'),'invalid_typed_metadata'),
            ('silent_normalize',lambda f,m:(m['units'][6]['target_metadata'].update(original_field='description'),m['units'][6]['target_metadata'].pop('description')),'invalid_typed_metadata'),
            ('duplicate_origin_cross_kind',lambda f,m:m['units'][5].update(identity=deepcopy(m['units'][4]['identity'])),'duplicate_origin'),
        ]
        for name,change,reason in changes:
            with self.subTest(name=name), TemporaryDirectory() as temp:
                w=Path(temp);files,m=typed_sample();change(files,m);src=w/'fixture.zip';save(src,files,m)
                with self.assertRaises(PackageDiagnostic) as ctx:prepare(src,w/'out')
                self.assertEqual(ctx.exception.reason,reason);self.assertFalse((w/'out').exists())
        for target in ('research','methodology','source'):
            with self.subTest(target=target),TemporaryDirectory() as temp:
                w=Path(temp);files,m=typed_sample();unit=next(x for x in m['units'] if x['target']==target);old=unit['source']['path'];raw=files.pop(old);path=old[:-4]+'.md';files[path]=raw;unit.update(format='markdown',source=entry(path,raw));save(w/'fixture.zip',files,m)
                with self.assertRaisesRegex(PackageDiagnostic,'typed_txt_required'):prepare(w/'fixture.zip',w/'out')
        print('M13.7.4 v1/v2 mismatch, guessed metadata, malformed pin, unsafe typed source and cross-kind duplicate fail closed PASS')

    def test_native_selection_v2_and_no_silent_target_change(self):
        with TemporaryDirectory() as temp:
            w=Path(temp);meta,selection,mp,sp,source,files=native_sample(w)
            one=next(x for x in selection['tabs'] if x['tab_id']=='t.parent');one.update(target='research',logical_role='initial_intent',target_metadata={'title':one['title'],'type_id':None,'priority':12,'status':'idea'})
            # Convert only the explicitly reselected nested local source to TXT
            # rather than silently reinterpret prior Markdown as methodology.
            child=next(x for x in selection['tabs'] if x['tab_id']=='t.nested');old=source/child['source']['path'];old.unlink();raw=b'Method body\nExplicit';path='texts/child.txt';(source/path).write_bytes(raw);child.update(target='methodology',logical_role='methodology',format='txt',source=entry(path,raw),target_metadata={'kind':'general','title':child['title'],'checklist':['One\nitem'],'direction_id':None,'direction_version':None})
            write_json(sp,selection);report=prepare_native(mp,sp,source,w/'out');kit=w/'out/kit';manifest=json.loads((kit/'source-manifest.json').read_bytes());self.assertEqual(manifest['format'],FORMAT_V2);self.assertEqual(json.loads((kit/'manifest.json').read_bytes())['parser'],POLICY_V2);self.assertEqual(report['included'],3);self.assertEqual(report['excluded'],1);self.assertEqual([u['target'] for u in manifest['units']],['research','methodology','publication-draft']);self.assertEqual(manifest['units'][0]['target_metadata'],one['target_metadata']);self.assertEqual(manifest['units'][1]['target_metadata'],child['target_metadata']);self.assertEqual((kit/'units/child/canonical.txt').read_bytes(),raw)
            child.pop('target_metadata');write_json(sp,selection)
            with self.assertRaises(PackageDiagnostic):prepare_native(mp,sp,source,w/'bad')
            self.assertFalse((w/'bad').exists())
        print('M13.7.4 actual native tabs mixed typed v2, explicit role and exact TXT no silent conversion PASS')

    def test_cli_v1_frozen_contract_and_v2_redacted(self):
        with TemporaryDirectory() as temp:
            w=Path(temp);v1files,v1=sample();save(w/'v1.zip',v1files,v1);result=prepare(w/'v1.zip',w/'v1');self.assertEqual(result['parser'],POLICY);self.assertNotIn('target_metadata',json.loads((w/'v1/units/note/manifest.json').read_bytes()))
            files,manifest=typed_sample();save(w/'v2.zip',files,manifest);run=subprocess.run([sys.executable,'-m','tools.prepare_private_package',str(w/'v2.zip'),str(w/'v2')],capture_output=True,timeout=20);self.assertEqual(run.returncode,0,run.stderr);self.assertIn(b'units: 7',run.stdout)
            manifest['units'][4]['target_metadata']['status']='archived';save(w/'bad.zip',files,manifest);bad=subprocess.run([sys.executable,'-m','tools.prepare_private_package',str(w/'bad.zip'),str(w/'bad')],capture_output=True,timeout=20);self.assertEqual(bad.returncode,2);self.assertFalse((w/'bad').exists())
            for item in (run,bad):
                text=item.stdout+item.stderr
                for private in (b'typed-fixture',b't.research',b'User selected title',str(w).encode()):self.assertNotIn(private,text)
        print('M13.7.4 real CLI v1 compatibility/v2 private redacted result PASS')
