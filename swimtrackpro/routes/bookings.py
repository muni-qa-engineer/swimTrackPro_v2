"""Booking creation and editing routes."""

from datetime import datetime, timedelta

from flask import flash, redirect, render_template, request, session, url_for, jsonify
from zoneinfo import ZoneInfo
from services.settings_service import get_setting
from services.booking_engine import parse_selected_days
from swimtrackpro.auth import login_required

from services.booking_engine import (
    generate_booking_code,
    generate_booking_id,
    generate_recurring_dates,
)
from services.email_service import (
    send_booking_confirmation_email,
    send_booking_alert_email,
)
from services.pricing_service import calculate_discounted_fee, get_pricing_config_dict
from services.package_tier_service import get_package_tier_info
from swimtrackpro.runtime import get_pg_connection, load_data


def book():
    if session.get('role') == 'trainer':
        flash('Trainer cannot create bookings directly')
        return redirect(url_for('index'))
    data = load_data()
    # Enhanced validation and logic for booking
    student = (request.form.get('student') or request.form.get('name') or request.form.get('owner_name') or '').strip()
    if student:
        student = ' '.join(w.capitalize() for w in student.split())
    if not student:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json or request.form.get('is_ajax') == 'true':
            return jsonify({'success': False, 'error': 'Please enter the swimmer / full name.'}), 400
        flash('Please enter your name.', 'warning')
        return redirect('/booking')

    date_str = (request.form.get('date') or request.form.get('start_date') or datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%Y-%m-%d')).strip()
    time_str = (request.form.get('time') or '').strip()

    is_ajax = (request.headers.get('X-Requested-With') == 'XMLHttpRequest' or 
               request.is_json or 
               request.form.get('is_ajax') == 'true')

    if not time_str:
        err_msg = 'Please select an available date and time slot.'
        if is_ajax:
            return jsonify({'success': False, 'error': err_msg}), 400
        flash(err_msg, 'warning')
        return redirect(request.referrer or '/booking')
    email = (request.form.get('email') or '').strip()
    package = request.form.get('package', 'Single')
    end_date = request.form.get('end_date') or date_str
    persons = int(request.form.get('persons') or 1)

    # Default fee based on package and group discount.
    session_count = None

    if package == 'Monthly':
        selected_days = request.form.get('selected_days', '')
        selected_days_list = [
            day.strip()
            for day in selected_days.split(',')
            if day.strip()
        ]
        session_count = len(selected_days_list)
        if session_count not in (2, 3):
            err_msg = 'Please select 2 or 3 weekly days for Monthly package.'
            if is_ajax:
                return jsonify({'success': False, 'error': err_msg}), 400
            flash(err_msg, 'danger')
            return redirect(request.referrer or '/booking')

    elif package in ('3_months', '6_months', '9_months', '12_months'):
        selected_days = request.form.get('selected_days', '')
        selected_days_list = [
            day.strip()
            for day in selected_days.split(',')
            if day.strip()
        ]
        if len(selected_days_list) != 3:
            err_msg = 'Please select 3 weekly training days for long term package.'
            if is_ajax:
                return jsonify({'success': False, 'error': err_msg}), 400
            flash(err_msg, 'danger')
            return redirect(request.referrer or '/booking')

    elif package == 'Custom':
        selected_days = request.form.get('selected_days', '')
        selected_days_list = [
            day.strip()
            for day in selected_days.split(',')
            if day.strip()
        ]
        if not selected_days_list:
            err_msg = 'Please select weekly training days for Custom package.'
            if is_ajax:
                return jsonify({'success': False, 'error': err_msg}), 400
            flash(err_msg, 'danger')
            return redirect(request.referrer or '/booking')
        session_count = len(
            generate_recurring_dates(
                date_str,
                end_date,
                selected_days
            )
        )
        if session_count < 1:
            err_msg = 'No session dates matched your selected days and date range.'
            if is_ajax:
                return jsonify({'success': False, 'error': err_msg}), 400
            flash(err_msg, 'danger')
            return redirect(request.referrer or '/booking')

    fee = calculate_discounted_fee(package, persons, session_count)
    if package == 'Demo':
        fee = 0

    # V0044.0 - Custom package fee: prefer client calculated fee if positive, else use server calculate_discounted_fee
    if package == 'Custom':
        try:
            client_custom_fee = int(float(request.form.get('fee', 0) or 0))
            if client_custom_fee > 0:
                fee = client_custom_fee
        except Exception:
            pass

    # Allow manual fee override only for admin users.
    # Guest users always use the system-calculated fee.
    if session.get('role') == 'trainer':
        manual_fee = (request.form.get('fee') or '').strip()
        if manual_fee:
            try:
                fee = int(float(manual_fee))
            except ValueError:
                pass

    raw_phone = (request.form.get('phone') or request.form.get('owner_phone') or session.get('phone') or '').strip()
    owner_phone = "".join(character for character in raw_phone if character.isdigit())
    
    # Validate contact number if guest or provided
    if not session.get('user_name') or owner_phone:
        from services.validation_service import validate_contact_number
        is_valid_phone, phone_err = validate_contact_number(owner_phone)
        if not is_valid_phone:
            if is_ajax:
                return jsonify({'success': False, 'error': phone_err}), 400
            flash(phone_err, 'danger')
            return redirect(request.referrer or '/booking')
    else:
        owner_phone = session.get('phone') or 'unconfirmed'

    # If user is not logged in, prevent creating orphan/conflicting accounts on an already-registered phone
    if not session.get('user_name') and len(owner_phone) >= 10:
        from swimtrackpro.routes.authentication import _lookup_guest_account_by_phone
        ex_conn = get_pg_connection()
        ex_cur = ex_conn.cursor()
        try:
            existing_acc = _lookup_guest_account_by_phone(ex_cur, owner_phone)
        finally:
            ex_conn.close()
        if existing_acc.get('is_blocked'):
            err_msg = 'Your account has been suspended by the administrator.'
            if is_ajax:
                return jsonify({'success': False, 'error': err_msg}), 403
            flash(err_msg, 'danger')
            return redirect(request.referrer or '/booking')
        if existing_acc.get('found'):
            err_msg = 'User already exists with this mobile number. Please log in first (or use Find my Login Details) to book under your account.'
            if is_ajax:
                return jsonify({'success': False, 'error': err_msg, 'existing_user': True}), 400
            flash(err_msg, 'warning')
            return redirect(url_for('index', login='true', role='guest', prefill_phone=owner_phone[-10:]))

    # Enforce Demo session is strictly once per user / contact number / swimmer
    if package == 'Demo':
        sess_phone = "".join(c for c in (session.get('phone') or '') if c.isdigit())
        sess_user = (session.get('user_name') or '').strip().lower()
        effective_phone = owner_phone if len(owner_phone) >= 10 else sess_phone
        chk_conn = get_pg_connection()
        chk_cur = chk_conn.cursor()
        chk_cur.execute('''
            SELECT id, booking_code, student_name, start_date FROM bookings
            WHERE LOWER(package) = 'demo'
              AND (
                  (LENGTH(%s) >= 10 AND (owner_phone LIKE %s OR owner_phone LIKE %s))
                  OR (LENGTH(%s) >= 10 AND (owner_phone LIKE %s OR owner_phone LIKE %s))
                  OR (LENGTH(%s) > 0 AND (
                      LOWER(TRIM(student_name)) = LOWER(TRIM(%s))
                      OR LOWER(TRIM(owner_name)) = LOWER(TRIM(%s))
                      OR LOWER(TRIM(created_by)) = LOWER(TRIM(%s))
                  ))
                  OR (LENGTH(%s) > 0 AND (
                      LOWER(TRIM(student_name)) = %s
                      OR LOWER(TRIM(owner_name)) = %s
                      OR LOWER(TRIM(created_by)) = %s
                  ))
              )
            LIMIT 1
        ''', (
            effective_phone, f'%{effective_phone[-10:]}', f'{effective_phone[-10:]}%',
            sess_phone, f'%{sess_phone[-10:]}', f'{sess_phone[-10:]}%',
            student, student, student, student,
            sess_user, sess_user, sess_user, sess_user
        ))
        existing_demo = chk_cur.fetchone()
        chk_conn.close()

        if existing_demo:
            err_msg = 'Free Demo session is allowed only once per swimmer / contact number. Please choose a Single Day or Monthly package.'
            if is_ajax:
                return jsonify({'success': False, 'error': err_msg}), 400
            flash(err_msg, 'warning')
            return redirect('/booking?package=Monthly')

    # Normalize end date based on package
    if package in ('Single', 'Demo'):
        end_date = date_str
    elif package == 'Monthly':
        start_dt = datetime.strptime(date_str, '%Y-%m-%d').date()
        next_month = start_dt + timedelta(days=31)
        end_date = (next_month - timedelta(days=1)).strftime('%Y-%m-%d')
    # Validate that end date is not earlier than start date
    try:
        start_dt = datetime.strptime(date_str, '%Y-%m-%d').date()
        end_dt = datetime.strptime(end_date, '%Y-%m-%d').date()

        if end_dt < start_dt:
            err_msg = 'End date cannot be earlier than start date'
            if is_ajax:
                return jsonify({'success': False, 'error': err_msg}), 400
            flash(err_msg, 'danger')
            return redirect(request.referrer or '/booking')
    except Exception:
        err_msg = 'Invalid start or end date'
        if is_ajax:
            return jsonify({'success': False, 'error': err_msg}), 400
        flash(err_msg, 'danger')
        return redirect(request.referrer or '/booking')

    # Validate past date and past time slots against current IST
    ist_tz = ZoneInfo('Asia/Kolkata')
    ist_now = datetime.now(ist_tz).replace(tzinfo=None)
    ist_today = ist_now.date()

    try:
        selected_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        if selected_date < ist_today:
            err_msg = 'Cannot book past dates'
            if is_ajax:
                return jsonify({'success': False, 'error': err_msg}), 400
            flash(err_msg, 'danger')
            return redirect(request.referrer or '/booking')
    except Exception:
        err_msg = 'Invalid date'
        if is_ajax:
            return jsonify({'success': False, 'error': err_msg}), 400
        flash(err_msg, 'danger')
        return redirect(request.referrer or '/booking')

    # Prevent booking past time slots on today's date
    try:
        booking_time = datetime.strptime(time_str.split('-')[0].strip(), '%I:%M %p')
    except Exception:
        err_msg = 'Invalid time format'
        if is_ajax:
            return jsonify({'success': False, 'error': err_msg}), 400
        flash(err_msg, 'danger')
        return redirect(request.referrer or '/booking')

    if selected_date == ist_today:
        slot_dt = datetime.combine(selected_date, booking_time.time())
        if slot_dt <= ist_now:
            err_msg = f'The slot time ({time_str}) for today has already passed. Please select an upcoming date and time slot.'
            if is_ajax:
                return jsonify({'success': False, 'error': err_msg}), 400
            flash(err_msg, 'warning')
            return redirect(request.referrer or '/booking')

    booking_id = generate_booking_id(student, date_str, time_str)

    conn = get_pg_connection()
    cursor = conn.cursor()
    booking_code = generate_booking_code(cursor)
    print('GENERATED BOOKING CODE:', booking_code)

    new_booking_dates = generate_recurring_dates(
        date_str,
        end_date,
        request.form.get('selected_days', '')
    )

    # -------------------------------------------------
    # Recurring-date Trainer Location Conflict Check & Group Swimmer Handling
    # -------------------------------------------------
    # 1. Duplicate Booking Check (same student, same time)
    trainer_username = (request.form.get('trainer_username') or 'asdf').strip().lower()
    new_location = (request.form.get('location') or '').strip().lower()
    owner_name = session.get('user_name') or (request.form.get('owner_name') or '').strip() or student.strip()
    current_user_lower = (session.get('user_name') or owner_name).strip().lower()

    # 1. Duplicate Booking Check (same student, same time)
    for b in data['bookings']:
        try:
            if b.get('payment_request') == 'unconfirmed' or b.get('status') == 'unconfirmed':
                continue
            b_owner = (b.get('owner_name') or '').strip().lower()
            same_student = (b.get('student', '').strip().lower() == student.strip().lower() and 
                            b_owner == current_user_lower)
            if not same_student:
                continue
            
            existing_start = str(b.get('start_date', ''))
            existing_end = str(b.get('end_date', b.get('start_date', '')))
            existing_days = b.get('selected_days', '')
            existing_booking_dates = generate_recurring_dates(existing_start, existing_end, existing_days)
            
            overlapping_dates = set(new_booking_dates) & set(existing_booking_dates)
            if not overlapping_dates:
                continue
                
            existing_time_str = b.get('time')
            if not existing_time_str: continue
            
            existing_time = datetime.strptime(existing_time_str.split('-')[0].strip(), '%I:%M %p')
            time_diff = abs((booking_time - existing_time).total_seconds()) / 60
            
            if time_diff < 60:
                err_msg = 'Duplicate booking already exists for this swimmer and time slot.'
                if is_ajax:
                    return jsonify({'success': False, 'error': err_msg}), 400
                flash(err_msg, 'warning')
                return redirect('/booking?booking_conflict=true')
        except Exception:
            continue

    # 2. Coach Availability & Group Swimming Check
    group_swimmers = set()
    for b in data['bookings']:
        try:
            if b.get('payment_request') == 'unconfirmed' or b.get('status') == 'unconfirmed':
                continue
            if b.get('trainer_username', '').strip().lower() != trainer_username:
                continue
                
            existing_start = str(b.get('start_date', ''))
            existing_end = str(b.get('end_date', b.get('start_date', '')))
            existing_days = b.get('selected_days', '')
            existing_booking_dates = generate_recurring_dates(existing_start, existing_end, existing_days)
            
            overlapping_dates = set(new_booking_dates) & set(existing_booking_dates)
            if not overlapping_dates:
                continue
                
            existing_time_str = b.get('time')
            if not existing_time_str: continue
            
            existing_time = datetime.strptime(existing_time_str.split('-')[0].strip(), '%I:%M %p')
            time_diff = abs((booking_time - existing_time).total_seconds()) / 60
            
            if time_diff < 60:
                existing_location = b.get('location', '').strip().lower()
                if existing_location != new_location:
                    suggested_time = (existing_time + timedelta(hours=1)).strftime('%I:%M %p')
                    err_msg = f'The slot is already booked in another location. Suggested time for this coach: {suggested_time}'
                    if is_ajax:
                        return jsonify({'success': False, 'error': err_msg}), 400
                    flash(f'The slot is already booked in other location. Please change timing, coach or location. Suggested time for this coach: {suggested_time}', 'warning')
                    return redirect('/booking?location_conflict=true')
                else:
                    group_swimmer_name = b.get('student')
                    if group_swimmer_name and group_swimmer_name.strip().lower() != student.strip().lower():
                        group_swimmers.add(group_swimmer_name)
        except Exception:
            continue
            
    if group_swimmers:
        swimmer_names = ", ".join(group_swimmers)
        flash(f'You will swim along with a swimmer: {swimmer_names}', 'info')

    payment_choice = 'unconfirmed'
    status = 'unconfirmed'

    new_booking = {
        "id": booking_id,
        "booking_code": booking_code,
        "student": student,
        "created_by": session.get('user_name') or owner_name,
        "start_date": date_str,
        "end_date": end_date,
        "package": package,
        "selected_days": (
            datetime.strptime(date_str, '%Y-%m-%d').strftime('%A') 
            if package in ('Single', 'Demo') 
            else request.form.get('selected_days', '')
        ),
        "location": request.form.get('location', '').strip(),
        "email": email,
        "persons": persons,
        "time": time_str,
        "fee": fee,
        "status": status,
        "payment_request": payment_choice,
        "owner_name": owner_name,
        "owner_phone": owner_phone,
        "trainer_username": trainer_username,
    }

    # For 0 fee class or Demo or existing logged-in users, create swimmer if needed
    is_free_or_demo = (int(fee) == 0 or package == 'Demo')
    if is_free_or_demo or session.get('user_name'):
        existing_swimmer = next(
            (
                s for s in data['students']
                if isinstance(s, dict)
                and (s.get('name') or '').strip().lower() == student.strip().lower()
                and s.get('owner_name') == owner_name
                and s.get('owner_phone') == owner_phone
            ),
            None
        )

        if not existing_swimmer:
            swimmer_conn = get_pg_connection()
            swimmer_cursor = swimmer_conn.cursor()

            swimmer_cursor.execute('''
            INSERT INTO students (
                student_name,
                owner_name,
                owner_phone,
                skill_level
            ) VALUES (%s, %s, %s, %s)
            ''', (
                student.strip(),
                owner_name,
                owner_phone,
                request.form.get('skill_level', 'Beginner')
            ))

            swimmer_conn.commit()
            swimmer_conn.close()

    # Convert group_swimmers set to sorted list for deterministic indexing
    group_swimmers = sorted(group_swimmers)
    # Flash group swimmer info if needed
    if group_swimmers:
        if len(group_swimmers) == 1:
            flash(f'You are swimming along with {group_swimmers[0]}.', 'info')
        else:
            name1 = group_swimmers[0]
            name2 = group_swimmers[1] if len(group_swimmers) > 1 else ''
            others_count = len(group_swimmers) - 2
            if others_count > 0:
                flash(f'You are swimming along with {name1}, {name2} and {others_count} others.', 'info')
            else:
                flash(f'You are swimming along with {name1}, {name2}.', 'info')

    # Clean up any abandoned unconfirmed booking for this session
    prev_pending_id = session.get('pending_booking_id')
    if prev_pending_id:
        try:
            cursor.execute(
                "DELETE FROM bookings WHERE id = %s AND (status = 'unconfirmed' OR payment_request = 'unconfirmed')",
                (str(prev_pending_id),)
            )
        except Exception as e:
            print("Cleanup prior unconfirmed booking error:", e)

    cursor.execute('''
    INSERT INTO bookings (
        id,
        booking_code,
        student_name,
        created_by,
        start_date,
        end_date,
        package,
        selected_days,
        location,
        persons,
        time,
        fee,
        status,
        payment_request,
        owner_name,
        owner_phone,
        email,
        trainer_username
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ''', (
        new_booking['id'],
        new_booking['booking_code'],
        new_booking['student'],
        new_booking['created_by'],
        new_booking['start_date'],
        new_booking['end_date'],
        new_booking['package'],
        new_booking['selected_days'],
        new_booking['location'],
        int(new_booking['persons']),
        new_booking['time'],
        int(new_booking['fee']),
        new_booking['status'],
        new_booking['payment_request'],
        new_booking['owner_name'],
        new_booking['owner_phone'],
        new_booking['email'],
        new_booking['trainer_username']
    ))

    conn.commit()
    conn.close()

    # If 0 fee booking or Demo, auto-confirm booking and create account immediately
    if int(fee) == 0 or package == 'Demo':
        if not session.get('user_name'):
            session['role'] = 'guest'
            session['user_name'] = owner_name
            session['phone'] = owner_phone

            try:
                act_conn = get_pg_connection()
                act_cursor = act_conn.cursor()
                act_cursor.execute(
                    "SELECT id, current_login, id_number FROM user_activity WHERE LOWER(user_name) = LOWER(%s) AND role = %s ORDER BY current_login DESC",
                    (owner_name.lower(), "guest")
                )
                act_rows = act_cursor.fetchall()
                if act_rows:
                    act_row = act_rows[0]
                    session["id_number"] = act_row[2] or "STPS0000"
                    act_cursor.execute(
                        "UPDATE user_activity SET previous_login = %s, current_login = CURRENT_TIMESTAMP, phone = %s WHERE id = %s",
                        (act_row[1], owner_phone, act_row[0])
                    )
                else:
                    act_cursor.execute("SELECT MAX(CAST(SUBSTRING(id_number FROM 5) AS INTEGER)) FROM user_activity WHERE id_number LIKE 'STPS%'")
                    max_guest_val = act_cursor.fetchone()[0] or 0
                    new_id_number = f"STPS{max_guest_val + 1:04d}"
                    session["id_number"] = new_id_number

                    act_cursor.execute(
                        "INSERT INTO user_activity (user_name, phone, role, current_login, previous_login, id_number) VALUES (%s, %s, %s, CURRENT_TIMESTAMP, NULL, %s)",
                        (owner_name, owner_phone, "guest", new_id_number)
                    )
                act_conn.commit()
                act_conn.close()
            except Exception as e:
                print("Auto-login user activity error:", e)

        try:
            cf_conn = get_pg_connection()
            cf_cur = cf_conn.cursor()
            cf_cur.execute(
                "UPDATE bookings SET status = 'Paid', payment_request = 'paid' WHERE id = %s",
                (booking_id,)
            )
            cf_conn.commit()
            cf_conn.close()

            # Send confirmation and alert emails
            send_booking_confirmation_email({
                'id': booking_id,
                'booking_code': booking_code,
                'student': student,
                'date': date_str,
                'time': time_str,
                'fee': 0,
                'persons': persons,
                'package': package,
                'location': request.form.get('location', '').strip(),
                'email': email,
                'owner_name': owner_name,
                'owner_phone': owner_phone,
                'trainer_username': trainer_username
            })
            send_booking_alert_email({
                'id': booking_id,
                'booking_code': booking_code,
                'student': student,
                'date': date_str,
                'time': time_str,
                'fee': 0,
                'persons': persons,
                'package': package,
                'location': request.form.get('location', '').strip(),
                'email': email,
                'owner_name': owner_name,
                'owner_phone': owner_phone,
                'trainer_username': trainer_username
            })
        except Exception as cf_err:
            print("Auto-confirm demo error:", cf_err)

        flash('Your Demo booking has been confirmed! Welcome to SwimTrackPro.', 'success')
        redirect_url = '/my-bookings?booking_success=true'
    else:
        # Paid package: do NOT create user_activity account or permanent guest session yet!
        # Do NOT send confirmation email yet — booking is unconfirmed until swimmer confirms on payment_options page.
        session['pending_booking_id'] = booking_id
        session['pending_guest_name'] = owner_name
        session['pending_guest_phone'] = owner_phone
        redirect_url = f'/payment_options/{booking_id}'

    if is_ajax:
        return jsonify({
            'success': True,
            'booking_id': booking_id,
            'redirect_url': redirect_url,
            'co_swimmers': list(group_swimmers)
        })

    return redirect(redirect_url)

def edit_booking(booking_id):
    data = load_data()

    # Find booking safely
    booking = next((b for b in data['bookings'] if str(b['id']) == str(booking_id)), None)

    if not booking:
        flash("Booking not found", "warning")
        return redirect(url_for('my_bookings_page'))

    # Trainer check
    if session.get('role') == 'trainer':
        trainer_user = session.get('trainer_username') or 'asdf'
        if (booking.get('trainer_username') or 'asdf').strip().lower() != trainer_user.strip().lower():
            flash("Unauthorized action", "danger")
            return redirect(url_for('my_bookings_page'))

    # Active booking guard for regular users
    is_active_booking = (booking.get('completed_classes', 0) or 0) > 0 or str(booking.get('status') or '').strip().lower() == 'active'
    if session.get('role') not in ('admin', 'trainer') and is_active_booking:
        flash("Active bookings cannot be edited.", "warning")
        return redirect(url_for('my_bookings_page'))

    conn = get_pg_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT username, name, available_slots FROM trainers ORDER BY name")
    trainers = [{"username": row[0], "name": row[1], "available_slots": row[2] or "[]"} for row in cursor.fetchall()]
    conn.close()

    # Prepare safe formatted dates & package for template pre-fill
    def to_input_date(d):
        if not d:
            return ''
        if hasattr(d, 'strftime'):
            return d.strftime('%Y-%m-%d')
        s = str(d).strip()
        for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d %b %Y', '%Y/%m/%d'):
            try:
                return datetime.strptime(s, fmt).strftime('%Y-%m-%d')
            except Exception:
                pass
        return s

    def normalize_time_slot(t_str):
        if not t_str:
            return '06:00 AM'
        s = str(t_str).strip()
        for fmt in ('%I:%M %p', '%I:%M%p', '%H:%M'):
            try:
                dt = datetime.strptime(s, fmt)
                hour = dt.hour % 12
                if hour == 0:
                    hour = 12
                ampm = 'PM' if dt.hour >= 12 else 'AM'
                return f"{hour:02d}:{dt.minute:02d} {ampm}"
            except Exception:
                pass
        return s

    raw_pkg = str(booking.get('package') or '').strip().lower()
    if 'demo' in raw_pkg:
        norm_pkg = 'Demo'
    elif 'single' in raw_pkg:
        norm_pkg = 'Single'
    elif '12' in raw_pkg or 'year' in raw_pkg:
        norm_pkg = '12_months'
    elif '9' in raw_pkg:
        norm_pkg = '9_months'
    elif '6' in raw_pkg:
        norm_pkg = '6_months'
    elif '3' in raw_pkg:
        norm_pkg = '3_months'
    elif 'custom' in raw_pkg:
        norm_pkg = 'Custom'
    elif 'monthly' in raw_pkg:
        norm_pkg = 'Monthly'
    else:
        norm_pkg = booking.get('package', 'Single')

    raw_days = booking.get('selected_days') or ''
    if isinstance(raw_days, list):
        selected_days_list = [str(d).strip() for d in raw_days if str(d).strip()]
    else:
        selected_days_list = [d.strip() for d in str(raw_days).split(',') if d.strip()]

    booking_prepared = dict(booking)
    booking_prepared['start_date'] = to_input_date(booking.get('start_date'))
    booking_prepared['end_date'] = to_input_date(booking.get('end_date'))
    booking_prepared['time'] = normalize_time_slot(booking.get('time'))
    booking_prepared['normalized_package'] = norm_pkg
    booking_prepared['selected_days_list'] = selected_days_list

    # Render edit page with booking data and user role
    return render_template(
        'editBooking.html',
        booking=booking_prepared,
        role=session.get('role', 'guest'),
        trainers=trainers,
        pricing_config=get_pricing_config_dict()
    )

def update_booking(booking_id):
    data = load_data()

    # Find booking safely
    booking = next((b for b in data['bookings'] if str(b['id']) == str(booking_id)), None)

    if not booking:
        flash("Booking not found", "warning")
        return redirect(url_for('my_bookings_page'))

    # Trainer check
    if session.get('role') == 'trainer':
        trainer_user = session.get('trainer_username') or 'asdf'
        if (booking.get('trainer_username') or 'asdf').strip().lower() != trainer_user.strip().lower():
            flash("Unauthorized action", "danger")
            return redirect(url_for('my_bookings_page'))

    # Active booking guard for regular users
    is_active_booking = (booking.get('completed_classes', 0) or 0) > 0 or str(booking.get('status') or '').strip().lower() == 'active'
    if session.get('role') not in ('admin', 'trainer') and is_active_booking:
        flash("Active bookings cannot be edited.", "warning")
        return redirect(url_for('my_bookings_page'))

    old_values = {
        'student': booking.get('student', ''),
        'start_date': booking.get('start_date', ''),
        'end_date': booking.get('end_date', ''),
        'package': booking.get('package', ''),
        'selected_days': booking.get('selected_days', ''),
        'location': booking.get('location', ''),
        'time': booking.get('time', ''),
        'fee': booking.get('fee', ''),
        'persons': booking.get('persons', '')
    }

    # Get updated values
    student = request.form['student'].strip()
    date_str = request.form['date'].strip()
    time_str = (request.form.get('time') or '').strip()

    if not time_str:
        flash('Please select a valid time slot before saving changes.', 'warning')
        return redirect(url_for('edit_booking', booking_id=booking_id))

    package = request.form.get('package', 'Single').strip()
    end_date = (request.form.get('end_date') or '').strip()
    if not end_date:
        end_date = date_str

    try:
        persons = int(request.form.get('persons') or 1)
    except Exception:
        persons = 1
    persons = max(1, min(5, persons))

    # Selected class days
    selected_days = request.form.getlist('selected_days')
    selected_days_str = ', '.join(selected_days)

    # Normalize end date based on package
    if package in ('Single', 'Demo'):
        end_date = date_str
    elif package == 'Monthly':
        start_dt = datetime.strptime(date_str, '%Y-%m-%d').date()
        next_month = start_dt + timedelta(days=31)
        end_date = (next_month - timedelta(days=1)).strftime('%Y-%m-%d')
    elif package == '3_months':
        start_dt = datetime.strptime(date_str, '%Y-%m-%d').date()
        next_target = start_dt + timedelta(days=93)
        end_date = (next_target - timedelta(days=1)).strftime('%Y-%m-%d')
    elif package == '6_months':
        start_dt = datetime.strptime(date_str, '%Y-%m-%d').date()
        next_target = start_dt + timedelta(days=186)
        end_date = (next_target - timedelta(days=1)).strftime('%Y-%m-%d')
    elif package == '9_months':
        start_dt = datetime.strptime(date_str, '%Y-%m-%d').date()
        next_target = start_dt + timedelta(days=279)
        end_date = (next_target - timedelta(days=1)).strftime('%Y-%m-%d')
    elif package == '12_months':
        start_dt = datetime.strptime(date_str, '%Y-%m-%d').date()
        next_target = start_dt + timedelta(days=372)
        end_date = (next_target - timedelta(days=1)).strftime('%Y-%m-%d')

    # Validate that end date is not earlier than start date
    try:
        start_dt = datetime.strptime(date_str, '%Y-%m-%d').date()
        end_dt = datetime.strptime(end_date, '%Y-%m-%d').date()

        if end_dt < start_dt:
            flash('End date cannot be earlier than start date', 'warning')
            return redirect(url_for('edit_booking', booking_id=booking_id))
    except Exception:
        flash('Invalid start or end date', 'warning')
        return redirect(url_for('edit_booking', booking_id=booking_id))

    if session.get('role') not in ('admin', 'trainer'):
        ist_now = datetime.now(ZoneInfo('Asia/Kolkata')).replace(tzinfo=None)
        if start_dt < ist_now.date():
            flash('Cannot update booking to a past date.', 'warning')
            return redirect(url_for('edit_booking', booking_id=booking_id))
        try:
            edit_time = datetime.strptime(time_str.split('-')[0].strip(), '%I:%M %p').time()
            if start_dt == ist_now.date() and datetime.combine(start_dt, edit_time) <= ist_now:
                flash(f'The slot time ({time_str}) for today has already passed. Please choose an upcoming time slot or future date.', 'warning')
                return redirect(url_for('edit_booking', booking_id=booking_id))
        except Exception:
            pass

        if package == 'Demo' and str(booking.get('package') or '') != 'Demo':
            flash('Free Demo session is allowed only once per user. Please keep or select a regular package.', 'warning')
            return redirect(url_for('edit_booking', booking_id=booking_id))

    # Default fee based on package and group discount
    session_count = None
    if package == 'Monthly':
        session_count = len([day.strip() for day in selected_days if day.strip()])
    elif package in ('3_months', '6_months', '9_months', '12_months'):
        session_count = 3
    elif package == 'Custom':
        session_count = len(
            generate_recurring_dates(
                date_str,
                end_date,
                selected_days_str
            )
        )

    fee = calculate_discounted_fee(package, persons, session_count)
    if package == 'Demo':
        fee = 0

    # If client submitted fee calculated by authoritative frontend PricingEngine:
    client_fee = request.form.get('fee')
    if client_fee:
        try:
            parsed_fee = int(float(client_fee))
            if parsed_fee > 0:
                fee = parsed_fee
        except Exception:
            pass

    if session.get('role') == 'trainer':
        manual_fee = (request.form.get('fee') or '').strip()
        if manual_fee:
            try:
                fee = int(float(manual_fee))
            except ValueError:
                pass

    # Convert selected days list to comma-separated string
    selected_days_str = ', '.join(selected_days)

    # Prevent overlapping bookings when editing
    try:
        booking_time = datetime.strptime(time_str, '%I:%M %p')
    except Exception:
        flash('Invalid time format')
        return redirect(url_for('edit_booking', booking_id=booking_id))

    new_booking_dates = generate_recurring_dates(
        date_str,
        end_date,
        selected_days_str
    )

    # --- Recurring-date Trainer Location Conflict Check (same as in book()) ---
    new_location = (request.form.get('location') or '').strip().lower()
    
    # 1. Duplicate Booking Check (same student, same time)
    for b in data['bookings']:
        try:
            # Skip the booking currently being edited
            if str(b.get('id')) == str(booking_id):
                continue
                
            same_student = (b.get('student', '').strip().lower() == student.strip().lower() and 
                            b.get('owner_name') == session.get('user_name'))
            if not same_student:
                continue
            
            existing_start = str(b.get('start_date', ''))
            existing_end = str(b.get('end_date', b.get('start_date', '')))
            existing_days = b.get('selected_days', '')
            existing_booking_dates = generate_recurring_dates(existing_start, existing_end, existing_days)
            
            overlapping_dates = set(new_booking_dates) & set(existing_booking_dates)
            if not overlapping_dates:
                continue
                
            existing_time_str = b.get('time')
            if not existing_time_str: continue
            
            existing_time = datetime.strptime(existing_time_str.split('-')[0].strip(), '%I:%M %p')
            time_diff = abs((booking_time - existing_time).total_seconds()) / 60
            
            if time_diff < 60:
                flash('Duplicate booking already exists.', 'warning')
                return redirect(url_for('edit_booking', booking_id=booking_id))
        except Exception:
            continue

    # 2. Coach Availability & Group Swimming Check
    group_swimmers = set()
    for b in data['bookings']:
        try:
            # Skip the booking currently being edited
            if str(b.get('id')) == str(booking_id):
                continue
                
            trainer_username = booking.get('trainer_username', 'asdf').strip().lower()
            if b.get('trainer_username', '').strip().lower() != trainer_username:
                continue
                
            existing_start = str(b.get('start_date', ''))
            existing_end = str(b.get('end_date', b.get('start_date', '')))
            existing_days = b.get('selected_days', '')
            existing_booking_dates = generate_recurring_dates(existing_start, existing_end, existing_days)
            
            overlapping_dates = set(new_booking_dates) & set(existing_booking_dates)
            if not overlapping_dates:
                continue
                
            existing_time_str = b.get('time')
            if not existing_time_str: continue
            
            existing_time = datetime.strptime(existing_time_str.split('-')[0].strip(), '%I:%M %p')
            time_diff = abs((booking_time - existing_time).total_seconds()) / 60
            
            if time_diff < 60:
                existing_location = b.get('location', '').strip().lower()
                new_location = request.form.get('location', '').strip().lower()
                if existing_location != new_location:
                    suggested_time = (existing_time + timedelta(hours=1)).strftime('%I:%M %p')
                    flash(f'The slot is already booked in other location. Please change timing, coach or location. Suggested time for this coach: {suggested_time}', 'warning')
                    return redirect(url_for('edit_booking', booking_id=booking_id))
                else:
                    group_swimmer_name = b.get('student')
                    if group_swimmer_name and group_swimmer_name.strip().lower() != student.strip().lower():
                        group_swimmers.add(group_swimmer_name)
        except Exception:
            continue
            
    if group_swimmers:
        swimmer_names = ", ".join(group_swimmers)
        flash(f'You will swim along with a swimmer: {swimmer_names}', 'info')

    # Update values
    booking['student'] = student
    booking['start_date'] = date_str
    booking['end_date'] = end_date
    booking['package'] = package
    booking['selected_days'] = selected_days_str
    booking['location'] = request.form.get('location', '').strip()
    booking['time'] = time_str
    booking['fee'] = fee

    booking['persons'] = persons

    payment_choice = request.form.get('payment_status', 'Not Paid')
    booking['payment_request'] = payment_choice

    role = session.get('role')

    # Guest payment request flow
    if role != 'trainer':

        if payment_choice == 'Paid':
            booking['status'] = 'Pending'
        else:
            booking['status'] = 'Not Paid'

    # Trainer edit flow
    else:

        # Trainer uses same edit dropdown
        if payment_choice == 'Paid':
            booking['status'] = 'Paid'
        else:
            booking['status'] = 'Not Paid'

    curr_status = str(booking.get('status') or '').strip().lower()
    curr_pkg_status = str(booking.get('package_status') or '').strip().lower()
    is_admin = (role in ('admin', 'trainer'))

    # Swimmers can edit & change coach while status is 'Booked'.
    # Once status turns 'Active', coach change can only be done by Admin.
    is_active = (curr_status in ('active', 'confirmed', 'paid')) or (curr_pkg_status == 'active' and curr_status not in ('booked', 'not paid', 'pending', 'unconfirmed'))
    can_change_coach = is_admin or not is_active

    if can_change_coach and request.form.get('trainer_username'):
        trainer_username = request.form.get('trainer_username').strip().lower()
        booking['trainer_username'] = trainer_username

    conn = get_pg_connection()
    cursor = conn.cursor()

    cursor.execute('''
    UPDATE bookings
    SET
        student_name = %s,
        start_date = %s,
        end_date = %s,
        package = %s,
        selected_days = %s,
        location = %s,
        time = %s,
        fee = %s,
        persons = %s,
        status = %s,
        payment_request = %s,
        trainer_username = %s
    WHERE id = %s
    ''', (
        booking['student'],
        booking['start_date'],
        booking['end_date'],
        booking['package'],
        booking['selected_days'],
        booking['location'],
        booking['time'],
        int(booking['fee']),
        int(booking['persons']),
        booking['status'],
        booking['payment_request'],
        booking['trainer_username'],
        str(booking_id)
    ))

    changes = []

    field_labels = {
        'student': 'Swimmer',
        'start_date': 'Start Date',
        'end_date': 'End Date',
        'package': 'Package',
        'selected_days': 'Selected Days',
        'location': 'Location',
        'time': 'Time',
        'fee': 'Fee',
        'persons': 'Persons'
    }

    for field, label in field_labels.items():
        old_value = str(old_values.get(field, ''))
        new_value = str(booking.get(field, ''))

        if old_value != new_value:
            changes.append({
                'field': label,
                'old': old_value,
                'new': new_value
            })

    conn.commit()
    conn.close()

    if changes:
        print('BOOKING UPDATED:', changes)

    flash("Booking updated successfully!", "success")
    return redirect('/my-bookings')

def is_date_holiday_or_closed(date_str):
    holidays = get_setting("public_holidays", ["2026-08-15", "2026-10-02", "2026-12-25"])
    closures = get_setting("pool_closures", [])
    return (date_str in holidays) or (date_str in closures)

def check_single_date_conflict(*, booking_id, trainer_username, student, owner_name, time_str, location, date_str, existing_bookings):
    for b in existing_bookings:
        if str(b.get("id")) == str(booking_id):
            continue
        if str(b.get("status")).strip().lower() == "cancelled":
            continue
        
        # Check trainer conflict (same trainer, same time, different location)
        if str(b.get("trainer_username", "")).strip().lower() == str(trainer_username).strip().lower():
            if date_str in b.get("calendar_dates", []):
                if b.get("time") == time_str:
                    if b.get("location", "").strip().lower() != location.strip().lower():
                        conflict_dt = datetime.strptime(date_str, '%Y-%m-%d')
                        conflict_date_str = conflict_dt.strftime('%d %b %Y')
                        return f"Trainer already has a session with {b.get('student', 'another swimmer')} at {b.get('location', '')} on {conflict_date_str} at {time_str}."
        
        # Check duplicate booking check for same student/owner within 1 hour
        if b.get("student") == student and b.get("owner_name") == owner_name:
            if date_str in b.get("calendar_dates", []):
                try:
                    t1 = datetime.strptime(time_str, '%I:%M %p')
                    t2 = datetime.strptime(b.get("time"), '%I:%M %p')
                    if abs((t1 - t2).total_seconds()) / 60 < 60:
                        conflict_dt = datetime.strptime(date_str, '%Y-%m-%d')
                        conflict_date_str = conflict_dt.strftime('%d %b %Y')
                        return f"Duplicate booking conflict: Student already has a session at {b.get('time')} on {conflict_date_str}."
                except Exception:
                    pass
    return None

@login_required
def pause_booking():
    current_role = session.get("role", "guest")
    if current_role == "trainer":
        return jsonify({"success": False, "error": "Coaches cannot pause bookings."}), 403

    booking_id = request.form.get("booking_id")
    reason = (request.form.get("reason") or "Personal").strip()
    other_reason = (request.form.get("other_reason") or "").strip()
    comments = (request.form.get("comments") or "").strip()
    
    if not booking_id:
        return jsonify({"success": False, "error": "Booking ID is required."}), 400
        
    data = load_data()
    booking = next((b for b in data.get("bookings", []) if str(b["id"]) == str(booking_id)), None)
    
    if not booking:
        return jsonify({"success": False, "error": "Booking not found."}), 404
        
    if booking.get("owner_name") != session.get("user_name"):
        return jsonify({"success": False, "error": "Unauthorized action."}), 403
        
    if booking.get("is_completed") or booking.get("delete_requested") or str(booking.get("status")).strip().lower() == "cancelled":
        return jsonify({"success": False, "error": "Completed, cancelled, or delete-requested bookings cannot be paused."}), 400
        
    # Check package eligibility:
    # Monthly packages CANNOT be paused.
    # 3, 6, 9, 12 months packages CAN be paused.
    pkg_tier = get_package_tier_info(booking.get("package"))
    if not pkg_tier['is_long_term']:
        return jsonify({
            "success": False, 
            "error": "Pause package is only available for 3, 6, 9 and 12-month memberships. Monthly packages include up to 3 skip sessions."
        }), 400
        
    available_pause_days = int(booking.get("available_pause_days", 0))
    if available_pause_days <= 0:
        return jsonify({"success": False, "error": "All allocated pause days for this membership have been exhausted."}), 400

    if booking.get("pause_status") in ("Paused", "PAUSED"):
        return jsonify({"success": False, "error": "Booking is already paused."}), 400

    today_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    today_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    
    start_date_param = (request.form.get("start_date") or "").strip()
    start_date_str = start_date_param if start_date_param else today_str
    try:
        start_dt = datetime.strptime(start_date_str, "%Y-%m-%d").date()
    except Exception:
        start_dt = today_date
        start_date_str = today_str

    if start_dt < today_date:
        return jsonify({"success": False, "error": "Pause start date cannot be in the past."}), 400

    pause_days_input = request.form.get("pause_days")
    end_date_param = (request.form.get("end_date") or "").strip()

    if pause_days_input:
        try:
            requested_days = int(pause_days_input)
        except ValueError:
            requested_days = 7
    elif end_date_param:
        try:
            end_dt = datetime.strptime(end_date_param, "%Y-%m-%d").date()
            requested_days = (end_dt - start_dt).days
        except Exception:
            requested_days = min(7, available_pause_days)
    else:
        requested_days = min(7, available_pause_days)

    if requested_days < 1:
        return jsonify({"success": False, "error": "Pause duration must be at least 1 day."}), 400
    if requested_days > available_pause_days:
        return jsonify({"success": False, "error": f"Requested pause of {requested_days} days exceeds your available balance of {available_pause_days} days."}), 400

    auto_resume_dt = start_dt + timedelta(days=requested_days)
    auto_resume_date = auto_resume_dt.strftime("%Y-%m-%d")

    calendar_dates = booking.get("calendar_dates", [])
    completed_dates = [d for d in calendar_dates if d < start_date_str]
    remaining_dates = [d for d in calendar_dates if d >= start_date_str]
    remaining_count = len(remaining_dates)

    if remaining_count <= 0:
        return jsonify({"success": False, "error": "All classes are already completed."}), 400

    weekday_map = {
        'mon': 0, 'tue': 1, 'wed': 2, 'thu': 3, 'fri': 4, 'sat': 5, 'sun': 6
    }
    selected_days = booking.get("selected_days", "")
    valid_days = {
        weekday_map[d]
        for d in parse_selected_days(selected_days)
        if d in weekday_map
    }

    rescheduled_dates = []
    temp_date = auto_resume_dt
    while len(rescheduled_dates) < remaining_count:
        if (not valid_days) or (temp_date.weekday() in valid_days):
            date_candidate_str = temp_date.strftime('%Y-%m-%d')
            if not is_date_holiday_or_closed(date_candidate_str):
                rescheduled_dates.append(date_candidate_str)
        temp_date += timedelta(days=1)
        if (temp_date - auto_resume_dt).days > 730:
            break

    new_calendar = completed_dates + rescheduled_dates
    new_end_date = new_calendar[-1] if new_calendar else auto_resume_date

    conn = get_pg_connection()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE bookings
        SET pause_status = 'PAUSED',
            package_status = 'PAUSED',
            pause_used = TRUE,
            pause_count = COALESCE(pause_count, 0) + 1,
            pause_date = %s,
            pause_start_date = %s,
            auto_resume_date = %s,
            pause_end_date = %s,
            paused_days = %s,
            pause_reason = %s,
            pause_other_reason = %s,
            last_status_change = CURRENT_TIMESTAMP,
            calendar_dates_override = %s,
            end_date = %s,
            original_end_date = COALESCE(original_end_date, %s),
            remaining_classes_at_pause = %s
        WHERE id = %s
    """, (
        start_date_str,
        start_date_str,
        auto_resume_date,
        auto_resume_date,
        requested_days,
        reason,
        other_reason,
        ",".join(new_calendar),
        new_end_date,
        booking.get('end_date'),
        remaining_count,
        booking_id
    ))

    ip_address = request.remote_addr or ""
    cursor.execute("""
        INSERT INTO package_pause_audit (booking_id, action, performed_by, pause_date, resume_date, reason, ip_address)
        VALUES (%s, 'PAUSE', %s, %s, %s, %s, %s)
    """, (
        booking_id,
        session.get("user_name"),
        start_date_str,
        auto_resume_date,
        f"Paused for {requested_days} days. Reason: {reason}: {other_reason}" if other_reason else f"Paused for {requested_days} days. Reason: {reason}",
        ip_address
    ))

    conn.commit()
    conn.close()

    return jsonify({
        "success": True, 
        "message": f"⏸️ Package paused for {requested_days} days! Auto-resumes on {datetime.strptime(auto_resume_date, '%Y-%m-%d').strftime('%d %b %Y')}. Your membership expiry is extended to {datetime.strptime(new_end_date, '%Y-%m-%d').strftime('%d %b %Y')}."
    })

@login_required
def resume_booking():
    current_role = session.get("role", "guest")
    user_name = session.get("user_name")
    trainer_user = session.get("trainer_username")

    booking_id = request.form.get("booking_id")
    if not booking_id:
        return jsonify({"success": False, "error": "Booking ID is required."}), 400
        
    data = load_data()
    booking = next((b for b in data.get("bookings", []) if str(b["id"]) == str(booking_id)), None)
    
    if not booking:
        return jsonify({"success": False, "error": "Booking not found."}), 404
        
    # Authorization: Admin can resume any, Coach can resume assigned/unassigned, Swimmer can resume own
    if current_role == "admin":
        pass
    elif current_role == "trainer":
        booking_trainer = (booking.get('trainer_username') or booking.get('trainer') or '').strip().lower()
        trainer_user_clean = (trainer_user or '').strip().lower()
        trainer_name_clean = (user_name or '').strip().lower()
        is_coach_authorized = (
            (bool(trainer_user_clean) and (booking_trainer == trainer_user_clean or trainer_user_clean in booking_trainer or booking_trainer in trainer_user_clean)) or
            (bool(trainer_name_clean) and (booking_trainer == trainer_name_clean or trainer_name_clean in booking_trainer or booking_trainer in trainer_name_clean)) or
            booking_trainer in ('', 'asdf', 'unassigned') or
            not bool(booking_trainer)
        )
        if not is_coach_authorized:
            return jsonify({"success": False, "error": "You are not assigned to this booking."}), 403
    else:
        if booking.get("owner_name") != user_name:
            return jsonify({"success": False, "error": "Unauthorized action."}), 403
        
    if str(booking.get("pause_status", "")).upper() not in ("PAUSED", "PAUSE"):
        return jsonify({"success": False, "error": "Package is not currently paused."}), 400
        
    today_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    current_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()

    start_date_str = booking.get('pause_start_date') or booking.get('pause_date') or today_str
    try:
        start_dt = datetime.strptime(start_date_str, "%Y-%m-%d").date()
    except Exception:
        start_dt = current_date

    scheduled_days = int(booking.get("paused_days") or 0)
    actual_days = max(1, (current_date - start_dt).days)
    if scheduled_days > 0:
        actual_days = min(actual_days, scheduled_days)
        refund_days = max(0, scheduled_days - actual_days)
    else:
        refund_days = 0
    
    calendar_dates = booking.get("calendar_dates", [])
    completed_dates = [d for d in calendar_dates if d < today_str]
    remaining_count = int(booking.get("remaining_classes_at_pause") or max(len(calendar_dates) - len(completed_dates), 0))
    
    if remaining_count <= 0:
        return jsonify({"success": False, "error": "No remaining sessions to reschedule."}), 400
        
    weekday_map = {
        'mon': 0, 'tue': 1, 'wed': 2, 'thu': 3, 'fri': 4, 'sat': 5, 'sun': 6
    }
    selected_days = booking.get("selected_days", "")
    valid_days = {
        weekday_map[d]
        for d in parse_selected_days(selected_days)
        if d in weekday_map
    }
    
    standard_candidate_dates = []
    temp_date = current_date
    while len(standard_candidate_dates) < remaining_count:
        if (not valid_days) or (temp_date.weekday() in valid_days):
            date_candidate_str = temp_date.strftime('%Y-%m-%d')
            if not is_date_holiday_or_closed(date_candidate_str):
                standard_candidate_dates.append(date_candidate_str)
        temp_date += timedelta(days=1)
        if (temp_date - current_date).days > 730:
            break
            
    new_calendar = completed_dates + standard_candidate_dates
    new_end_date = new_calendar[-1] if new_calendar else today_str
    
    conn = get_pg_connection()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE bookings
        SET pause_status = 'ACTIVE',
            package_status = 'ACTIVE',
            used_pause_days = COALESCE(used_pause_days, 0) + %s,
            resume_date = %s,
            auto_resume_date = NULL,
            pause_end_date = NULL,
            last_status_change = CURRENT_TIMESTAMP,
            calendar_dates_override = %s,
            end_date = %s,
            remaining_classes_at_pause = NULL
        WHERE id = %s
    """, (
        actual_days,
        today_str,
        ",".join(new_calendar),
        new_end_date,
        booking_id
    ))
    
    ip_address = request.remote_addr or ""
    cursor.execute("""
        INSERT INTO package_pause_audit (booking_id, action, performed_by, resume_date, is_auto_resume, reason, ip_address)
        VALUES (%s, 'RESUME_EARLY', %s, %s, FALSE, %s, %s)
    """, (
        booking_id,
        session.get("user_name"),
        today_str,
        f"Early resume. {actual_days} pause days used, {refund_days} days refunded to pause pool.",
        ip_address
    ))
    
    conn.commit()
    conn.close()
    
    return jsonify({
        "success": True, 
        "message": f"Package resumed successfully! {refund_days} unused pause days have been credited back to your pool."
    })

