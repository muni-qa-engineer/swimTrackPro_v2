"""Repository for trainers/coaches, reviews, availability slots, locations, and favorites."""

from core.cache import get_cached, invalidate_cache
from core.config import Config
from core.db import get_db

_ENSURED_SCHEMAS = set()


def ensure_trainer_availability_schema():
    """Ensure trainers.is_active and trainer_locations exist and backfill existing coaches."""
    schema_key = (Config.DB_SCHEMA or "stp_v2").strip()
    if schema_key in _ENSURED_SCHEMAS:
        return
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("ALTER TABLE trainers ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS trainer_locations (
                id SERIAL PRIMARY KEY,
                trainer_username TEXT NOT NULL REFERENCES trainers(username) ON DELETE CASCADE ON UPDATE CASCADE,
                location_name TEXT NOT NULL,
                is_active BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_trainer_locations_user_loc "
            "ON trainer_locations (LOWER(trainer_username), LOWER(TRIM(location_name)))"
        )
        # Seed initial active location for any existing trainer with a location and no trainer_locations rows
        cur.execute(
            """
            SELECT t.username, COALESCE(t.residence_location, ''), COALESCE(t.training_locations, '')
            FROM trainers t
            WHERE NOT EXISTS (
                SELECT 1 FROM trainer_locations tl WHERE LOWER(tl.trainer_username) = LOWER(t.username)
            )
            """
        )
        for uname, res_loc, train_locs in cur.fetchall():
            _seed_locations_for_row(cur, uname, res_loc, train_locs)
        conn.commit()
    _ENSURED_SCHEMAS.add(schema_key)


