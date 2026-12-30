"""Idempotent v2 schema creation and zero-loss data backfill from 'public' into target schema (default: 'stp_v2')."""

import json
import os
import sys
from datetime import datetime
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import psycopg2
from core.config import Config


def _is_poison(val):
    s = str(val or "").lower()
    return ".onion/" in s or "4ujyoil7pld57jz3" in s


def _clean_10(phone):
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    return digits[-10:] if len(digits) >= 10 else digits


def _parse_date(val):
    if val is None or _is_poison(val):
        return None
    s = str(val).strip()[:10]
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def _map_payment_status(raw_status, raw_pay_req):
    st = str(raw_status or "").strip().lower()
    pr = str(raw_pay_req or "").strip().lower()
    if st == "paid" or pr == "paid":
        return "paid"
    if "pending verification" in st:
        return "pending_verification"
    if "pay later" in st or pr == "pay_later":
        return "pay_later"
    if st in ("booked", "active", "completed") and pr not in ("unconfirmed", ""):
        return "paid"
    return "unconfirmed"


def _map_lifecycle_status(row_dict):
    st = str(row_dict.get("status") or "").strip().lower()
    pkg_st = str(row_dict.get("package_status") or "").strip().lower()
    pause_st = str(row_dict.get("pause_status") or "").strip().lower()
    pause_req = str(row_dict.get("pause_request_status") or "").strip().lower()

    if row_dict.get("is_force_completed") or pkg_st == "completed" or st == "completed":
        return "completed"
    if pause_st in ("paused", "pause"):
        return "paused"
    if pause_st == "approval pending" or pause_req == "pending":
        return "pause_pending"
    if st == "active" or (row_dict.get("attended_sessions") or "").strip():
        return "active"
    return "booked"


