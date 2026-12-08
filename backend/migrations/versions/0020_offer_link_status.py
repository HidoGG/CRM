"""Estado del link de cada oferta y link del mail aparte.

job_offers:
  link_status      'confirmado' | 'sin_confirmar' | 'vencido' (NULL = oferta de Gmail,
                   cuyo link no se revisa: el servidor no abre links de los mails).
  link_note        por qué (texto corto para la tarjeta).
  link_checked_at  cuándo se revisó.
  url_previous     link que se sacó del botón "Ver aviso" por vencido o genérico
                   (portada/listado). Nunca se borra: sirve para volver atrás.
  mail_link        link del aviso que vino en el mail cuando la oferta también
                   llegó por internet (origin='both'). Solo para mostrar, nunca
                   va a la IA.

status 'archived' (= archivada): oferta sacada de la lista por el sistema
(ej. notas D/F viejas). Distinta de 'dismissed' (la descartó el usuario).

Sin cambios de datos: la limpieza de los links ya guardados es un script
aparte (tools/clean_offer_links.py) que primero muestra qué cambiaría.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-08
"""
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE job_offers
            ADD COLUMN IF NOT EXISTS link_status TEXT,
            ADD COLUMN IF NOT EXISTS link_note TEXT,
            ADD COLUMN IF NOT EXISTS link_checked_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS url_previous TEXT,
            ADD COLUMN IF NOT EXISTS mail_link TEXT;
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE job_offers
            DROP COLUMN IF EXISTS link_status,
            DROP COLUMN IF EXISTS link_note,
            DROP COLUMN IF EXISTS link_checked_at,
            DROP COLUMN IF EXISTS url_previous,
            DROP COLUMN IF EXISTS mail_link;
    """)
