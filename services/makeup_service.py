"""Make-up credit helpers backed by the pooled PostgreSQL connection."""

from core.db import get_db


def has_makeup_credit(booking_id, original_date):
    """Return True if a make-up credit already exists for this booking/date."""
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1
            FROM makeup_credits
            WHERE booking_id = %s
              AND original_date = %s
            LIMIT 1
            """,
            (str(booking_id), original_date),
        )
        return cur.fetchone() is not None


def create_makeup_credit(booking_id, original_date, notes="Skipped session"):
    """Create a make-up credit for a skipped class if not already created."""
    if has_makeup_credit(booking_id, original_date):
        return False

    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO makeup_credits (booking_id, original_date, status, notes)
            VALUES (%s, %s, 'available', %s)
            """,
            (str(booking_id), original_date, notes),
        )
        conn.commit()
    return True


def get_available_makeup_credits(booking_id):
    """Return all available make-up credits for a booking."""
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, original_date, notes, created_at
            FROM makeup_credits
            WHERE booking_id = %s
              AND status = 'available'
            ORDER BY original_date
            """,
            (str(booking_id),),
        )
        rows = cur.fetchall()

    return [
        {
            "id": row[0],
            "original_date": str(row[1]),
            "notes": row[2] or "",
            "created_at": str(row[3]) if row[3] else "",
        }
        for row in rows
    ]
