"""Fecha de postulación aproximada.

job_offers.applied_before: TRUE = no se sabe el día exacto; applied_at es el
límite («Postulado antes del 27/11/2026»). FALSE = applied_at es la fecha real.
Solo una columna nueva en una tabla que ya tiene RLS (0019).

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-27
"""
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE job_offers ADD COLUMN IF NOT EXISTS applied_before BOOLEAN NOT NULL DEFAULT FALSE")


def downgrade() -> None:
    op.execute("ALTER TABLE job_offers DROP COLUMN IF EXISTS applied_before")
