from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import calendar
from flask import has_request_context, session as flask_session

from core.db import get_db
from core.security import clean_phone
from services.package_tier_service import get_package_tier_info
from services.settings_service import get_setting
from services.pricing_service import get_pricing_config_dict

def get_admin_dashboard_data(current_user, data=None):
    """Fetch and process data specifically for the Admin dashboard using pooled queries."""
    from core.db import get_db
    from repositories import booking_repo, notice_repo, trainer_repo, visitor_repo

    if data is None:
        all_bookings = booking_repo.list_bookings_for_admin()
        data = {"bookings": all_bookings, "students": []}

    trainer_repo.ensure_trainer_availability_schema()
    conn = get_db()
    cursor = conn.cursor()

    # Fetch trainers with availability & active coaching location
    cursor.execute("""
        SELECT t.username, t.name, t.phone, t.email, t.experience, t.qualification, t.currently_working,
               t.residence_location, t.rating, t.is_approved, t.is_blocked, t.photos, t.id_proof,
               t.id_proof_file, t.qualification_file, t.id_proof_status, t.qualification_status,
               COALESCE(t.is_active, TRUE),
               COALESCE(
                   NULLIF(TRIM(al.active_location), ''),
                   NULLIF(TRIM(t.residence_location), ''),
                   ''
               ) AS active_location,
               COALESCE(t.profile_pic_url, '') AS profile_pic_url
        FROM trainers t
        LEFT JOIN (
            SELECT DISTINCT ON (LOWER(trainer_username))
                   LOWER(trainer_username) AS t_user,
                   location_name AS active_location
            FROM trainer_locations
            WHERE is_active = TRUE
            ORDER BY LOWER(trainer_username), id ASC
        ) al ON al.t_user = LOWER(t.username)
        ORDER BY t.name
    """)
    trainer_rows = cursor.fetchall()

    trainers_list = []
    for row in trainer_rows:
        photos_str = row[11] if row[11] else ""
        photos_list = [p for p in photos_str.split(",") if p]
        trainers_list.append({
            'username': row[0],
            'name': row[1],
            'phone': row[2],
            'email': row[3],
            'experience': row[4],
            'qualification': row[5],
            'currently_working': row[6],
            'residence_location': row[7],
            'rating': float(row[8]) if row[8] else 5.0,
            'is_approved': row[9],
            'is_blocked': row[10],
            'photos': photos_list,
            'id_proof': row[12] or "",
            'id_proof_file': row[13] or "",
            'qualification_file': row[14] or "",
            'id_proof_status': row[15] or "pending",
            'qualification_status': row[16] or "pending",
            'is_active': bool(row[17]),
            'active_location': row[18] or (row[7] or ""),
            'profile_pic': row[19] or "",
        })

    # Fetch recent guest account activity
    cursor.execute("""
        SELECT owner_name, phone, 'guest', current_login, previous_login
        FROM accounts
        WHERE current_login IS NOT NULL
        ORDER BY current_login DESC
        LIMIT 50
    """)
    activities_list = [
        {
            'user_name': row[0],
            'phone': row[1],
            'role': row[2],
            'current_login': row[3].strftime('%Y-%m-%d %H:%M:%S') if row[3] else '--',
            'previous_login': row[4].strftime('%Y-%m-%d %H:%M:%S') if row[4] else '--'
        }
        for row in cursor.fetchall()
    ]

    # Fetch package pause audit logs
    cursor.execute("SELECT id, booking_id, action, performed_by, pause_date, resume_date, is_auto_resume, reason, ip_address, created_at FROM package_pause_audit ORDER BY created_at DESC LIMIT 100")
    audit_logs = [
        {
            'id': r[0],
            'booking_id': r[1],
            'action': r[2],
            'performed_by': r[3],
            'pause_date': r[4],
            'resume_date': r[5],
            'is_auto_resume': r[6],
            'reason': r[7],
            'ip_address': r[8],
            'created_at': r[9].strftime('%Y-%m-%d %H:%M:%S') if r[9] else '--'
        }
        for r in cursor.fetchall()
    ]

    # Calculate today's sessions and weekly distribution
    today_str = datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%Y-%m-%d')
    today_sessions = []
    days_of_week = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
    day_counts = {d: 0 for d in days_of_week}

    bookings_data = [
        b for b in data.get('bookings', [])
        if (b.get('payment_status') or '').lower() != 'unconfirmed'
        and b.get('payment_request') != 'unconfirmed'
    ]
    for b in bookings_data:
        if today_str in b.get('calendar_dates', []):
            today_sessions.append({
                'time': b.get('time', '06:00 AM'),
                'student': b.get('student', '--'),
                'package': b.get('package', '--'),
                'trainer_username': b.get('trainer_username', 'asdf'),
                'booking_id': b.get('id')
            })
        sel_days = b.get('selected_days', '')
        if sel_days:
            for day in days_of_week:
                if day.lower() in sel_days.lower():
                    day_counts[day] += 1

    paused_bookings = [b for b in bookings_data if str(b.get('pause_status')).upper() == 'PAUSED']
    paused_packages_count = len(paused_bookings)
    today_date = datetime.now(ZoneInfo('Asia/Kolkata')).date()
    auto_resume_today_count = sum(1 for b in paused_bookings if b.get('auto_resume_date') == today_str)

    paused_this_week_count = 0
    for b in paused_bookings:
        p_date_str = b.get('pause_date')
        if p_date_str:
            try:
                p_date = datetime.strptime(p_date_str, '%Y-%m-%d').date()
                if 0 <= (today_date - p_date).days <= 7:
                    paused_this_week_count += 1
            except ValueError:
                pass

    resume_pending_count = sum(1 for b in bookings_data if b.get('pause_status') == 'Approval Pending')
    chart_data = [day_counts[d] for d in days_of_week]

    # Fetch normalized pricing plans
    packages_list = [
        {
            'id': idx + 1,
            'category': p['category'],
            'package_name': p['package_key'],
            'base_price': p['base_price'],
            'discount_percentage': p['discount_percentage'],
        }
        for idx, p in enumerate(notice_repo.get_pricing_plans())
    ]

    cursor.execute("SELECT id, image_url FROM homepage_carousel ORDER BY created_at DESC")
    carousel_images = [{'id': row[0], 'url': row[1]} for row in cursor.fetchall()]

    # Fetch all gallery photos joined with trainer info
    gallery_photos = []
    gallery_by_coach = {}
    try:
        cursor.execute("""
            SELECT g.id, g.photo_url, COALESCE(g.trainer_username, ''),
                   COALESCE(t.name, g.display_label, 'Admin / Academy'),
                   COALESCE(t.id_number, 'STP-PLATFORM'),
                   g.section, g.caption, g.is_published, g.uploaded_by, g.created_at
            FROM gallery_photos g
            LEFT JOIN trainers t ON LOWER(t.username) = LOWER(g.trainer_username)
            ORDER BY g.created_at DESC
        """)
        for row in cursor.fetchall():
            item = {
                'id': row[0],
                'url': row[1],
                'coach_username': row[2] or '',
                'coach_name': row[3] or 'Admin / Academy',
                'coach_id': row[4] or 'STP-PLATFORM',
                'section': row[5] or 'coaching',
                'caption': row[6] or '',
                'is_published': bool(row[7]),
                'uploaded_by': row[8] or 'coach',
                'created_at': row[9].strftime('%Y-%m-%d %H:%M') if row[9] else ''
            }
            gallery_photos.append(item)

            c_key = f"{item['coach_name']} • {item['coach_id']}"
            if c_key not in gallery_by_coach:
                gallery_by_coach[c_key] = {
                    'coach_name': item['coach_name'],
                    'coach_id': item['coach_id'],
                    'coach_username': item['coach_username'],
                    'photos': []
                }
            gallery_by_coach[c_key]['photos'].append(item)
    except Exception as ge:
        print("Note: Gallery photos query in dashboard_service:", ge)

    published_gallery_count = sum(1 for p in gallery_photos if p['is_published'])
    pending_gallery_count = len(gallery_photos) - published_gallery_count

    # CRM overview breakdowns (computed in-memory from already-loaded bookings & trainers)
    total_revenue = sum(int(b.get('fee') or 0) for b in bookings_data if str(b.get('payment_status') or b.get('status') or '').lower() == 'paid')
    pending_revenue = sum(int(b.get('fee') or 0) for b in bookings_data if str(b.get('payment_status') or b.get('status') or '').lower() != 'paid')
    active_bookings_count = sum(1 for b in bookings_data if not b.get('is_completed') and str(b.get('pause_status') or '').upper() != 'PAUSED')
    completed_bookings_count = sum(1 for b in bookings_data if b.get('is_completed'))
    paid_bookings_count = sum(1 for b in bookings_data if str(b.get('payment_status') or b.get('status') or '').lower() == 'paid')
    pending_payments_count = len(bookings_data) - paid_bookings_count
    pending_coach_approvals = sum(1 for t in trainers_list if not t.get('is_approved'))

    pkg_counts = {'Single': 0, 'Monthly': 0, 'Long Term': 0, 'Custom': 0, 'Demo': 0}
    for b in bookings_data:
        raw_p = str(b.get('package') or 'Single').strip().lower()
        if raw_p == 'demo':
            pkg_counts['Demo'] += 1
        elif 'single' in raw_p:
            pkg_counts['Single'] += 1
        elif 'month' in raw_p and ('3' in raw_p or '6' in raw_p or '9' in raw_p or '12' in raw_p or 'year' in raw_p or '_' in raw_p):
            pkg_counts['Long Term'] += 1
        elif 'month' in raw_p:
            pkg_counts['Monthly'] += 1
        else:
            pkg_counts['Custom'] += 1

    # 6-month trend labels & booked vs completed series
    month_labels = []
    month_keys = []
    cur_m = today_date.replace(day=1)
    for _ in range(6):
        month_keys.append(cur_m.strftime('%Y-%m'))
        month_labels.append(cur_m.strftime('%b'))
        prev_day = cur_m - timedelta(days=1)
        cur_m = prev_day.replace(day=1)
    month_keys.reverse()
    month_labels.reverse()
    booked_by_m = {k: 0 for k in month_keys}
    completed_by_m = {k: 0 for k in month_keys}
    for b in bookings_data:
        sd = str(b.get('start_date') or '')[:7]
        if sd in booked_by_m:
            booked_by_m[sd] += 1
            if b.get('is_completed'):
                completed_by_m[sd] += 1

    visitor_analytics = visitor_repo.get_visitor_analytics_summary()

    return {
        'trainers': trainers_list,
        'bookings': bookings_data,
        'students': data.get('students', []),
        'today_sessions': today_sessions,
        'activities': activities_list,
        'visitor_analytics': visitor_analytics,
        'chart_data': chart_data,
        'paused_packages_count': paused_packages_count,
        'auto_resume_today_count': auto_resume_today_count,
        'paused_this_week_count': paused_this_week_count,
        'resume_pending_count': resume_pending_count,
        'audit_logs': audit_logs,
        'packages': packages_list,
        'carousel_images': carousel_images,
        'gallery_photos': gallery_photos,
        'gallery_by_coach': gallery_by_coach,
        'published_gallery_count': published_gallery_count,
        'pending_gallery_count': pending_gallery_count,
        'pricing_config': get_pricing_config_dict(),
        'admin_crm': {
            'total_revenue': total_revenue,
            'pending_revenue': pending_revenue,
            'active_bookings_count': active_bookings_count,
            'completed_bookings_count': completed_bookings_count,
            'paid_bookings_count': paid_bookings_count,
            'pending_payments_count': pending_payments_count,
            'pending_coach_approvals': pending_coach_approvals,
            'package_labels': list(pkg_counts.keys()),
            'package_values': list(pkg_counts.values()),
            'trend_labels': month_labels,
            'trend_booked': [booked_by_m[k] for k in month_keys],
            'trend_completed': [completed_by_m[k] for k in month_keys],
        }
    }


