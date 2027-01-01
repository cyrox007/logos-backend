from unittest import TestCase

from components.editor_entry import DEFAULT_EDITOR_ENTRY, validate_editor_entry, entry_candidate


class EditorEntryConfiguration(TestCase):
    def test_default_and_custom_single_segment(self):
        self.assertEqual(validate_editor_entry(), DEFAULT_EDITOR_ENTRY)
        self.assertEqual(validate_editor_entry('/workspace-fixture'), '/workspace-fixture')
        self.assertEqual(validate_editor_entry('/' + 'a' * 64), '/' + 'a' * 64)

    def test_rejects_reserved_ambiguous_and_unsafe_paths(self):
        values = ('', '/', '/ab', '/editor/', '/nested/path', '/EDITOR', '/a%2fb',
                  '//example.invalid', 'https://example.invalid', '/workspace?q=x',
                  '/workspace#qr', '/workspace\n', '/workspace\\', '/' + 'a' * 65,
                  '/catalog', '/api', '/static', '/assets', '/js', '/docs', '/auth', '/logos-editor-assets',
                  '/materials', '/lecture', '/authors', '/projects', '/works',
                  '/sources', '/info', '/dictionary', '/robots', '/sitemap')
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValueError) as caught:
                validate_editor_entry(value)
            self.assertNotIn(repr(value), str(caught.exception))
        with self.assertRaises(ValueError):
            validate_editor_entry('/custom-static', static_url='/custom-static/images')

    def test_candidate_exact_existing_html_routes_only(self):
        root='/workspace-fixture'
        uid='5b82b7bf-0463-4f27-9c38-31cffc8dfcc0'
        for suffix in ('','/','/categories','/settings','/collections','/drafts/'+uid,'/drafts/'+uid+'/'):
            self.assertEqual(entry_candidate(root+suffix),root)
        for value in (root+'//',root+'/settings//',root+'/drafts/invalid',root+'/drafts/'+'-'*36,root+'/admin',
                      '/catalog/settings','/api/editor','/auth/login','/js','/assets','/logos-editor-assets/settings','/custom-static/settings',
                      '/workspace%2fsettings','/workspace-fixture?x=1'):
            self.assertIsNone(entry_candidate(value,static_url='/custom-static'),value)