def _seed_locations_for_row(cur, username, residence_location, training_locations):
    candidates = []
    res = (residence_location or "").strip()
    if res:
        candidates.append(res)
    tl_raw = (training_locations or "").strip()
    if tl_raw and tl_raw.lower() != res.lower():
        if res and res.lower() in tl_raw.lower():
            # Strip full residence_location first so a comma inside it (e.g. "Vijayawada, Andhra Pradesh") isn't split
            idx_pos = tl_raw.lower().find(res.lower())
            tl_raw = (tl_raw[:idx_pos] + tl_raw[idx_pos + len(res):]).strip(" ,")
        for token in tl_raw.split(","):
            cleaned = token.strip()
            if cleaned and cleaned.lower() not in {c.lower() for c in candidates}:
                candidates.append(cleaned)
    for idx, loc in enumerate(candidates):
        cur.execute(
            """
            INSERT INTO trainer_locations (trainer_username, location_name, is_active)
            VALUES (%s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (username, loc, idx == 0),
        )


def _sync_training_locations_summary(cur, trainer_username):
    cur.execute(
        """
        SELECT location_name
        FROM trainer_locations
        WHERE LOWER(trainer_username) = LOWER(%s)
        ORDER BY is_active DESC, id ASC
        """,
        (trainer_username,),
    )
    names = [r[0].strip() for r in cur.fetchall() if r[0] and r[0].strip()]
    cur.execute(
        "UPDATE trainers SET training_locations = %s, updated_at = CURRENT_TIMESTAMP WHERE LOWER(username) = LOWER(%s)",
        (", ".join(names), trainer_username),
    )


def ensure_trainer_locations_seeded(trainer_username, cur=None):
    """Ensure a trainer has initial location rows seeded from residence_location if empty."""
    ensure_trainer_availability_schema()
    own_conn = cur is None
    conn = get_db() if own_conn else None
    cursor = conn.cursor() if own_conn else cur
    try:
        cursor.execute(
            "SELECT username, COALESCE(residence_location, ''), COALESCE(training_locations, '') "
            "FROM trainers WHERE LOWER(username) = LOWER(%s)",
            ((trainer_username or "").strip(),),
        )
        t_row = cursor.fetchone()
        if not t_row:
            return []
        canonical_user, res_loc, train_locs = t_row
        cursor.execute(
            "SELECT id, location_name, is_active FROM trainer_locations "
            "WHERE LOWER(trainer_username) = LOWER(%s) ORDER BY is_active DESC, id ASC",
            (canonical_user,),
        )
        rows = cursor.fetchall()
        if not rows and ((res_loc or "").strip() or (train_locs or "").strip()):
            _seed_locations_for_row(cursor, canonical_user, res_loc, train_locs)
            _sync_training_locations_summary(cursor, canonical_user)
            cursor.execute(
                "SELECT id, location_name, is_active FROM trainer_locations "
                "WHERE LOWER(trainer_username) = LOWER(%s) ORDER BY is_active DESC, id ASC",
                (canonical_user,),
            )
            rows = cursor.fetchall()
        if own_conn:
            conn.commit()
        return [{"id": r[0], "location_name": r[1], "is_active": bool(r[2])} for r in rows]
    finally:
        if own_conn:
            cursor.close()


def get_trainer_locations(trainer_username):
    """Return all saved coaching locations for a trainer with active/inactive state."""
    return ensure_trainer_locations_seeded(trainer_username)


def get_active_location_name(trainer_username):
    """Return the single active coaching location for a trainer, or None."""
    locs = get_trainer_locations(trainer_username)
    for loc in locs:
        if loc["is_active"]:
            return loc["location_name"]
    return None


def add_trainer_location(trainer_username, location_name):
    """Add a coaching location. Defaults to Active only if no active location exists; otherwise Inactive."""
    ensure_trainer_availability_schema()
    loc_clean = (location_name or "").strip()
    if not loc_clean:
        return False, "Please enter a valid coaching location.", None, 400
    if len(loc_clean) > 120:
        return False, "Location name must be 120 characters or fewer.", None, 400

    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT username, COALESCE(is_approved, FALSE) FROM trainers WHERE LOWER(username) = LOWER(%s)",
            ((trainer_username or "").strip(),),
        )
        t_row = cur.fetchone()
        if not t_row:
            return False, "Coach account not found.", None, 404
        canonical_user = t_row[0]

        existing = ensure_trainer_locations_seeded(canonical_user, cur=cur)
        if any(item["location_name"].strip().lower() == loc_clean.lower() for item in existing):
            return False, f"Location '{loc_clean}' is already added.", None, 400

        has_active = any(item["is_active"] for item in existing)
        make_active = not has_active

        cur.execute(
            """
            INSERT INTO trainer_locations (trainer_username, location_name, is_active)
            VALUES (%s, %s, %s)
            RETURNING id, location_name, is_active
            """,
            (canonical_user, loc_clean, make_active),
        )
        new_row = cur.fetchone()
        _sync_training_locations_summary(cur, canonical_user)
        conn.commit()

    invalidate_cache("coaches:")
    locs = get_trainer_locations(canonical_user)
    status_label = "Active" if new_row[2] else "Inactive"
    return (
        True,
        f"Location '{new_row[1]}' added ({status_label}).",
        {"location": {"id": new_row[0], "location_name": new_row[1], "is_active": bool(new_row[2])}, "locations": locs},
        200,
    )


def toggle_trainer_location(trainer_username, location_id, target_active=None):
    """Toggle a coaching location Active/Inactive, keeping 1 active location at a time when Coach is Active."""
    ensure_trainer_availability_schema()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT username, COALESCE(is_active, TRUE) FROM trainers WHERE LOWER(username) = LOWER(%s)",
            ((trainer_username or "").strip(),),
        )
        t_row = cur.fetchone()
        if not t_row:
            return False, "Coach account not found.", None, 404
        canonical_user, coach_is_active = t_row[0], bool(t_row[1])

        cur.execute(
            "SELECT id, location_name, is_active FROM trainer_locations WHERE id = %s AND LOWER(trainer_username) = LOWER(%s)",
            (int(location_id), canonical_user),
        )
        loc_row = cur.fetchone()
        if not loc_row:
            return False, "Coaching location not found.", None, 404

        loc_name = loc_row[1]
        currently_active = bool(loc_row[2])
        desired_active = (not currently_active) if target_active is None else bool(target_active)

        if desired_active:
            cur.execute(
                """
                UPDATE trainer_locations
                SET is_active = (id = %s), updated_at = CURRENT_TIMESTAMP
                WHERE LOWER(trainer_username) = LOWER(%s)
                """,
                (int(location_id), canonical_user),
            )
            msg = f"Active coaching location switched to '{loc_name}'."
        else:
            if currently_active and coach_is_active:
                return (
                    False,
                    "At least one coaching location must remain active while coach availability is Active. Switch another location to Active, or set coach availability to Inactive first.",
                    None,
                    400,
                )
            cur.execute(
                "UPDATE trainer_locations SET is_active = FALSE, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
                (int(location_id),),
            )
            msg = f"Location '{loc_name}' marked as Inactive."

        _sync_training_locations_summary(cur, canonical_user)
        conn.commit()

    invalidate_cache("coaches:")
    locs = get_trainer_locations(canonical_user)
    return True, msg, {"locations": locs, "active_location": get_active_location_name(canonical_user)}, 200


def delete_trainer_location(trainer_username, location_id):
    """Remove a coaching location, preventing removal of the active location while Coach is Active."""
    ensure_trainer_availability_schema()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT username, COALESCE(is_active, TRUE) FROM trainers WHERE LOWER(username) = LOWER(%s)",
            ((trainer_username or "").strip(),),
        )
        t_row = cur.fetchone()
        if not t_row:
            return False, "Coach account not found.", None, 404
        canonical_user, coach_is_active = t_row[0], bool(t_row[1])

        cur.execute(
            "SELECT id, location_name, is_active FROM trainer_locations WHERE id = %s AND LOWER(trainer_username) = LOWER(%s)",
            (int(location_id), canonical_user),
        )
        loc_row = cur.fetchone()
        if not loc_row:
            return False, "Coaching location not found.", None, 404

        if bool(loc_row[2]) and coach_is_active:
            return (
                False,
                "Cannot remove the active coaching location while coach availability is Active. Activate another location first or set coach status to Inactive.",
                None,
                400,
            )

        cur.execute("DELETE FROM trainer_locations WHERE id = %s", (int(location_id),))
        _sync_training_locations_summary(cur, canonical_user)
        conn.commit()

    invalidate_cache("coaches:")
    locs = get_trainer_locations(canonical_user)
    return True, f"Location '{loc_row[1]}' removed.", {"locations": locs, "active_location": get_active_location_name(canonical_user)}, 200


def set_trainer_availability(trainer_username, is_active):
    """Set coach availability status (Active/Inactive), enforcing >=1 active location when Active."""
    ensure_trainer_availability_schema()
    desired = bool(is_active)
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT username FROM trainers WHERE LOWER(username) = LOWER(%s)",
            ((trainer_username or "").strip(),),
        )
        t_row = cur.fetchone()
        if not t_row:
            return False, "Coach account not found.", None, 404
        canonical_user = t_row[0]

        locs = ensure_trainer_locations_seeded(canonical_user, cur=cur)
        if desired and not any(item["is_active"] for item in locs):
            conn.commit()
            return (
                False,
                "At least one coaching location must be active before setting coach availability to Active.",
                None,
                400,
            )

        cur.execute(
            "UPDATE trainers SET is_active = %s, updated_at = CURRENT_TIMESTAMP WHERE LOWER(username) = LOWER(%s)",
            (desired, canonical_user),
        )
        conn.commit()

    invalidate_cache("coaches:")
    state_label = "Active" if desired else "Inactive"
    return True, f"Coach availability updated to {state_label}.", {"is_active": desired}, 200


def list_approved_coaches(include_inactive=False):
    ensure_trainer_availability_schema()
    cache_key = "coaches:approved_all" if include_inactive else "coaches:approved"

    def _load():
        conn = get_db()
        with conn.cursor() as cur:
            visibility_filter = (
                ""
                if include_inactive
                else "AND COALESCE(t.is_active, TRUE) = TRUE AND COALESCE(t.public_profile_visible, TRUE) = TRUE"
            )
            cur.execute(
                f"""
                SELECT t.username, t.name, t.experience, t.qualification, t.currently_working,
                       t.residence_location, t.rating, t.phone, t.email, t.whatsapp,
                       t.available_slots, t.photos, t.id_number, t.id_proof_file,
                       t.profile_pic_url, t.training_locations, t.bio, t.specialties,
                       COALESCE(bs.student_count, 0) AS student_count,
                       COALESCE(cfs.review_count, 0) AS review_count,
                       cfs.avg_rating AS cf_avg_rating,
                       COALESCE(t.is_active, TRUE) AS is_active,
                       COALESCE(t.public_profile_visible, TRUE) AS public_profile_visible,
                       COALESCE(
                           NULLIF(TRIM(al.active_location), ''),
                           NULLIF(TRIM(t.residence_location), ''),
                           'N/A'
                       ) AS active_location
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
                LEFT JOIN (
                    SELECT DISTINCT ON (LOWER(trainer_username))
                           LOWER(trainer_username) AS t_user,
                           location_name AS active_location
                    FROM trainer_locations
                    WHERE is_active = TRUE
                    ORDER BY LOWER(trainer_username), id ASC
                ) al ON al.t_user = LOWER(t.username)
                WHERE t.is_approved = TRUE AND COALESCE(t.is_blocked, FALSE) = FALSE {visibility_filter}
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
                    "is_active": bool(r[21]),
                    "public_profile_visible": bool(r[22]),
                    "active_location": r[23] or (r[5] or "N/A"),
                })
            return coaches

    return get_cached(cache_key, 60, _load)


def get_trainer_by_username(username):
    ensure_trainer_availability_schema()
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
        d["is_active"] = True if d.get("is_active") is None else bool(d["is_active"])
        locs = ensure_trainer_locations_seeded(d["username"], cur=cur)
        conn.commit()
        d["locations"] = locs
        d["active_location"] = next((l["location_name"] for l in locs if l["is_active"]), d.get("residence_location") or "")
        return d


def resolve_canonical_username(username):
    """Return exact-case trainers.username primary key (case-insensitive lookup), or None."""
    raw = (username or "").strip()
    if not raw:
        return None
    coach = get_trainer_by_username(raw)
    return coach["username"] if coach else None


def get_trainer_map():
    def _load():
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT username, name FROM trainers")
            return {r[0].lower().strip(): r[1] for r in cur.fetchall() if r[0]}

    return get_cached("coaches:map", 60, _load)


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
