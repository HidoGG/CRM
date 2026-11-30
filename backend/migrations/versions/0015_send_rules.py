"""Reglas de envío (límite por contacto, recordatorio, tope diario), tipo de
respuesta (real / automática), pausa de Gmail y manejo de rebotes.

- delivery_schedules: max_sends_per_contact, min_days_between_sends,
  daily_limit (NULL = automático según ventana e intervalo) y send_weekdays
  (convención Python: 0 = lunes … 6 = domingo).
- email_jobs: is_reminder (2.º mail) y claimed_at (para liberar jobs que
  quedaron colgados en 'processing'). Nuevo estado 'bounced' (salió y rebotó).
- contacts: reply_kind ('real' | 'auto'), send_counter_reset_at (Reanudar
  reinicia el contador de envíos), bounce_retry_count y last_bounce_message_id
  (un solo reintento ante rebotes temporales, sin procesar dos veces el mismo
  aviso).

Datos:
- reply_kind histórico: 'real' si hay alguna respuesta real registrada en el
  historial (evento email.replied); si no, 'auto' cuando hubo auto-respuesta.
- Rebotes históricos: estaban como 'failed' aunque el mail SÍ salió → 'bounced'.
- Fallos por Gmail desautorizado: nunca salieron → 'cancelled' (no son fallidos).

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-29
"""
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE delivery_schedules
            ADD COLUMN IF NOT EXISTS max_sends_per_contact INTEGER NOT NULL DEFAULT 2,
            ADD COLUMN IF NOT EXISTS min_days_between_sends INTEGER NOT NULL DEFAULT 30,
            ADD COLUMN IF NOT EXISTS daily_limit INTEGER,
            ADD COLUMN IF NOT EXISTS send_weekdays TEXT NOT NULL DEFAULT '0,1,2,3,4,5'
    """)
    op.execute("""
        ALTER TABLE email_jobs
            ADD COLUMN IF NOT EXISTS is_reminder BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ
    """)
    op.execute("""
        ALTER TABLE contacts
            ADD COLUMN IF NOT EXISTS reply_kind TEXT,
            ADD COLUMN IF NOT EXISTS send_counter_reset_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS bounce_retry_count INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS last_bounce_message_id TEXT
    """)

    # reply_kind histórico. Una respuesta real registrada gana siempre: aunque
    # después haya llegado un "fuera de oficina", esa persona ya contestó.
    op.execute("""
        UPDATE contacts c
        SET reply_kind = CASE
            WHEN EXISTS (
                SELECT 1 FROM history h
                WHERE h.event_type = 'email.replied'
                  AND h.entity_type = 'contact'
                  AND h.entity_id = c.id::text
            ) THEN 'real'
            WHEN c.autoreply_reason IS NOT NULL THEN 'auto'
            ELSE 'real'
        END
        WHERE c.replied_at IS NOT NULL AND c.reply_kind IS NULL
    """)

    op.execute("""
        UPDATE email_jobs SET status = 'bounced'
        WHERE status = 'failed' AND sent_at IS NOT NULL
          AND error_message LIKE 'Rebote:%'
    """)
    op.execute("""
        UPDATE email_jobs
        SET status = 'cancelled', error_message = 'Pausa: Gmail desconectado (histórico)'
        WHERE status = 'failed' AND sent_at IS NULL
          AND error_message LIKE 'Gmail no est%autorizado%'
    """)


def downgrade() -> None:
    op.execute("UPDATE email_jobs SET status = 'failed' WHERE status = 'bounced'")
    op.execute("""
        ALTER TABLE contacts
            DROP COLUMN IF EXISTS last_bounce_message_id,
            DROP COLUMN IF EXISTS bounce_retry_count,
            DROP COLUMN IF EXISTS send_counter_reset_at,
            DROP COLUMN IF EXISTS reply_kind
    """)
    op.execute("""
        ALTER TABLE email_jobs
            DROP COLUMN IF EXISTS claimed_at,
            DROP COLUMN IF EXISTS is_reminder
    """)
    op.execute("""
        ALTER TABLE delivery_schedules
            DROP COLUMN IF EXISTS send_weekdays,
            DROP COLUMN IF EXISTS daily_limit,
            DROP COLUMN IF EXISTS min_days_between_sends,
            DROP COLUMN IF EXISTS max_sends_per_contact
    """)
