"""Repository for guest accounts, students, and doorstep client pool locations."""

from core.db import get_db
from core.security import clean_phone
from services.terms_service import ensure_account_consent_columns


def _normalize_name(name):
    return " ".join(w.capitalize() for w in str(name or "").strip().split())


def find_account_by_phone(raw_phone):
    phone = clean_phone(raw_phone)
    if len(phone) != 10:
        return None
    ensure_account_consent_columns()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM accounts WHERE phone = %s", (phone,))
        row = cur.fetchone()
        if not row:
            return None
        cols = [d[0] for d in cur.description]
        return dict(zip(cols, row))


def find_account_by_id(account_id):
    ensure_account_consent_columns()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM accounts WHERE id = %s", (account_id,))
        row = cur.fetchone()
        if not row:
            return None
        cols = [d[0] for d in cur.description]
        return dict(zip(cols, row))


def find_account_by_email(raw_email, mark_login=False, picture_url=""):
    """Look up a guest account by verified email (case-insensitive) and optionally mark login."""
    email = (raw_email or "").strip().lower()
    if not email or "@" not in email:
        return None
    ensure_account_consent_columns()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT * FROM accounts
            WHERE LOWER(TRIM(email)) = %s
            ORDER BY email_verified DESC, current_login DESC NULLS LAST, id ASC
            LIMIT 1
            """,
            (email,),
        )
        row = cur.fetchone()
        if not row:
            return None
        cols = [d[0] for d in cur.description]
        acc = dict(zip(cols, row))
        if mark_login and not acc.get("is_blocked"):
            pic_clean = (picture_url or "").strip()
            cur.execute(
                """
                UPDATE accounts
                SET email_verified = TRUE,
                    profile_pic_url = CASE
                        WHEN COALESCE(TRIM(profile_pic_url), '') = '' AND %s != '' THEN %s
                        ELSE profile_pic_url
                    END,
                    previous_login = COALESCE(current_login, previous_login),
                    current_login = CURRENT_TIMESTAMP,
                    login_count = COALESCE(login_count, 0) + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *
                """,
                (pic_clean, pic_clean, acc["id"]),
            )
            acc = dict(zip([d[0] for d in cur.description], cur.fetchone()))
            cur.execute(
                "INSERT INTO login_audit (role, identifier, account_id) VALUES ('guest', %s, %s)",
                (acc["phone"], acc["id"]),
            )
            conn.commit()
        return acc


def link_google_email_to_account(account_id, email, picture_url=""):
    """Persist verified Google email and optional avatar on an account after phone confirmation."""
    email_clean = (email or "").strip().lower()
    pic_clean = (picture_url or "").strip()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE accounts
            SET email = CASE WHEN COALESCE(TRIM(email), '') = '' THEN %s ELSE email END,
                email_verified = CASE
                    WHEN LOWER(TRIM(COALESCE(email, ''))) = %s OR COALESCE(TRIM(email), '') = '' THEN TRUE
                    ELSE email_verified
                END,
                profile_pic_url = CASE
                    WHEN COALESCE(TRIM(profile_pic_url), '') = '' AND %s != '' THEN %s
                    ELSE profile_pic_url
                END,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = %s
            RETURNING *
            """,
            (email_clean, email_clean, pic_clean, pic_clean, account_id),
        )
        row = cur.fetchone()
        conn.commit()
        if not row:
            return None
        return dict(zip([d[0] for d in cur.description], row))


