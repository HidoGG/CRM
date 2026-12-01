"""Derivaciones en respuestas + empresas con varios dominios.

company_domains: agrupa dominios de una misma empresa (tetratec.com +
onetetra.com = TETRA) para que las reglas "por empresa" (1 mail por día,
empresa que ya rebotó, empresa que ya respondió) cuenten bien.

contacts.derivation_*: la respuesta pidió ir a un portal o escribir a otra
casilla (modules/reply_derivation.py). Es una tarea en "Hoy", no una
respuesta real (reply_kind = 'derivacion', fuera de las métricas).
  derivation_kind:   'portal' | 'email'
  derivation_target: URL o dirección
  derivation_status: 'pendiente' | 'hecha' | 'descartada' | 'ya_contactada'

Datos: SACDE (derivó al portal) y TETRA (derivó a rrhh@onetetra.com, que ya
había recibido 16 mails: "ya contactada, no insistir").

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-01
"""
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS company_domains (
            domain       TEXT PRIMARY KEY,
            company_key  TEXT NOT NULL,
            company_name TEXT,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_company_domains_key ON company_domains (company_key)")
    op.execute("""
        INSERT INTO company_domains (domain, company_key, company_name) VALUES
            ('tetratec.com', 'tetra', 'TETRA'),
            ('onetetra.com', 'tetra', 'TETRA')
        ON CONFLICT (domain) DO NOTHING
    """)
    op.execute("""
        ALTER TABLE contacts
            ADD COLUMN IF NOT EXISTS derivation_kind TEXT,
            ADD COLUMN IF NOT EXISTS derivation_target TEXT,
            ADD COLUMN IF NOT EXISTS derivation_status TEXT,
            ADD COLUMN IF NOT EXISTS derivation_at TIMESTAMPTZ
    """)
    op.execute("""
        UPDATE contacts
        SET reply_kind = 'derivacion',
            derivation_kind = 'portal',
            derivation_target = 'https://www.sacde.com.ar/talento/',
            derivation_status = 'pendiente',
            derivation_at = COALESCE(replied_at, now()),
            portal_url = 'https://www.sacde.com.ar/talento/',
            portal_status = 'pendiente',
            status = 'portal', next_action = 'portal',
            updated_at = now()
        WHERE lower(email) = 'contacto@sacde.com.ar'
    """)
    op.execute("""
        UPDATE contacts
        SET reply_kind = 'derivacion',
            derivation_kind = 'email',
            derivation_target = 'rrhh@onetetra.com',
            derivation_status = 'ya_contactada',
            derivation_at = COALESCE(replied_at, now()),
            alternative_email = 'rrhh@onetetra.com',
            notes = concat_ws(E'\\n', NULLIF(notes, ''),
                'Derivó a rrhh@onetetra.com, que ya había recibido 16 mails: ya contactada, no insistir.'),
            updated_at = now()
        WHERE lower(email) = 'ctumini@tetratec.com'
    """)
    op.execute("""
        UPDATE contacts
        SET status = 'sacar', next_action = 'revisar_manual',
            notes = concat_ws(E'\\n', NULLIF(notes, ''), 'Ya contactada (16 mails): no insistir.'),
            updated_at = now()
        WHERE lower(email) = 'rrhh@onetetra.com'
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE contacts
            DROP COLUMN IF EXISTS derivation_kind,
            DROP COLUMN IF EXISTS derivation_target,
            DROP COLUMN IF EXISTS derivation_status,
            DROP COLUMN IF EXISTS derivation_at
    """)
    op.execute("DROP TABLE IF EXISTS company_domains")