def get_all_packages():
    """Fetch normalized pricing plans grouped for templates."""
    from repositories.notice_repo import get_pricing_plans
    pkg_dict = {}
    for idx, p in enumerate(get_pricing_plans()):
        bp = p['base_price']
        dp = p['discount_percentage']
        final_price = int(bp - (bp * dp / 100.0)) if dp > 0 else bp
        item = {
            'id': idx + 1,
            'category': p['category'],
            'package_name': p['package_key'],
            'base_price': bp,
            'discount_percentage': dp,
            'final_price': final_price,
        }
        pkg_dict.setdefault(p['category'], {})[p['package_key']] = item
    return pkg_dict


def _parse_date_tokens(val):
    if not val:
        return set()
    if isinstance(val, str):
        return {d.strip() for d in val.split(',') if d.strip()}
    return {str(d).strip() for d in val if str(d).strip()}


def _is_confirmed_booking(b):
    ps = (b.get('payment_status') or '').lower()
    if ps:
        return ps != 'unconfirmed'
    return b.get('payment_request') != 'unconfirmed'


def get_trainer_dashboard_data(trainer_username, data=None):
    """Fetch and process data specifically for the Trainer dashboard."""
    if data is None:
        from repositories import booking_repo
        user_bookings = [
            b for b in booking_repo.list_bookings_for_trainer(trainer_username)
            if _is_confirmed_booking(b)
        ]
        data = {'bookings': user_bookings, 'students': []}
    trainer_user_lower = (trainer_username or 'asdf').strip().lower()

    user_bookings = [
        b for b in data.get('bookings', [])
        if (b.get('trainer_username') or 'asdf').strip().lower() == trainer_user_lower
        and _is_confirmed_booking(b)
    ]
    
    assigned_student_keys = set(
        ((b.get('owner_name') or '').strip().lower(), b.get('owner_phone'))
        for b in user_bookings
    )
    user_students = [
        s for s in data.get('students', [])
        if isinstance(s, dict)
        and ((s.get('owner_name') or '').strip().lower(), s.get('owner_phone')) in assigned_student_keys
    ]
    base_data = _process_common_dashboard_data(user_bookings, user_students, 'trainer', trainer_username)
    
    # Custom Trainer Metrics
    # 1. Pending Approvals
    from repositories import makeup_repo
    pending_pauses = [b for b in user_bookings if b.get('pause_status') == 'Approval Pending']
    pending_payments = [
        b for b in user_bookings
        if (b.get('payment_status') or '').lower() in ('pending_verification', 'pay_later', 'not_paid')
        and (b.get('lifecycle_status') or '').lower() != 'cancelled'
    ]
    pending_makeups = [
        r for r in makeup_repo.list_requests_for_trainer(trainer_username)
        if str(r.get('status') or '').lower() == 'pending'
    ]
    
    # 2. Earnings and Trends (Monthly)
    ist_now = datetime.now(ZoneInfo('Asia/Kolkata'))
    current_year = ist_now.year
    current_month = ist_now.month
    
    monthly_earnings = [0] * 12
    monthly_bookings = [0] * 12
    total_earnings = 0
    earnings_by_month = {}
    earnings_by_year = {}
    for b in user_bookings:
        ps = str(b.get('payment_status', '')).lower()
        status = str(b.get('status', '')).lower()
        is_paid = ps == 'paid' or status == 'paid'
        fee = int(b.get('fee', 0) or 0)
        if is_paid:
            total_earnings += fee
            
        start_date_str = (b.get('start_date') or b.get('created_at') or '').strip().split('T')[0].split(' ')[0]
        if start_date_str:
            try:
                dt = datetime.strptime(start_date_str, '%Y-%m-%d')
                if dt.year == current_year:
                    if is_paid:
                        monthly_earnings[dt.month - 1] += fee
                    monthly_bookings[dt.month - 1] += 1
                
                if is_paid:
                    ym_key = dt.strftime('%Y-%m')
                    y_key = str(dt.year)
                    earnings_by_month[ym_key] = earnings_by_month.get(ym_key, 0) + fee
                    earnings_by_year[y_key] = earnings_by_year.get(y_key, 0) + fee
            except ValueError:
                pass
                    
    students_this_month = 0
    students_last_month = 0
    for b in user_bookings:
        start_date_str = b.get('start_date')
        if start_date_str:
            try:
                dt = datetime.strptime(start_date_str, '%Y-%m-%d')
                if dt.year == current_year and dt.month == current_month:
                    students_this_month += 1
                elif (dt.year == current_year and dt.month == current_month - 1) or (current_month == 1 and dt.year == current_year - 1 and dt.month == 12):
                    students_last_month += 1
            except ValueError:
                pass
                
    trend_growth = students_this_month - students_last_month

    # 3. Feedback and Ratings
    feedbacks = []
    avg_rating = 0.0
    available_slots = "[]"
    try:
        from core.db import get_db
        conn = get_db()
        cursor = conn.cursor()

        cursor.execute("SELECT rating, available_slots FROM trainers WHERE LOWER(username) = LOWER(%s)", (trainer_username,))
        row = cursor.fetchone()
        if row:
            if row[0]:
                avg_rating = float(row[0])
            if row[1]:
                available_slots = row[1]

        cursor.execute("""
            SELECT COALESCE(a.owner_name, 'Swimmer'), cf.rating, cf.comment, cf.created_at
            FROM coach_feedback cf
            LEFT JOIN accounts a ON a.id = cf.account_id
            WHERE LOWER(cf.trainer_username) = LOWER(%s)
            ORDER BY cf.created_at DESC LIMIT 10
        """, (trainer_username,))
        fb_rows = cursor.fetchall()
        if not fb_rows:
            try:
                cursor.execute("""
                    SELECT COALESCE(NULLIF(TRIM(guest_name), ''), 'Swimmer'), rating, comment, created_at
                    FROM public.coach_feedback
                    WHERE LOWER(trainer_username) = LOWER(%s)
                    ORDER BY created_at DESC LIMIT 10
                """, (trainer_username,))
                fb_rows = cursor.fetchall()
            except Exception:
                conn.rollback()
                fb_rows = []

        for f in fb_rows:
            feedbacks.append({
                'guest_name': f[0],
                'rating': f[1],
                'comment': f[2] or '',
                'created_at': f[3].strftime('%b %d, %Y') if f[3] else ''
            })
        if fb_rows:
            avg_rating = round(sum(float(f[1] or 0) for f in fb_rows) / len(fb_rows), 2)
    except Exception as e:
        print(f"Error fetching feedback: {e}")

    # 4. Pending Session Confirmations for Coach (Triggered when session ends)
    today_str = ist_now.strftime('%Y-%m-%d')
    current_time_dt = ist_now.replace(tzinfo=None)
    pending_confirmations = []

    for b in user_bookings:
        if b.get('is_completed'):
            continue
        if str(b.get('pause_status', '')).upper() in ('PAUSED', 'PAUSE'):
            continue
        if str(b.get('status', '')).lower() in ('cancelled', 'deleted'):
            continue

        calendar_dates = b.get('calendar_dates', [])
        b_time = (b.get('time') or '06:00 AM').strip()
        attended_sessions = _parse_date_tokens(b.get('attended_sessions'))
        skipped_dates = _parse_date_tokens(b.get('skipped_dates'))

        # Only check today's scheduled sessions on active packages
        if today_str in calendar_dates:
            try:
                session_dt = datetime.strptime(f"{today_str} {b_time}", '%Y-%m-%d %I:%M %p')
                end_dt = session_dt + timedelta(hours=1)

                # If session end time has passed
                if current_time_dt >= end_dt:
                    # Neither confirmed attended nor marked as makeup/skipped
                    if today_str not in attended_sessions and today_str not in skipped_dates:
                        end_time_str = end_dt.strftime('%I:%M %p')
                        pending_confirmations.append({
                            'booking_id': str(b.get('id')),
                            'student_name': b.get('student', '--'),
                            'session_date': today_str,
                            'session_date_display': session_dt.strftime('%d %b %Y'),
                            'time': b_time,
                            'end_time': end_time_str,
                            'time_range': f"{b_time} - {end_time_str}",
                            'location': b.get('location', '--'),
                            'package': b.get('package', '--'),
                            'is_today': True
                        })
            except Exception:
                continue

    base_data.update({
        'pending_pauses': pending_pauses,
        'pending_payments': pending_payments,
        'pending_makeups': pending_makeups,
        'pending_confirmations': pending_confirmations,
        'monthly_earnings': monthly_earnings,
        'monthly_bookings': monthly_bookings,
        'month_earnings': monthly_earnings[current_month - 1],
        'yearly_earnings': sum(monthly_earnings),
        'total_earnings': total_earnings,
        'earnings_by_month': earnings_by_month,
        'earnings_by_year': earnings_by_year,
        'current_month': current_month,
        'current_month_name': ist_now.strftime('%B'),
        'current_year': current_year,
        'trend_growth': trend_growth,
        'students_this_month': students_this_month,
        'lifetime_students': len(assigned_student_keys),
        'avg_rating': avg_rating,
        'feedbacks': feedbacks,
        'available_slots': available_slots
    })

    try:
        from repositories import trainer_repo as _tr_repo
        _t_obj = _tr_repo.get_trainer_by_username(trainer_username)
        base_data['trainer_is_active'] = bool(_t_obj.get('is_active', True)) if _t_obj else True
        base_data['trainer_active_location'] = (_t_obj.get('active_location') or _t_obj.get('residence_location') or '') if _t_obj else ''
    except Exception:
        base_data['trainer_is_active'] = True
        base_data['trainer_active_location'] = ''
    
    return base_data

