"""add line_recipients and symptom ticket_code

Revision ID: c8f3a6d14e92
Revises: b7d2e51c0a44
Create Date: 2026-06-13 01:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c8f3a6d14e92'
down_revision = 'b7d2e51c0a44'
branch_labels = None
depends_on = None


def upgrade():
    # Inspector-based checks keep this idempotent on both PostgreSQL and
    # SQLite (information_schema / pg_indexes exist only on PostgreSQL).
    inspector = sa.inspect(op.get_bind())

    # Idempotent: skip if table already exists (handles interrupted prior runs)
    table_exists = 'line_recipients' in inspector.get_table_names()
    if not table_exists:
        op.create_table('line_recipients',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('line_user_id', sa.String(length=64), nullable=False),
        sa.Column('display_name', sa.String(length=120), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('registered_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('line_user_id')
        )

    col_exists = 'ticket_code' in {
        col['name'] for col in inspector.get_columns('symptom_reports')
    }
    if not col_exists:
        with op.batch_alter_table('symptom_reports', schema=None) as batch_op:
            batch_op.add_column(sa.Column('ticket_code', sa.String(length=8), nullable=True))

    idx_exists = 'ix_symptom_ticket' in {
        idx['name'] for idx in inspector.get_indexes('symptom_reports')
    }
    if not idx_exists:
        with op.batch_alter_table('symptom_reports', schema=None) as batch_op:
            batch_op.create_index('ix_symptom_ticket', ['ticket_code'], unique=False)


def downgrade():
    with op.batch_alter_table('symptom_reports', schema=None) as batch_op:
        batch_op.drop_index('ix_symptom_ticket')
        batch_op.drop_column('ticket_code')

    op.drop_table('line_recipients')
