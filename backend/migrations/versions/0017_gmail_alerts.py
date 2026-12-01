"""Búsquedas: ofertas leídas de las alertas de Gmail (sin IA).

job_offers:
- origin: 'internet' (búsqueda con Gemini), 'gmail' (alerta de un portal) o
  'both' (la encontraron las dos; los datos visibles son los de internet).
- gmail_message_id / gmail_label / gmail_url: para el botón "Ver mail".
- keyword_score: coincidencias con palabras clave del perfil (calculado en el
  servidor, sin IA). Solo para las de Gmail.
- ai_evaluated: FALSE = sin nota A–F (no pasó por la IA).

gmail_alert_messages: IDs de mails ya procesados (para no repetirlos). NO se
guarda el contenido del mail.

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-30
"""
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE job_offers
            ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'internet',
            ADD COLUMN IF NOT EXISTS gmail_message_id TEXT,
            ADD COLUMN IF NOT EXISTS gmail_label TEXT,
            ADD COLUMN IF NOT EXISTS gmail_url TEXT,
            ADD COLUMN IF NOT EXISTS keyword_score INTEGER,
            ADD COLUMN IF NOT EXISTS ai_evaluated BOOLEAN NOT NULL DEFAULT TRUE
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS gmail_alert_messages (
            message_id   TEXT PRIMARY KEY,
            portal       TEXT,
            label_name   TEXT,
            mail_date    TIMESTAMPTZ,
            offers_found INTEGER NOT NULL DEFAULT 0,
            processed_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS gmail_alert_messages")
    op.execute("""
        ALTER TABLE job_offers
            DROP COLUMN IF EXISTS ai_evaluated,
            DROP COLUMN IF EXISTS keyword_score,
            DROP COLUMN IF EXISTS gmail_url,
            DROP COLUMN IF EXISTS gmail_label,
            DROP COLUMN IF EXISTS gmail_message_id,
            DROP COLUMN IF EXISTS origin
    """)