def get_guest_dashboard_data(current_user, current_phone, data=None):
    """Fetch and process data specifically for the Guest dashboard using targeted JOINs."""
    from repositories import account_repo, booking_repo

    current_user_lower = (current_user or '').strip().lower()
    current_phone_clean = clean_phone(current_phone)

    if data is None:
        acc = account_repo.find_account_by_phone(current_phone_clean)
        user_bookings = booking_repo.list_bookings_for_guest(account_id=acc['id']) if acc else []
        user_students = account_repo.get_students_for_account(acc['id']) if acc else []
    else:
        acc = None
        user_bookings = [
            b for b in data.get('bookings', [])
            if _is_confirmed_booking(b)
            and clean_phone(b.get('owner_phone')) == current_phone_clean
        ]
        user_students = [
            s for s in data.get('students', [])
            if isinstance(s, dict) and clean_phone(s.get('owner_phone')) == current_phone_clean
        ]
    result = _process_common_dashboard_data(user_bookings, user_students, 'guest', current_user)

    coaches_list = []
    favorite_usernames = set()
    try:
        conn = get_db()
        cursor = conn.cursor()

        cursor.execute(
            """
            SELECT gf.trainer_username
            FROM guest_favorites gf
            JOIN accounts a ON a.id = gf.account_id
            WHERE a.phone = %s
            """,
            (current_phone_clean,),
        )
        favorite_usernames = {row[0] for row in cursor.fetchall()}

        cursor.execute("""
            SELECT username, name, experience, qualification, currently_working, residence_location,
                   rating, photos, bio, specialties, instagram, facebook, twitter, youtube,
                   id_number, profile_pic_url
            FROM trainers
            WHERE is_approved = TRUE AND COALESCE(is_blocked, FALSE) = FALSE
            ORDER BY rating DESC, name
        """)

        for row in cursor.fetchall():
            coaches_list.append({
                'username': row[0],
                'name': row[1],
                'experience': row[2],
                'qualification': row[3],
                'currently_working': row[4],
                'residence_location': row[5],
                'rating': float(row[6]) if row[6] is not None else 5.0,
                'photos': row[7],
                'bio': row[8],
                'specialties': row[9],
                'instagram': row[10],
                'facebook': row[11],
                'twitter': row[12],
                'youtube': row[13],
                'is_favorited': row[0] in favorite_usernames,
                'profile_pic': row[15] or ''
            })
    except Exception as e:
        print("Error fetching coaches for guest dashboard:", e)

    result['available_coaches'] = coaches_list
    account_id = acc['id'] if acc else (user_bookings[0].get('account_id') if user_bookings else None)
    result['pending_feedback_prompt'] = get_pending_feedback_prompt(account_id, user_bookings)
    return result