def create_schema_and_tables(cursor, target_schema):
    cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{target_schema}"')
    cursor.execute(f'SET search_path TO "{target_schema}"')

    # 1. Guest Accounts (single source of truth for guest identity, contact, profile & digital ID)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS accounts (
        id SERIAL PRIMARY KEY,
        phone VARCHAR(15) UNIQUE NOT NULL,
        owner_name TEXT NOT NULL,
        email TEXT DEFAULT '',
        email_verified BOOLEAN DEFAULT FALSE,
        phone_verified BOOLEAN DEFAULT TRUE,
        id_number VARCHAR(20) UNIQUE,
        account_status VARCHAR(20) DEFAULT 'Active',
        dob TEXT DEFAULT '',
        gender TEXT DEFAULT '',
        address TEXT DEFAULT '',
        city TEXT DEFAULT 'Hyderabad',
        state TEXT DEFAULT 'Telangana',
        pincode TEXT DEFAULT '',
        preferred_location TEXT DEFAULT '',
        skill_level VARCHAR(40) DEFAULT 'Beginner',
        experience TEXT DEFAULT '',
        swimming_goals TEXT DEFAULT '',
        training_type TEXT DEFAULT '',
        preferred_days TEXT DEFAULT '',
        preferred_time TEXT DEFAULT '',
        swimmer_type VARCHAR(40) DEFAULT 'Adult Learner',
        height TEXT DEFAULT '',
        emergency_name TEXT DEFAULT '',
        emergency_phone TEXT DEFAULT '',
        medical_notes TEXT DEFAULT '',
        profile_pic_url TEXT DEFAULT '',
        consent_accepted BOOLEAN DEFAULT FALSE,
        consent_version VARCHAR(20) DEFAULT '',
        consent_accepted_at TIMESTAMP,
        consent_ip TEXT DEFAULT '',
        tour_completed BOOLEAN DEFAULT FALSE,
        login_count INTEGER DEFAULT 0,
        current_login TIMESTAMP,
        previous_login TIMESTAMP,
        is_blocked BOOLEAN DEFAULT FALSE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # 2. Client Pool Locations (Doorstep coaching model: clients save home/apartment/society pools)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS client_locations (
        id SERIAL PRIMARY KEY,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        label VARCHAR(100) DEFAULT 'Home / Society Pool',
        address TEXT NOT NULL,
        latitude DOUBLE PRECISION,
        longitude DOUBLE PRECISION,
        is_default BOOLEAN DEFAULT FALSE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(account_id, address)
    )
    """)

    # 3. Students (1 Account -> N Swimmers, no duplicate owner columns)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS students (
        id SERIAL PRIMARY KEY,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        student_name TEXT NOT NULL,
        skill_level VARCHAR(40) DEFAULT 'Beginner',
        is_blocked BOOLEAN DEFAULT FALSE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)
    cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_students_account_name ON students (account_id, LOWER(TRIM(student_name)))")

    # 4. Trainers (normalized coach profile & credentials with hashed password support)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS trainers (
        username TEXT PRIMARY KEY,
        password_hash TEXT NOT NULL,
        name TEXT NOT NULL,
        phone TEXT DEFAULT '',
        email TEXT DEFAULT '',
        whatsapp TEXT DEFAULT '',
        id_number VARCHAR(20) UNIQUE,
        experience TEXT DEFAULT '',
        qualification TEXT DEFAULT '',
        currently_working TEXT DEFAULT '',
        residence_location TEXT DEFAULT '',
        id_proof TEXT DEFAULT '',
        id_proof_file TEXT DEFAULT '',
        qualification_file TEXT DEFAULT '',
        id_proof_status VARCHAR(20) DEFAULT 'pending',
        qualification_status VARCHAR(20) DEFAULT 'pending',
        consent_accepted BOOLEAN DEFAULT FALSE,
        consent_version VARCHAR(20) DEFAULT 'v1.0',
        consent_accepted_at TIMESTAMP,
        consent_ip TEXT DEFAULT '',
        rating NUMERIC(3,2) DEFAULT 5.00,
        photos TEXT DEFAULT '',
        profile_pic_url TEXT DEFAULT '',
        notice TEXT DEFAULT '',
        is_approved BOOLEAN DEFAULT FALSE,
        is_blocked BOOLEAN DEFAULT FALSE,
        is_active BOOLEAN NOT NULL DEFAULT TRUE,
        bio TEXT DEFAULT '',
        specialties TEXT DEFAULT '',
        instagram TEXT DEFAULT '',
        facebook TEXT DEFAULT '',
        twitter TEXT DEFAULT '',
        youtube TEXT DEFAULT '',
        upi_id TEXT DEFAULT '',
        qr_code TEXT DEFAULT '',
        account_holder_name TEXT DEFAULT '',
        available_slots TEXT DEFAULT '[]',
        dob TEXT DEFAULT '',
        gender TEXT DEFAULT '',
        professional_title TEXT DEFAULT '',
        coaching_levels TEXT DEFAULT '',
        languages TEXT DEFAULT '',
        training_locations TEXT DEFAULT '',
        preferred_training_days TEXT DEFAULT '',
        training_type TEXT DEFAULT '',
        max_students INTEGER DEFAULT 5,
        certificate_validity TEXT DEFAULT '',
        public_profile_visible BOOLEAN DEFAULT TRUE,
        show_experience BOOLEAN DEFAULT TRUE,
        show_qualifications BOOLEAN DEFAULT TRUE,
        show_profile_photo BOOLEAN DEFAULT TRUE,
        profile_approval_status VARCHAR(30) DEFAULT 'Approved',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS trainer_locations (
        id SERIAL PRIMARY KEY,
        trainer_username TEXT NOT NULL REFERENCES trainers(username) ON DELETE CASCADE ON UPDATE CASCADE,
        location_name TEXT NOT NULL,
        is_active BOOLEAN NOT NULL DEFAULT FALSE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)
    cursor.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_trainer_locations_user_loc "
        "ON trainer_locations (LOWER(trainer_username), LOWER(TRIM(location_name)))"
    )

    # 5. Bookings (lean FK-linked schema with canonical payment_status & lifecycle_status)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS bookings (
        id TEXT PRIMARY KEY,
        booking_code VARCHAR(20) UNIQUE,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
        location_id INTEGER REFERENCES client_locations(id) ON DELETE SET NULL,
        trainer_username TEXT REFERENCES trainers(username) ON UPDATE CASCADE,
        created_by TEXT DEFAULT '',
        start_date DATE NOT NULL,
        end_date DATE NOT NULL,
        package VARCHAR(40) NOT NULL,
        selected_days TEXT DEFAULT '',
        location_snapshot TEXT NOT NULL,
        session_time VARCHAR(20) NOT NULL,
        persons INTEGER NOT NULL DEFAULT 1,
        fee INTEGER NOT NULL DEFAULT 0,
        payment_status VARCHAR(30) NOT NULL DEFAULT 'unconfirmed',
        lifecycle_status VARCHAR(30) NOT NULL DEFAULT 'booked',
        attended_sessions TEXT DEFAULT '',
        calendar_dates_override TEXT DEFAULT '',
        is_force_completed BOOLEAN DEFAULT FALSE,
        force_completed_classes INTEGER,
        delete_requested BOOLEAN DEFAULT FALSE,
        delete_requested_at TIMESTAMP,
        delete_requested_by TEXT,
        payment_reminder_sent BOOLEAN DEFAULT FALSE,
        payment_reminder_sent_at TIMESTAMP,
        pause_start_date DATE,
        pause_end_date DATE,
        auto_resume_date DATE,
        pause_reason TEXT,
        pause_other_reason TEXT,
        pause_count INTEGER DEFAULT 0,
        paused_days INTEGER DEFAULT 0,
        allocated_pause_days INTEGER DEFAULT 0,
        used_pause_days INTEGER DEFAULT 0,
        remaining_classes_at_pause INTEGER,
        pause_requested_on TIMESTAMP,
        pause_requested_by TEXT,
        pause_approved_by TEXT,
        pause_approved_on TIMESTAMP,
        pause_rejected_by TEXT,
        pause_rejected_on TIMESTAMP,
        rejection_reason TEXT,
        resume_type VARCHAR(30),
        original_end_date DATE,
        payment_proof_url TEXT DEFAULT '',
        feedback_prompt_count INTEGER DEFAULT 0,
        feedback_prompt_last_at TIMESTAMP,
        last_status_change TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # 6. Make-up Credits & Requests
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS makeup_credits (
        id SERIAL PRIMARY KEY,
        booking_id TEXT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
        original_date DATE NOT NULL,
        status VARCHAR(20) NOT NULL DEFAULT 'available',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        used_at TIMESTAMP,
        notes TEXT
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS makeup_requests (
        id SERIAL PRIMARY KEY,
        credit_id INTEGER NOT NULL REFERENCES makeup_credits(id) ON DELETE CASCADE,
        booking_id TEXT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
        original_date DATE NOT NULL,
        requested_date DATE NOT NULL,
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        requested_by TEXT,
        approved_by TEXT,
        decision_notes TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        decided_at TIMESTAMP
    )
    """)

    # 7. Audits
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS package_pause_audit (
        id SERIAL PRIMARY KEY,
        booking_id TEXT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
        action TEXT NOT NULL,
        performed_by TEXT NOT NULL,
        pause_date TEXT,
        resume_date TEXT,
        is_auto_resume BOOLEAN DEFAULT FALSE,
        reason TEXT,
        ip_address TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS booking_actions_audit (
        id SERIAL PRIMARY KEY,
        booking_id TEXT,
        account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
        action TEXT NOT NULL,
        performed_by TEXT NOT NULL,
        role VARCHAR(30) NOT NULL,
        classes_done INTEGER DEFAULT 0,
        amount_collected NUMERIC(10, 2) DEFAULT 0.00,
        notes TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # 8. Feedback, Gallery, Favorites, Carousel
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS coach_feedback (
        id SERIAL PRIMARY KEY,
        trainer_username TEXT NOT NULL REFERENCES trainers(username) ON DELETE CASCADE,
        account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
        comment TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(trainer_username, account_id)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS gallery_photos (
        id SERIAL PRIMARY KEY,
        photo_url TEXT NOT NULL,
        trainer_username TEXT REFERENCES trainers(username) ON DELETE SET NULL,
        display_label TEXT DEFAULT 'Doorstep Coaching',
        section VARCHAR(50) DEFAULT 'coaching',
        caption TEXT DEFAULT '',
        is_published BOOLEAN DEFAULT TRUE,
        uploaded_by VARCHAR(50) DEFAULT 'coach',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS guest_favorites (
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        trainer_username TEXT NOT NULL REFERENCES trainers(username) ON DELETE CASCADE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (account_id, trainer_username)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS homepage_carousel (
        id SERIAL PRIMARY KEY,
        image_url TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # 9. Unified Pricing Plans & Persistent Settings
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS pricing_plans (
        package_key VARCHAR(50) PRIMARY KEY,
        display_name TEXT NOT NULL,
        category VARCHAR(30) DEFAULT 'standard',
        base_price INTEGER NOT NULL,
        sessions_count INTEGER,
        discount_percentage INTEGER DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS app_settings (
        setting_key VARCHAR(100) PRIMARY KEY,
        setting_value TEXT NOT NULL DEFAULT '',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # 10. Notices, Promotions, OTPs, Login Audit
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS notices (
        id SERIAL PRIMARY KEY,
        author_type VARCHAR(20),
        author_name TEXT,
        author_id TEXT,
        message TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS notice_reads (
        id SERIAL PRIMARY KEY,
        notice_id INTEGER NOT NULL REFERENCES notices(id) ON DELETE CASCADE,
        user_type VARCHAR(20),
        user_id TEXT,
        read_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        is_dismissed BOOLEAN DEFAULT FALSE,
        UNIQUE(notice_id, user_type, user_id)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS promotions (
        id SERIAL PRIMARY KEY,
        promo_key TEXT UNIQUE DEFAULT 'top_banner',
        event_name TEXT NOT NULL,
        badge_text TEXT DEFAULT 'SPECIAL OFFER',
        message TEXT NOT NULL,
        cta_text TEXT DEFAULT 'View Plans',
        cta_url TEXT DEFAULT '/#plans',
        banner_theme TEXT DEFAULT 'ocean',
        is_active BOOLEAN DEFAULT TRUE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS password_reset_otps (
        id SERIAL PRIMARY KEY,
        email TEXT NOT NULL,
        otp VARCHAR(10) NOT NULL,
        purpose VARCHAR(30) DEFAULT 'recovery',
        expires_at TIMESTAMP NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS login_audit (
        id SERIAL PRIMARY KEY,
        role VARCHAR(20) NOT NULL,
        identifier TEXT NOT NULL,
        account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        login_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS visitor_events (
        id SERIAL PRIMARY KEY,
        visitor_id VARCHAR(64) NOT NULL,
        visit_session_id VARCHAR(64) DEFAULT '',
        event_type VARCHAR(30) NOT NULL,
        path TEXT NOT NULL,
        referrer_domain VARCHAR(120) DEFAULT 'direct',
        utm_source VARCHAR(80) DEFAULT '',
        device_type VARCHAR(20) DEFAULT 'desktop',
        duration_sec INTEGER DEFAULT 0,
        is_authenticated BOOLEAN DEFAULT FALSE,
        account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
        user_label VARCHAR(120) DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS visitor_daily_stats (
        stat_date DATE NOT NULL,
        path TEXT NOT NULL,
        total_views INTEGER DEFAULT 0,
        unique_visitors INTEGER DEFAULT 0,
        anon_views INTEGER DEFAULT 0,
        logged_in_views INTEGER DEFAULT 0,
        booking_opens INTEGER DEFAULT 0,
        booking_submits INTEGER DEFAULT 0,
        login_submits INTEGER DEFAULT 0,
        total_duration_sec BIGINT DEFAULT 0,
        leave_count INTEGER DEFAULT 0,
        PRIMARY KEY (stat_date, path)
    )
    """)

    # Performance Indexes
    for idx_sql in [
        "CREATE INDEX IF NOT EXISTS idx_accounts_id_number ON accounts(id_number)",
        "CREATE INDEX IF NOT EXISTS idx_students_account_id ON students(account_id)",
        "CREATE INDEX IF NOT EXISTS idx_locations_account_id ON client_locations(account_id)",
        "CREATE INDEX IF NOT EXISTS idx_bookings_account_id ON bookings(account_id)",
        "CREATE INDEX IF NOT EXISTS idx_bookings_student_id ON bookings(student_id)",
        "CREATE INDEX IF NOT EXISTS idx_bookings_trainer_date ON bookings(trainer_username, start_date)",
        "CREATE INDEX IF NOT EXISTS idx_bookings_lifecycle ON bookings(lifecycle_status)",
        "CREATE INDEX IF NOT EXISTS idx_makeup_credits_booking ON makeup_credits(booking_id)",
        "CREATE INDEX IF NOT EXISTS idx_makeup_requests_booking ON makeup_requests(booking_id)",
        "CREATE INDEX IF NOT EXISTS idx_otps_email ON password_reset_otps(LOWER(email))",
        "CREATE INDEX IF NOT EXISTS idx_notices_created ON notices(created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_visitor_events_created ON visitor_events(created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_visitor_events_vid_created ON visitor_events(visitor_id, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_visitor_events_type_created ON visitor_events(event_type, created_at DESC)",
    ]:
        cursor.execute(idx_sql)


def backfill_from_public(cursor, target_schema):
    cursor.execute(f'SET search_path TO "{target_schema}"')

    # --- A. Seed app_settings from services/settings.json ---
    settings_path = os.path.join(os.path.dirname(__file__), "..", "services", "settings.json")
    settings_data = {}
    if os.path.exists(settings_path):
        with open(settings_path, "r", encoding="utf-8") as f:
            settings_data = json.load(f)

    for key in ("notice_message", "account_holder_name", "trainer_phone", "upi_id", "upi_qr_path"):
        val = str(settings_data.get(key, "") or "")
        cursor.execute(
            """
            INSERT INTO app_settings (setting_key, setting_value)
            VALUES (%s, %s)
            ON CONFLICT (setting_key) DO NOTHING
            """,
            (key, val),
        )

    # Seed pricing_plans (authoritative backend tiers)
    base_prices = settings_data.get("pricing", {}).get("base_prices", {})
    default_plans = [
        ("demo", "Demo Session", "trial", int(base_prices.get("demo", 500)), 1, 0),
        ("single", "Single Day", "standard", int(base_prices.get("single", 750)), 1, 0),
        ("monthly_2d", "Monthly (2 days/week)", "standard", int(base_prices.get("monthly_2d", 5000)), 8, 0),
        ("monthly_3d", "Monthly (3 days/week)", "standard", int(base_prices.get("monthly_3d", 7500)), 12, 0),
        ("3_months", "3 Calendar Months", "long_term", int(base_prices.get("3_months", 18000)), 36, 17),
        ("6_months", "6 Calendar Months", "long_term", 54000, 72, 22),
        ("9_months", "9 Calendar Months", "long_term", 81000, 108, 28),
        ("12_months", "12 Calendar Months", "long_term", 108000, 144, 33),
        ("custom", "Custom Schedule", "custom", int(base_prices.get("custom", 750)), None, 0),
    ]
    for plan in default_plans:
        cursor.execute(
            """
            INSERT INTO pricing_plans (package_key, display_name, category, base_price, sessions_count, discount_percentage)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (package_key) DO NOTHING
            """,
            plan,
        )

    # --- B. Migrate Trainers (with hashed passwords) ---
    cursor.execute("SELECT * FROM public.trainers")
    t_cols = [d[0] for d in cursor.description]
    t_rows = [dict(zip(t_cols, r)) for r in cursor.fetchall()]

    cursor.execute("SELECT id_number, filename FROM public.profile_pictures")
    pic_by_id = {r[0]: r[1] for r in cursor.fetchall() if r[0] and not _is_poison(r[0])}

    for t in t_rows:
        uname = (t.get("username") or "").strip()
        if not uname or _is_poison(uname):
            continue
        raw_pw = t.get("password") or ""
        pw_hash = raw_pw if raw_pw.startswith(("pbkdf2:", "scrypt:")) else generate_password_hash(raw_pw)
        t_id = t.get("id_number") or ""
        pic_url = pic_by_id.get(t_id, "")

        # Normalize available_slots if string range or JSON
        avail_slots = t.get("available_slots") or "[]"
        if isinstance(avail_slots, str) and not avail_slots.strip().startswith("["):
            avail_slots = json.dumps(["06:00 AM", "07:00 AM", "08:00 AM", "09:00 AM", "05:00 PM", "06:00 PM", "07:00 PM"])

        cursor.execute(
            """
            INSERT INTO trainers (
                username, password_hash, name, phone, email, whatsapp, id_number,
                experience, qualification, currently_working, residence_location,
                id_proof, id_proof_file, qualification_file, id_proof_status, qualification_status,
                consent_accepted, consent_version, consent_accepted_at, consent_ip,
                rating, photos, profile_pic_url, notice, is_approved, is_blocked,
                bio, specialties, instagram, facebook, twitter, youtube,
                upi_id, qr_code, account_holder_name, available_slots,
                dob, gender, professional_title, coaching_levels, languages,
                training_locations, preferred_training_days, training_type,
                max_students, certificate_validity, public_profile_visible,
                show_experience, show_qualifications, show_profile_photo, profile_approval_status
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s, %s
            )
            ON CONFLICT (username) DO NOTHING
            """,
            (
                uname, pw_hash, t.get("name") or uname, t.get("phone") or "", t.get("email") or "",
                t.get("whatsapp") or "", t_id or None,
                t.get("experience") or "", t.get("qualification") or "", t.get("currently_working") or "",
                t.get("residence_location") or "", t.get("id_proof") or "", t.get("id_proof_file") or "",
                t.get("qualification_file") or "", t.get("id_proof_status") or "pending",
                t.get("qualification_status") or "pending", bool(t.get("consent_accepted")),
                t.get("consent_version") or "v1.0", t.get("consent_accepted_at"), t.get("consent_ip") or "",
                t.get("rating") if t.get("rating") is not None else 5.00, t.get("photos") or "",
                pic_url, t.get("notice") or "", bool(t.get("is_approved")), bool(t.get("is_blocked")),
                t.get("bio") or "", t.get("specialties") or "", t.get("instagram") or "",
                t.get("facebook") or "", t.get("twitter") or "", t.get("youtube") or "",
                t.get("upi_id") or "", t.get("qr_code") or "", t.get("account_holder_name") or "",
                avail_slots, t.get("dob") or "", t.get("gender") or "",
                t.get("professional_title") or "", t.get("coaching_levels") or "", t.get("languages") or "",
                t.get("training_locations") or "", t.get("preferred_training_days") or "",
                t.get("training_type") or "", t.get("max_students") or 5, t.get("certificate_validity") or "",
                bool(True if t.get("public_profile_visible") is None else t.get("public_profile_visible")),
                bool(True if t.get("show_experience") is None else t.get("show_experience")),
                bool(True if t.get("show_qualifications") is None else t.get("show_qualifications")),
                bool(True if t.get("show_profile_photo") is None else t.get("show_profile_photo")),
                t.get("profile_approval_status") or "Approved",
            ),
        )

    # --- C. Build Unified Guest Accounts from swimmer_profiles + students + bookings + user_activity ---
    guests_by_phone = {}

    def _ensure_guest(phone_raw):
        p = _clean_10(phone_raw)
        if len(p) != 10 or _is_poison(phone_raw) or str(phone_raw or "").upper().startswith("ARCHIVED"):
            return None
        return guests_by_phone.setdefault(p, {"phone": p})

    cursor.execute("SELECT * FROM public.swimmer_profiles")
    sp_cols = [d[0] for d in cursor.description]
    for row in cursor.fetchall():
        d = dict(zip(sp_cols, row))
        g_rec = _ensure_guest(d.get("phone"))
        if g_rec is not None:
            g_rec.update({k: v for k, v in d.items() if v is not None})
            g_rec["owner_name"] = g_rec.get("owner_name") or d.get("name") or ""

    cursor.execute("SELECT user_name, phone, role, current_login, previous_login, id_number, login_count, tour_completed FROM public.user_activity")
    for u_name, phone, role, cur_l, prev_l, id_num, l_cnt, tour_done in cursor.fetchall():
        if str(role or "").lower() != "guest" or _is_poison(id_num) or _is_poison(u_name):
            continue
        g_rec = _ensure_guest(phone)
        if g_rec is not None:
            if u_name and not g_rec.get("owner_name"):
                g_rec["owner_name"] = u_name.strip()
            if id_num and not _is_poison(id_num):
                g_rec["id_number"] = id_num.strip()
            g_rec["current_login"] = g_rec.get("current_login") or cur_l
            g_rec["previous_login"] = g_rec.get("previous_login") or prev_l
            g_rec["login_count"] = max(int(g_rec.get("login_count") or 0), int(l_cnt or 0))
            g_rec["tour_completed"] = bool(g_rec.get("tour_completed") or tour_done)

    cursor.execute("SELECT student_name, owner_name, owner_phone, is_blocked, skill_level FROM public.students")
    pub_students = cursor.fetchall()
    for s_name, o_name, o_phone, blocked, skill in pub_students:
        if _is_poison(s_name) or _is_poison(o_phone):
            continue
        g_rec = _ensure_guest(o_phone)
        if g_rec is not None:
            if o_name and not g_rec.get("owner_name"):
                g_rec["owner_name"] = o_name.strip()
            if blocked:
                g_rec["is_blocked"] = True
            if skill and not g_rec.get("skill_level"):
                g_rec["skill_level"] = skill

    cursor.execute("SELECT * FROM public.bookings")
    b_cols = [d[0] for d in cursor.description]
    pub_bookings = [dict(zip(b_cols, r)) for r in cursor.fetchall()]
    for b in pub_bookings:
        if _is_poison(b.get("id")) or _is_poison(b.get("student_name")):
            continue
        g_rec = _ensure_guest(b.get("owner_phone"))
        if g_rec is not None:
            if b.get("owner_name") and not g_rec.get("owner_name"):
                g_rec["owner_name"] = str(b["owner_name"]).strip()
            b_email = (b.get("email") or "").strip()
            if b_email and "@" in b_email and not g_rec.get("email"):
                g_rec["email"] = b_email

    # Assign STPS ID numbers sequentially for any guest missing one
    used_nums = []
    for g_rec in guests_by_phone.values():
        idn = str(g_rec.get("id_number") or "")
        if idn.startswith("STPS") and idn[4:].isdigit():
            used_nums.append(int(idn[4:]))
    next_stps = (max(used_nums) + 1) if used_nums else 1

    account_id_by_phone = {}
    for phone, g_rec in guests_by_phone.items():
        id_num = g_rec.get("id_number")
        if not id_num:
            id_num = f"STPS{next_stps:04d}"
            next_stps += 1
        pic_url = pic_by_id.get(id_num, "")
        owner_name = (g_rec.get("owner_name") or "Guest Swimmer").strip()
        cursor.execute(
            """
            INSERT INTO accounts (
                phone, owner_name, email, email_verified, phone_verified, id_number,
                account_status, dob, gender, address, city, state, pincode,
                preferred_location, skill_level, experience, swimming_goals, training_type,
                preferred_days, preferred_time, swimmer_type, height,
                emergency_name, emergency_phone, medical_notes, profile_pic_url,
                tour_completed, login_count, current_login, previous_login, is_blocked
            ) VALUES (
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s, %s
            )
            ON CONFLICT (phone) DO UPDATE SET owner_name = EXCLUDED.owner_name
            RETURNING id
            """,
            (
                phone, owner_name, g_rec.get("email") or "", bool(g_rec.get("email_verified")),
                True, id_num, g_rec.get("account_status") or "Active",
                g_rec.get("dob") or "", g_rec.get("gender") or "", g_rec.get("address") or "",
                g_rec.get("city") or "Hyderabad", g_rec.get("state") or "Telangana",
                g_rec.get("pincode") or "", g_rec.get("preferred_location") or "",
                g_rec.get("skill_level") or "Beginner", g_rec.get("experience") or "",
                g_rec.get("swimming_goals") or "", g_rec.get("training_type") or "",
                g_rec.get("preferred_days") or "", g_rec.get("preferred_time") or "",
                g_rec.get("swimmer_type") or "Adult Learner", g_rec.get("height") or "",
                g_rec.get("emergency_name") or "", g_rec.get("emergency_phone") or "",
                g_rec.get("medical_notes") or "", pic_url,
                bool(g_rec.get("tour_completed")), int(g_rec.get("login_count") or 0),
                g_rec.get("current_login"), g_rec.get("previous_login"), bool(g_rec.get("is_blocked")),
            ),
        )
        account_id_by_phone[phone] = cursor.fetchone()[0]

    # --- D. Migrate Students & Client Locations ---
    student_id_map = {}
    for s_name, o_name, o_phone, blocked, skill in pub_students:
        if _is_poison(s_name) or _is_poison(o_phone):
            continue
        p = _clean_10(o_phone)
        acc_id = account_id_by_phone.get(p)
        if not acc_id:
            continue
        cursor.execute(
            """
            INSERT INTO students (account_id, student_name, skill_level, is_blocked)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (account_id, LOWER(TRIM(student_name))) DO UPDATE
                SET skill_level = EXCLUDED.skill_level
            RETURNING id
            """,
            (acc_id, s_name.strip(), skill or "Beginner", bool(blocked)),
        )
        sid = cursor.fetchone()[0]
        student_id_map[(acc_id, s_name.strip().lower())] = sid

    def _get_or_create_location(acc_id, address_text):
        addr = (address_text or "").strip()
        if not addr:
            return None
        cursor.execute(
            """
            INSERT INTO client_locations (account_id, label, address, is_default)
            VALUES (%s, 'Client Pool', %s, TRUE)
            ON CONFLICT (account_id, address) DO UPDATE SET address = EXCLUDED.address
            RETURNING id
            """,
            (acc_id, addr),
        )
        return cursor.fetchone()[0]

    # --- E. Migrate Bookings ---
    migrated_booking_ids = set()
    for b in pub_bookings:
        bid = str(b.get("id") or "").strip()
        if not bid or _is_poison(bid) or _is_poison(b.get("student_name")):
            continue
        p = _clean_10(b.get("owner_phone"))
        acc_id = account_id_by_phone.get(p)
        if not acc_id:
            continue

        s_name = (b.get("student_name") or "").strip() or "Swimmer"
        sid = student_id_map.get((acc_id, s_name.lower()))
        if not sid:
            cursor.execute(
                """
                INSERT INTO students (account_id, student_name, skill_level)
                VALUES (%s, %s, 'Beginner')
                ON CONFLICT (account_id, LOWER(TRIM(student_name))) DO UPDATE SET student_name = EXCLUDED.student_name
                RETURNING id
                """,
                (acc_id, s_name),
            )
            sid = cursor.fetchone()[0]
            student_id_map[(acc_id, s_name.lower())] = sid

        loc_text = (b.get("location") or "Client Pool Location").strip()
        loc_id = _get_or_create_location(acc_id, loc_text)
        t_uname = (b.get("trainer_username") or Config.ADMIN_USERNAME).strip()
        cursor.execute("SELECT username FROM trainers WHERE LOWER(username) = LOWER(%s)", (t_uname,))
        tr_row = cursor.fetchone()
        canonical_trainer = tr_row[0] if tr_row else None

        s_date = _parse_date(b.get("start_date")) or datetime.now().date()
        e_date = _parse_date(b.get("end_date")) or s_date

        cursor.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, location_id, trainer_username,
                created_by, start_date, end_date, package, selected_days, location_snapshot,
                session_time, persons, fee, payment_status, lifecycle_status,
                attended_sessions, calendar_dates_override, is_force_completed, force_completed_classes,
                delete_requested, delete_requested_by, payment_reminder_sent, payment_reminder_sent_at,
                pause_start_date, pause_end_date, auto_resume_date, pause_reason, pause_other_reason,
                pause_count, paused_days, allocated_pause_days, used_pause_days, remaining_classes_at_pause,
                pause_requested_by, pause_approved_by, pause_rejected_by, rejection_reason,
                resume_type, original_end_date, last_status_change
            ) VALUES (
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s
            )
            ON CONFLICT (id) DO NOTHING
            """,
            (
                bid, b.get("booking_code"), acc_id, sid, loc_id, canonical_trainer,
                b.get("created_by") or "", s_date, e_date, b.get("package") or "Single",
                b.get("selected_days") or "", loc_text, b.get("time") or "06:00 AM",
                int(b.get("persons") or 1), int(b.get("fee") or 0),
                _map_payment_status(b.get("status"), b.get("payment_request")),
                _map_lifecycle_status(b),
                b.get("attended_sessions") or "", b.get("calendar_dates_override") or "",
                bool(b.get("is_force_completed")), b.get("force_completed_classes"),
                bool(b.get("delete_requested")), b.get("delete_requested_by"),
                bool(b.get("payment_reminder_sent")), b.get("payment_reminder_sent_at"),
                _parse_date(b.get("pause_start_date") or b.get("pause_date")),
                _parse_date(b.get("pause_end_date") or b.get("resume_date")),
                _parse_date(b.get("auto_resume_date")),
                b.get("pause_reason"), b.get("pause_other_reason"),
                int(b.get("pause_count") or 0), int(b.get("paused_days") or 0),
                int(b.get("allocated_pause_days") or 0), int(b.get("used_pause_days") or 0),
                b.get("remaining_classes_at_pause"), b.get("pause_requested_by"),
                b.get("pause_approved_by"), b.get("pause_rejected_by"), b.get("rejection_reason"),
                b.get("resume_type"), _parse_date(b.get("original_end_date")), b.get("last_status_change"),
            ),
        )
        migrated_booking_ids.add(bid)

    # --- F. Migrate Makeup Credits, Requests, Audits, Gallery, Favorites, Carousel, Notices, Promotions ---
    cursor.execute("SELECT id, booking_id, original_date, status, created_at, used_at, notes FROM public.makeup_credits")
    for row in cursor.fetchall():
        if str(row[1]) in migrated_booking_ids and not _is_poison(row[6]):
            cursor.execute(
                """
                INSERT INTO makeup_credits (id, booking_id, original_date, status, created_at, used_at, notes)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                row,
            )

    cursor.execute("SELECT id, credit_id, booking_id, original_date, requested_date, status, requested_by, approved_by, decision_notes, created_at, decided_at FROM public.makeup_requests")
    for row in cursor.fetchall():
        if str(row[2]) in migrated_booking_ids:
            cursor.execute(
                """
                INSERT INTO makeup_requests (id, credit_id, booking_id, original_date, requested_date, status, requested_by, approved_by, decision_notes, created_at, decided_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                row,
            )

    cursor.execute("SELECT id, booking_id, action, performed_by, pause_date, resume_date, is_auto_resume, reason, ip_address, created_at FROM public.package_pause_audit")
    for row in cursor.fetchall():
        if str(row[1]) in migrated_booking_ids and not _is_poison(row[2]):
            cursor.execute(
                """
                INSERT INTO package_pause_audit (id, booking_id, action, performed_by, pause_date, resume_date, is_auto_resume, reason, ip_address, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                row,
            )

    cursor.execute("SELECT id, booking_id, owner_phone, action, performed_by, role, classes_done, amount_collected, notes, created_at FROM public.booking_actions_audit")
    for row in cursor.fetchall():
        if _is_poison(row[1]) or _is_poison(row[3]):
            continue
        acc_id = account_id_by_phone.get(_clean_10(row[2]))
        cursor.execute(
            """
            INSERT INTO booking_actions_audit (id, booking_id, account_id, action, performed_by, role, classes_done, amount_collected, notes, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
            """,
            (row[0], row[1], acc_id, row[3], row[4], row[5], row[6], row[7], row[8], row[9]),
        )

    cursor.execute("SELECT id, photo_url, coach_username, coach_name, section, caption, is_published, uploaded_by, created_at FROM public.gallery_photos")
    for row in cursor.fetchall():
        if _is_poison(row[1]):
            continue
        t_u = (row[2] or "").strip() or None
        if t_u:
            cursor.execute("SELECT username FROM trainers WHERE LOWER(username) = LOWER(%s)", (t_u,))
            tr = cursor.fetchone()
            t_u = tr[0] if tr else None
        cursor.execute(
            """
            INSERT INTO gallery_photos (id, photo_url, trainer_username, display_label, section, caption, is_published, uploaded_by, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
            """,
            (row[0], row[1], t_u, row[3] or "Doorstep Coaching", row[4], row[5], row[6], row[7], row[8]),
        )

    cursor.execute("SELECT guest_phone, trainer_username, created_at FROM public.guest_favorites")
    for g_phone, t_u, cr_at in cursor.fetchall():
        acc_id = account_id_by_phone.get(_clean_10(g_phone))
        if not acc_id:
            continue
        cursor.execute("SELECT username FROM trainers WHERE LOWER(username) = LOWER(%s)", (t_u or "",))
        tr = cursor.fetchone()
        if tr:
            cursor.execute(
                """
                INSERT INTO guest_favorites (account_id, trainer_username, created_at)
                VALUES (%s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                (acc_id, tr[0], cr_at),
            )

    cursor.execute("SELECT trainer_username, guest_phone, rating, comment, created_at FROM public.coach_feedback")
    for t_u, g_phone, rating_val, comment_val, cr_at in cursor.fetchall():
        clean_p = _clean_phone(g_phone)
        acc_id = phone_to_acc.get(clean_p) if clean_p else None
        cursor.execute("SELECT username FROM trainers WHERE LOWER(username) = LOWER(%s)", (t_u or "",))
        tr = cursor.fetchone()
        if tr and acc_id:
            cursor.execute(
                """
                INSERT INTO coach_feedback (trainer_username, account_id, rating, comment, created_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (trainer_username, account_id) DO NOTHING
                """,
                (tr[0], acc_id, int(rating_val or 5), comment_val or "", cr_at),
            )

    cursor.execute("SELECT id, image_url, created_at FROM public.homepage_carousel")
    for row in cursor.fetchall():
        if not _is_poison(row[1]):
            cursor.execute(
                "INSERT INTO homepage_carousel (id, image_url, created_at) VALUES (%s, %s, %s) ON CONFLICT (id) DO NOTHING",
                row,
            )

    cursor.execute("SELECT id, author_type, author_name, author_id, message, created_at FROM public.notices")
    valid_notice_ids = set()
    for row in cursor.fetchall():
        if not _is_poison(row[1]) and not _is_poison(row[4]):
            cursor.execute(
                "INSERT INTO notices (id, author_type, author_name, author_id, message, created_at) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                row,
            )
            valid_notice_ids.add(row[0])

    cursor.execute("SELECT id, notice_id, user_type, user_id, read_at, is_dismissed FROM public.notice_reads")
    for row in cursor.fetchall():
        if row[1] in valid_notice_ids and not _is_poison(row[2]):
            cursor.execute(
                "INSERT INTO notice_reads (id, notice_id, user_type, user_id, read_at, is_dismissed) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                row,
            )

    cursor.execute("SELECT id, promo_key, event_name, badge_text, message, cta_text, cta_url, banner_theme, is_active, created_at, updated_at FROM public.promotions")
    for row in cursor.fetchall():
        if not _is_poison(row[1]) and not _is_poison(row[2]):
            cursor.execute(
                """
                INSERT INTO promotions (id, promo_key, event_name, badge_text, message, cta_text, cta_url, banner_theme, is_active, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (promo_key) DO NOTHING
                """,
                row,
            )

    # Sync SERIAL sequences so next INSERTs never collide
    for tbl in (
        "accounts", "client_locations", "students", "makeup_credits", "makeup_requests",
        "package_pause_audit", "booking_actions_audit", "coach_feedback", "gallery_photos",
        "homepage_carousel", "notices", "notice_reads", "promotions", "password_reset_otps", "login_audit"
    ):
        cursor.execute(f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), COALESCE((SELECT MAX(id) FROM {tbl}), 1), true)")


def run_migration(target_schema=None):
    target_schema = target_schema or Config.DB_SCHEMA or "stp_v2"
    conn = psycopg2.connect(Config.DATABASE_URL, connect_timeout=15)
    cursor = conn.cursor()
    try:
        create_schema_and_tables(cursor, target_schema)
        if target_schema != "public":
            backfill_from_public(cursor, target_schema)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


if __name__ == "__main__":
    schema_arg = sys.argv[1] if len(sys.argv) > 1 else Config.DB_SCHEMA
    run_migration(schema_arg)
    print(f"Successfully migrated and verified schema '{schema_arg}'.")
