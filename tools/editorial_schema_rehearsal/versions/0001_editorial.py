"""Isolated test branch using the same DDL as the application's migration."""
from pathlib import Path
from runpy import run_path

revision = "logos_0001_editorial"
down_revision = None
branch_labels = None
depends_on = None

migration = run_path(str(Path(__file__).resolve().parents[3] / "alembic/versions/logos_0001_editorial.py"))
upgrade = migration["upgrade"]
downgrade = migration["downgrade"]
