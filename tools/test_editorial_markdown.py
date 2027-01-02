"""Pure parser contract: no silent dropped structures or active content."""
from hashlib import sha256
from unittest import TestCase
from components.editorial_markdown import convert_markdown,MarkdownDiagnostic
from components.editorial_article_import import _ImportSource

class MarkdownCanonical(TestCase):
    def test_exact_structure_and_safe_references(self):
        source='# Heading {#start}\n\n## Подраздел\n\nText **bold** *italic* [^a] and [^a]. [Go](#start) [source](https://example.test/a?x=1&y=2).\n\n| A | B |\n|---|---|\n| one \\| pipe | two [^b] |\n\n> Цитата\n\n1. List\n2. Next\n\n```\n<script>literal code</script>\n```\n\n[^a]: Note *text*.\n[^b]: Another **note**.\n'
        html,manifest=convert_markdown(source)
        self.assertEqual(convert_markdown(source),(html,manifest));self.assertEqual(manifest['sha256'],sha256(html.encode()).hexdigest());self.assertEqual(manifest['heading_shift'],1)
        self.assertIn('<h2 id="start">Heading</h2>',html);self.assertIn('<h3 id="md-heading-2">Подраздел</h3>',html)
        self.assertIn('<table data-logos-block="table">',html);self.assertIn('one | pipe',html);self.assertIn('href="#start"',html);self.assertIn('https://example.test/a?x=1&amp;y=2',html)
        self.assertEqual(manifest['counts']['footnotes'],2);self.assertEqual(manifest['counts']['footnote_refs'],3);self.assertEqual(manifest['counts']['table_cells'],4);self.assertEqual(html.count('href="#md-note-1"'),2);self.assertEqual(html.count('href="#md-ref-1"'),2);self.assertIn('href="#md-ref-2"',html)
        self.assertIn('&lt;script&gt;literal code&lt;/script&gt;',html);self.assertNotIn('<script>',html);self.assertFalse(_ImportSource(html).images)
    def test_reference_definition_and_explicit_rejections(self):
        html,_=convert_markdown('[source][a]\n\n[a]: https://example.test/path');self.assertIn('data-logos-citation="true"',html)
        bad=[('<script>alert(1)</script>','raw_html'),('text <b>raw</b>','raw_html'),('![photo](https://example.test/a)','image'),('[bad](javascript:alert(1))','unsafe_link'),('[bad](http://example.test/)','unsafe_link'),('[bad](https://@example.test/)','unsafe_link'),('[bad](#missing)','unresolved_reference'),('Text [^missing]','unresolved_reference'),('[a]: https://example.test/\n\nText','unused_reference'),('[a]: https://example.test/\n[a]: https://example.test/b\n\n[a]','duplicate_reference'),('[^a]: unused\n\nText','unused_footnote'),('[^a]: first\n[^a]: second\n\nText [^a]','duplicate_or_unsupported_footnote'),('| A | B |\n|---|---|\n| x | y | z |','table_shape'),('| A | B |\n|---|---|\n| x |','table_shape'),('| A | B |\n|:---|---:|\n| x | y |','unsupported_attributes'),('3. list','unsupported_attributes'),('# First\n\n###### Sixth','heading_depth'),('# A {#same}\n\n## B {#same}','heading_anchor'),('```python\nprint(1)\n```','fence_language'),('---','unsupported_block'),('x'*8193,'size'),('> '*18+'deep','depth')]
        for source,reason in bad:
            with self.subTest(reason=reason,source=source[:60]):
                with self.assertRaises(MarkdownDiagnostic) as exc:convert_markdown(source)
                self.assertEqual(exc.exception.reason,reason)
