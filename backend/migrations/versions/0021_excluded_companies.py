"""Empresas excluidas + motivo cuando el sistema saca una oferta.

excluded_companies: empresas a las que NO se les manda nada y cuyas ofertas no
se muestran (ej. H&P: proceso avanzado, no hay que escribirles ni ver avisos).
  kind  'nombre'  → se compara con la empresa del contacto / de la oferta
                    (sin acentos ni mayúsculas, por palabras completas).
        'dominio' → se compara con el dominio del mail del contacto y el host
                    del link de la oferta (incluye subdominios).
  value texto normalizado (minúsculas).
  label cómo lo escribió el usuario (para mostrar).

job_offers.auto_reason: por qué el sistema movió la oferta sola
  ('vencida' = el link dio 404 / dice "ya no está disponible",
   'ya_postulado' / 'rechazado' = llegó un mail de la empresa sobre esa
   postulación, 'empresa_excluida'). NULL = la movió el usuario o nadie.

application_mails: mails de confirmación ("recibimos tu postulación") o de
rechazo de los sistemas de empleo conocidos (modules/application_mails.py,
reglas fijas sin IA). Solo se guarda lo extraído (tipo, puesto, empresa,
fecha) y el ID del mensaje, nunca el cuerpo. offer_id = oferta de Búsquedas
que se marcó como postulada / rechazada (se vuelve a buscar en cada búsqueda,
así una oferta que entra después también se marca).

Datos: H&P (Helmerich & Payne, "H&P", hpidc.com).

Como todas las tablas de `public` (0019): RLS activado sin políticas y sin
permisos para anon / authenticated.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-24
"""
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS excluded_companies (
            id         SERIAL PRIMARY KEY,
            kind       TEXT NOT NULL CHECK (kind IN ('nombre', 'dominio')),
            value      TEXT NOT NULL,
            label      TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (kind, value)
        )
    """)
    op.execute("ALTER TABLE excluded_companies ENABLE ROW LEVEL SECURITY")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                REVOKE ALL ON excluded_companies FROM anon;
                REVOKE ALL ON SEQUENCE excluded_companies_id_seq FROM anon;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                REVOKE ALL ON excluded_companies FROM authenticated;
                REVOKE ALL ON SEQUENCE excluded_companies_id_seq FROM authenticated;
            END IF;
        END $$;
    """)
    op.execute("""
        INSERT INTO excluded_companies (kind, value, label) VALUES
            ('nombre', 'helmerich payne', 'Helmerich & Payne'),
            ('nombre', 'h p', 'H&P'),
            ('dominio', 'hpidc.com', 'hpidc.com')
        ON CONFLICT (kind, value) DO NOTHING
    """)
    op.execute("ALTER TABLE job_offers ADD COLUMN IF NOT EXISTS auto_reason TEXT")
    op.execute("""
        CREATE TABLE IF NOT EXISTS application_mails (
            message_id  TEXT PRIMARY KEY,
            -- 'otro' = coincidió con la búsqueda de Gmail pero no es una
            -- postulación: se anota para no volver a pedirlo en cada búsqueda.
            kind        TEXT NOT NULL CHECK (kind IN ('confirmado', 'rechazado', 'otro')),
            title       TEXT NOT NULL DEFAULT '',
            company     TEXT,
            mail_date   TIMESTAMPTZ,
            offer_id    INTEGER,
            matched_at  TIMESTAMPTZ,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("ALTER TABLE application_mails ENABLE ROW LEVEL SECURITY")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                REVOKE ALL ON application_mails FROM anon;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                REVOKE ALL ON application_mails FROM authenticated;
            END IF;
        END $$;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS application_mails")
    op.execute("ALTER TABLE job_offers DROP COLUMN IF EXISTS auto_reason")
    op.execute("DROP TABLE IF EXISTS excluded_companies")