def is_feedback_popup_package(package_name):
    """Return True for Monthly, Custom, or Long-Term (3/6/9/12 months) packages; False for Single/Demo."""
    tier = get_package_tier_info(package_name)
    return bool(tier.get("is_monthly") or tier.get("is_long_term"))


def get_pending_feedback_prompt(account_id, user_bookings, session_obj=None):
    """Select at most one completed eligible package for the post-completion bottom feedback overlay."""
    if session_obj is None and has_request_context():
        session_obj = flask_session
    if session_obj and session_obj.get("feedback_prompted_this_session"):
        return None
    if not account_id or not user_bookings:
        return None

    candidates = []
    for b in user_bookings:
        if not b.get("is_completed"):
            continue
        if str(b.get("lifecycle_status") or "").strip().lower() == "cancelled":
            continue
        trainer_username = (b.get("trainer_username") or "").strip()
        if not trainer_username:
            continue
        if not is_feedback_popup_package(b.get("package")):
            continue
        if int(b.get("feedback_prompt_count") or 0) >= 2:
            continue
        if not bool(b.get("feedback_prompt_cooldown_ok", True)):
            continue
        candidates.append(b)

    if not candidates:
        return None

    reviewed_map = {}
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT LOWER(trainer_username), created_at FROM coach_feedback WHERE account_id = %s",
                (account_id,),
            )
            for t_user, created_at in cur.fetchall():
                if t_user:
                    reviewed_map[str(t_user).strip().lower()] = created_at
    except Exception as e:
        print("Error checking coach_feedback for prompt:", e)

    filtered = []
    for b in candidates:
        t_lower = str(b.get("trainer_username") or "").strip().lower()
        rev_ts = reviewed_map.get(t_lower)
        if rev_ts is not None:
            rev_date = rev_ts.date() if hasattr(rev_ts, "date") else None
            start_raw = str(b.get("start_date") or "").strip()[:10]
            try:
                b_start = datetime.strptime(start_raw, "%Y-%m-%d").date() if start_raw else None
            except Exception:
                b_start = None
            if rev_date is None or b_start is None or rev_date >= b_start:
                continue
        filtered.append(b)

    if not filtered:
        return None

    filtered.sort(
        key=lambda b: (str(b.get("end_date") or b.get("start_date") or "1970-01-01")[:10], str(b.get("id") or "")),
        reverse=True,
    )
    chosen = filtered[0]
    tier = get_package_tier_info(chosen.get("package"))
    return {
        "booking_id": str(chosen.get("id") or ""),
        "booking_code": chosen.get("booking_code") or str(chosen.get("id") or ""),
        "trainer_username": chosen.get("trainer_username"),
        "trainer_name": chosen.get("trainer_name") or chosen.get("trainer_username") or "Coach",
        "student_name": chosen.get("student") or chosen.get("student_name") or "Swimmer",
        "package": chosen.get("package") or "Package",
        "package_label": tier.get("name") or chosen.get("package") or "Package",
        "end_date": chosen.get("end_date_display") or chosen.get("end_date") or "",
        "completed_classes": int(chosen.get("completed_classes") or 0),
        "total_classes": int(chosen.get("total_classes") or 0),
        "prompt_number": int(chosen.get("feedback_prompt_count") or 0) + 1,
    }

