import os
import io
import csv
from functools import wraps
from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, send_file
)
from flask_sqlalchemy import SQLAlchemy
from flask_mail import Mail, Message
from datetime import datetime
from twilio.rest import Client
import json
from datetime import datetime, timedelta

# ------------------------
# App setup
# ------------------------
app = Flask(__name__)

# Secret key for sessions (change for production; use env var)
app.secret_key = os.environ.get('FLASK_SECRET', 'dev-secret-key')

# Admin / app settings
app.config['ADMIN_PASSWORD'] = os.environ.get('ADMIN_PASSWORD', 'Admin@123')
app.config['PRICE_PER_SEAT'] = int(os.environ.get('PRICE_PER_SEAT', 500))

# ------------------------
# Database configuration
# ------------------------
db_path = os.path.join(os.path.dirname(__file__), "bus_booking.db")
app.config['SQLALCHEMY_DATABASE_URI'] = f"sqlite:///{db_path}"
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)

# ------------------------
# Mail configuration (fill via env for production)
# ------------------------
app.config['MAIL_SERVER'] = os.environ.get('MAIL_SERVER', 'smtp.gmail.com')
app.config['MAIL_PORT'] = int(os.environ.get('MAIL_PORT', 587))
app.config['MAIL_USE_TLS'] = os.environ.get('MAIL_USE_TLS', 'True') == 'True'
app.config['MAIL_USERNAME'] = os.environ.get('MAIL_USERNAME', 'your_email@gmail.com')
app.config['MAIL_PASSWORD'] = os.environ.get('MAIL_PASSWORD', 'your_email_password')
mail = Mail(app)

# ------------------------
# Twilio configuration (fill via env)
# ------------------------
TWILIO_ACCOUNT_SID = os.environ.get('TWILIO_ACCOUNT_SID', 'your_twilio_sid')
TWILIO_AUTH_TOKEN = os.environ.get('TWILIO_AUTH_TOKEN', 'your_twilio_token')
TWILIO_PHONE_NUMBER = os.environ.get('TWILIO_PHONE_NUMBER', '+1234567890')
twilio_client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)

