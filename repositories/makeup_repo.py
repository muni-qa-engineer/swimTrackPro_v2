"""Normalized make-up credits and reschedule requests repository."""

from core.db import get_db


def list_requests_for_trainer(trainer_username):
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT mr.id, mr.credit_id, mr.booking_id, mr.original_date, mr.requested_date,
                   mr.status, mr.requested_by, mr.approved_by, mr.decision_notes, mr.created_at,
                   s.student_name, a.owner_name, a.phone, b.session_time, b.location_snapshot, b.booking_code
            FROM makeup_requests mr
            JOIN bookings b ON b.id = mr.booking_id
            JOIN students s ON s.id = b.student_id
            JOIN accounts a ON a.id = b.account_id
            WHERE LOWER(b.trainer_username) = LOWER(%s)
            ORDER BY CASE WHEN mr.status = 'pending' THEN 0 ELSE 1 END, mr.created_at DESC
            """,
            (trainer_username,),
        )
        return [
            {
                "id": r[0],
                "credit_id": r[1],
                "booking_id": r[2],
                "original_date": r[3].strftime("%Y-%m-%d") if hasattr(r[3], "strftime") else str(r[3]),
                "requested_date": r[4].strftime("%Y-%m-%d") if hasattr(r[4], "strftime") else str(r[4]),
                "status": r[5],
                "requested_by": r[6] or "",
                "approved_by": r[7] or "",
                "decision_notes": r[8] or "",
                "created_at": r[9].strftime("%Y-%m-%d %H:%M") if r[9] else "",
                "student_name": r[10],
                "owner_name": r[11],
                "owner_phone": r[12],
                "time": r[13],
                "location": r[14],
                "booking_code": r[15] or "",
            }
            for r in cur.fetchall()
        ]


def list_requests_for_admin():
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT mr.id, mr.credit_id, mr.booking_id, mr.original_date, mr.requested_date,
                   mr.status, mr.requested_by, mr.approved_by, mr.decision_notes, mr.created_at,
                   s.student_name, a.owner_name, a.phone, b.session_time, b.location_snapshot,
                   b.booking_code, b.trainer_username
            FROM makeup_requests mr
            JOIN bookings b ON b.id = mr.booking_id
            JOIN students s ON s.id = b.student_id
            JOIN accounts a ON a.id = b.account_id
            ORDER BY CASE WHEN mr.status = 'pending' THEN 0 ELSE 1 END, mr.created_at DESC
            """
        )
        return [
            {
                "id": r[0],
                "credit_id": r[1],
                "booking_id": r[2],
                "original_date": r[3].strftime("%Y-%m-%d") if hasattr(r[3], "strftime") else str(r[3]),
                "requested_date": r[4].strftime("%Y-%m-%d") if hasattr(r[4], "strftime") else str(r[4]),
                "status": r[5],
                "requested_by": r[6] or "",
                "approved_by": r[7] or "",
                "decision_notes": r[8] or "",
                "created_at": r[9].strftime("%Y-%m-%d %H:%M") if r[9] else "",
                "student_name": r[10],
                "owner_name": r[11],
                "owner_phone": r[12],
                "time": r[13],
                "location": r[14],
                "booking_code": r[15] or "",
                "trainer_username": r[16] or "",
            }
            for r in cur.fetchall()
        ]
