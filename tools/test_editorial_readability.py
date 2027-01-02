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
