"""Canonical public taxonomy, fail closed for broken ancestry without recursion."""
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from components.editorial_categories import public_category_rows


class PublicRubricVisibility(unittest.TestCase):
    def test_inherited_visibility_and_stable_sort_order(self):
        root, child, leaf, absent, orphan, orphan_leaf, cycle_a, cycle_b = [uuid4() for _ in range(8)]
        # Database already applies direct visibility and ordering. The parent
        # of the orphan is absent (hidden); cycles cannot be publicly rooted.
        ordered=[
            {'id':leaf,'parent_id':child},
            {'id':orphan_leaf,'parent_id':orphan},
            {'id':root,'parent_id':None},
            {'id':cycle_a,'parent_id':cycle_b},
            {'id':child,'parent_id':root},
            {'id':orphan,'parent_id':absent},
            {'id':cycle_b,'parent_id':cycle_a},
        ]
        db=Mock();db.execute.return_value.mappings.return_value.all.return_value=ordered
        self.assertEqual(public_category_rows(db),[ordered[0],ordered[2],ordered[4]])
        db.execute.assert_called_once()

    def test_size_bound_is_not_silently_truncated(self):
        db=Mock();db.execute.return_value.mappings.return_value.all.return_value=[
            {'id':uuid4(),'parent_id':None},{'id':uuid4(),'parent_id':None}]
        with patch('components.editorial_categories.CATEGORY_LIMIT',1):
            self.assertIsNone(public_category_rows(db))
