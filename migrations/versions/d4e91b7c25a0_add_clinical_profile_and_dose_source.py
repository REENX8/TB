"""add clinical profile, treatment phase, dose source and reply receipt

Revision ID: d4e91b7c25a0
Revises: c8f3a6d14e92
Create Date: 2026-08-07 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'd4e91b7c25a0'
down_revision = 'c8f3a6d14e92'
branch_labels = None
depends_on = None


# (table, column, type) — every column is nullable so existing rows are fine.
NEW_COLUMNS = [
    ('patients', 'intensive_days', sa.Integer()),
    ('patients', 'allergies', sa.Text()),
    ('patients', 'comorbidities', sa.String(length=255)),
    ('patients', 'next_appointment', sa.Date()),
    ('medication_doses', 'taken_source', sa.String(length=20)),
    ('medication_doses', 'taken_by', sa.String(length=60)),
    ('symptom_reports', 'reply_seen_at', sa.DateTime()),
]


def _existing_columns(table: str) -> set[str]:
    """Dialect-independent column lookup (works on SQLite and PostgreSQL)."""
    inspector = sa.inspect(op.get_bind())
    return {col['name'] for col in inspector.get_columns(table)}


def upgrade():
    by_table: dict[str, set[str]] = {}
    for table, column, coltype in NEW_COLUMNS:
        if table not in by_table:
            by_table[table] = _existing_columns(table)
        # Idempotent: a partially applied run can be resumed safely.
        if column in by_table[table]:
            continue
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(sa.Column(column, coltype, nullable=True))

    # Existing confirmations predate source tracking; they were all recorded
    # through the patient's QR scan page or by staff, and cannot be told
    # apart retroactively, so they stay NULL ("ไม่ระบุ") rather than guessing.


def downgrade():
    for table, column, _coltype in reversed(NEW_COLUMNS):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_column(column)