def _process_common_dashboard_data(user_bookings, user_students, current_role, current_user):
    """Shared metrics and analytics logic for Trainer and Guest dashboards."""
    ist_now = datetime.now(ZoneInfo('Asia/Kolkata'))
    current_year = ist_now.year
    current_month = ist_now.month
    today_day = ist_now.day
    today_date = ist_now.date()
    current_month_name = ist_now.strftime('%B %Y')

    total_swimmers = len(user_students)
    active_bookings = sum(1 for b in user_bookings if not b.get('is_completed', False))
    completed_bookings = sum(1 for b in user_bookings if b.get('is_completed', False))
    
    has_active_package = any(not b.get('is_completed', False) and str(b.get('status', '')).strip().lower() in ('active', 'confirmed', 'paid') for b in user_bookings)
    has_monthly_custom = any(not b.get('is_completed', False) and str(b.get('status', '')).strip().lower() in ('active', 'confirmed', 'paid') and b.get('package') in ('Monthly', 'Custom') for b in user_bookings)
    has_pausable_package = any(not b.get('is_completed', False) and b.get('is_long_term', False) for b in user_bookings)

    for b in user_bookings:
        raw_s = b.get('student')
        if raw_s:
            b['student'] = ' '.join(w.capitalize() for w in str(raw_s).split())
        b['is_paused'] = str(b.get('pause_status', '')).upper() in ('PAUSED', 'PAUSE')
        if b.get('end_date'):
            try:
                b['end_date_display'] = datetime.strptime(str(b['end_date']), '%Y-%m-%d').strftime('%d %b %Y')
            except Exception:
                b['end_date_display'] = str(b['end_date'])
        else:
            b['end_date_display'] = '--'

        if b.get('auto_resume_date'):
            try:
                b['auto_resume_date_display'] = datetime.strptime(str(b['auto_resume_date']), '%Y-%m-%d').strftime('%d %b %Y')
            except Exception:
                b['auto_resume_date_display'] = str(b['auto_resume_date'])
        else:
            b['auto_resume_date_display'] = '--'

    monthly_revenue = sum(int(b.get('fee', 0) or 0) for b in user_bookings if str(b.get('status', '')).lower() == 'paid')
    pending_payments = sum(int(b.get('fee', 0) or 0) for b in user_bookings if str(b.get('status', '')).lower() != 'paid')

    total_sessions = sum(int(b.get('total_classes', 0) or 0) for b in user_bookings)
    completed_sessions = sum(int(b.get('completed_classes', 0) or 0) for b in user_bookings)
    remaining_sessions = sum(int(b.get('remaining_classes', 0) or 0) for b in user_bookings)
    total_makeup_credits = sum(b.get('available_makeup_credits_count', 0) for b in user_bookings)
    expired_makeup_credits = sum(b.get('expired_makeup_credits_count', 0) for b in user_bookings)
    makeup_sessions = total_makeup_credits
    available_makeup_cards = []
    expired_makeup_cards = []

    for b in user_bookings:
        raw_student = b.get('student', '--')
        formatted_student = ' '.join(w.capitalize() for w in str(raw_student).split()) if raw_student else '--'
        for c in b.get('available_credits_list', []):
            available_makeup_cards.append({
                'credit_id': c['id'],
                'booking_id': str(b.get('id')),
                'student_name': formatted_student,
                'package': b.get('package', '--'),
                'original_date': c['original_date'],
                'created_at': c.get('created_at'),
                'trainer_username': b.get('trainer_username'),
                'valid_until': b.get('end_date_display', '--'),
                'status': 'available'
            })
        for c in b.get('expired_credits_list', []):
            expired_makeup_cards.append({
                'credit_id': c['id'],
                'booking_id': str(b.get('id')),
                'student_name': formatted_student,
                'package': b.get('package', '--'),
                'original_date': c['original_date'],
                'created_at': c.get('created_at'),
                'trainer_username': b.get('trainer_username'),
                'valid_until': b.get('end_date_display', '--'),
                'status': 'expired'
            })
    total_skips_remaining = sum(int(b.get('skip_remaining', 0) or 0) for b in user_bookings)

    booked_dates = set()
    makeup_dates = set()

    for booking in user_bookings:
        booking_time = (booking.get('time') or '06:00 AM').strip()
        skipped_set = _parse_date_tokens(booking.get('skipped_dates'))
        for session_date in booking.get('calendar_dates', []):
            if session_date in skipped_set:
                continue
            try:
                dt = datetime.strptime(session_date, '%Y-%m-%d')
                session_datetime = datetime.strptime(f"{session_date} {booking_time}", '%Y-%m-%d %I:%M %p')
                session_end = session_datetime + timedelta(hours=1)
                if dt.year == current_year and dt.month == current_month and session_end > ist_now.replace(tzinfo=None):
                    booked_dates.add(dt.day)
            except Exception:
                pass

        for makeup_date in booking.get('used_makeup_dates', []):
            try:
                dt = datetime.strptime(str(makeup_date), '%Y-%m-%d')
                if dt.year == current_year and dt.month == current_month:
                    makeup_dates.add(dt.day)
            except Exception:
                pass

    cal = calendar.Calendar(firstweekday=0)
    calendar_days = []
    for week in cal.monthdayscalendar(current_year, current_month):
        for day in week:
            if day == 0:
                calendar_days.append({'day': None, 'is_today': False, 'is_booked': False, 'is_makeup': False})
            else:
                calendar_days.append({
                    'day': day,
                    'is_today': day == today_day,
                    'is_booked': day in booked_dates,
                    'is_makeup': day in makeup_dates
                })

    current_date_display = ist_now.strftime('%A, %d %b %Y')
    
    if current_role == 'trainer':
        hero_message = f'Manage {len(user_students)} swimmers and {len(user_bookings)} bookings from one place.'
    else:
        hero_message = 'Track sessions, bookings, payments and swimmer progress from one place.'

    next_session_name = '--'
    next_session_date = '--'
    next_session_time = '--'
    guest_upcoming_sessions = []
    trainer_upcoming_slots = []
    trainer_remaining_slots = 0
    upcoming_sessions = []
    all_future_sessions = []

    student_colors = {}
    color_classes = ['#06b6d4', '#f59e0b', '#10b981', '#8b5cf6', '#ec4899', '#f43f5e', '#3b82f6']
    color_idx = 0

    guest_upcoming_raw = []

    for booking in user_bookings:
        booking_time = (booking.get('time') or '').strip()
        student_name = booking.get('student', '--')
        completed_classes = int(booking.get('completed_classes', 0) or 0)
        
        if student_name not in student_colors:
            student_colors[student_name] = color_classes[color_idx % len(color_classes)]
            color_idx += 1
            
        skipped_set = _parse_date_tokens(booking.get('skipped_dates'))
        booking_future = []
        for session_date in booking.get('calendar_dates', []):
            if session_date in skipped_set:
                continue
            try:
                session_datetime = datetime.strptime(f"{session_date} {booking_time}", '%Y-%m-%d %I:%M %p')
                current_time = ist_now.replace(tzinfo=None)
                if session_datetime >= current_time:
                    session_info = {
                        'datetime': session_datetime,
                        'student': student_name,
                        'time': booking_time,
                        'booking_id': booking.get('id'),
                        'raw_date': session_date,
                        'completed_classes': completed_classes,
                        'color_code': student_colors[student_name]
                    }
                    booking_future.append(session_info)
            except Exception:
                continue
                
        booking_future.sort(key=lambda x: x['datetime'])
        all_future_sessions.extend(booking_future)
        
        if completed_classes == 0:
            guest_upcoming_raw.extend(booking_future[:1])
        else:
            guest_upcoming_raw.extend(booking_future[:3])

    all_future_sessions.sort(key=lambda x: x['datetime'])
    guest_upcoming_raw.sort(key=lambda x: x['datetime'])
    upcoming_sessions = all_future_sessions

    if current_role == 'trainer':
        slot_counts = {}
        for session in upcoming_sessions:
            date_text = session['datetime'].strftime('%d %b')
            time_text = session['datetime'].strftime('%I:%M %p')
            slot_key = (date_text, time_text)
            if slot_key not in slot_counts:
                slot_counts[slot_key] = {'count': 0, 'swimmers': []}
            slot_counts[slot_key]['count'] += 1
            slot_counts[slot_key]['swimmers'].append(session.get('student', '--'))
            
        sorted_slots = sorted(slot_counts.items(), key=lambda x: datetime.strptime(f"{x[0][0]} {x[0][1]}", "%d %b %I:%M %p"))
        trainer_remaining_slots = max(len(sorted_slots) - 3, 0)
        trainer_upcoming_slots = [
            {
                'date': date_text,
                'slot': time_text,
                'count': slot_data['count'],
                'swimmer_names': ', '.join(slot_data['swimmers'][:2]) + (f" +{len(slot_data['swimmers']) - 2} More" if len(slot_data['swimmers']) > 2 else '')
            }
            for (date_text, time_text), slot_data in sorted_slots[:3]
        ]
    elif guest_upcoming_raw:
        guest_upcoming_sessions = [
            {
                'name': s['student'],
                'date': s['datetime'].strftime('%d %b'),
                'time': s['time'],
                'booking_id': s['booking_id'],
                'raw_date': s['raw_date'],
                'completed_classes': s['completed_classes'],
                'color_code': s['color_code']
            }
            for s in guest_upcoming_raw
        ]
        next_session = guest_upcoming_raw[0]
        next_session_name = next_session['student']
        next_session_date = next_session['datetime'].strftime('%d %b')
    booking_map = {str(b.get('id')): b for b in user_bookings}
    guest_all_future = [
        {
            'name': s['student'],
            'date': s['datetime'].strftime('%d %b %Y'),
            'time': s['time'],
            'booking_id': s['booking_id'],
            'raw_date': s['raw_date'],
            'skip_remaining': booking_map.get(str(s['booking_id']), {}).get('skip_remaining', 0),
            'skip_eligible': booking_map.get(str(s['booking_id']), {}).get('skip_eligible', False),
            'package': booking_map.get(str(s['booking_id']), {}).get('package', '')
        }
        for s in all_future_sessions[:25]
    ]
    total_packages = len(user_bookings)
    active_packages = active_bookings
    completed_packages = completed_bookings
    active_package_name = 'No Package'
    active_package_valid_till = '--'
    package_status = 'Active'

    active_booking = None
    for booking in sorted(user_bookings, key=lambda b: str(b.get('end_date', '')), reverse=True):
        if not booking.get('is_completed', False):
            active_booking = booking
            break

    if active_booking:
        active_package_name = active_booking.get('package', 'No Package')
        valid_till = active_booking.get('end_date')
        if valid_till:
            try:
                active_package_valid_till = datetime.strptime(str(valid_till), '%Y-%m-%d').strftime('%d %b %Y')
            except Exception:
                active_package_valid_till = str(valid_till)
        try:
            expiry_date = datetime.strptime(str(active_booking.get('end_date')), '%Y-%m-%d').date()
            if expiry_date < ist_now.date():
                package_status = 'Expired'
        except Exception:
            pass

    enriched_students = []
    for swimmer in user_students:
        swimmer_name = (swimmer.get('name') or '').strip()
        swimmer_bookings = [b for b in user_bookings if (b.get('student') or '').strip().lower() == swimmer_name.lower()]
        
        completed_total = sum(int(b.get('completed_classes', 0) or 0) for b in swimmer_bookings)
        sessions_total = sum(int(b.get('total_classes', 0) or 0) for b in swimmer_bookings)
        
        next_session_dt = ''
        future_dates = []
        for booking in swimmer_bookings:
            skipped_set = _parse_date_tokens(booking.get('skipped_dates'))
            for session_date in booking.get('calendar_dates', []):
                if session_date in skipped_set:
                    continue
                try:
                    dt = datetime.strptime(session_date, '%Y-%m-%d').date()
                    if dt >= ist_now.date():
                        future_dates.append(dt)
                except Exception:
                    pass
        if future_dates:
            next_session_dt = min(future_dates).strftime('%d %b %Y')
            
        active_pkg = ''
        active_bkg = None
        for b in sorted(swimmer_bookings, key=lambda b: str(b.get('end_date', '')), reverse=True):
            if not b.get('is_completed', False):
                active_bkg = b
                break
        if active_bkg:
            active_pkg = active_bkg.get('package', '')
            
        swimmer_copy = dict(swimmer)
        swimmer_copy['name'] = ' '.join(w.capitalize() for w in swimmer_name.split()) if swimmer_name else ''
        swimmer_copy['completed_sessions'] = completed_total
        swimmer_copy['total_sessions'] = sessions_total
        swimmer_copy['next_session'] = next_session_dt
        swimmer_copy['package'] = active_pkg
        swimmer_copy['color_code'] = student_colors.get(swimmer_name, '#06b6d4')
        enriched_students.append(swimmer_copy)
        
    user_students = enriched_students

    from core.db import get_db
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT location_snapshot FROM bookings WHERE location_snapshot IS NOT NULL AND TRIM(location_snapshot) <> '' ORDER BY location_snapshot")
    location_suggestions = [row[0] for row in cursor.fetchall() if row[0]]

    # Notifications & Notices
    notification_list = []
    notice_message = ""
    
    if current_role == 'trainer':
        cursor.execute("SELECT notice FROM trainers WHERE username = %s", (current_user,))
        row_notice = cursor.fetchone()
        notice_message = row_notice[0] if (row_notice and row_notice[0]) else "Welcome to SwimTrackPro! Use • to separate multiple announcements."
        
        for b in user_bookings:
            if str(b.get('status', '')).lower() == 'pending verification':
                notification_list.append(f"💰 Payment verification needed for {b.get('student', 'Swimmer')}'s {b.get('package')} package.")
            if b.get('delete_requested'):
                notification_list.append(f"🗑️ Deletion requested by {b.get('student', 'Swimmer')} for booking #{b.get('id')}.")
            for req in b.get('makeup_requests', []):
                if req.get('status') == 'pending':
                    notification_list.append(f"⏳ Pending Make-up request for {b.get('student', 'Swimmer')} on {req.get('requested_date')}.")
    else:
        # Determine assigned trainers from in-progress bookings
        in_progress_trainers = list(set([
            b.get("trainer_username") 
            for b in user_bookings 
            if b.get("trainer_username") and str(b.get("status", "")).strip().lower() in ('active', 'confirmed', 'paid')
        ]))
        
        if in_progress_trainers:
            import os
            try:
                from config import ADMIN_USERNAME
            except ImportError:
                ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
                
            if ADMIN_USERNAME not in in_progress_trainers:
                in_progress_trainers.append(ADMIN_USERNAME)
                
            placeholders = ", ".join(["%s"] * len(in_progress_trainers))
            cursor.execute(f"SELECT name, notice FROM trainers WHERE username IN ({placeholders}) AND is_approved = TRUE", tuple(in_progress_trainers))
        else:
            cursor.execute("SELECT name, notice FROM trainers WHERE is_approved = TRUE")
            
        rows_notice = cursor.fetchall()
        announcements_list = []
        for name, notice in rows_notice:
            if notice:
                for ann in notice.split("•"):
                    ann_text = ann.strip()
                    if ann_text:
                        prefix = "Admin" if str(name).lower() == "admin" else f"Coach {name.title()}"
                        announcements_list.append(f"{prefix}: {ann_text}")
        if announcements_list:
            notice_message = " • ".join(announcements_list)
            for ann in announcements_list:
                notification_list.append(f"📢 Notice: {ann}")
                
        for b in user_bookings:
            if str(b.get('status', '')).lower() != 'paid':
                notification_list.append(f"💰 Payment due: Please complete payment of ₹{b.get('fee')} for {b.get('student')}'s {b.get('package')} package.")
            if b.get('has_available_makeup_credit'):
                notification_list.append(f"🔄 Make-up credit available for {b.get('student')} (Valid until {b.get('valid_until')}).")
                
    notification_count = len(notification_list)

    return {
        'bookings': user_bookings,
        'students': user_students,
        'total_swimmers': total_swimmers,
        'active_bookings': active_bookings,
        'has_active_package': has_active_package,
        'has_monthly_custom': has_monthly_custom,
        'has_pausable_package': has_pausable_package,
        'completed_bookings': completed_bookings,
        'monthly_revenue': monthly_revenue,
        'pending_payments': pending_payments,
        'total_sessions': total_sessions,
        'completed_sessions': completed_sessions,
        'remaining_sessions': remaining_sessions,
        'makeup_sessions': makeup_sessions,
        'total_makeup_credits': total_makeup_credits,
        'available_makeup_credits': total_makeup_credits,
        'expired_makeup_credits': expired_makeup_credits,
        'available_makeup_cards': available_makeup_cards,
        'expired_makeup_cards': expired_makeup_cards,
        'total_skips_remaining': total_skips_remaining,
        'location_suggestions': location_suggestions,
        'current_month_name': current_month_name,
        'today_day': today_day,
        'booked_dates': booked_dates,
        'makeup_dates': makeup_dates,
        'calendar_days': calendar_days,
        'notification_count': notification_count,
        'notification_list': notification_list,
        'hero_message': hero_message,
        'current_date_display': current_date_display,
        'next_session_name': next_session_name,
        'next_session_date': next_session_date,
        'next_session_time': next_session_time,
        'guest_upcoming_sessions': guest_upcoming_sessions,
        'guest_all_future': guest_all_future,
        'trainer_upcoming_slots': trainer_upcoming_slots,
        'trainer_remaining_slots': trainer_remaining_slots,
        'upcoming_sessions': upcoming_sessions,
        'active_package_name': active_package_name,
        'active_package_valid_till': active_package_valid_till,
        'package_status': package_status,
        'total_packages': total_packages,
        'active_packages': active_packages,
        'completed_packages': completed_packages,
        'received_amount': monthly_revenue,
        'pending_amount': pending_payments,
        'notice_message': notice_message,
        'account_holder_name': get_setting("account_holder_name", ""),
        'trainer_phone': get_setting("trainer_phone", ""),
        'upi_id': get_setting("upi_id", "")
    }
