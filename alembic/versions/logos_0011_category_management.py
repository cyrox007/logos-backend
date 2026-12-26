"""Preserve category addresses and visibility without changing publications."""
from alembic import op
import sqlalchemy as sa

revision = 'logos_0011_category_management'
down_revision = 'logos_0010_editor_roles'
branch_labels = None
depends_on = None

def upgrade():
    op.add_column('categories', sa.Column('is_visible', sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column('categories', sa.Column('sort_order', sa.Integer(), nullable=False, server_default='100'))
    op.add_column('categories', sa.Column('category_version', sa.Integer(), nullable=False, server_default='0'))
    op.create_table('category_slug_aliases',
                    sa.Column('slug', sa.String(255), primary_key=True),
                    sa.Column('category_id', sa.Uuid(), sa.ForeignKey('categories.id', ondelete='RESTRICT'), nullable=False))

def downgrade():
    op.execute('LOCK TABLE categories, category_slug_aliases IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM category_slug_aliases)
      OR EXISTS (SELECT 1 FROM categories WHERE category_version <> 0 OR NOT is_visible OR sort_order <> 100)
      THEN RAISE EXCEPTION 'Cannot remove category management state'; END IF; END $$""")
    op.drop_table('category_slug_aliases')
    for field in ('category_version', 'sort_order', 'is_visible'):
        op.drop_column('categories', field)