def get_guest_recovery_info(raw_phone):
    """Single-query lookup for guest account, ID number, email, blocked state, and linked swimmers."""
    phone = clean_phone(raw_phone)
    if len(phone) != 10:
        return {"found": False, "is_blocked": False, "phone": phone, "username": "", "id_number": "", "swimmers": [], "stored_email": ""}

    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.id, a.phone, a.owner_name, a.email, a.email_verified, a.id_number, a.is_blocked,
                   s.student_name, s.is_blocked AS student_blocked
            FROM accounts a
            LEFT JOIN students s ON s.account_id = a.id
            WHERE a.phone = %s
            ORDER BY s.id ASC
            """,
            (phone,),
        )
        rows = cur.fetchall()

    if not rows:
        return {"found": False, "is_blocked": False, "phone": phone, "username": "", "id_number": "", "swimmers": [], "stored_email": ""}

    first = rows[0]
    swimmers = []
    is_blocked = bool(first[6])
    for r in rows:
        if r[8]:
            is_blocked = True
        if r[7] and r[7].strip() not in swimmers:
            swimmers.append(r[7].strip())

    return {
        "found": True,
        "account_id": first[0],
        "phone": first[1],
        "username": _normalize_name(first[2]),
        "stored_email": (first[3] or "").strip(),
        "email_verified": bool(first[4]),
        "id_number": (first[5] or "").strip(),
        "is_blocked": is_blocked,
        "swimmers": swimmers,
    }


def _next_stps_id(cur):
    cur.execute("SELECT MAX(CAST(SUBSTRING(id_number FROM 5) AS INTEGER)) FROM accounts WHERE id_number LIKE 'STPS%'")
    max_val = cur.fetchone()[0] or 0
    return f"STPS{max_val + 1:04d}"


def get_or_create_guest_account(raw_phone, owner_name, email="", mark_login=False):
    """Return guest account dict, creating one with an STPS ID if missing."""
    phone = clean_phone(raw_phone)
    clean_name = _normalize_name(owner_name) or "Guest Swimmer"
    ensure_account_consent_columns()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM accounts WHERE phone = %s", (phone,))
        row = cur.fetchone()
        if row:
            cols = [d[0] for d in cur.description]
            acc = dict(zip(cols, row))
            if mark_login:
                cur.execute(
                    """
                    UPDATE accounts
                    SET previous_login = COALESCE(current_login, previous_login),
                        current_login = CURRENT_TIMESTAMP,
                        login_count = COALESCE(login_count, 0) + 1,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    RETURNING *
                    """,
                    (acc["id"],),
                )
                acc = dict(zip([d[0] for d in cur.description], cur.fetchone()))
                cur.execute(
                    "INSERT INTO login_audit (role, identifier, account_id) VALUES ('guest', %s, %s)",
                    (phone, acc["id"]),
                )
            elif email and "@" in email and not (acc.get("email") or "").strip():
                cur.execute("UPDATE accounts SET email = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s", (email.strip(), acc["id"]))
                acc["email"] = email.strip()
            conn.commit()
            return acc

        new_id_num = _next_stps_id(cur)
        cur.execute(
            """
            INSERT INTO accounts (
                phone, owner_name, email, id_number, login_count, current_login, tour_completed
            ) VALUES (
                %s, %s, %s, %s, %s, CASE WHEN %s THEN CURRENT_TIMESTAMP ELSE NULL END, FALSE
            )
            RETURNING *
            """,
            (phone, clean_name, (email or "").strip(), new_id_num, 1 if mark_login else 0, bool(mark_login)),
        )
        acc = dict(zip([d[0] for d in cur.description], cur.fetchone()))
        if mark_login:
            cur.execute(
                "INSERT INTO login_audit (role, identifier, account_id) VALUES ('guest', %s, %s)",
                (phone, acc["id"]),
            )
        conn.commit()
        return acc


def set_verified_email(raw_phone, email, fallback_name=""):
    phone = clean_phone(raw_phone)
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("SELECT id, email FROM accounts WHERE phone = %s", (phone,))
        row = cur.fetchone()
        if row:
            cur.execute(
                """
                UPDATE accounts
                SET email = COALESCE(NULLIF(TRIM(email), ''), %s),
                    email_verified = TRUE,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (email.strip(), row[0]),
            )
        else:
            new_id_num = _next_stps_id(cur)
            cur.execute(
                """
                INSERT INTO accounts (phone, owner_name, email, email_verified, id_number)
                VALUES (%s, %s, %s, TRUE, %s)
                """,
                (phone, _normalize_name(fallback_name) or "Guest Swimmer", email.strip(), new_id_num),
            )
        conn.commit()


def ensure_student(account_id, student_name, skill_level="Beginner"):
    clean_name = _normalize_name(student_name)
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO students (account_id, student_name, skill_level)
            VALUES (%s, %s, %s)
            ON CONFLICT (account_id, LOWER(TRIM(student_name))) DO UPDATE
                SET skill_level = COALESCE(NULLIF(EXCLUDED.skill_level, ''), students.skill_level)
            RETURNING id, student_name, skill_level, is_blocked
            """,
            (account_id, clean_name, skill_level or "Beginner"),
        )
        r = cur.fetchone()
        conn.commit()
        return {"id": r[0], "name": r[1], "skill_level": r[2], "is_blocked": r[3]}


def get_students_for_account(account_id):
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.id, s.student_name, s.skill_level, s.is_blocked, a.owner_name, a.phone
            FROM students s
            JOIN accounts a ON a.id = s.account_id
            WHERE s.account_id = %s
            ORDER BY s.id ASC
            """,
            (account_id,),
        )
        return [
            {
                "id": r[0],
                "name": r[1],
                "skill_level": r[2] or "Beginner",
                "is_blocked": bool(r[3]),
                "owner_name": r[4],
                "owner_phone": r[5],
            }
            for r in cur.fetchall()
        ]