# ------------------------
# Database Models
# ------------------------
class Bus(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    from_city = db.Column(db.String(50), nullable=False)
    to_city = db.Column(db.String(50), nullable=False)
    date = db.Column(db.String(20), nullable=False)
    seats = db.Column(db.Integer, nullable=False)

class Booking(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    bus_id = db.Column(db.Integer, db.ForeignKey('bus.id'), nullable=False)
    seat_number = db.Column(db.Integer, nullable=False)
    user_name = db.Column(db.String(50), nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    email = db.Column(db.String(50), nullable=False)
    booking_time = db.Column(db.DateTime, default=datetime.utcnow)

# ------------------------
# Helper: admin_required decorator
# ------------------------
def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get('admin_logged_in'):
            return redirect(url_for('admin_login'))
        return fn(*args, **kwargs)
    return wrapper

# ------------------------
# Public Routes
# ------------------------
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/search', methods=['POST'])
def search():
    src = request.form.get('source')
    dst = request.form.get('destination')
    date = request.form.get('date')
    results = Bus.query.filter_by(from_city=src, to_city=dst, date=date).all()
    return render_template('search_results.html', buses=results, source=src, destination=dst, date=date)

@app.route('/seat/<int:bus_id>', methods=['GET', 'POST'])
def seat_layout(bus_id):
    bus = Bus.query.get_or_404(bus_id)

    # already booked seats
    booked_seats = [b.seat_number for b in Booking.query.filter_by(bus_id=bus.id).all()]

    if request.method == 'POST':
        # retrieve form inputs
        # note: support either checkboxes (multiple 'seat' values) or a single hidden 'seat' value with CSV
        raw_seats = request.form.getlist('seat')  # returns [] or list
        if not raw_seats:
            # also accept a single comma-separated 'seat' field (some templates used hidden input)
            single = request.form.get('seat', '')
            raw_seats = [s for s in single.split(',')] if single else []

        user_name = request.form.get('user_name', '').strip()
        phone = (request.form.get('phone') or '').strip()
        email = (request.form.get('email') or '').strip()

        # basic validation
        if not raw_seats or not user_name or not phone or not email:
            flash('All fields (name, phone, email) and at least one seat are required.', 'error')
            return redirect(url_for('seat_layout', bus_id=bus_id))

        # normalize and parse seat numbers safely
        selected_seats = []
        for s in raw_seats:
            if s is None:
                continue
            s_str = str(s).strip()
            if not s_str:
                continue
            # if seats were submitted as '1,2,3' make sure to split
            if ',' in s_str and len(raw_seats) == 1:
                parts = [p.strip() for p in s_str.split(',') if p.strip()]
                for p in parts:
                    try:
                        selected_seats.append(int(p))
                    except ValueError:
                        pass
            else:
                try:
                    selected_seats.append(int(s_str))
                except ValueError:
                    pass

        if not selected_seats:
            flash('No valid seats selected.', 'error')
            return redirect(url_for('seat_layout', bus_id=bus_id))

        # save bookings
        for seat_num in selected_seats:
            if seat_num not in booked_seats:
                booking = Booking(
                    bus_id=bus.id,
                    seat_number=seat_num,
                    user_name=user_name,
                    phone=phone,
                    email=email
                )
                db.session.add(booking)
        db.session.commit()

        # Try SMS (Twilio)
        try:
            msg_body = f"Hi {user_name}, your seats {', '.join(map(str, selected_seats))} for Bus {bus.id} ({bus.from_city}→{bus.to_city} on {bus.date}) are booked."
            twilio_client.messages.create(body=msg_body, from_=TWILIO_PHONE_NUMBER, to=phone)
            app.logger.info(f"SMS sent to {phone}")
        except Exception as e:
            app.logger.warning(f"Twilio SMS failed: {e}")

        # Try email
        try:
            msg = Message(
                "Bus Booking Confirmation",
                sender=app.config['MAIL_USERNAME'],
                recipients=[email]
            )
            msg.html = render_template('booking_success.html',
                                       seats=selected_seats,
                                       user=user_name,
                                       phone=phone,
                                       email=email,
                                       bus=bus)
            mail.send(msg)
            app.logger.info(f"Email sent to {email}")
        except Exception as e:
            app.logger.warning(f"Send email failed: {e}")

        return render_template('booking_success.html',
                               seats=selected_seats,
                               user=user_name,
                               phone=phone,
                               email=email,
                               bus=bus)

    # GET: prepare seat layout
    seats = [{"num": i+1, "status": "booked" if i+1 in booked_seats else "available"} for i in range(bus.seats)]
    return render_template('seat_layout.html', bus=bus, seats=seats)

# ------------------------
# Admin routes
# ------------------------
@app.route('/admin', methods=['GET', 'POST'])
def admin_login():
    # If already logged in, redirect to dashboard
    if session.get('admin_logged_in'):
        return redirect(url_for('admin_dashboard'))

    if request.method == 'POST':
        pwd = request.form.get('password', '')
        if pwd == app.config['ADMIN_PASSWORD']:
            session['admin_logged_in'] = True
            flash('Logged in as admin', 'success')
            return redirect(url_for('admin_dashboard'))
        else:
            flash('Invalid password', 'error')
            return render_template('admin_login.html')

    return render_template('admin_login.html')

@app.route('/admin/logout')
@admin_required
def admin_logout():
    session.pop('admin_logged_in', None)
    flash('Logged out', 'info')
    return redirect(url_for('admin_login'))

# replace existing admin_dashboard route with this
@app.route('/admin/dashboard', methods=['GET', 'POST'])
@admin_required
def admin_dashboard():
    """
    Admin dashboard with optional date filtering.
    GET params: start_date (YYYY-MM-DD), end_date (YYYY-MM-DD)
    """
    price = app.config.get('PRICE_PER_SEAT', 500)

    # read optional date range from query params (GET) or form (POST)
    start_date_str = request.values.get('start_date', '').strip()
    end_date_str = request.values.get('end_date', '').strip()

    # parse dates into datetimes for filtering; if not provided, set None
    start_dt = None
    end_dt = None
    try:
        if start_date_str:
            start_dt = datetime.strptime(start_date_str, "%Y-%m-%d")
        if end_date_str:
            # include entire end day by adding 23:59:59
            end_dt = datetime.strptime(end_date_str, "%Y-%m-%d") + timedelta(hours=23, minutes=59, seconds=59)
    except ValueError:
        flash("Invalid date format. Use YYYY-MM-DD", "error")
        start_dt = None
        end_dt = None

    # Base query for bookings; apply date filter if present
    def booking_count_for_bus(bus_id):
        q = Booking.query.filter_by(bus_id=bus_id)
        if start_dt:
            q = q.filter(Booking.booking_time >= start_dt)
        if end_dt:
            q = q.filter(Booking.booking_time <= end_dt)
        return q.count()

    # totals (within date range if present)
    q_all = Booking.query
    if start_dt:
        q_all = q_all.filter(Booking.booking_time >= start_dt)
    if end_dt:
        q_all = q_all.filter(Booking.booking_time <= end_dt)
    total_bookings = q_all.count()
    total_revenue = total_bookings * price

    # per-bus breakdown
    buses = Bus.query.order_by(Bus.id).all()
    per_bus = []
    labels = []
    revenue_values = []
    occupancy_values = []
    for b in buses:
        cnt = booking_count_for_bus(b.id)
        revenue_amt = cnt * price
        pct = (cnt / b.seats) * 100 if b.seats else 0

        # <-- NEW: add formatted display strings here -->
        per_bus.append({
            'bus': b,
            'booked': cnt,
            'revenue': revenue_amt,
            'pct': round(pct, 2),
            'revenue_display': f"{revenue_amt:,}",
            'pct_display': f"{pct:.2f}%"
        })

        labels.append(f"{b.from_city}→{b.to_city}")
        revenue_values.append(revenue_amt)
        occupancy_values.append(round(pct, 2))

    # format total revenue for display
    try:
        total_revenue_display = f"{total_revenue:,}"
    except Exception:
        total_revenue_display = str(total_revenue)

    # prepare JSON strings for Chart.js (safe)
    labels_json = labels
    revenue_json = revenue_values
    occupancy_json = occupancy_values


    return render_template(
        'admin_dashboard.html',
        total_buses=Bus.query.count(),
        total_bookings=total_bookings,
        total_revenue=total_revenue,
        total_revenue_display=total_revenue_display,
        per_bus=per_bus,
        labels_json=labels_json,
        revenue_json=revenue_json,
        occupancy_json=occupancy_json,
        start_date=start_date_str,
        end_date=end_date_str
    )

@app.route('/admin/add_bus', methods=['GET','POST'])
@admin_required
def admin_add_bus():
    if request.method == 'POST':
        from_city = request.form.get('from_city', '').strip()
        to_city = request.form.get('to_city', '').strip()
        date = request.form.get('date', '').strip()
        try:
            seats = int(request.form.get('seats') or 0)
        except ValueError:
            seats = 0
        if from_city and to_city and date and seats > 0:
            b = Bus(from_city=from_city, to_city=to_city, date=date, seats=seats)
            db.session.add(b)
            db.session.commit()
            flash('Bus added', 'success')
            return redirect(url_for('admin_dashboard'))
        flash('Please fill all fields correctly', 'error')
    return render_template('admin_add_bus.html')

@app.route('/admin/remove_bus/<int:bus_id>', methods=['POST'])
@admin_required
def admin_remove_bus(bus_id):
    b = Bus.query.get_or_404(bus_id)
    Booking.query.filter_by(bus_id=b.id).delete()
    db.session.delete(b)
    db.session.commit()
    flash('Bus and its bookings removed', 'info')
    return redirect(url_for('admin_dashboard'))

@app.route('/admin/bookings')
@admin_required
def admin_bookings():
    bookings = Booking.query.order_by(Booking.booking_time.desc()).all()
    return render_template('admin_bookings.html', bookings=bookings)

@app.route('/admin/bookings/export')
@admin_required
def admin_bookings_export():
    bookings = Booking.query.order_by(Booking.booking_time.desc()).all()
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(['id','bus_id','seat_number','user_name','phone','email','booking_time'])
    for b in bookings:
        cw.writerow([b.id, b.bus_id, b.seat_number, b.user_name, b.phone, b.email, b.booking_time])
    mem = io.BytesIO()
    mem.write(si.getvalue().encode('utf-8'))
    mem.seek(0)
    return send_file(mem, mimetype='text/csv', download_name='bookings.csv', as_attachment=True)

@app.route('/admin/revenue')
@admin_required
def admin_revenue():
    price = app.config.get('PRICE_PER_SEAT', 500)
    buses = Bus.query.all()
    per_bus = []
    total = 0
    for b in buses:
        cnt = Booking.query.filter_by(bus_id=b.id).count()
        amt = cnt * price
        per_bus.append({'bus': b, 'booked': cnt, 'amount': amt})
        total += amt
    return render_template('admin_revenue.html', per_bus=per_bus, total=total, price=price)

@app.route('/admin/occupancy/<int:bus_id>')
@admin_required
def admin_occupancy(bus_id):
    bus = Bus.query.get_or_404(bus_id)
    booked = [b.seat_number for b in Booking.query.filter_by(bus_id=bus.id).all()]
    pct = (len(booked) / bus.seats) * 100 if bus.seats else 0
    return render_template('admin_occupancy.html', bus=bus, booked=booked, pct=round(pct,2))

# ------------------------
# Initialize DB & run
# ------------------------
if __name__ == '__main__':
    with app.app_context():
        db.create_all()
        # Sample buses (only if none exist)
        if not Bus.query.first():
            buses = [
                Bus(from_city="Hyderabad", to_city="Bangalore", date="2025-10-30", seats=40),
                Bus(from_city="Hyderabad", to_city="Chennai", date="2025-10-30", seats=30)
            ]
            db.session.add_all(buses)
            db.session.commit()
            print("Sample buses added.")
    app.run(debug=True, host='0.0.0.0', port=5001)
