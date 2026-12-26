"""Verificación de la nota de las ofertas de Búsquedas.

job_offers.verified_at: cuándo se verificó la nota buscando el aviso puntual
  en Google (job_search.research_offer: «Buscar» lo hace solo con las A/B
  nuevas, o el usuario con «Volver a evaluar» → Aplicar). NULL = sin verificar.
job_offers.verify_note: por qué no se pudo verificar en «Buscar»
  ('tope', 'limite_gemini', 'no_encontrado', 'error'); NULL si se verificó o
  si nunca se intentó.

Solo columnas nuevas en una tabla que ya tiene RLS (0019): no cambia permisos.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-26
"""
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE job_offers ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ")
    op.execute("ALTER TABLE job_offers ADD COLUMN IF NOT EXISTS verify_note TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE job_offers DROP COLUMN IF EXISTS verify_note")
    op.execute("ALTER TABLE job_offers DROP COLUMN IF EXISTS verified_at")
