"""Lightweight deterministic metrics, no database, source rewrites or provider calls."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from components.editorial_readability import analyze_html, analyze_draft


def prose(count):
    return '<p>'+' '.join(['слово']*count)+'</p>'


def image(alt='План храма',caption='Восточный фасад'):
    return f'<figure><img src="/api/editor/media/00000000-0000-4000-8000-000000000001/preview" alt="{alt}">{f"<figcaption>{caption}</figcaption>" if caption else ""}</figure>'


class ReadabilityTests(unittest.TestCase):
    def test_exact_thresholds_and_final_trailing_interval(self):
        for count,warning,review in [(349,False,False),(500,False,False),(501,True,False),(600,True,False),(601,True,True)]:
            with self.subTest(count=count):
                report,preview=analyze_html(prose(count));gaps=[r for r in report['issues'] if r['code']=='visual_gap']
                self.assertEqual((count,count,review,warning),(report['prose_words'],report['max_visual_gap'],report['requires_review'],bool(gaps)))
                if gaps:self.assertEqual((1,count,count),(gaps[0]['start_word'],gaps[0]['end_word'],gaps[0]['words']));self.assertIn(f'data-logos-readability="{gaps[0]["target"]}"',preview)
        report,_=analyze_html(prose(400)+image()+prose(601));self.assertEqual((1,601,True),(report['visuals'],report['max_visual_gap'],report['requires_review']))

    def test_headings_lists_quotes_do_not_reset(self):
        report,_=analyze_html(prose(300)+'<h2 id="logos-section-part">Раздел</h2><ul><li>список</li></ul><blockquote>цитата</blockquote>'+prose(298))
        self.assertEqual((601,0,True),(report['max_visual_gap'],report['visuals'],report['requires_review']))
        gap=next(i for i in report['issues'] if i['code']=='visual_gap');self.assertEqual('',gap['heading'])
        self.assertEqual(2,report['long_paragraphs'])

    def test_meaningful_figures_tables_native_flows_and_callout(self):
        valid=['<table><tr><th>Год</th><th>Место</th></tr><tr><td>1899</td><td>Воронеж</td></tr></table>','<ol data-logos-block="flow"><li>Начало</li><li>Конец</li></ol>','<ol data-logos-block="flow-graph" data-logos-edges="1:2"><li>Начало</li><li>Конец</li></ol>','<blockquote data-logos-block="callout"><strong>Важно</strong><p>Проверить источник</p></blockquote>',image()]
        for visual in valid:
            with self.subTest(visual=visual):
                report,_=analyze_html(prose(350)+visual+prose(350));self.assertEqual((1,350,False),(report['visuals'],report['max_visual_gap'],report['requires_review']))
        for invalid in ['<figure><figcaption>Пустая подпись</figcaption></figure>','<table><tr><td>Одна строка</td><td>Нет данных</td></tr></table>','<ol data-logos-block="flow"><li>Единственный шаг</li></ol>','<blockquote data-logos-block="callout"><p>Цитата</p></blockquote>',image('',''),image('изображение',''),'<figure data-readability-hidden="true">'+image()+'</figure>']:
            with self.subTest(invalid=invalid):
                report,_=analyze_html(prose(310)+invalid+prose(310));self.assertEqual(0,report['visuals']);self.assertTrue(report['requires_review'])
        report,_=analyze_html(image('', 'План храма'));self.assertEqual(1,report['visuals']);self.assertIn('image_alt',[p['code'] for p in report['issues']])

    def test_footnotes_only_real_referenced_definitions_and_unicode(self):
        ident='logos-section-note-'+'a'*32
        note=f'<p id="{ident}">'+('сноска '*1000)+'</p>'
        report,_=analyze_html('<p>Воро<strong>неж</strong>, 1899-й, мѣсто<sup><a href="#'+ident+'">[*]</a></sup></p>'+note)
        self.assertEqual(3,report['prose_words']);self.assertFalse(report['requires_review'])
        report,_=analyze_html(note);self.assertEqual(1000,report['prose_words']);self.assertTrue(report['requires_review'])
        report,_=analyze_html('<p>'+'слово '*71+'</p>');self.assertEqual(1,report['long_paragraphs'])

    def test_malformed_and_hidden_unavailable_image(self):
        report,_=analyze_html('<p>'+('слово '*610));self.assertTrue(report['requires_review']);self.assertIn('malformed_html',[p['code'] for p in report['issues']])
        uid=uuid4();current=SimpleNamespace(publication_id=uuid4(),version=3,state_version=2,content=prose(350)+f'<div hidden><figure><img data-logos-editor-image="{uid}" alt="План храма"><figcaption>План храма</figcaption></figure></div>'+prose(350)+'<script>спрятанный текст</script><img src="https://example.test/a.jpg">')
        with patch('components.editorial_media.available_editor_images',return_value={uid}):
            report,preview=analyze_draft(None,current)
        self.assertEqual((3,2,0,True),(report['version'],report['state_version'],report['visuals'],report['requires_review']))
        self.assertNotIn('спрятанный текст',preview);self.assertNotIn('https://example.test/a.jpg',preview);self.assertNotIn('data-readability-hidden',preview)
        current.content=prose(350)+f'<figure><img data-logos-editor-image="{uid}" alt="План храма"><figcaption>План храма</figcaption></figure>'+prose(350)
        with patch('components.editorial_media.available_editor_images',return_value=set()):
            report,_=analyze_draft(None,current)
        self.assertEqual(0,report['visuals']);self.assertTrue(report['requires_review'])
        with patch('components.editorial_media.available_editor_images',return_value={uid}):
            report,_=analyze_draft(None,current)
        self.assertEqual(1,report['visuals']);self.assertFalse(report['requires_review'])

    def test_real_converter_note_fixtures_and_broken_reciprocity(self):
        from hashlib import sha256
        from pathlib import Path
        from components.editorial_drafts import render_reading_html
        fixtures=Path(__file__).parent/'fixtures'/'readability'
        exact={
            'markdown':('ad349c506bd5e4e344547d48b920177bcfaa502f017595165b25039da6b66eb8','md-note-1','md-ref-1','md-ref-2'),
            'docx':('200c07c735acdb8c078591c7ddb0feaa7f160166acf01007fcbf31b63291a997','docx-note-1','docx-block-1','docx-block-2'),
        }
        def analyze(html):
            current=SimpleNamespace(publication_id=uuid4(),version=5,state_version=2,content=html)
            return analyze_draft(None,current)
        for format,(digest,note,ref1,ref2) in exact.items():
            with self.subTest(format=format):
                data=(fixtures/(format+'.html')).read_bytes();self.assertEqual(sha256(data).hexdigest(),digest)
                html=data.decode()
                report,preview=analyze(html)
                self.assertEqual((490,490,0,False),(report['prose_words'],report['max_visual_gap'],report['visuals'],report['requires_review']))
                self.assertFalse(any(i['code']=='visual_gap' for i in report['issues']))
                self.assertIn('id="logos-section-'+note+'"',preview)
                self.assertEqual(preview.count('href="#logos-section-'+note+'"'),2)
                self.assertIn('href="#logos-section-'+ref1+'"',preview)
                self.assertIn('href="#logos-section-'+ref2+'"',preview)
                # Readability annotates only the private view; the original
                # canonical note text and both return links remain intact.
                self.assertNotIn('data-logos-readability',render_reading_html(html))
                for broken in (
                    html.replace(f'<a href="#{ref2}">↩</a>',''),
                    html.replace(f'<a href="#{ref2}">↩</a>','<a href="#unknown">↩</a>'),
                    html.replace(f'id="{ref1}"','id="ordinary-heading"'),
                    html.replace(f'<a href="#{note}">[1]</a>',f'<a href="#{note}">[2]</a>'),
                    html.replace(f'<sup><a href="#{note}">[1]</a></sup>',f'<a href="#{note}">[1]</a>'),
                ):
                    bad,_=analyze(broken)
                    self.assertGreaterEqual(bad['prose_words'],610)
                    self.assertTrue(bad['requires_review'])

    def test_legacy_numbered_notes_require_real_blocks_and_return_arrows(self):
        before='<p id="ref-1">'+' '.join(['слово']*245)+' <a href="#note-1">[1]</a></p>'
        second='<p id="ref-1-2">'+' '.join(['слово']*245)+' <sup><a href="#note-1">[1]</a></sup></p>'
        definition='<ol><li id="note-1">'+' '.join(['примечание']*120)+' <a href="#ref-1">↩</a> <a href="#ref-1-2">↩</a></li></ol>'
        def analyze(source):
            return analyze_draft(None,SimpleNamespace(publication_id=uuid4(),version=1,state_version=0,content=source))[0]
        valid=analyze(before+second+definition)
        self.assertEqual((490,490,False),(valid['prose_words'],valid['max_visual_gap'],valid['requires_review']))
        for suffix in (
            definition.replace('<a href="#ref-1-2">↩</a>',''),
            definition.replace('<a href="#ref-1">↩</a>','<a href="#ref-1">Обычная ссылка</a>'),
            definition.replace('id="note-1"','id="note-2"'),
            definition.replace('<ol>','<ul>').replace('</ol>','</ul>'),
            definition.replace('<ol><li','<ol data-logos-block="flow"><li'),
            '<p id="note-1">'+' '.join(['библиография']*120)+'</p>',
            '<ol><li id="note-1">'+' '.join(['библиография']*120)+'</li></ol>',
        ):
            bad=analyze(before+second+suffix)
            self.assertGreaterEqual(bad['prose_words'],610)
            self.assertTrue(bad['requires_review'])
        # Unlinked bibliography is prose, not excluded because its IDs happen
        # to resemble a note. Empty definitions don't remove reference marks.
        ordinary=analyze(prose(490)+'<h2>Библиография</h2><ol><li id="note-1">'+' '.join(['источник']*120)+'</li></ol>')
        self.assertEqual(611,ordinary['prose_words']);self.assertTrue(ordinary['requires_review'])
        empty=analyze(before+second+'<ol><li id="note-1"><a href="#ref-1">↩</a><a href="#ref-1-2">↩</a></li></ol>')
        self.assertEqual(492,empty['prose_words'])
        duplicate=analyze_html('<p id="ref-1">'+('слово '*490)+'<a href="#note-1">[1]</a></p><p id="ref-1">дубликат</p><ol><li id="note-1">'+('источник '*120)+'<a href="#ref-1">↩</a></li></ol>')[0]
        self.assertTrue(duplicate['requires_review'])

    def test_validated_parallel_figures_are_one_meaningful_visual_each(self):
        from tools.parallel_lane_fixture import full_scale_parallel
        from components.editorial_drafts import render_reading_html
        def lane(count):
            return '<figure><figcaption>Схема</figcaption><ol data-logos-block="flow-lanes">'+''.join(
                '<li><strong>Полоса '+str(i)+'</strong><ol data-logos-block="flow-lane"><li>Начало</li><li><b>↓</b>Конец</li></ol></li>'
                for i in range(count))+'</ol></figure>'
        def analyze(source):
            current=SimpleNamespace(publication_id=uuid4(),version=8,state_version=3,content=source)
            return analyze_draft(None,current)
        for count in (2,3):
            with self.subTest(count=count):
                source=prose(310)+lane(count)+prose(310)
                direct,_=analyze_html(source)
                report,preview=analyze(source)
                for metrics in (direct,report):
                    self.assertEqual((620,1,310,False),(metrics['prose_words'],metrics['visuals'],metrics['max_visual_gap'],metrics['requires_review']))
                    self.assertEqual({'flow_lanes':1},metrics['visual_kinds'])
                self.assertIn('data-logos-block="flow-lanes" role="list"',preview)
                self.assertEqual(preview.count('data-logos-block="flow-lane"'),count)
                self.assertEqual(preview.count('<b>↓</b>'),count)
                self.assertNotIn('data-logos-readability',render_reading_html(source))
        for bad in (
            lane(1),lane(4),lane(2).replace('flow-lane"','other"',1),
            lane(2).replace('<li>Начало</li>','<li></li>',1),
            lane(2).replace('<li>Начало</li>','<li>→</li>',1),
            lane(2).replace('<li>Начало</li>','<li hidden>Начало</li>',1),
            lane(2).replace('<figcaption>Схема</figcaption>',''),
            lane(2).replace('<figure>','').replace('</figure>',''),
        ):
            with self.subTest(invalid=bad[:100]):
                report,preview=analyze(prose(310)+bad+prose(310))
                self.assertEqual(0,report['visuals'])
                self.assertTrue(report['requires_review'])
                self.assertNotIn('data-readability-hidden',preview)
        full=full_scale_parallel()
        report,preview=analyze(prose(310)+full+prose(310))
        self.assertEqual((3,310,False),(report['visuals'],report['max_visual_gap'],report['requires_review']))
        self.assertEqual(21,preview.count('<b>↓</b>'))
