#!/usr/bin/env python3
"""Verify updated product documents exist on disk, open cleanly as PDFs, and match PostgreSQL references."""
import json
import sys
from pathlib import Path
from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replace_product_documents import get_db_connection, PROJECT_ROOT

def verify(ripl_codes=None):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            if ripl_codes:
                cur.execute(
                    "SELECT ripl_code, name, slug, brochures FROM products WHERE UPPER(ripl_code) = ANY(%s)",
                    ([c.upper() for c in ripl_codes],),
                )
            else:
                cur.execute("SELECT ripl_code, name, slug, brochures FROM products")
            rows = cur.fetchall()
    finally:
        conn.close()

    ok_count = 0
    broken = []
    for rc, name, slug, brochures in rows:
        for b in brochures or []:
            url = (b.get("url") or "").strip()
            if url.startswith("/uploads/"):
                disk_path = PROJECT_ROOT / "public" / url.lstrip("/")
                if not disk_path.exists():
                    broken.append((rc, b.get("name"), url, "File missing on disk"))
                elif disk_path.suffix.lower() == ".pdf":
                    try:
                        pages = len(PdfReader(str(disk_path)).pages)
                        if pages < 1:
                            broken.append((rc, b.get("name"), url, "0-page PDF"))
                        else:
                            ok_count += 1
                            if ripl_codes:
                                print(f"  OK | {rc} | {b.get('name')} | {url} | {pages} pages | {disk_path.stat().st_size:,} bytes")
                    except Exception as e:
                        broken.append((rc, b.get("name"), url, f"Corrupt PDF: {e}"))

    print(f"Verified PDFs: {ok_count} OK, {len(broken)} broken")
    for item in broken[:20]:
        print("  BROKEN:", item)
    return len(broken) == 0

if __name__ == "__main__":
    codes = sys.argv[1].split(",") if len(sys.argv) > 1 and sys.argv[1] else None
    success = verify(codes)
    sys.exit(0 if success else 1)
