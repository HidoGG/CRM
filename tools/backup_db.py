"""Respaldo de la base (solo lectura) a archivos locales.

Uso (desde la carpeta CRM, con el venv del backend):
    backend/.venv/Scripts/python.exe tools/backup_db.py

Crea respaldos/<fecha-hora>/ con:
  - <tabla>.json.gz  — todas las filas de cada tabla de `public`.
  - permisos.json    — RLS y permisos de anon/authenticated (para volver atrás).
La carpeta respaldos/ está en .gitignore: tiene datos personales, nunca se sube.
Cada transacción es de SOLO LECTURA (BEGIN READ ONLY): no puede modificar nada.

OJO: nunca usar `SET SESSION ... READ ONLY` (ni ningún SET de sesión) contra el
puerto 6543: es un pool en modo transacción, el ajuste queda pegado a la
conexión y el pool se la presta después al backend de Render, que pasa a fallar
con "read-only transaction" (pasó el 8/12/2026 y tumbó el arranque).
"""
import gzip
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / "backend" / ".env")

import psycopg  # noqa: E402


def main() -> int:
    url = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://")
    if not url:
        print("Falta DATABASE_URL en backend/.env")
        return 1
    out = ROOT / "respaldos" / datetime.now().strftime("%Y-%m-%d_%H%M")
    out.mkdir(parents=True, exist_ok=True)

    with psycopg.connect(url, prepare_threshold=None) as conn:
        conn.read_only = True  # psycopg abre cada transacción con BEGIN READ ONLY
        tables = [r[0] for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")]
        total = 0
        for table in tables:
            cur = conn.execute(f'SELECT * FROM public."{table}"')
            cols = [d.name for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            with gzip.open(out / f"{table}.json.gz", "wt", encoding="utf-8") as f:
                json.dump({"table": table, "columns": cols, "rows": rows}, f,
                          ensure_ascii=False, default=str)
            total += len(rows)
            print(f"  {table}: {len(rows)} filas")

        perms = {
            "rls": [list(r) for r in conn.execute(
                "SELECT tablename, rowsecurity FROM pg_tables WHERE schemaname = 'public'")],
            "grants": [list(r) for r in conn.execute("""
                SELECT grantee, table_name, privilege_type
                FROM information_schema.role_table_grants
                WHERE table_schema = 'public' AND grantee IN ('anon', 'authenticated')""")],
        }
        (out / "permisos.json").write_text(json.dumps(perms, ensure_ascii=False, indent=1),
                                           encoding="utf-8")

    print(f"Listo: {len(tables)} tablas, {total} filas → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
