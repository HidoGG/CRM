"""Validación del importador y CV sugerido real en Búsquedas.

- import_candidates.suggested_email: corrección sugerida ("¿Quisiste decir …?").
- import_candidates.warnings_json: avisos de la validación (dominio sin correo,
  casi duplicado…), como lista JSON. Así la revisión sobrevive a recargar.
- job_offers.cv_file_id: el CV real (tabla cv_files) que sugiere la IA.

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-29
"""
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE import_candidates
            ADD COLUMN IF NOT EXISTS suggested_email TEXT,
            ADD COLUMN IF NOT EXISTS warnings_json TEXT
    """)
    op.execute("""
        ALTER TABLE job_offers
            ADD COLUMN IF NOT EXISTS cv_file_id INTEGER REFERENCES cv_files(id) ON DELETE SET NULL
    """)
    # Las ofertas viejas tenían "CV sugeridos" con nombres que no existían.
    op.execute("""
        UPDATE job_offers SET cv_recommended = NULL
        WHERE cv_file_id IS NULL AND cv_recommended IN (
            'CV Petróleo y Gas / Pulling / Torre',
            'CV Automatización e Instrumentación Industrial',
            'CV Mantenimiento Industrial / Hidráulica',
            'CV Operaciones Generales / HSE / Logística'
        )
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE job_offers DROP COLUMN IF EXISTS cv_file_id")
    op.execute("""
        ALTER TABLE import_candidates
            DROP COLUMN IF EXISTS warnings_json,
            DROP COLUMN IF EXISTS suggested_email
    """)
