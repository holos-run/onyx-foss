"""add note to search_doc

Revision ID: 3c1f0a7be942
Revises: 6fb778103ec0
Create Date: 2026-12-24 00:50:00.000000

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "3c1f0a7be942"
down_revision = "6fb778103ec0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("search_doc", sa.Column("note", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("search_doc", "note")
