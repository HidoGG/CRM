"""Cerrar la base a la API pública de Supabase (anon / authenticated).

Hasta acá las 21 tablas de `public` tenían RLS apagado y los roles `anon` y
`authenticated` con permiso total. Con la "anon key" (que la web necesita para
el login y que es pública por diseño) cualquiera podía leer y modificar todo
por la API REST de Supabase, incluido el permiso de Gmail cifrado.

El backend y pg_cron entran como `postgres` (dueño de las tablas, BYPASSRLS):
nada de esto los afecta. La web nunca lee la base directo: todo pasa por el
backend.

- RLS activado en todas las tablas de `public`, SIN políticas = nadie entra
  por la API pública.
- Se quitan los permisos de anon/authenticated sobre tablas, secuencias y
  funciones de `public`, y los permisos por defecto para tablas futuras.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-08
"""
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$
        DECLARE t record;
        BEGIN
            FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
                EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t.tablename);
            END LOOP;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon;
                REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon;
                REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM anon;
                ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon;
                ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon;
                ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM anon;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                REVOKE ALL ON ALL TABLES IN SCHEMA public FROM authenticated;
                REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM authenticated;
                REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM authenticated;
                ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM authenticated;
                ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM authenticated;
                ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM authenticated;
            END IF;
        END $$;
    """)


def downgrade() -> None:
    # Solo se apaga RLS; los permisos a anon/authenticated NO se devuelven
    # (volver a abrir la base tiene que ser una decisión explícita).
    op.execute("""
        DO $$
        DECLARE t record;
        BEGIN
            FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
                EXECUTE format('ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY', t.tablename);
            END LOOP;
        END $$;
    """)
