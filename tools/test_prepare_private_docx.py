"""M13.3 synthetic OOXML fixtures; offline only, no database/network."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4
import json,os,stat,zipfile,warnings
from PIL import Image
from components.editorial_article_import import _ImportSource
from components.editorial_notes import _check
from tools.prepare_private_docx import prepare,sha,DocxDiagnostic,W,R,PR,CT,WP,A
PIC='http://schemas.openxmlformats.org/drawingml/2006/picture'
IDENTITY={'provider':'local','document_key':'fictional-docx','tab_key':'main','logical_role':'note','source_revision':'r1'}

def png_bytes():
    out=BytesIO();Image.new('RGB',(16,12),(30,70,100)).save(out,'PNG');return out.getvalue()

def package(image=True):
    media=png_bytes()
    drawing=f'''<w:drawing><wp:inline><wp:extent cx="1000" cy="750"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:docPr id="1" name="picture" descr="Синтетическое изображение"/><a:graphic><a:graphicData><pic:pic><pic:blipFill><a:blip r:embed="rImg"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1000" cy="750"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing>'''
    picture=f'<w:p><w:r>{drawing}</w:r></w:p><w:p><w:r>{drawing}</w:r></w:p>' if image else ''
    document=f'''<w:document xmlns:w="{W}" xmlns:r="{R}" xmlns:wp="{WP}" xmlns:a="{A}" xmlns:pic="{PIC}"><w:body>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:bookmarkStart w:id="7" w:name="chapter"/><w:r><w:t>Раздел</w:t></w:r><w:bookmarkEnd w:id="7"/></w:p>
<w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>Подраздел</w:t></w:r></w:p>
<w:p><w:r><w:rPr><w:b/><w:i/></w:rPr><w:t>Важный текст </w:t></w:r><w:r><w:t>ссылка </w:t></w:r><w:hyperlink w:anchor="chapter"><w:r><w:t>Внутри</w:t></w:r></w:hyperlink><w:hyperlink r:id="rLink"><w:r><w:t>Источник</w:t></w:r></w:hyperlink><w:r><w:footnoteReference w:id="1"/><w:footnoteReference w:id="1"/></w:r></w:p>
<w:p><w:r><w:t>Повтор</w:t><w:footnoteReference w:id="1"/></w:r></w:p>
<w:tbl><w:tblPr><w:tblCaption w:val="Таблица А"/><w:tblDescription w:val="Описание"/></w:tblPr><w:tblGrid><w:gridCol w:w="1000"/><w:gridCol w:w="1000"/></w:tblGrid><w:tr><w:trPr><w:tblHeader/></w:trPr><w:tc><w:p><w:r><w:t>Колонка А</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Колонка Б</w:t></w:r></w:p></w:tc></w:tr><w:tr><w:tc><w:tcPr><w:tcW w:w="1000"/></w:tcPr><w:p><w:r><w:t>Ячейка 1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Ячейка 2</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="9"/></w:numPr></w:pPr><w:r><w:t>Первый</w:t></w:r></w:p><w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="9"/></w:numPr></w:pPr><w:r><w:t>Второй</w:t></w:r></w:p>{picture}
<w:sectPr><w:pgSz w:w="12240" w:h="15840"/></w:sectPr></w:body></w:document>'''
    ct=f'''<Types xmlns="{CT}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/><Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/></Types>'''
    top=f'<Relationships xmlns="{PR}"><Relationship Id="doc" Type="{R}/officeDocument" Target="word/document.xml"/></Relationships>'
    rels=f'<Relationships xmlns="{PR}"><Relationship Id="rLink" Type="{R}/hyperlink" Target="https://example.test/a?x=1&amp;y=2" TargetMode="External"/><Relationship Id="rFoot" Type="{R}/footnotes" Target="footnotes.xml"/><Relationship Id="rNum" Type="{R}/numbering" Target="numbering.xml"/>'+ (f'<Relationship Id="rImg" Type="{R}/image" Target="media/image1.png"/>' if image else '')+'</Relationships>'
    foot=f'''<w:footnotes xmlns:w="{W}" xmlns:r="{R}"><w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote><w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote><w:footnote w:id="1"><w:p><w:r><w:footnoteRef/></w:r><w:r><w:t>Примечание </w:t></w:r><w:hyperlink r:id="rNoteLink"><w:r><w:t>Примечание-источник</w:t></w:r></w:hyperlink></w:p></w:footnote></w:footnotes>'''
    foot_rels=f'<Relationships xmlns="{PR}"><Relationship Id="rNoteLink" Type="{R}/hyperlink" Target="https://example.test/note" TargetMode="External"/></Relationships>'
    numbering=f'<w:numbering xmlns:w="{W}"><w:abstractNum w:abstractNumId="2"><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl></w:abstractNum><w:num w:numId="9"><w:abstractNumId w:val="2"/></w:num></w:numbering>'
    parts={'[Content_Types].xml':ct,'_rels/.rels':top,'word/document.xml':document,'word/_rels/document.xml.rels':rels,'word/footnotes.xml':foot,'word/_rels/footnotes.xml.rels':foot_rels,'word/numbering.xml':numbering}
    if image:parts['word/media/image1.png']=media
    return parts

def write_zip(path,parts,extra=None):
    with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as z:
        for k,v in parts.items():z.writestr(k,v)
        if extra:extra(z)

class OfflineDocx(TestCase):
    def test_native_fidelity_bundle_and_l07_placeholder(self):
        with TemporaryDirectory() as work:
            work=Path(work);source=work/'fixture.docx';out=work/'bundle';parts=package();write_zip(source,parts);original=source.read_bytes();manifest=prepare(source,out,IDENTITY,'publication-draft')
            self.assertEqual(source.read_bytes(),original);self.assertEqual((out/'original.docx').read_bytes(),original);self.assertEqual(manifest['original_sha256'],sha(original));self.assertEqual(manifest['original_size'],len(original));self.assertEqual(manifest,json.loads((out/'manifest.json').read_text()));self.assertTrue(manifest['not_uploaded']);self.assertEqual(manifest['identity'],IDENTITY)
            html=(out/'canonical.html').read_text();self.assertEqual(manifest['canonical_sha256'],sha(html.encode()));self.assertIn('<h2 id="docx-block-1">Раздел</h2>',html);self.assertIn('<h3 id="docx-block-2">Подраздел</h3>',html);self.assertIn('<strong><em>Важный текст </em></strong>',html)
            self.assertIn('<figcaption>Таблица А<br>Описание</figcaption>',html);self.assertIn('<th><p>Колонка А</p></th>',html);self.assertIn('<td><p>Ячейка 2</p></td>',html);self.assertIn('<ol><li><p>Первый</p></li><li><p>Второй</p></li></ol>',html)
            self.assertEqual(manifest['counts']['footnotes'],1);self.assertEqual(manifest['counts']['footnote_refs'],3);self.assertEqual(html.count('href="#docx-note-1"'),3);self.assertEqual(len(manifest['footnotes'][0]['return_block_ids']),3)
            self.assertIn('href="#docx-block-1"',html);self.assertIn('href="https://example.test/a?x=1&amp;y=2" data-logos-citation="true"',html);self.assertIn('https://example.test/note',html);self.assertEqual(manifest['bookmarks']['chapter'],'docx-block-1')
            self.assertEqual(len(manifest['media']),1);self.assertEqual(len(manifest['image_refs']),2);self.assertEqual([x['key'] for x in manifest['image_refs']],['i1','i2']);self.assertEqual(manifest['image_refs'][0]['sha256'],sha(parts['word/media/image1.png']));self.assertEqual(manifest['image_refs'][0]['width'],16);self.assertEqual(manifest['image_refs'][0]['height'],12);self.assertEqual((out/manifest['media'][0]['file']).read_bytes(),parts['word/media/image1.png']);self.assertEqual(len(list((out/'media').iterdir())),1)
            parser=_ImportSource(html);self.assertEqual(list(parser.images),['i1','i2']);ids={key:str(uuid4()) for key in parser.images};mapped=parser.mapped(ids);self.assertEqual(mapped.count('data-logos-editor-image'),2);self.assertIn(ids['i1'],mapped);self.assertIn(ids['i2'],mapped);self.assertNotIn('/api/editor/import-media/',mapped)
            if os.name=='posix':self.assertEqual(stat.S_IMODE(out.stat().st_mode),0o700);self.assertEqual(stat.S_IMODE((out/'original.docx').stat().st_mode),0o600)
            with self.assertRaises(DocxDiagnostic) as exc:prepare(source,out,IDENTITY,'publication-draft')
            self.assertEqual(exc.exception.reason,'output_must_be_new_directory');self.assertEqual((out/'original.docx').read_bytes(),original)
    def test_real_cli_entrypoint_atomic_output(self):
        import subprocess,sys
        with TemporaryDirectory() as work:
            work=Path(work);source=work/'fixture.docx';out=work/'output';write_zip(source,package(False));before=sha(source.read_bytes())
            args=[sys.executable,'-m','tools.prepare_private_docx',str(source),str(out),'--provider','local','--document-key','fictional-docx','--tab-key','main','--logical-role','note','--source-revision','r1','--target','note']
            ok=subprocess.run(args,cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,timeout=10);self.assertEqual(ok.returncode,0,ok.stderr);self.assertIn(before,ok.stdout);self.assertEqual(sha((out/'original.docx').read_bytes()),before)
            repeat=subprocess.run(args,cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,timeout=10);self.assertEqual(repeat.returncode,2);self.assertIn('output_must_be_new_directory',repeat.stderr);self.assertEqual(sha((out/'original.docx').read_bytes()),before)
    def test_note_target_only_text_and_no_media_discard(self):
        with TemporaryDirectory() as work:
            work=Path(work);source=work/'fixture.docx';out=work/'note';write_zip(source,package(False));result=prepare(source,out,IDENTITY,'note');html=(out/'canonical.html').read_text();self.assertFalse(_ImportSource(html).images);self.assertEqual(result['counts'].get('image_refs',0),0)
            _check({'title':'','content':html,'content_format':'html','provenance_kind':'author','provenance_detail':'','observed_at':None})
            source2=work/'image.docx';write_zip(source2,package());with_output=work/'rejected'
            with self.assertRaises(DocxDiagnostic) as exc:prepare(source2,with_output,IDENTITY,'note')
            self.assertEqual(exc.exception.reason,'image_requires_article_target');self.assertFalse(with_output.exists())
    def test_fail_closed_unsafe_container_and_unsupported_ooxml(self):
        cases=[('tracked',lambda p:p.__setitem__('word/document.xml',p['word/document.xml'].replace('<w:r><w:t>Повтор</w:t>', '<w:ins><w:r><w:t>Повтор</w:t></w:r></w:ins><w:r>')),'unsupported_paragraph_content'),('merged',lambda p:p.__setitem__('word/document.xml',p['word/document.xml'].replace('<w:tcPr><w:tcW','<w:tcPr><w:gridSpan w:val="2"/><w:tcW')),'merged_cell_unsupported'),('complex',lambda p:p.__setitem__('word/document.xml',p['word/document.xml'].replace('w:ilvl w:val="0"','w:ilvl w:val="1"')),'complex_numbering'),('bookmark',lambda p:p.__setitem__('word/document.xml',p['word/document.xml'].replace('w:anchor="chapter"','w:anchor="missing"')),'unresolved_bookmark'),('footnote',lambda p:p.__setitem__('word/document.xml',p['word/document.xml'].replace('w:footnoteReference w:id="1"','w:footnoteReference w:id="8"')),'missing_footnote'),('external',lambda p:p.__setitem__('word/_rels/document.xml.rels',p['word/_rels/document.xml.rels'].replace('Target="media/image1.png"','Target="https://example.test/image.png" TargetMode="External"')),'unsafe_external_relationship'),('url',lambda p:p.__setitem__('word/_rels/document.xml.rels',p['word/_rels/document.xml.rels'].replace('https://example.test/a?x=1&amp;y=2','https://@example.test/')),'unsafe_external_relationship'),('macro',lambda p:p.__setitem__('word/vbaProject.bin',b'not code fixture'),'unsupported_package_part'),('traversal',lambda p:p.__setitem__('../attack.txt',b'x'),'unsafe_zip_path'),('duplicate',lambda p:p.__setitem__('WORD/document.xml',p['word/document.xml']),'duplicate_entry'),('doctype',lambda p:p.__setitem__('word/document.xml','<!DOCTYPE x [<!ENTITY a "private">]>'+p['word/document.xml']),'unsafe_or_invalid_xml'),('floating',lambda p:p.__setitem__('word/document.xml',p['word/document.xml'].replace('wp:inline','wp:anchor')),'unsupported_floating_image'),('crop',lambda p:p.__setitem__('word/document.xml',p['word/document.xml'].replace('<a:stretch>','<a:srcRect l="100"/><a:stretch>')),'unsupported_image_crop'),('bad-media',lambda p:p.__setitem__('word/media/image1.png',b'not image'),'invalid_image'),('bomb',lambda p:p.__setitem__('word/settings.xml','<x>'+('a'*300000)+'</x>'),'archive_expansion_limit'),('custom-marker',lambda p:p.__setitem__('word/document.xml',p['word/document.xml'].replace('w:footnoteReference w:id="1"','w:footnoteReference w:id="1" w:customMarkFollows="1"')),'custom_footnote_marker'),('style-semantic',lambda p:p.__setitem__('word/styles.xml',f'<w:styles xmlns:w="{W}"><w:style w:type="paragraph" w:styleId="Normal"><w:rPr><w:highlight w:val="yellow"/></w:rPr></w:style></w:styles>'),'unsupported_style_semantics'),('missing-foot-rel',lambda p:p.__setitem__('word/_rels/document.xml.rels',p['word/_rels/document.xml.rels'].replace(f'<Relationship Id="rFoot" Type="{R}/footnotes" Target="footnotes.xml"/>','')),'missing_footnotes_relationship')]
        with TemporaryDirectory() as work:
            work=Path(work)
            for i,(name,change,reason) in enumerate(cases):
                with self.subTest(case=name):
                    parts=package();change(parts);source=work/f'{i}.docx';out=work/f'bundle{i}';write_zip(source,parts);before=sha(source.read_bytes())
                    with self.assertRaises(DocxDiagnostic) as exc:prepare(source,out,IDENTITY,'publication-draft')
                    self.assertEqual(exc.exception.reason,reason);self.assertFalse(out.exists());self.assertEqual(sha(source.read_bytes()),before)
            source=work/'symlink.docx';out=work/'bad';parts=package()
            def extra(z):
                info=zipfile.ZipInfo('word/media/link.png');info.create_system=3;info.external_attr=(stat.S_IFLNK|0o777)<<16;z.writestr(info,b'../private')
            write_zip(source,parts,extra)
            with self.assertRaises(DocxDiagnostic) as exc:prepare(source,out,IDENTITY,'publication-draft')
            self.assertEqual(exc.exception.reason,'symlink_or_special_entry');self.assertFalse(out.exists())
            for kind in ('prefix','comment'):
                source=work/(kind+'.docx');out=work/(kind+'-out');write_zip(source,package())
                if kind=='prefix':source.write_bytes(b'fake-executable-prefix'+source.read_bytes())
                else:
                    with zipfile.ZipFile(source,'a') as z:z.comment=b'private synthetic comment'
                with self.assertRaises(DocxDiagnostic) as exc:prepare(source,out,IDENTITY,'publication-draft')
                self.assertEqual(exc.exception.reason,'unsupported_zip_prefix_or_comment');self.assertFalse(out.exists())
