"""Export all PostgreSQL tables in a schema to a JSON snapshot for safe migration backups."""

import argparse
import json
import os
import sys
from datetime import date, datetime
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import psycopg2
try:
    from config import DATABASE_URL
except ImportError:
    DATABASE_URL = os.getenv("DATABASE_URL", "")


def _json_default(val):
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, Decimal):
        return float(val)
    return str(val)


def backup_schema(schema="public", output_path="backup_neon.json"):
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")

    conn = psycopg2.connect(DATABASE_URL, connect_timeout=15)
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT tablename
        FROM pg_tables
        WHERE schemaname = %s
        ORDER BY tablename
        """,
        (schema,),
    )
    tables = [row[0] for row in cursor.fetchall()]

    snapshot = {
        "schema": schema,
        "exported_at": datetime.utcnow().isoformat() + "Z",
        "tables": {},
    }

    for table in tables:
        cursor.execute(f'SELECT * FROM "{schema}"."{table}"')
        colnames = [desc[0] for desc in cursor.description]
        rows = [dict(zip(colnames, r)) for r in cursor.fetchall()]
        snapshot["tables"][table] = {
            "count": len(rows),
            "columns": colnames,
            "rows": rows,
        }

    conn.close()

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, indent=2, default=_json_default)

    return snapshot


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backup PostgreSQL schema to JSON.")
    parser.add_argument("--schema", default="public")
    parser.add_argument("--output", default="backup_neon.json")
    args = parser.parse_args()

    snap = backup_schema(schema=args.schema, output_path=args.output)
    print(f"Exported schema '{args.schema}' to {args.output}:")
    for tbl, info in snap["tables"].items():
        if info["count"] > 0:
            print(f"  {tbl}: {info['count']} rows (cols: {', '.join(info['columns'])})")