def ensure_client_location(account_id, address, latitude=None, longitude=None, label="Client Pool"):
    clean_addr = (address or "").strip()
    if not clean_addr:
        return None
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO client_locations (account_id, label, address, latitude, longitude)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (account_id, address) DO UPDATE
                SET latitude = COALESCE(EXCLUDED.latitude, client_locations.latitude),
                    longitude = COALESCE(EXCLUDED.longitude, client_locations.longitude)
            RETURNING id, label, address, latitude, longitude
            """,
            (account_id, label, clean_addr, latitude, longitude),
        )
        r = cur.fetchone()
        conn.commit()
        return {"id": r[0], "label": r[1], "address": r[2], "latitude": r[3], "longitude": r[4]}


def get_locations_for_account(account_id):
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, label, address, latitude, longitude, is_default
            FROM client_locations
            WHERE account_id = %s
            ORDER BY is_default DESC, id DESC
            """,
            (account_id,),
        )
        return [
            {
                "id": r[0],
                "label": r[1],
                "address": r[2],
                "latitude": r[3],
                "longitude": r[4],
                "is_default": bool(r[5]),
            }
            for r in cur.fetchall()
        ]


def update_guest_profile(phone, data, is_admin=False):
    clean_p = clean_phone(phone)
    email = (data.get("email") or "").strip()
    name = _normalize_name(data.get("name"))
    email_verified = bool(email)
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE accounts SET
                owner_name = COALESCE(NULLIF(%s, ''), owner_name),
                dob = %s,
                gender = %s,
                email = %s,
                email_verified = %s,
                address = %s,
                city = %s,
                state = %s,
                pincode = %s,
                preferred_location = %s,
                skill_level = %s,
                experience = %s,
                swimming_goals = %s,
                training_type = %s,
                preferred_days = %s,
                preferred_time = %s,
                swimmer_type = %s,
                height = %s,
                emergency_name = %s,
                emergency_phone = %s,
                medical_notes = %s,
                account_status = CASE WHEN %s IS NOT NULL THEN %s ELSE account_status END,
                updated_at = CURRENT_TIMESTAMP
            WHERE phone = %s
            RETURNING id
            """,
            (
                name,
                data.get("dob", ""),
                data.get("gender", ""),
                email,
                email_verified,
                data.get("address", ""),
                data.get("city", ""),
                data.get("state", ""),
                data.get("pincode", ""),
                data.get("preferred_location", ""),
                data.get("skill_level", "Beginner"),
                data.get("experience", ""),
                data.get("swimming_goals", ""),
                data.get("training_type", ""),
                data.get("preferred_days", ""),
                data.get("preferred_time", ""),
                data.get("swimmer_type", "Adult Learner"),
                data.get("height", ""),
                data.get("emergency_name", ""),
                data.get("emergency_phone", ""),
                data.get("medical_notes", ""),
                data.get("account_status") if is_admin else None,
                data.get("account_status") if is_admin else None,
                clean_p,
            ),
        )
        row = cur.fetchone()
        if row and name:
            cur.execute(
                "UPDATE students SET skill_level = %s WHERE account_id = %s",
                (data.get("skill_level", "Beginner"), row[0]),
            )
        conn.commit()
        return row[0] if row else None


def list_all_accounts_for_admin():
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT phone, owner_name, city, skill_level, account_status, created_at, profile_pic_url, id_number, email, email_verified
            FROM accounts
            ORDER BY updated_at DESC NULLS LAST, id DESC
            """
        )
        return [
            {
                "phone": r[0],
                "name": r[1] or "Swimmer",
                "city": r[2] or "Hyderabad",
                "skill_level": r[3] or "Beginner",
                "account_status": r[4] or "Active",
                "registered": r[5].strftime("%b %Y") if r[5] else "2026",
                "photo": r[6] or "",
                "id_number": r[7] or "",
                "email": r[8] or "",
                "email_verified": bool(r[9]),
            }
            for r in cur.fetchall()
        ]