def check_and_perform_auto_resumes():
    try:
        today_str = datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%Y-%m-%d')
        conn = get_pg_connection()
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT id, trainer_username, time, location, student_name, owner_name, selected_days, auto_resume_date, pause_date, paused_days
            FROM bookings
            WHERE pause_status = 'PAUSED' AND auto_resume_date <= %s
        """, (today_str,))
        paused_bookings = cursor.fetchall()
        
        if not paused_bookings:
            conn.close()
            return
            
        cursor.execute("SELECT id, student_name, owner_name, start_date, end_date, selected_days, time, location, status, trainer_username, calendar_dates_override FROM bookings")
        all_booking_rows = cursor.fetchall()
        
        existing_bookings_mapped = []
        for b in all_booking_rows:
            cal_override = b[10]
            if cal_override:
                dates = [d.strip() for d in cal_override.split(',') if d.strip()]
            else:
                dates = generate_recurring_dates(str(b[3]), str(b[4]), b[5])
            existing_bookings_mapped.append({
                'id': b[0],
                'student': b[1],
                'owner_name': b[2],
                'time': b[6],
                'location': b[7],
                'status': b[8],
                'trainer_username': b[9] or 'asdf',
                'calendar_dates': dates
            })
            
        for row in paused_bookings:
            booking_id = row[0]
            trainer_username = row[1] or 'asdf'
            time_str = row[2]
            location = row[3]
            student = row[4]
            owner = row[5]
            selected_days = row[6]
            auto_resume_date_str = row[7]
            pause_date_str = row[8]
            paused_days_count = int(row[9] or 7)
            
            cursor.execute("SELECT calendar_dates_override, start_date, end_date, selected_days, remaining_classes_at_pause FROM bookings WHERE id = %s", (booking_id,))
            b_info = cursor.fetchone()
            if not b_info:
                continue
                
            cal_override = b_info[0]
            if cal_override:
                calendar_dates = [d.strip() for d in cal_override.split(',') if d.strip()]
            else:
                calendar_dates = generate_recurring_dates(str(b_info[1]), str(b_info[2]), b_info[3])
                
            completed_dates = calendar_dates
            completed_count = len(completed_dates)
            
            remaining_count = b_info[4]
            if remaining_count is None:
                orig_dates = generate_recurring_dates(str(b_info[1]), str(b_info[2]), b_info[3])
                total_classes = len(orig_dates) if orig_dates else 12
                remaining_count = max(total_classes - completed_count, 0)
            
            if remaining_count <= 0:
                cursor.execute("""
                    UPDATE bookings
                    SET pause_status = 'ACTIVE',
                        resume_date = %s,
                        used_pause_days = COALESCE(used_pause_days, 0) + %s,
                        auto_resume_date = NULL,
                        pause_end_date = NULL,
                        package_status = 'ACTIVE',
                        last_status_change = CURRENT_TIMESTAMP,
                        remaining_classes_at_pause = NULL
                    WHERE id = %s
                """, (auto_resume_date_str, paused_days_count, booking_id))
                continue
                
            rescheduled_dates = []
            weekday_map = {
                'mon': 0, 'tue': 1, 'wed': 2, 'thu': 3, 'fri': 4, 'sat': 5, 'sun': 6
            }
            valid_days = {
                weekday_map[d]
                for d in parse_selected_days(selected_days)
                if d in weekday_map
            }
            
            temp_date = datetime.strptime(auto_resume_date_str, '%Y-%m-%d').date()
            while len(rescheduled_dates) < remaining_count:
                if (not valid_days) or (temp_date.weekday() in valid_days):
                    date_candidate_str = temp_date.strftime('%Y-%m-%d')
                    if not is_date_holiday_or_closed(date_candidate_str):
                        conflict_msg = check_single_date_conflict(
                            booking_id=booking_id,
                            trainer_username=trainer_username,
                            student=student,
                            owner_name=owner,
                            time_str=time_str,
                            location=location,
                            date_str=date_candidate_str,
                            existing_bookings=existing_bookings_mapped
                        )
                        if not conflict_msg:
                            rescheduled_dates.append(date_candidate_str)
                temp_date += timedelta(days=1)
                if (temp_date - datetime.strptime(auto_resume_date_str, '%Y-%m-%d').date()).days > 365:
                    break
                    
            new_calendar = completed_dates + rescheduled_dates
            new_end_date = new_calendar[-1] if new_calendar else auto_resume_date_str
            
            cursor.execute("""
                UPDATE bookings
                SET pause_status = 'ACTIVE',
                    resume_date = %s,
                    paused_days = %s,
                    used_pause_days = COALESCE(used_pause_days, 0) + %s,
                    auto_resume_date = NULL,
                    pause_end_date = NULL,
                    package_status = 'ACTIVE',
                    last_status_change = CURRENT_TIMESTAMP,
                    calendar_dates_override = %s,
                    end_date = %s,
                    remaining_classes_at_pause = NULL
                WHERE id = %s
            """, (
                auto_resume_date_str,
                paused_days_count,
                paused_days_count,
                ",".join(new_calendar),
                new_end_date,
                booking_id
            ))
            
            cursor.execute("""
                INSERT INTO package_pause_audit (booking_id, action, performed_by, resume_date, is_auto_resume, reason, ip_address)
                VALUES (%s, 'AUTO_RESUME', 'SYSTEM', %s, TRUE, 'Auto resume after maximum pause period.', '127.0.0.1')
            """, (
                booking_id,
                auto_resume_date_str
            ))
            
        conn.commit()
        conn.close()
    except Exception as exc:
        print("AUTO RESUME BACKGROUND CHECK ERROR:", exc)

def check_demo_eligibility():
    phone = "".join(c for c in (request.args.get('phone') or request.form.get('phone') or session.get('phone') or '') if c.isdigit())
    name = (request.args.get('name') or request.args.get('student') or request.form.get('name') or request.form.get('student') or session.get('user_name') or '').strip()

    if not phone and not name:
        return jsonify({'eligible': True})

    chk_conn = get_pg_connection()
    chk_cur = chk_conn.cursor()
    chk_cur.execute("""
        SELECT id, booking_code, student_name FROM bookings
        WHERE LOWER(package) = 'demo'
          AND (
              (LENGTH(%s) >= 10 AND (owner_phone LIKE %s OR owner_phone LIKE %s))
              OR (LENGTH(%s) > 0 AND (
                  LOWER(TRIM(student_name)) = LOWER(TRIM(%s))
                  OR LOWER(TRIM(owner_name)) = LOWER(TRIM(%s))
                  OR LOWER(TRIM(created_by)) = LOWER(TRIM(%s))
              ))
          )
        LIMIT 1
    """, (
        phone, f"%{phone[-10:]}", f"{phone[-10:]}%",
        name, name, name, name
    ))
    row = chk_cur.fetchone()
    chk_conn.close()
    return jsonify({'eligible': not bool(row)})


def register_bookings_routes(app):
    app.add_url_rule('/book', endpoint='book', view_func=book, methods=['POST'])
    app.add_url_rule('/api/check_demo_eligibility', endpoint='check_demo_eligibility', view_func=check_demo_eligibility, methods=['GET', 'POST'])
    app.add_url_rule('/edit/<booking_id>', endpoint='edit_booking', view_func=edit_booking)
    app.add_url_rule('/update/<booking_id>', endpoint='update_booking', view_func=update_booking, methods=['POST'])
    app.add_url_rule('/booking/pause', endpoint='pause_booking', view_func=pause_booking, methods=['POST'])
    app.add_url_rule('/booking/resume', endpoint='resume_booking', view_func=resume_booking, methods=['POST'])
    app.add_url_rule('/booking/approve_pause', endpoint='approve_pause', view_func=approve_pause, methods=['POST'])
    app.add_url_rule('/booking/reject_pause', endpoint='reject_pause', view_func=reject_pause, methods=['POST'])
    app.add_url_rule('/booking/confirm_paynow/<booking_id>', endpoint='confirm_paynow', view_func=confirm_paynow, methods=['POST'])
    app.add_url_rule('/booking/confirm_paylater/<booking_id>', endpoint='confirm_paylater', view_func=confirm_paylater, methods=['POST'])
    app.add_url_rule('/booking/cancel/<booking_id>', endpoint='cancel_booking', view_func=cancel_booking, methods=['GET', 'POST'])
    app.add_url_rule('/booking/renew', endpoint='renew_booking', view_func=renew_booking, methods=['POST'])

def confirm_paynow(booking_id):
    data = load_data()
    booking = next((b for b in data.get('bookings', []) if str(b['id']) == str(booking_id)), None)
    
    if not booking:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
            return jsonify({'success': False, 'error': 'Booking not found'}), 404
        flash("Booking not found", "danger")
        return redirect(url_for('index'))
        
    owner_name = (booking.get('owner_name') or '').strip()
    owner_phone = (booking.get('owner_phone') or '').strip()
    student = (booking.get('student') or owner_name).strip()
    current_user = (session.get('user_name') or '').strip().lower()
    b_owner = owner_name.lower()
    b_created = (booking.get('created_by') or '').strip().lower()
    pending_id = str(session.get('pending_booking_id') or '')

    is_authorized = (
        (current_user and (current_user == b_owner or current_user == b_created or session.get('role') == 'admin')) or
        (pending_id == str(booking_id)) or
        (session.get('pending_guest_phone') == owner_phone)
    )

    if not is_authorized:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
            return jsonify({'success': False, 'error': 'Unauthorized action'}), 403
        flash("Unauthorized action", "danger")
        return redirect(url_for('index'))
        
    payment_ref = (request.form.get('payment_reference') or '').strip()

    conn = get_pg_connection()
    cursor = conn.cursor()
    
    # Mark as Pending Verification (Swimmer has initiated / made UPI payment, awaiting coach confirmation)
    cursor.execute("UPDATE bookings SET payment_request = 'Paid', status = 'Pending Verification' WHERE id = %s", (booking_id,))
    
    # 1. Ensure student exists in students table
    cursor.execute(
        "SELECT id FROM students WHERE LOWER(student_name) = LOWER(%s) AND LOWER(owner_name) = LOWER(%s) AND owner_phone = %s",
        (student, owner_name, owner_phone)
    )
    if not cursor.fetchone():
        cursor.execute('''
        INSERT INTO students (student_name, owner_name, owner_phone, skill_level)
        VALUES (%s, %s, %s, %s)
        ''', (student, owner_name, owner_phone, 'Beginner'))

    # 2. Create guest account & session if not already logged in
    if not session.get('user_name'):
        session['role'] = 'guest'
        session['user_name'] = owner_name
        session['phone'] = owner_phone

        cursor.execute(
            "SELECT id, current_login, id_number FROM user_activity WHERE LOWER(user_name) = LOWER(%s) AND role = %s ORDER BY current_login DESC",
            (owner_name.lower(), "guest")
        )
        act_rows = cursor.fetchall()
        if act_rows:
            act_row = act_rows[0]
            session["id_number"] = act_row[2] or "STPS0000"
            cursor.execute(
                "UPDATE user_activity SET previous_login = %s, current_login = CURRENT_TIMESTAMP, phone = %s WHERE id = %s",
                (act_row[1], owner_phone, act_row[0])
            )
        else:
            cursor.execute("SELECT MAX(CAST(SUBSTRING(id_number FROM 5) AS INTEGER)) FROM user_activity WHERE id_number LIKE 'STPS%'")
            max_guest_val = cursor.fetchone()[0] or 0
            new_id_number = f"STPS{max_guest_val + 1:04d}"
            session["id_number"] = new_id_number

            cursor.execute(
                "INSERT INTO user_activity (user_name, phone, role, current_login, previous_login, id_number) VALUES (%s, %s, %s, CURRENT_TIMESTAMP, NULL, %s)",
                (owner_name, owner_phone, "guest", new_id_number)
            )

    conn.commit()
    conn.close()
    
    # Clear pending state
    session.pop('pending_booking_id', None)
    session.pop('pending_guest_name', None)
    session.pop('pending_guest_phone', None)

    # Update dict so email has correct status
    booking['payment_request'] = 'Paid'
    booking['status'] = 'Pending Verification'
    if payment_ref:
        booking['payment_reference'] = payment_ref
    
    try:
        send_booking_confirmation_email(booking)
        send_booking_alert_email(booking)
    except Exception as mail_err:
        print("Booking confirmation email error:", mail_err)
    
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
        return jsonify({
            'success': True,
            'message': 'Payment submitted for verification. Booking confirmed!',
            'redirect': '/my-bookings?booking_success=true&payment=submitted'
        })

    flash("Payment submitted! Your booking is reserved and awaiting coach verification.", "success")
    return redirect('/my-bookings?booking_success=true&payment=submitted')

def confirm_paylater(booking_id):
    data = load_data()
    booking = next((b for b in data.get('bookings', []) if str(b['id']) == str(booking_id)), None)
    
    if not booking:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
            return jsonify({'success': False, 'error': 'Booking not found'}), 404
        flash("Booking not found", "danger")
        return redirect(url_for('index'))
        
    owner_name = (booking.get('owner_name') or '').strip()
    owner_phone = (booking.get('owner_phone') or '').strip()
    student = (booking.get('student') or owner_name).strip()
    current_user = (session.get('user_name') or '').strip().lower()
    b_owner = owner_name.lower()
    b_created = (booking.get('created_by') or '').strip().lower()
    pending_id = str(session.get('pending_booking_id') or '')

    is_authorized = (
        (current_user and (current_user == b_owner or current_user == b_created or session.get('role') == 'admin')) or
        (pending_id == str(booking_id)) or
        (session.get('pending_guest_phone') == owner_phone)
    )

    if not is_authorized:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
            return jsonify({'success': False, 'error': 'Unauthorized action'}), 403
        flash("Unauthorized action", "danger")
        return redirect(url_for('index'))
        
    conn = get_pg_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE bookings SET payment_request = 'Not Paid', status = 'Not Paid' WHERE id = %s", (booking_id,))
    
    # 1. Ensure student exists in students table
    cursor.execute(
        "SELECT id FROM students WHERE LOWER(student_name) = LOWER(%s) AND LOWER(owner_name) = LOWER(%s) AND owner_phone = %s",
        (student, owner_name, owner_phone)
    )
    if not cursor.fetchone():
        cursor.execute('''
        INSERT INTO students (student_name, owner_name, owner_phone, skill_level)
        VALUES (%s, %s, %s, %s)
        ''', (student, owner_name, owner_phone, 'Beginner'))

    # 2. Create guest account & session if not already logged in
    if not session.get('user_name'):
        session['role'] = 'guest'
        session['user_name'] = owner_name
        session['phone'] = owner_phone

        cursor.execute(
            "SELECT id, current_login, id_number FROM user_activity WHERE LOWER(user_name) = LOWER(%s) AND role = %s ORDER BY current_login DESC",
            (owner_name.lower(), "guest")
        )
        act_rows = cursor.fetchall()
        if act_rows:
            act_row = act_rows[0]
            session["id_number"] = act_row[2] or "STPS0000"
            cursor.execute(
                "UPDATE user_activity SET previous_login = %s, current_login = CURRENT_TIMESTAMP, phone = %s WHERE id = %s",
                (act_row[1], owner_phone, act_row[0])
            )
        else:
            cursor.execute("SELECT MAX(CAST(SUBSTRING(id_number FROM 5) AS INTEGER)) FROM user_activity WHERE id_number LIKE 'STPS%'")
            max_guest_val = cursor.fetchone()[0] or 0
            new_id_number = f"STPS{max_guest_val + 1:04d}"
            session["id_number"] = new_id_number

            cursor.execute(
                "INSERT INTO user_activity (user_name, phone, role, current_login, previous_login, id_number) VALUES (%s, %s, %s, CURRENT_TIMESTAMP, NULL, %s)",
                (owner_name, owner_phone, "guest", new_id_number)
            )

    conn.commit()
    conn.close()
    
    # Clear pending state
    session.pop('pending_booking_id', None)
    session.pop('pending_guest_name', None)
    session.pop('pending_guest_phone', None)

    # Update dict so email has correct status
    booking['payment_request'] = 'Not Paid'
    booking['status'] = 'Not Paid'
    
    try:
        send_booking_confirmation_email(booking)
        send_booking_alert_email(booking)
    except Exception as mail_err:
        print("Booking confirmation email error:", mail_err)
    
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
        return jsonify({
            'success': True,
            'message': 'Booking confirmed with Pay Later!',
            'redirect': '/my-bookings?booking_success=true'
        })
    
    return redirect('/my-bookings?booking_success=true')

def cancel_booking(booking_id):
    """Deletes an unconfirmed or abandoned booking and clears pending state."""
    try:
        conn = get_pg_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT owner_name, owner_phone, created_by, status, payment_request FROM bookings WHERE id = %s", (booking_id,))
        row = cursor.fetchone()
        if row:
            b_owner, b_phone, b_creator, b_status, b_preq = row
            current_user = (session.get('user_name') or '').strip().lower()
            pending_id = str(session.get('pending_booking_id') or '')
            
            is_authorized = (
                (pending_id == str(booking_id)) or
                (session.get('pending_guest_phone') == b_phone) or
                (current_user and (current_user == (b_owner or '').lower() or current_user == (b_creator or '').lower() or session.get('role') == 'admin')) or
                (b_status == 'unconfirmed' or b_preq == 'unconfirmed')
            )
            
            if is_authorized:
                cursor.execute("DELETE FROM bookings WHERE id = %s", (booking_id,))
                conn.commit()
        conn.close()
    except Exception as e:
        print("Cancel booking error:", e)

    # Clear pending guest session keys
    session.pop('pending_booking_id', None)
    session.pop('pending_guest_name', None)
    session.pop('pending_guest_phone', None)

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
        return jsonify({'success': True, 'redirect': url_for('index')})

    flash("Your pending booking was cancelled.", "info")
    return redirect(url_for('index'))

@login_required
def approve_pause():
    current_role = session.get("role")
    if current_role not in ("trainer", "admin"):
        return jsonify({"success": False, "error": "Unauthorized action."}), 403

    booking_id = request.form.get("booking_id")
    if not booking_id:
        return jsonify({"success": False, "error": "Booking ID is required."}), 400

    data = load_data()
    booking = next((b for b in data.get("bookings", []) if str(b["id"]) == str(booking_id)), None)

    if not booking:
        return jsonify({"success": False, "error": "Booking not found."}), 404

    if booking.get("pause_request_status") != "Pending":
        return jsonify({"success": False, "error": "No pending pause request found for this booking."}), 400

    today_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    today_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()

    calendar_dates = booking.get("calendar_dates", [])
    completed_count = int(booking.get("completed_classes", 0))
    completed_dates = calendar_dates[:completed_count]

    auto_resume_date = (today_date + timedelta(days=7)).strftime("%Y-%m-%d")
    new_pause_count = int(booking.get("pause_count", 0)) + 1

    conn = get_pg_connection()
    cursor = conn.cursor()
    remaining_classes_val = len(calendar_dates) - completed_count
    cursor.execute("""
        UPDATE bookings
        SET pause_status = 'Paused',
            pause_used = TRUE,
            pause_count = %s,
            pause_date = %s,
            auto_resume_date = %s,
            package_status = 'Paused',
            last_status_change = CURRENT_TIMESTAMP,
            calendar_dates_override = %s,
            end_date = %s,
            pause_request_status = 'Approved',
            pause_approved_by = %s,
            pause_approved_on = CURRENT_TIMESTAMP,
            remaining_classes_at_pause = %s
        WHERE id = %s
    """, (
        new_pause_count,
        today_str,
        auto_resume_date,
        ",".join(completed_dates) if completed_dates else "",
        completed_dates[-1] if completed_dates else today_str,
        session.get("user_name"),
        remaining_classes_val,
        booking_id
    ))

    ip_address = request.remote_addr or ""
    cursor.execute("""
        INSERT INTO package_pause_audit (booking_id, action, performed_by, pause_date, reason, ip_address)
        VALUES (%s, 'PAUSE_APPROVED', %s, %s, 'Additional pause approved.', %s)
    """, (
        booking_id,
        session.get("user_name"),
        today_str,
        ip_address
    ))

    cursor.execute("""
        INSERT INTO package_pause_audit (booking_id, action, performed_by, pause_date, reason, ip_address)
        VALUES (%s, 'PAUSE', 'SYSTEM', %s, 'Package paused after approval.', %s)
    """, (
        booking_id,
        today_str,
        ip_address
    ))

    conn.commit()
    conn.close()

    return jsonify({
        "success": True,
        "message": "✅ Your additional package pause request has been approved."
    })

@login_required
def reject_pause():
    current_role = session.get("role")
    if current_role not in ("trainer", "admin"):
        return jsonify({"success": False, "error": "Unauthorized action."}), 403

    booking_id = request.form.get("booking_id")
    rejection_reason = (request.form.get("rejection_reason") or "").strip()

    if not booking_id:
        return jsonify({"success": False, "error": "Booking ID is required."}), 400
    if not rejection_reason:
        return jsonify({"success": False, "error": "Rejection reason is required."}), 400

    data = load_data()
    booking = next((b for b in data.get("bookings", []) if str(b["id"]) == str(booking_id)), None)

    if not booking:
        return jsonify({"success": False, "error": "Booking not found."}), 404

    if booking.get("pause_request_status") != "Pending":
        return jsonify({"success": False, "error": "No pending pause request found for this booking."}), 400

    today_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")

    conn = get_pg_connection()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE bookings
        SET pause_status = 'Active',
            package_status = 'ACTIVE',
            last_status_change = CURRENT_TIMESTAMP,
            pause_request_status = 'Rejected',
            pause_rejected_by = %s,
            pause_rejected_on = CURRENT_TIMESTAMP,
            rejection_reason = %s
        WHERE id = %s
    """, (
        session.get("user_name"),
        rejection_reason,
        booking_id
    ))

    ip_address = request.remote_addr or ""
    cursor.execute("""
        INSERT INTO package_pause_audit (booking_id, action, performed_by, pause_date, reason, ip_address)
        VALUES (%s, 'PAUSE_REJECTED', %s, %s, %s, %s)
    """, (
        booking_id,
        session.get("user_name"),
        today_str,
        f"Rejected: {rejection_reason}",
        ip_address
    ))

    conn.commit()
    conn.close()

    return jsonify({
        "success": True,
        "message": "❌ Your package pause request has been declined. Please contact your trainer for further assistance."
    })

