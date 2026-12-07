"""Repository for trainers/coaches, reviews, availability slots, and favorites."""

from core.cache import get_cached, invalidate_cache
from core.db import get_db


def list_approved_coaches():
    def _load():
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.username, t.name, t.experience, t.qualification, t.currently_working,
                       t.residence_location, t.rating, t.phone, t.email, t.whatsapp,
                       t.available_slots, t.photos, t.id_number, t.id_proof_file,
                       t.profile_pic_url, t.training_locations, t.bio, t.specialties,
                       COALESCE(bs.student_count, 0) AS student_count,
                       COALESCE(cfs.review_count, 0) AS review_count,
                       cfs.avg_rating AS cf_avg_rating
                FROM trainers t
                LEFT JOIN (
                    SELECT LOWER(trainer_username) AS t_user,
                           COUNT(DISTINCT CASE WHEN payment_status != 'unconfirmed' THEN student_id END) AS student_count
                    FROM bookings
                    GROUP BY LOWER(trainer_username)
                ) bs ON bs.t_user = LOWER(t.username)
                LEFT JOIN (
                    SELECT LOWER(trainer_username) AS t_user,
                           COUNT(*) AS review_count,
                           ROUND(AVG(rating)::numeric, 2) AS avg_rating
                    FROM coach_feedback
                    GROUP BY LOWER(trainer_username)
                ) cfs ON cfs.t_user = LOWER(t.username)
                WHERE t.is_approved = TRUE AND COALESCE(t.is_blocked, FALSE) = FALSE
                ORDER BY t.rating DESC, t.name ASC
                """
            )
            rows = cur.fetchall()

            public_stats = {}
            if any(int(r[19] or 0) == 0 for r in rows):
                try:
                    cur.execute(
                        """
                        SELECT LOWER(trainer_username), COUNT(*), ROUND(AVG(rating)::numeric, 2)
                        FROM public.coach_feedback
                        GROUP BY LOWER(trainer_username)
                        """
                    )
                    for pu, pcnt, pavg in cur.fetchall():
                        if pu:
                            public_stats[pu.strip()] = (int(pcnt or 0), float(pavg) if pavg is not None else None)
                except Exception:
                    conn.rollback()

            coaches = []
            for r in rows:
                photos = [p.strip() for p in (r[11] or "").split(",") if p.strip()]
                u_key = (r[0] or "").strip().lower()
                rev_cnt = int(r[19] or 0)
                cf_avg = float(r[20]) if r[20] is not None else None
                if rev_cnt == 0 and u_key in public_stats:
                    rev_cnt, pub_avg = public_stats[u_key]
                    if pub_avg is not None:
                        cf_avg = pub_avg
                rating_val = cf_avg if (rev_cnt > 0 and cf_avg is not None) else (float(r[6]) if r[6] is not None else 5.0)
                coaches.append({
                    "username": r[0],
                    "name": r[1],
                    "experience": r[2] or "N/A",
                    "qualification": r[3] or "N/A",
                    "currently_working": r[4] or "N/A",
                    "residence_location": r[5] or "N/A",
                    "rating": rating_val,
                    "phone": r[7] or "",
                    "email": r[8] or "",
                    "whatsapp": r[9] or "",
                    "available_slots": r[10] or "[]",
                    "photos": photos,
                    "id_number": r[12] or "",
                    "id_proof_file": r[13] or "",
                    "profile_pic": r[14] or "",
                    "training_locations": r[15] or "",
                    "bio": r[16] or "",
                    "specialties": r[17] or "",
                    "student_count": int(r[18] or 0),
                    "review_count": rev_cnt,
                })
            return coaches

    return get_cached("coaches:approved", 60, _load)


def get_trainer_by_username(username):
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM trainers WHERE LOWER(username) = LOWER(%s)", ((username or "").strip(),))
        row = cur.fetchone()
        if not row:
            return None
        cols = [d[0] for d in cur.description]
        d = dict(zip(cols, row))
        # Expose legacy 'password' alias cleanly for backward checks if needed
        d.setdefault("password", d.get("password_hash", ""))
        return d


def resolve_canonical_username(username):
    """Return exact-case trainers.username primary key (case-insensitive lookup), or None."""
    raw = (username or "").strip()
    if not raw:
        return None
    coach = get_trainer_by_username(raw)
    return coach["username"] if coach else None


def get_trainer_map():
    coaches = list_approved_coaches()
    if coaches:
        return {c["username"].lower().strip(): c["name"] for c in coaches}
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("SELECT username, name FROM trainers")
        return {r[0].lower().strip(): r[1] for r in cur.fetchall() if r[0]}


def update_trainer_slots(username, slots_json):
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE trainers SET available_slots = %s, updated_at = CURRENT_TIMESTAMP WHERE LOWER(username) = LOWER(%s)",
            (slots_json, username),
        )
        conn.commit()
    invalidate_cache("coaches:")


def get_recent_reviews(limit=12):
    def _load():
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COALESCE(NULLIF(TRIM(a.owner_name), ''), 'Swimmer') AS guest_name,
                       cf.rating, cf.comment,
                       COALESCE(NULLIF(TRIM(t.name), ''), cf.trainer_username, 'Coach') AS coach_name,
                       cf.created_at
                FROM coach_feedback cf
                LEFT JOIN accounts a ON a.id = cf.account_id
                LEFT JOIN trainers t ON LOWER(t.username) = LOWER(cf.trainer_username)
                ORDER BY cf.created_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            rows = cur.fetchall()
            if not rows:
                try:
                    cur.execute(
                        """
                        SELECT COALESCE(NULLIF(TRIM(c.guest_name), ''), 'Swimmer') AS guest_name,
                               c.rating, c.comment,
                               COALESCE(NULLIF(TRIM(t.name), ''), c.trainer_username, 'Coach') AS coach_name,
                               c.created_at
                        FROM public.coach_feedback c
                        LEFT JOIN trainers t ON LOWER(t.username) = LOWER(c.trainer_username)
                        ORDER BY c.created_at DESC
                        LIMIT %s
                        """,
                        (limit,),
                    )
                    rows = cur.fetchall()
                except Exception:
                    conn.rollback()
                    rows = []
            return [
                {
                    "guest_name": (r[0] or "Swimmer").strip().split(" ")[0],
                    "rating": r[1],
                    "comment": (r[2] or "").strip() or "Great coaching experience at SwimTrackPro!",
                    "coach_name": r[3],
                    "created_at": r[4],
                }
                for r in rows
            ]

    return get_cached("reviews:recent", 60, _load)