@login_required
def renew_booking():
    if session.get('role') == 'trainer':
        flash('Trainer cannot renew bookings')
        return redirect(url_for('index'))
    
    booking_id = request.form.get('booking_id')
    start_date = request.form.get('start_date')
    
    if not booking_id or not start_date:
        flash('Missing required booking renewal parameters', 'warning')
        return redirect('/my-bookings')
        
    data = load_data()
    original = next((b for b in data['bookings'] if str(b['id']) == str(booking_id)), None)
    if not original:
        flash('Original booking not found', 'danger')
        return redirect('/my-bookings')
        
    package = original.get('package', 'Single')
    if package == 'Demo' or original.get('package') == 'Demo':
        flash('Demo class is valid only once. Please select a regular package (Single Day or Monthly) to continue training.', 'warning')
        return redirect(f'/booking?renew_from={booking_id}&package=Monthly')

    ist_tz = ZoneInfo('Asia/Kolkata')
    ist_now = datetime.now(ist_tz).replace(tzinfo=None)
    ist_today = ist_now.date()

    try:
        selected_date = datetime.strptime(start_date, "%Y-%m-%d").date()
        if selected_date < ist_today:
            flash("Cannot book past dates", 'warning')
            return redirect('/my-bookings')
    except Exception:
        flash("Invalid start date", 'warning')
        return redirect('/my-bookings')
        
    selected_days = original.get('selected_days', '')
    
    # Ensure correct day for Single/Demo
    if package in ('Single', 'Demo'):
        selected_days = datetime.strptime(start_date, '%Y-%m-%d').strftime('%A')
    
    if package in ('Single', 'Demo'):
        end_date = start_date
    elif package == 'Monthly':
        start_dt = datetime.strptime(start_date, '%Y-%m-%d').date()
        next_month = start_dt + timedelta(days=31)
        end_date = (next_month - timedelta(days=1)).strftime('%Y-%m-%d')
    else: # Custom
        try:
            orig_start = datetime.strptime(original.get('start_date'), '%Y-%m-%d').date()
            orig_end = datetime.strptime(original.get('end_date', original.get('start_date')), '%Y-%m-%d').date()
            duration_days = (orig_end - orig_start).days
            start_dt = datetime.strptime(start_date, '%Y-%m-%d').date()
            end_date = (start_dt + timedelta(days=duration_days)).strftime('%Y-%m-%d')
        except Exception:
            end_date = start_date

    # Validate duplicate/conflicts
    time_str = original.get('time', '')
    try:
        booking_time = datetime.strptime(time_str.split('-')[0].strip(), '%I:%M %p')
    except Exception:
        flash('Invalid time format', 'warning')
        return redirect('/my-bookings')

    if selected_date == ist_today:
        slot_dt = datetime.combine(selected_date, booking_time.time())
        if slot_dt <= ist_now:
            flash(f'The slot time ({time_str}) for today has already passed. Please select an upcoming date and time slot.', 'warning')
            return redirect(f'/booking?renew_from={booking_id}')

    new_booking_dates = generate_recurring_dates(start_date, end_date, selected_days)
    trainer_username = original.get('trainer_username', 'asdf').strip().lower()
    trainer_username = original.get('trainer_username', 'asdf').strip().lower()
    new_location = original.get('location', '').strip().lower()
    student = original.get('student', '')
    owner_name = original.get('owner_name', '')
    owner_phone = original.get('owner_phone', '')
    current_user_lower = (session.get('user_name') or '').strip().lower()

    # 1. Duplicate Booking Check (same student, same time)
    for b in data['bookings']:
        try:
            b_owner = (b.get('owner_name') or '').strip().lower()
            same_student = (b.get('student', '').strip().lower() == student.strip().lower() and 
                            b_owner == current_user_lower)
            if not same_student:
                continue
            
            existing_start = str(b.get('start_date', ''))
            existing_end = str(b.get('end_date', b.get('start_date', '')))
            existing_days = b.get('selected_days', '')
            existing_booking_dates = generate_recurring_dates(existing_start, existing_end, existing_days)
            
            overlapping_dates = set(new_booking_dates) & set(existing_booking_dates)
            if not overlapping_dates:
                continue
                
            existing_time_str = b.get('time')
            if not existing_time_str: continue
            
            existing_time = datetime.strptime(existing_time_str.split('-')[0].strip(), '%I:%M %p')
            time_diff = abs((booking_time - existing_time).total_seconds()) / 60
            
            if time_diff < 60:
                flash('Duplicate booking already exists.', 'warning')
                return redirect('/my-bookings')
        except Exception:
            continue

    # 2. Coach Availability Check
    group_swimmers = set()
    for b in data['bookings']:
        try:
            if b.get('trainer_username', '').strip().lower() != trainer_username:
                continue
                
            existing_start = str(b.get('start_date', ''))
            existing_end = str(b.get('end_date', b.get('start_date', '')))
            existing_days = b.get('selected_days', '')
            existing_booking_dates = generate_recurring_dates(existing_start, existing_end, existing_days)
            
            overlapping_dates = set(new_booking_dates) & set(existing_booking_dates)
            if not overlapping_dates:
                continue
                
            existing_time_str = b.get('time')
            if not existing_time_str: continue
            
            existing_time = datetime.strptime(existing_time_str.split('-')[0].strip(), '%I:%M %p')
            time_diff = abs((booking_time - existing_time).total_seconds()) / 60
            
            if time_diff < 60:
                existing_location = b.get('location', '').strip().lower()
                if existing_location != new_location:
                    suggested_time = (existing_time + timedelta(hours=1)).strftime('%I:%M %p')
                    flash(f'The slot is already booked in other location. Please change timing, coach or location. Suggested time for this coach: {suggested_time}', 'warning')
                    return redirect('/my-bookings')
                else:
                    group_swimmer_name = b.get('student')
                    if group_swimmer_name and group_swimmer_name.strip().lower() != student.strip().lower():
                        group_swimmers.add(group_swimmer_name)
        except Exception:
            continue

    if group_swimmers:
        swimmer_names = ", ".join(group_swimmers)
        flash(f'You will swim along with a swimmer: {swimmer_names}', 'info')

    # Calculate Session Count & Fee
    session_count = None
    if package == 'Monthly':
        session_count = len([day.strip() for day in selected_days.split(',') if day.strip()])
    elif package == 'Custom':
        session_count = len(generate_recurring_dates(start_date, end_date, selected_days))
        
    persons = original.get('persons', 1)
    fee = calculate_discounted_fee(package, persons, session_count)
    if package == 'Demo':
        fee = 0
    if package == 'Custom':
        if fee == 0:
            fee = original.get('fee', 0)

    # Generate new booking ID
    new_booking_id = generate_booking_id(student, start_date, time_str)
    
    conn = get_pg_connection()
    cursor = conn.cursor()
    booking_code = generate_booking_code(cursor)

    cursor.execute('''
    INSERT INTO bookings (
        id,
        booking_code,
        student_name,
        created_by,
        start_date,
        end_date,
        package,
        selected_days,
        location,
        persons,
        time,
        fee,
        status,
        payment_request,
        owner_name,
        owner_phone,
        email,
        trainer_username
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ''', (
        new_booking_id,
        booking_code,
        student,
        session.get('user_name') or owner_name,
        start_date,
        end_date,
        package,
        selected_days,
        original.get('location', '').strip(),
        int(persons),
        time_str,
        int(fee),
        'unconfirmed',
        'unconfirmed',
        owner_name,
        owner_phone,
        original.get('email', '').strip(),
        trainer_username
    ))
    conn.commit()
    conn.close()

    return redirect(f'/payment_options/{new_booking_id}')
