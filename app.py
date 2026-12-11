from flask import Flask, render_template, request, redirect, url_for, session, g
from datetime import date, timedelta
import os
import uuid
import math
from functools import wraps
from urllib.parse import urlparse
from werkzeug.security import check_password_hash, generate_password_hash

from firebase_config import get_firestore_db
from account_utils import generate_iesc_credentials, encrypt_iesc_password


app = Flask(__name__)


# ==========================================================
# SECRET KEY
# ==========================================================

_secret_key = os.environ.get("SECRET_KEY")
if not _secret_key:
    if os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"):
        raise RuntimeError("Set a strong SECRET_KEY in Vercel Environment Variables before deployment.")
    # Local development only: use an unpredictable key for this process.
    _secret_key = os.urandom(32)
app.secret_key = _secret_key
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV")),
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
    MAX_CONTENT_LENGTH=5 * 1024 * 1024,
)


# ==========================================================
# LOGIN DETAILS
# ==========================================================

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

STAFF_USERNAME = os.environ.get("STAFF_USERNAME", "").strip()
STAFF_PASSWORD = os.environ.get("STAFF_PASSWORD", "")


# ==========================================================
# HELPER — SHORT DISPLAY ID
# ==========================================================

def safe_money(value, default=0.0):
    """Parse a non-negative finite monetary value without crashing on bad data."""
    try:
        amount = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(amount) or amount < 0:
        return default
    return amount


def parse_nonnegative_money(value, default=0.0):
    """Parse user-entered money and reject malformed, infinite or negative values."""
    if value is None or str(value).strip() == "":
        return float(default)
    try:
        amount = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Enter a valid amount.") from exc
    if not math.isfinite(amount) or amount < 0:
        raise ValueError("Amount must be a finite, non-negative number.")
    return amount


def fee_breakdown(payment):
    """Return a consistent, non-duplicated fee breakdown for old and new challans."""
    payment = payment or {}
    other_fee = safe_money(payment.get("other_fee"))
    annual_fee = safe_money(payment.get("annual_fee"))
    stationery_fee = safe_money(payment.get("stationery_fee"))
    if payment.get("fee_breakdown_version") != 2:
        # Legacy bulk challans included annual/stationery in other_fee too.
        other_fee = max(0.0, other_fee - annual_fee - stationery_fee)
    return other_fee, annual_fee, stationery_fee


def short_id(doc_id):
    """Return the first 8 characters of a Firestore document ID."""
    return str(doc_id)[:8].upper()


# ==========================================================
# HELPER — FIRESTORE DOCUMENT TO DICTIONARY
# ==========================================================

def doc_to_dict(doc, default_index=1):
    """Convert Firestore DocumentSnapshot to a plain dictionary."""

    d = doc.to_dict() or {}
    d["id"] = doc.id

    serial = d.get("serial_id")

    if not serial:
        serial = default_index

    try:
        serial = int(serial)
    except (ValueError, TypeError, OverflowError):
        serial = default_index

    d["serial_id"] = serial
    d["display_id"] = "IESC-%04d" % serial

    return d


# ==========================================================
# HELPER — CLASS SORTING
# ==========================================================

def class_sort_order(class_name):

    class_name = str(class_name or "").strip().lower()

    class_order = {
        "playgroup": 0,
        "prep1": 1,
        "prep 1": 1,
        "prep2": 2,
        "prep 2": 2,
        "1": 3,
        "2": 4,
        "3": 5,
        "4": 6,
        "5": 7,
        "6": 8,
        "7": 9,
        "8": 10,
        "9": 11,
        "10": 12,
    }

    return class_order.get(class_name, 999)


# ==========================================================
# MULTI-TENANT PORTFOLIO & USER AUTHENTICATION
# ==========================================================

DEFAULT_PORTFOLIO_ID = "default_portfolio"


def get_current_portfolio_id():
    """Return active portfolio ID."""
    return session.get("portfolio_id") or DEFAULT_PORTFOLIO_ID


def is_doc_in_portfolio(doc_dict):
    """Check whether document belongs to current portfolio."""

    pid = get_current_portfolio_id()
    doc_pid = (doc_dict or {}).get("portfolio_id")

    if pid == DEFAULT_PORTFOLIO_ID:
        return doc_pid in (
            None,
            "",
            DEFAULT_PORTFOLIO_ID
        )

    return doc_pid == pid


def get_portfolio_docs(collection_name):
    """Fetch portfolio documents once per collection during this request."""

    pid = get_current_portfolio_id()
    cache = getattr(g, "_portfolio_docs_cache", None)
    if cache is None:
        cache = {}
        g._portfolio_docs_cache = cache

    cache_key = (collection_name, pid)
    if cache_key not in cache:
        db = get_firestore_db()

        if pid == DEFAULT_PORTFOLIO_ID:
            all_docs = db.collection(collection_name).get()
            cache[cache_key] = [
                doc for doc in all_docs
                if (doc.to_dict() or {}).get("portfolio_id")
                in (None, "", DEFAULT_PORTFOLIO_ID)
            ]
        else:
            cache[cache_key] = db.collection(collection_name).where(
                "portfolio_id", "==", pid
            ).get()

    return cache[cache_key]


def get_user_by_credentials(username, password, role):

    username = str(username or "").strip()
    password = str(password or "")
    uname = username.lower()
    if not uname or not password or len(uname) > 150 or len(password) > 128:
        return None

    db = get_firestore_db()
    matching_account_exists = False
    try:

        docs = db.collection("users").where(
            "role",
            "==",
            role
        ).get()

        # ------------------------------------------------------
        # FIRESTORE LOGIN — SUPPORT HASHED AND LEGACY PASSWORDS
        # ------------------------------------------------------

        for d in docs:

            u = d.to_dict() or {}

            if str(u.get("username") or "").strip().lower() != uname:
                continue
            matching_account_exists = True

            if u.get("is_active") is False:
                continue

            stored_password = u.get("password") or ""
            password_matches = False

            # New records use Werkzeug password hashes.
            try:
                password_matches = check_password_hash(
                    stored_password,
                    password
                )
            except (ValueError, TypeError):
                password_matches = False

            # Existing records may still contain a legacy plaintext password.
            if not password_matches and stored_password == password:
                password_matches = True

                # Upgrade the legacy plaintext password immediately after
                # successful authentication.
                try:
                    d.reference.update({
                        "password": generate_password_hash(password)
                    })
                except Exception as e:
                    print(
                        f"Error upgrading password hash: {e}"
                    )

            if password_matches:
                u["id"] = d.id
                return u

    except Exception as e:

        print(
            f"Firestore user lookup error: {e}"
        )

    # ----------------------------------------------------------
    # DEFAULT ADMIN
    # ----------------------------------------------------------

    if (
        not matching_account_exists
        and role == "admin"
        and ADMIN_USERNAME
        and ADMIN_PASSWORD
        and uname == ADMIN_USERNAME.lower()
        and password == ADMIN_PASSWORD
    ):

        return {
            "username": ADMIN_USERNAME,
            "role": "admin",
            "portfolio_id": DEFAULT_PORTFOLIO_ID,
            "school_name": "Irshad Educational Academy"
        }

    # ----------------------------------------------------------
    # DEFAULT STAFF
    # ----------------------------------------------------------

    if (
        not matching_account_exists
        and role == "staff"
        and STAFF_USERNAME
        and STAFF_PASSWORD
        and uname == STAFF_USERNAME.lower()
        and password == STAFF_PASSWORD
    ):

        return {
            "username": STAFF_USERNAME,
            "role": "staff",
            "portfolio_id": DEFAULT_PORTFOLIO_ID,
            "school_name": "Irshad Educational Academy"
        }

    return None


def admin_required(function):

    @wraps(function)
    def decorated_function(*args, **kwargs):

        if session.get("admin_logged_in") is not True:

            return redirect(
                url_for("admin_login")
            )

        return function(*args, **kwargs)

    return decorated_function


def staff_required(function):

    @wraps(function)
    def decorated_function(*args, **kwargs):

        if session.get("staff_logged_in") is not True:

            return redirect(
                url_for("staff_login")
            )

        return function(*args, **kwargs)

    return decorated_function


@app.before_request
def _protect_unsafe_requests():
    """Reject cross-origin form submissions before they reach write routes."""
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if not source:
        return "Request origin could not be verified.", 403
    try:
        if urlparse(source).netloc.lower() != request.host.lower():
            return "Cross-origin request blocked.", 403
    except (TypeError, ValueError):
        return "Invalid request origin.", 403
    return None


@app.after_request
def _apply_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if any(session.get(key) is True for key in (
        "admin_logged_in", "staff_logged_in", "student_logged_in", "parent_logged_in"
    )):
        response.headers["Cache-Control"] = "no-store, private"
    return response


@app.before_request
def _refresh_authenticated_session():
    # Remove password hashes from cookies issued by older application versions.
    for key in ("student_user", "parent_user"):
        account = session.get(key)
        if isinstance(account, dict) and "password" in account:
            safe_account = dict(account)
            safe_account.pop("password", None)
            session[key] = safe_account

    if any(session.get(key) is True for key in (
        "admin_logged_in", "staff_logged_in", "student_logged_in", "parent_logged_in"
    )):
        session.permanent = True


def login_required(function):

    @wraps(function)
    def decorated_function(*args, **kwargs):

        if not (
            session.get("admin_logged_in") is True
            or session.get("staff_logged_in") is True
        ):

            return redirect(
                url_for("home")
            )

        return function(*args, **kwargs)

    return decorated_function


# ==========================================================
# HOME
# ==========================================================

@app.route("/")
def home():

    return render_template(
        "role_selection.html"
    )


# ==========================================================
# ADMIN LOGIN
# ==========================================================

@app.route(
    "/admin-login",
    methods=["GET", "POST"]
)
def admin_login():

    if request.method == "POST":

        username = request.form.get(
            "username",
            ""
        ).strip()

        password = request.form.get(
            "password",
            ""
        )

        user = get_user_by_credentials(
            username,
            password,
            "admin"
        )

        if user:

            session.clear()
            session.permanent = True

            session["admin_logged_in"] = True

            session["username"] = user.get(
                "username",
                username
            )
            session["display_name"] = user.get("name", user.get("username", username))
            session["teacher_id"] = user.get("teacher_id", "")

            session["portfolio_id"] = user.get(
                "portfolio_id",
                DEFAULT_PORTFOLIO_ID
            )

            session["school_name"] = user.get(
                "school_name",
                "Irshad Educational Academy"
            )

            return redirect(
                url_for("lms.admin_lms")
            )

        return render_template(
            "admin_login.html",
            error="Invalid admin username or password."
        )

    return render_template(
        "admin_login.html"
    )


# ==========================================================
# ADMIN DASHBOARD
# ==========================================================

@app.route("/admin")
@admin_required
def admin():

    students_docs = get_portfolio_docs(
        "students"
    )

    total_students = len(
        students_docs
    )

    payments_docs = get_portfolio_docs(
        "fee_payments"
    )

    total_received = 0.0
    total_paid = 0
    total_unpaid = 0
    total_late_fee = 0.0
    total_annual_fee = 0.0
    total_stationery_fee = 0.0
    total_discount = 0.0

    for doc in payments_docs:

        p = doc.to_dict() or {}

        status = str(p.get("status", "UNPAID")).upper()

        if status == "PAID":

            total_received += (
                safe_money(p.get("amount_received"))
                or safe_money(p.get("total_payable"))
            )

            total_paid += 1

            total_late_fee += safe_money(p.get("late_fee"))

            total_annual_fee += safe_money(p.get("annual_fee"))

            total_stationery_fee += safe_money(p.get("stationery_fee"))

            total_discount += safe_money(p.get("discount"))

        else:

            total_unpaid += 1

    expenses_docs = get_portfolio_docs(
        "expenses"
    )

    recorded_expenses = sum(
        safe_money((doc.to_dict() or {}).get("amount"))
        for doc in expenses_docs
    )

    teachers_docs = get_portfolio_docs(
        "teachers"
    )

    total_teacher_salaries = sum(
        safe_money((doc.to_dict() or {}).get("salary"))
        for doc in teachers_docs
    )

    total_expenses = (
        recorded_expenses
        + total_teacher_salaries
    )

    net_profit_loss = (
        total_received
        - total_expenses
    )

    return render_template(
        "admin.html",

        total_students=total_students,

        total_received=total_received,

        total_paid=total_paid,

        total_unpaid=total_unpaid,

        total_late_fee=total_late_fee,

        total_annual_fee=total_annual_fee,

        total_stationery_fee=total_stationery_fee,

        total_discount=total_discount,

        total_expenses=total_expenses,

        net_profit_loss=net_profit_loss,

        current_username=session.get(
            "username",
            "admin"
        ),

        current_school_name=session.get(
            "school_name",
            "Irshad Educational Academy"
        ),

    )


# ==========================================================
# UPDATE STAFF CREDENTIALS
# ==========================================================

@app.route(
    "/admin/update-staff",
    methods=["POST"]
)
@admin_required
def update_staff_credentials():

    new_staff_username = request.form.get(
        "staff_username",
        ""
    ).strip().lower()

    new_staff_password = request.form.get(
        "staff_password",
        ""
    ).strip()

    if not new_staff_username or len(new_staff_username) > 150:
        return redirect(url_for("admin"))
    if new_staff_password and new_staff_password != "********" and not 8 <= len(new_staff_password) <= 128:
        return redirect(url_for("admin"))

    db = get_firestore_db()
    pid = get_current_portfolio_id()

    try:

        staff_docs = [
            doc for doc in get_portfolio_docs("users")
            if (doc.to_dict() or {}).get("role") == "staff"
        ]

        if staff_docs:

            staff_doc = staff_docs[0]
            staff_data = staff_doc.to_dict() or {}
            duplicate_users = db.collection("users").get()
            if any(
                doc.id != staff_doc.id
                and str((doc.to_dict() or {}).get("username", "")).strip().lower() == new_staff_username
                for doc in duplicate_users
            ):
                return redirect(url_for("admin"))

            update_data = {
                "username": new_staff_username,
            }

            # The dashboard shows a masked password. If the mask is submitted,
            # keep the existing password unchanged. Otherwise hash the new one.
            if new_staff_password and new_staff_password != "********":
                update_data["password"] = generate_password_hash(
                    new_staff_password
                )
            elif not staff_data.get("password"):
                return redirect(
                    url_for("admin")
                )

            staff_doc.reference.update(update_data)

        else:

            if not new_staff_password or new_staff_password == "********":
                return redirect(
                    url_for("admin")
                )
            existing_usernames = {
                str((doc.to_dict() or {}).get("username", "")).strip().lower()
                for doc in db.collection("users").get()
            }
            if new_staff_username in existing_usernames:
                return redirect(url_for("admin"))

            db.collection("users").add({

                "username": new_staff_username,

                "password": generate_password_hash(
                    new_staff_password
                ),

                "role": "staff",

                "portfolio_id": pid,

                "school_name": session.get(
                    "school_name",
                    "Irshad Educational Academy"
                ),

                "created_at": date.today().isoformat(),

            })

    except Exception as e:

        print(
            f"Error updating staff credentials: {e}"
        )

    return redirect(
        url_for("admin")
    )


# ==========================================================
# REGISTER
# ==========================================================

@app.route(
    "/register",
    methods=["GET", "POST"]
)
@admin_required
def register():

    if request.method == "POST":

        admin_username = request.form.get(
            "admin_username",
            ""
        ).strip()

        admin_password = request.form.get(
            "admin_password",
            ""
        ).strip()

        school_name = request.form.get(
            "school_name",
            ""
        ).strip() or "Irshad Educational Academy"

        staff_username = request.form.get(
            "staff_username",
            ""
        ).strip()

        staff_password = request.form.get(
            "staff_password",
            ""
        ).strip()

        form_data = {

            "admin_username": admin_username,

            "school_name": school_name,

            "staff_username": staff_username,

        }

        if not admin_username or not admin_password:
            return render_template(
                "register.html",
                error="Admin username and password are required.",
                form_data=form_data
            )

        if not staff_username or not staff_password:
            return render_template(
                "register.html",
                error="Staff username and password are required.",
                form_data=form_data
            )

        if (
            len(admin_username) > 150
            or len(staff_username) > 150
            or not 8 <= len(admin_password) <= 128
            or not 8 <= len(staff_password) <= 128
        ):
            return render_template(
                "register.html",
                error="Usernames must be at most 150 characters and passwords must be 8–128 characters.",
                form_data=form_data
            )

        if admin_username.lower() == staff_username.lower():

            return render_template(
                "register.html",
                error="Admin and Staff usernames cannot be identical.",
                form_data=form_data
            )

        db = get_firestore_db()

        try:

            existing_users = db.collection(
                "users"
            ).get()

            taken_usernames = {

                ADMIN_USERNAME.strip().lower(),

                STAFF_USERNAME.strip().lower()

            }

            for u in existing_users:

                u_name = str((u.to_dict() or {}).get("username") or "").strip().lower()

                if u_name:

                    taken_usernames.add(
                        u_name
                    )

            if admin_username.lower() in taken_usernames:

                return render_template(
                    "register.html",
                    error=f"Admin username '{admin_username}' is already taken. Please pick another.",
                    form_data=form_data
                )

            if staff_username.lower() in taken_usernames:

                return render_template(
                    "register.html",
                    error=f"Staff username '{staff_username}' is already taken. Please pick another.",
                    form_data=form_data
                )

        except Exception as e:

            print(
                f"Error checking usernames: {e}"
            )

        portfolio_id = (
            f"port_{uuid.uuid4().hex[:10]}"
        )

        batch = db.batch()
        admin_ref = db.collection("users").document()
        staff_ref = db.collection("users").document()
        batch.set(admin_ref, {
            "username": admin_username,
            "password": generate_password_hash(admin_password),
            "role": "admin",
            "portfolio_id": portfolio_id,
            "school_name": school_name,
            "is_active": True,
            "created_at": date.today().isoformat(),
        })
        batch.set(staff_ref, {
            "username": staff_username,
            "password": generate_password_hash(staff_password),
            "role": "staff",
            "portfolio_id": portfolio_id,
            "school_name": school_name,
            "is_active": True,
            "created_at": date.today().isoformat(),
        })
        batch.commit()

        session.clear()
        session.permanent = True

        session["admin_logged_in"] = True

        session["username"] = admin_username

        session["portfolio_id"] = portfolio_id

        session["school_name"] = school_name

        return redirect(
            url_for("admin")
        )

    return render_template(
        "register.html"
    )


# ==========================================================
# ADMIN LOGOUT
# ==========================================================

@app.route("/admin-logout")
def admin_logout():

    session.clear()

    return redirect(
        url_for("home")
    )


# ==========================================================
# STAFF LOGIN
# ==========================================================

@app.route(
    "/staff-login",
    methods=["GET", "POST"]
)
def staff_login():

    if request.method == "POST":

        username = request.form.get(
            "username",
            ""
        ).strip()

        password = request.form.get(
            "password",
            ""
        )

        user = get_user_by_credentials(
            username,
            password,
            "staff"
        )

        if user:

            session.clear()
            session.permanent = True

            session["staff_logged_in"] = True

            session["username"] = user.get(
                "username",
                username
            )
            session["display_name"] = user.get("name", user.get("username", username))
            # Link the logged-in faculty account to its teacher record so the
            # LMS can resolve assigned classes and students correctly.
            session["teacher_id"] = user.get("teacher_id", "")

            session["portfolio_id"] = user.get(
                "portfolio_id",
                DEFAULT_PORTFOLIO_ID
            )

            session["school_name"] = user.get(
                "school_name",
                "Irshad Educational Academy"
            )

            return redirect(
                url_for("lms.staff_lms")
            )

        return render_template(
            "staff_login.html",
            error="Invalid staff username or password."
        )

    return render_template(
        "staff_login.html"
    )


# ==========================================================
# STAFF PORTAL
# ==========================================================

@app.route("/staff")
@login_required
def staff():
    if session.get("admin_logged_in") is True:
        return redirect(url_for("admin"))
    return redirect(url_for("lms.staff_lms"))


# ==========================================================
# STAFF LOGOUT
# ==========================================================

@app.route("/staff-logout")
def staff_logout():

    session.clear()

    return redirect(
        url_for("home")
    )


# ==========================================================
# STUDENTS
# ==========================================================

@app.route("/students")
@admin_required
def students():

    docs = get_portfolio_docs("students")

    student_list = [

        doc_to_dict(
            doc,
            default_index=idx
        )

        for idx, doc in enumerate(
            docs,
            start=1
        )

    ]

    student_list.sort(
        key=lambda s: (
            class_sort_order(
                s.get("class_name")
            ),
            int(
                s.get("serial_id") or 0
            ),
            s.get(
                "student_name"
            ) or ""
        )
    )

    return render_template(
        "students.html",
        students=student_list
    )


# ==========================================================
# GENERATE CHALLAN LIST
# ==========================================================

@app.route("/generate-challan")
@admin_required
def generate_challan_list():

    search_id = request.args.get(
        "student_id",
        ""
    ).strip()

    docs = get_portfolio_docs(
        "students"
    )

    all_students = [

        doc_to_dict(
            doc,
            default_index=idx
        )

        for idx, doc in enumerate(
            docs,
            start=1
        )

    ]

    if search_id:

        clean = search_id.strip()

        student_list = [

            s for s in all_students

            if (
                s["id"] == clean

                or s["display_id"] == clean

                or str(
                    s.get("serial_id")
                ) == clean.lstrip("0")

                or clean.lower()
                in s.get(
                    "student_name",
                    ""
                ).lower()

                or clean.lower()
                in s.get(
                    "roll_no",
                    ""
                ).lower()
            )

        ]

    else:

        student_list = all_students

        student_list.sort(
            key=lambda s: (
                class_sort_order(
                    s.get("class_name")
                ),
                int(
                    s.get("serial_id") or 0
                ),
                str(s.get("student_name") or "")
            )
        )

    return render_template(
        "generate_challan_list.html",

        students=student_list,

        search_id=search_id
    )


# ==========================================================
# ADD STUDENT
# ==========================================================

@app.route(
    "/students/add",
    methods=["GET", "POST"]
)
@admin_required
def add_student():

    if request.method == "POST":

        student_name = request.form.get(
            "student_name",
            ""
        )

        roll_no = request.form.get(
            "roll_no",
            ""
        )

        father_name = request.form.get(
            "father_name",
            ""
        )

        date_of_birth = request.form.get(
            "date_of_birth",
            ""
        )

        gender = request.form.get(
            "gender",
            ""
        )

        class_name = request.form.get(
            "class_name",
            ""
        )

        section = request.form.get(
            "section",
            ""
        )

        mother_phone = request.form.get(
            "mother_phone",
            ""
        )

        father_phone = request.form.get(
            "father_phone",
            ""
        )

        address = request.form.get(
            "address",
            ""
        )

        monthly_fee = request.form.get(
            "monthly_fee"
        ) or "0"

        previous_school = request.form.get(
            "previous_school",
            ""
        )

        previous_coaching = request.form.get(
            "previous_coaching",
            ""
        )

        if not student_name.strip():
            return "Student name is required.", 400
        if date_of_birth:
            try:
                date.fromisoformat(date_of_birth)
            except (ValueError, TypeError):
                return "Enter a valid date of birth.", 400
        try:
            monthly_fee = parse_nonnegative_money(monthly_fee)
        except ValueError as exc:
            return str(exc), 400

        db = get_firestore_db()

        pid = get_current_portfolio_id()

        portfolio_students_docs = (
            get_portfolio_docs(
                "students"
            )
        )

        serials = []

        for s_doc in portfolio_students_docs:

            s_dict = s_doc.to_dict() or {}

            if s_dict.get("serial_id"):

                try:

                    serials.append(
                        int(
                            s_dict["serial_id"]
                        )
                    )

                except (
                    ValueError,
                    TypeError,
                    OverflowError
                ):

                    pass

        credentials = generate_iesc_credentials(db)
        next_serial = int(credentials["iesc_id"].split("-", 1)[1])
        student_ref = db.collection("students").document()
        user_ref = db.collection("users").document()
        batch = db.batch()
        batch.set(student_ref, {
            "portfolio_id": pid,
            "serial_id": next_serial,
            "iesc_id": credentials["iesc_id"],
            "student_name": student_name,
            "roll_no": roll_no,
            "father_name": father_name,
            "date_of_birth": date_of_birth,
            "gender": gender,
            "class_name": class_name,
            "section": section,
            "mother_phone": mother_phone,
            "father_phone": father_phone,
            "address": address,
            "monthly_fee": monthly_fee,
            "previous_school": previous_school,
            "previous_coaching": previous_coaching,
            "created_at": date.today().isoformat(),
        })
        batch.set(user_ref, {
            "iesc_id": credentials["iesc_id"],
            "username": credentials["username"],
            "password": credentials["password_hash"],
            "password_encrypted": encrypt_iesc_password(credentials["password"], app.secret_key),
            "role": "student",
            "name": student_name,
            "class_name": class_name,
            "section": section,
            "student_id": student_ref.id,
            "portfolio_id": pid,
            "school_name": session.get("school_name", "Irshad Educational Academy"),
            "is_active": True,
            "created_by": session.get("username", "admin"),
            "created_at": date.today().isoformat(),
        })
        batch.commit()

        response = app.make_response(render_template(
            "add_student.html",
            credentials=credentials,
            created=True
        ))
        response.headers["Cache-Control"] = "no-store, private"
        return response

    return render_template(
        "add_student.html"
    )


# ==========================================================
# UPDATE STUDENT
# ==========================================================

@app.route(
    "/students/update/<student_id>",
    methods=["GET", "POST"]
)
@admin_required
def update_student(student_id):

    db = get_firestore_db()

    ref = db.collection(
        "students"
    ).document(
        student_id
    )

    doc = ref.get()

    if (
        not doc.exists
        or not is_doc_in_portfolio(
            doc.to_dict()
        )
    ):

        return "Student not found", 404

    student = doc_to_dict(
        doc
    )

    if request.method == "POST":

        student_name = request.form.get(
            "student_name",
            ""
        )

        roll_no = request.form.get(
            "roll_no",
            ""
        )

        father_name = request.form.get(
            "father_name",
            ""
        )

        date_of_birth = request.form.get(
            "date_of_birth",
            ""
        )

        gender = request.form.get(
            "gender",
            ""
        )

        class_name = request.form.get(
            "class_name",
            ""
        )

        section = request.form.get(
            "section",
            ""
        )

        mother_phone = request.form.get(
            "mother_phone",
            ""
        )

        father_phone = request.form.get(
            "father_phone",
            ""
        )

        address = request.form.get(
            "address",
            ""
        )

        monthly_fee = request.form.get(
            "monthly_fee"
        ) or "0"

        previous_school = request.form.get(
            "previous_school",
            ""
        )

        previous_coaching = request.form.get(
            "previous_coaching",
            ""
        )

        if not student_name.strip():
            return "Student name is required.", 400
        if date_of_birth:
            try:
                date.fromisoformat(date_of_birth)
            except (ValueError, TypeError):
                return "Enter a valid date of birth.", 400
        try:
            monthly_fee = parse_nonnegative_money(monthly_fee)
        except ValueError as exc:
            return str(exc), 400

        ref.update({

            "student_name": student_name,

            "roll_no": roll_no,

            "father_name": father_name,

            "date_of_birth": date_of_birth,

            "gender": gender,

            "class_name": class_name,

            "section": section,

            "mother_phone": mother_phone,

            "father_phone": father_phone,

            "address": address,

            "monthly_fee": monthly_fee,

            "previous_school": previous_school,

            "previous_coaching": previous_coaching,

        })

        for user_doc in get_portfolio_docs("users"):
            user_data = user_doc.to_dict() or {}
            if user_data.get("student_id") == student_id and user_data.get("role") == "student":
                user_doc.reference.update({"name": student_name})

        return redirect(
            url_for("students")
        )

    return render_template(
        "update_student.html",
        student=student
    )


# ==========================================================
# DELETE STUDENT
# ==========================================================

@app.route(
    "/students/delete/<student_id>",
    methods=["POST"]
)
@admin_required
def delete_student(student_id):

    db = get_firestore_db()

    ref = db.collection(
        "students"
    ).document(
        student_id
    )

    doc = ref.get()

    if (
        not doc.exists
        or not is_doc_in_portfolio(
            doc.to_dict()
        )
    ):

        return "Student not found", 404

    payments = (
        db.collection("fee_payments")
        .where(
            "student_id",
            "==",
            student_id
        )
        .get()
    )

    for payment in payments:

        payment_data = payment.to_dict() or {}

        if is_doc_in_portfolio(payment_data):

            payment.reference.delete()

    # Remove the linked login so a deleted student cannot keep authenticating.
    for user_doc in get_portfolio_docs("users"):
        if (user_doc.to_dict() or {}).get("student_id") == student_id:
            user_doc.reference.delete()
    for parent_doc in get_portfolio_docs("parent_accounts"):
        if (parent_doc.to_dict() or {}).get("student_id") == student_id:
            parent_doc.reference.delete()

    ref.delete()

    return redirect(
        url_for("students")
    )


# ==========================================================
# DELETE ALL STUDENTS
# ==========================================================

@app.route(
    "/students/delete-all",
    methods=["POST"]
)
@admin_required
def delete_all_students():

    db = get_firestore_db()

    students_docs = get_portfolio_docs(
        "students"
    )

    student_ids = {student_doc.id for student_doc in students_docs}
    for user_doc in get_portfolio_docs("users"):
        if (user_doc.to_dict() or {}).get("student_id") in student_ids:
            user_doc.reference.delete()
    for parent_doc in get_portfolio_docs("parent_accounts"):
        if (parent_doc.to_dict() or {}).get("student_id") in student_ids:
            parent_doc.reference.delete()

    for student_doc in students_docs:

        student_id = student_doc.id

        payments = (
            db.collection(
                "fee_payments"
            )
            .where(
                "student_id",
                "==",
                student_id
            )
            .get()
        )

        for payment in payments:

            payment_data = payment.to_dict() or {}

            if is_doc_in_portfolio(
                payment_data
            ):

                payment.reference.delete()

        student_doc.reference.delete()

    return redirect(
        url_for("students")
    )


# ==========================================================
# INDIVIDUAL CHALLAN
# ==========================================================

@app.route(
    "/students/generate/<student_id>",
    methods=["GET", "POST"]
)
@admin_required
def generate_challan(student_id):

    db = get_firestore_db()

    doc = (
        db.collection("students")
        .document(student_id)
        .get()
    )

    if (
        not doc.exists
        or not is_doc_in_portfolio(
            doc.to_dict()
        )
    ):

        return "Student not found", 404

    student = doc_to_dict(
        doc
    )

    challan_date = date.today()

    due_date = (
        challan_date
        + timedelta(days=10)
    )

    fee_month = challan_date.strftime(
        "%B %Y"
    )

    if request.method == "POST":

        tuition_raw = request.form.get("tuition_fee", "").strip()
        try:
            tuition_fee = (
                safe_money(student.get("monthly_fee"))
                if not tuition_raw
                else parse_nonnegative_money(tuition_raw)
            )
            other_fee = parse_nonnegative_money(request.form.get("other_fee", "0") or "0")
            late_fee = parse_nonnegative_money(request.form.get("late_fee", "0") or "0")
            discount = parse_nonnegative_money(request.form.get("discount", "0") or "0")
        except ValueError as exc:
            return str(exc), 400

        all_student_payments = (
            db.collection("fee_payments")
            .where(
                "student_id",
                "==",
                student_id
            )
            .get()
        )

        existing_doc = None
        existing_data = {}

        for p_doc in all_student_payments:
            payment_data = p_doc.to_dict() or {}
            if (
                payment_data.get("fee_month") == fee_month
                and is_doc_in_portfolio(payment_data)
            ):
                existing_doc = p_doc
                existing_data = payment_data
                break

        annual_fee = 0.0
        stationery_fee = 0.0
        if existing_doc and str(existing_data.get("status", "")).upper() != "PAID":
            _, annual_fee, stationery_fee = fee_breakdown(existing_data)

        existing_is_paid = bool(existing_doc and str(existing_data.get("status", "")).upper() == "PAID")
        if not existing_is_paid and discount > tuition_fee + other_fee + annual_fee + stationery_fee + late_fee:
            return "Discount cannot exceed the total fee.", 400

        total_payable = max(
            tuition_fee + other_fee + annual_fee + stationery_fee + late_fee - discount,
            0.0
        )

        if existing_doc:

            existing = doc_to_dict(
                existing_doc
            )

            if str(existing.get("status", "")).upper() == "PAID":
                existing_other_fee, annual_fee, stationery_fee = fee_breakdown(existing)
                try:
                    paid_challan_date = date.fromisoformat(str(existing.get("challan_date", ""))).strftime("%d-%m-%Y")
                except (ValueError, TypeError):
                    paid_challan_date = challan_date.strftime("%d-%m-%Y")
                try:
                    paid_due_date = date.fromisoformat(str(existing.get("due_date", ""))).strftime("%d-%m-%Y")
                except (ValueError, TypeError):
                    paid_due_date = due_date.strftime("%d-%m-%Y")
                return render_template(
                    "generate_challan.html",
                    student=student,
                    challan_date=paid_challan_date,
                    due_date=paid_due_date,
                    fee_month=fee_month,
                    tuition_fee=safe_money(existing.get("tuition_fee")),
                    other_fee=existing_other_fee,
                    annual_fee=annual_fee,
                    stationery_fee=stationery_fee,
                    late_fee=safe_money(existing.get("late_fee")),
                    discount=safe_money(existing.get("discount")),
                    total_payable=safe_money(existing.get("total_payable"))
                )

            existing_doc.reference.update({

                "challan_date":
                    challan_date.isoformat(),

                "due_date":
                    due_date.isoformat(),

                "tuition_fee":
                    tuition_fee,

                "other_fee":
                    other_fee,

                "annual_fee":
                    annual_fee,

                "stationery_fee":
                    stationery_fee,

                "fee_breakdown_version":
                    2,

                "late_fee":
                    late_fee,

                "discount":
                    discount,

                "total_payable":
                    total_payable,

            })

        else:

            db.collection(
                "fee_payments"
            ).add({

                "portfolio_id":
                    get_current_portfolio_id(),

                "student_id":
                    student_id,

                "student_name":
                    student.get(
                        "student_name",
                        ""
                    ),

                "father_name":
                    student.get(
                        "father_name",
                        ""
                    ),

                "roll_no":
                    student.get(
                        "roll_no",
                        ""
                    ),

                "class_name":
                    student.get(
                        "class_name",
                        ""
                    ),

                "fee_month":
                    fee_month,

                "challan_date":
                    challan_date.isoformat(),

                "due_date":
                    due_date.isoformat(),

                "tuition_fee":
                    tuition_fee,

                "other_fee":
                    other_fee,

                "annual_fee":
                    annual_fee,

                "stationery_fee":
                    stationery_fee,

                "fee_breakdown_version":
                    2,

                "late_fee":
                    late_fee,

                "discount":
                    discount,

                "total_payable":
                    total_payable,

                "status":
                    "UNPAID",

                "payment_date":
                    None,

                "amount_received":
                    0.0,

            })

        return render_template(

            "generate_challan.html",

            student=student,

            challan_date=
                challan_date.strftime(
                    "%d-%m-%Y"
                ),

            due_date=
                due_date.strftime(
                    "%d-%m-%Y"
                ),

            fee_month=fee_month,

            tuition_fee=tuition_fee,

            other_fee=other_fee,

            annual_fee=annual_fee,

            stationery_fee=stationery_fee,

            late_fee=late_fee,

            discount=discount,

            total_payable=total_payable
        )

    return render_template(

        "challan_form.html",

        student=student,

        challan_date=
            challan_date.strftime(
                "%d-%m-%Y"
            ),

        due_date=
            due_date.strftime(
                "%d-%m-%Y"
            ),

        default_date=
            challan_date.isoformat()
    )


# ==========================================================
# GENERATE ALL CHALLANS
# ==========================================================

@app.route(
    "/students/generate-all",
    methods=["GET", "POST"]
)
@admin_required
def generate_all_challans():

    db = get_firestore_db()

    challan_date = date.today()

    due_date = (
        challan_date
        + timedelta(days=10)
    )

    fee_month = challan_date.strftime(
        "%B %Y"
    )

    if request.method == "POST":

        fee_date_input = (
            request.form.get(
                "fee_date"
            )
            or challan_date.isoformat()
        )

        try:

            parsed_date = date.fromisoformat(
                fee_date_input
            )

            challan_date = parsed_date

            fee_month = parsed_date.strftime(
                "%B %Y"
            )

        except (
            ValueError,
            TypeError
        ):
            return "Enter a valid challan issue date.", 400

        due_date_input = (
            request.form.get(
                "due_date"
            )
            or (
                challan_date
                + timedelta(days=10)
            ).isoformat()
        )

        try:

            due_date = date.fromisoformat(
                due_date_input
            )

        except (
            ValueError,
            TypeError
        ):
            return "Enter a valid challan due date.", 400

        if due_date < challan_date:
            return "Due date cannot be earlier than the challan issue date.", 400

        try:
            other_fee = parse_nonnegative_money(request.form.get("other_fee", "0") or "0")
            annual_fee = parse_nonnegative_money(request.form.get("annual_fee", "0") or "0")
            stationery_fee = parse_nonnegative_money(request.form.get("stationery_fee", "0") or "0")
            late_fee = parse_nonnegative_money(request.form.get("late_fee", "0") or "0")
            discount = parse_nonnegative_money(request.form.get("discount", "0") or "0")
        except ValueError as exc:
            return str(exc), 400

        combined_other_fee = (
            other_fee
            + annual_fee
            + stationery_fee
        )

        docs = get_portfolio_docs(
            "students"
        )

        student_list = [
            doc_to_dict(doc)
            for doc in docs
        ]

        student_list.sort(
            key=lambda s: (
                class_sort_order(
                    s.get("class_name")
                ),
                s.get(
                    "student_name"
                ) or ""
            )
        )

        if any(
            discount > safe_money(student.get("monthly_fee")) + combined_other_fee + late_fee
            for student in student_list
        ):
            return "Discount cannot exceed an individual student's total fee.", 400

        challans = []

        for student in student_list:

            tuition_fee = safe_money(student.get("monthly_fee"))
            student_other_fee = other_fee
            student_annual_fee = annual_fee
            student_stationery_fee = stationery_fee
            student_late_fee = late_fee
            student_discount = discount

            total_payable = max(

                tuition_fee
                + student_other_fee
                + student_annual_fee
                + student_stationery_fee
                + student_late_fee
                - student_discount,

                0.0

            )

            all_student_payments = (
                db.collection(
                    "fee_payments"
                )
                .where(
                    "student_id",
                    "==",
                    student["id"]
                )
                .get()
            )

            existing_doc = None
            existing_data = {}

            for p_doc in all_student_payments:
                payment_data = p_doc.to_dict() or {}
                if (
                    payment_data.get("fee_month") == fee_month
                    and is_doc_in_portfolio(payment_data)
                ):
                    existing_doc = p_doc
                    existing_data = payment_data
                    break

            if existing_doc and str(existing_data.get("status", "")).upper() == "PAID":
                # Never rewrite a paid receipt when regenerating a bulk challan.
                tuition_fee = safe_money(existing_data.get("tuition_fee", tuition_fee))
                student_other_fee = safe_money(existing_data.get("other_fee", student_other_fee))
                student_annual_fee = safe_money(existing_data.get("annual_fee", student_annual_fee))
                student_stationery_fee = safe_money(existing_data.get("stationery_fee", student_stationery_fee))
                # Older bulk challans stored annual and stationery fees inside
                # other_fee as well as in their own fields. Correct only the
                # displayed breakdown for those legacy records; do not rewrite
                # the paid receipt or its stored total.
                if existing_data.get("fee_breakdown_version") != 2:
                    student_other_fee = max(
                        0.0,
                        student_other_fee - student_annual_fee - student_stationery_fee
                    )
                student_late_fee = safe_money(existing_data.get("late_fee", student_late_fee))
                student_discount = safe_money(existing_data.get("discount", student_discount))
                total_payable = safe_money(existing_data.get("total_payable", total_payable))
                try:
                    challan_date_display = date.fromisoformat(str(existing_data.get("challan_date"))).strftime("%d-%m-%Y")
                except (ValueError, TypeError):
                    challan_date_display = challan_date.strftime("%d-%m-%Y")
                try:
                    due_date_display = date.fromisoformat(str(existing_data.get("due_date"))).strftime("%d-%m-%Y")
                except (ValueError, TypeError):
                    due_date_display = due_date.strftime("%d-%m-%Y")
            else:
                payment_values = {
                    "student_name": student.get("student_name", ""),
                    "father_name": student.get("father_name", ""),
                    "roll_no": student.get("roll_no", ""),
                    "class_name": student.get("class_name", ""),
                    "fee_month": fee_month,
                    "challan_date": challan_date.isoformat(),
                    "due_date": due_date.isoformat(),
                    "tuition_fee": tuition_fee,
                    "other_fee": student_other_fee,
                    "annual_fee": student_annual_fee,
                    "stationery_fee": student_stationery_fee,
                    "fee_breakdown_version": 2,
                    "late_fee": student_late_fee,
                    "discount": student_discount,
                    "total_payable": total_payable,
                    "status": "UNPAID",
                    "payment_date": None,
                    "amount_received": 0.0,
                }
                if existing_doc:
                    existing_doc.reference.update(payment_values)
                else:
                    payment_values["portfolio_id"] = get_current_portfolio_id()
                    payment_values["student_id"] = student["id"]
                    db.collection("fee_payments").add(payment_values)
                challan_date_display = challan_date.strftime("%d-%m-%Y")
                due_date_display = due_date.strftime("%d-%m-%Y")

            challans.append({
                "student": student,
                "challan_date": challan_date_display,
                "due_date": due_date_display,
                "fee_month": fee_month,
                "tuition_fee": tuition_fee,
                "other_fee": student_other_fee,
                "annual_fee": student_annual_fee,
                "stationery_fee": student_stationery_fee,
                "late_fee": student_late_fee,
                "discount": student_discount,
                "total_payable": total_payable,
            })

        return render_template(
            "all_challans.html",
            challans=challans
        )

    return render_template(

        "bulk_challan_form.html",

        default_date=
            challan_date.isoformat(),

        due_date=
            due_date.strftime(
                "%d-%m-%Y"
            )

    )


# ==========================================================
# FEE PAYMENTS
# ==========================================================

@app.route("/fee-payments")
@admin_required
def fee_payments():

    search_id = request.args.get(
        "student_id",
        ""
    ).strip()

    selected_status = request.args.get(
        "status",
        "ALL"
    ).upper().strip()

    valid_statuses = [
        "ALL",
        "PAID",
        "UNPAID",
        "OVERDUE"
    ]

    if selected_status not in valid_statuses:

        selected_status = "ALL"

    db = get_firestore_db()

    if search_id:

        docs = (
            db.collection(
                "fee_payments"
            )
            .where(
                "student_id",
                "==",
                search_id
            )
            .get()
        )

        docs = [
            d for d in docs
            if is_doc_in_portfolio(
                d.to_dict()
            )
        ]

    else:

        docs = get_portfolio_docs(
            "fee_payments"
        )

    payments = [
        doc_to_dict(doc)
        for doc in docs
    ]

    today = date.today()

    for payment in payments:

        if str(payment.get("status", "")).upper() == "PAID":

            payment[
                "display_status"
            ] = "PAID"

        else:

            try:

                due = date.fromisoformat(
                    payment[
                        "due_date"
                    ]
                )

                payment[
                    "display_status"
                ] = (

                    "OVERDUE"

                    if today > due

                    else "UNPAID"

                )

            except (
                ValueError,
                TypeError,
                KeyError
            ):

                payment[
                    "display_status"
                ] = "UNPAID"

        payment[
            "status"
        ] = payment[
            "display_status"
        ]

    if selected_status != "ALL":

        payments = [

            p for p in payments

            if p["status"]
            == selected_status

        ]

    status_order = {

        "OVERDUE": 0,

        "UNPAID": 1,

        "PAID": 2

    }

    payments.sort(

        key=lambda p: (

            status_order.get(
                p["status"],
                3
            ),

            str(p.get("due_date") or ""),

            str(p.get("student_name") or "")

        )

    )

    return render_template(

        "fee_payments.html",

        payments=payments,

        search_id=search_id,

        selected_status=selected_status

    )


# ==========================================================
# MARK PAYMENT AS PAID
# ==========================================================

@app.route(
    "/fee-payments/mark-paid/<payment_id>",
    methods=["POST"]
)
@admin_required
def mark_paid(payment_id):

    db = get_firestore_db()

    ref = (
        db.collection(
            "fee_payments"
        )
        .document(
            payment_id
        )
    )

    doc = ref.get()

    if (
        not doc.exists
        or not is_doc_in_portfolio(
            doc.to_dict()
        )
    ):

        return "Payment record not found", 404

    payment = doc.to_dict() or {}

    if str(payment.get("status", "")).upper() == "PAID":

        return redirect(
            url_for(
                "fee_payments"
            )
        )

    ref.update({

        "status": "PAID",

        "payment_date":
            date.today().isoformat(),

        "amount_received": safe_money(payment.get("total_payable")),

    })

    return redirect(
        url_for(
            "fee_payments"
        )
    )


# ==========================================================
# MARK ALL VISIBLE PAYMENTS AS PAID
# ==========================================================

@app.route(
    "/fee-payments/mark-all-paid",
    methods=["POST"]
)
@admin_required
def mark_all_paid():

    db = get_firestore_db()

    status_filter = request.form.get(
        "status_filter",
        "ALL"
    ).upper().strip()

    student_id_filter = request.form.get(
        "student_id_filter",
        ""
    ).strip()

    valid_statuses = [
        "ALL",
        "PAID",
        "UNPAID",
        "OVERDUE"
    ]

    if status_filter not in valid_statuses:

        status_filter = "ALL"

    # ------------------------------------------------------
    # Get payment records
    # ------------------------------------------------------

    if student_id_filter:

        payment_docs = (
            db.collection(
                "fee_payments"
            )
            .where(
                "student_id",
                "==",
                student_id_filter
            )
            .get()
        )

        payment_docs = [
            doc for doc in payment_docs
            if is_doc_in_portfolio(
                doc.to_dict()
            )
        ]

    else:

        payment_docs = get_portfolio_docs(
            "fee_payments"
        )

    today = date.today()

    # ------------------------------------------------------
    # Mark matching unpaid / overdue records as PAID
    # ------------------------------------------------------

    for payment_doc in payment_docs:

        payment = payment_doc.to_dict() or {}

        if not is_doc_in_portfolio(payment):
            continue

        current_status = str(payment.get("status", "UNPAID")).upper()

        # Already paid — leave unchanged
        if current_status == "PAID":
            continue

        # Determine actual current status
        display_status = "UNPAID"

        try:

            due_date_value = payment.get(
                "due_date"
            )

            if due_date_value:

                due_date = date.fromisoformat(
                    due_date_value
                )

                if today > due_date:

                    display_status = "OVERDUE"

        except (
            ValueError,
            TypeError
        ):

            display_status = "UNPAID"

        # --------------------------------------------------
        # Respect selected filter
        # --------------------------------------------------

        if status_filter != "ALL":

            if display_status != status_filter:
                continue

        # --------------------------------------------------
        # Mark payment as paid
        # --------------------------------------------------

        total_payable = safe_money(payment.get("total_payable"))

        payment_doc.reference.update({

            "status": "PAID",

            "payment_date":
                today.isoformat(),

            "amount_received":
                total_payable,

        })

    return redirect(
        url_for(
            "fee_payments",
            status=status_filter,
            student_id=student_id_filter
        )
    )


# ==========================================================
# MARK AS UNPAID
# ==========================================================

@app.route(
    "/fee-payments/mark-unpaid/<payment_id>",
    methods=["POST"]
)
@admin_required
def mark_unpaid(payment_id):

    db = get_firestore_db()

    ref = (
        db.collection(
            "fee_payments"
        )
        .document(
            payment_id
        )
    )

    doc = ref.get()

    if (
        not doc.exists
        or not is_doc_in_portfolio(
            doc.to_dict()
        )
    ):

        return "Payment record not found", 404

    ref.update({

        "status": "UNPAID",

        "payment_date": None,

        "amount_received": 0.0,

    })

    return redirect(
        url_for(
            "fee_payments"
        )
    )


# ==========================================================
# DELETE FEE RECORD
# ==========================================================

@app.route(
    "/fee-payments/delete/<payment_id>",
    methods=["POST"]
)
@admin_required
def delete_fee_payment(payment_id):

    db = get_firestore_db()

    ref = (
        db.collection(
            "fee_payments"
        )
        .document(
            payment_id
        )
    )

    doc = ref.get()

    if (
        not doc.exists
        or not is_doc_in_portfolio(
            doc.to_dict()
        )
    ):

        return "Fee record not found", 404

    ref.delete()

    return redirect(
        url_for(
            "fee_payments"
        )
    )


# ==========================================================
# DELETE ALL FEE RECORDS
# ==========================================================

@app.route(
    "/fee-payments/delete-all",
    methods=["POST"]
)
@admin_required
def delete_all_fee_payments():

    payment_docs = get_portfolio_docs(
        "fee_payments"
    )

    for payment_doc in payment_docs:

        payment_doc.reference.delete()

    return redirect(
        url_for(
            "fee_payments"
        )
    )


# ==========================================================
# TEACHERS MANAGEMENT
# ==========================================================

@app.route("/teachers")
@admin_required
def teachers():

    docs = get_portfolio_docs(
        "teachers"
    )

    teacher_list = [

        doc_to_dict(
            doc,
            default_index=idx
        )

        for idx, doc in enumerate(
            docs,
            start=1
        )

    ]

    teacher_list.sort(
        key=lambda t:
            int(
                t.get(
                    "serial_id"
                ) or 0
            )
    )

    return render_template(
        "teachers.html",
        teachers=teacher_list
    )


@app.route(
    "/teachers/add",
    methods=["GET", "POST"]
)
@admin_required
def add_teacher():

    if request.method == "POST":

        teacher_name = request.form.get(
            "teacher_name",
            ""
        )

        phone = request.form.get(
            "phone",
            ""
        )

        allotted_class = request.form.get(
            "allotted_class",
            ""
        )

        allotted_subjects = request.form.get(
            "allotted_subjects",
            ""
        )

        salary = request.form.get(
            "salary"
        ) or "0"

        if not teacher_name.strip():
            return "Faculty name is required.", 400
        try:
            salary = parse_nonnegative_money(salary)
        except ValueError as exc:
            return str(exc), 400

        db = get_firestore_db()

        pid = get_current_portfolio_id()

        docs = get_portfolio_docs(
            "teachers"
        )

        serials = []

        for d in docs:

            d_dict = d.to_dict() or {}

            if d_dict.get(
                "serial_id"
            ):

                try:

                    serials.append(
                        int(
                            d_dict[
                                "serial_id"
                            ]
                        )
                    )

                except (
                    ValueError,
                    TypeError
                ):

                    pass

        credentials = generate_iesc_credentials(db)
        next_serial = int(credentials["iesc_id"].split("-", 1)[1])
        teacher_ref = db.collection("teachers").document()
        user_ref = db.collection("users").document()
        batch = db.batch()
        batch.set(teacher_ref, {
            "portfolio_id": pid,
            "serial_id": next_serial,
            "iesc_id": credentials["iesc_id"],
            "teacher_name": teacher_name,
            "name": teacher_name,
            "phone": phone,
            "allotted_class": allotted_class,
            "allotted_subjects": allotted_subjects,
            "salary": salary,
            "created_at": date.today().isoformat(),
        })
        batch.set(user_ref, {
            "iesc_id": credentials["iesc_id"],
            "username": credentials["username"],
            "password": credentials["password_hash"],
            "password_encrypted": encrypt_iesc_password(credentials["password"], app.secret_key),
            "role": "staff",
            "name": teacher_name,
            "allotted_class": allotted_class,
            "allotted_subjects": allotted_subjects,
            "teacher_id": teacher_ref.id,
            "portfolio_id": pid,
            "school_name": session.get("school_name", "Irshad Educational Academy"),
            "is_active": True,
            "created_by": session.get("username", "admin"),
            "created_at": date.today().isoformat(),
        })
        batch.commit()

        response = app.make_response(render_template(
            "add_teacher.html",
            credentials=credentials,
            created=True
        ))
        response.headers["Cache-Control"] = "no-store, private"
        return response

    return render_template(
        "add_teacher.html"
    )


@app.route(
    "/teachers/update/<teacher_id>",
    methods=["GET", "POST"]
)
@admin_required
def update_teacher(teacher_id):

    db = get_firestore_db()

    ref = (
        db.collection(
            "teachers"
        )
        .document(
            teacher_id
        )
    )

    doc = ref.get()

    if (
        not doc.exists
        or not is_doc_in_portfolio(
            doc.to_dict()
        )
    ):

        return "Teacher not found", 404

    teacher = doc_to_dict(
        doc
    )

    if request.method == "POST":

        teacher_name = request.form.get(
            "teacher_name",
            ""
        )

        phone = request.form.get(
            "phone",
            ""
        )

        allotted_class = request.form.get(
            "allotted_class",
            ""
        )

        allotted_subjects = request.form.get(
            "allotted_subjects",
            ""
        )

        salary = request.form.get(
            "salary"
        ) or "0"

        if not teacher_name.strip():
            return "Faculty name is required.", 400
        try:
            salary = parse_nonnegative_money(salary)
        except ValueError as exc:
            return str(exc), 400

        ref.update({

            "teacher_name":
                teacher_name,

            "phone":
                phone,

            "allotted_class":
                allotted_class,

            "allotted_subjects":
                allotted_subjects,

            "salary":
                salary,

        })

        for user_doc in get_portfolio_docs("users"):
            user_data = user_doc.to_dict() or {}
            if user_data.get("teacher_id") == teacher_id:
                user_doc.reference.update({"name": teacher_name})

        return redirect(
            url_for("teachers")
        )

    return render_template(
        "update_teacher.html",
        teacher=teacher
    )


@app.route(
    "/teachers/delete/<teacher_id>",
    methods=["POST"]
)
@admin_required
def delete_teacher(teacher_id):

    db = get_firestore_db()

    ref = (
        db.collection(
            "teachers"
        )
        .document(
            teacher_id
        )
    )

    doc = ref.get()

    if (
        not doc.exists
        or not is_doc_in_portfolio(
            doc.to_dict()
        )
    ):

        return "Teacher not found", 404

    for user_doc in get_portfolio_docs("users"):
        if (user_doc.to_dict() or {}).get("teacher_id") == teacher_id:
            user_doc.reference.delete()
    for allocation in get_portfolio_docs("class_teachers"):
        if (allocation.to_dict() or {}).get("teacher_id") == teacher_id:
            allocation.reference.delete()
    for class_doc in get_portfolio_docs("classes"):
        if (class_doc.to_dict() or {}).get("teacher_id") == teacher_id:
            class_doc.reference.update({"teacher_id": "", "teacher_name": ""})

    ref.delete()

    return redirect(
        url_for("teachers")
    )


@app.route("/teachers/delete-all", methods=["POST"])
@admin_required
def delete_all_teachers():

    db = get_firestore_db()
    docs = get_portfolio_docs("teachers")

    teacher_ids = {doc.id for doc in docs}

    # Remove linked LMS faculty accounts and class/subject allocations too.
    if teacher_ids:
        for user_doc in get_portfolio_docs("users"):
            if (user_doc.to_dict() or {}).get("teacher_id") in teacher_ids:
                user_doc.reference.delete()
        for allocation in get_portfolio_docs("class_teachers"):
            if (allocation.to_dict() or {}).get("teacher_id") in teacher_ids:
                allocation.reference.delete()
        for class_doc in get_portfolio_docs("classes"):
            if (class_doc.to_dict() or {}).get("teacher_id") in teacher_ids:
                class_doc.reference.update({"teacher_id": "", "teacher_name": ""})

    for teacher_doc in docs:
        teacher_doc.reference.delete()

    return redirect(url_for("teachers"))


@app.route("/expenses/delete-all", methods=["POST"])
@admin_required
def delete_all_expenses():

    for expense_doc in get_portfolio_docs("expenses"):
        expense_doc.reference.delete()

    return redirect(url_for("expenses"))


# ==========================================================
# EXPENSES MANAGEMENT
# ==========================================================

@app.route("/expenses")
@admin_required
def expenses():

    docs = get_portfolio_docs(
        "expenses"
    )

    expense_list = [

        doc_to_dict(
            doc,
            default_index=idx
        )

        for idx, doc in enumerate(
            docs,
            start=1
        )

    ]

    expense_list.sort(
        key=lambda e:
            str(e.get("expense_date") or e.get("date") or ""),
        reverse=True
    )

    total_expenses_sum = sum(

        safe_money(e.get("amount"))

        for e in expense_list

    )

    return render_template(

        "expenses.html",

        expenses=expense_list,

        total_expenses_sum=
            total_expenses_sum

    )


@app.route(
    "/expenses/add",
    methods=["GET", "POST"]
)
@admin_required
def add_expense():

    if request.method == "POST":

        category = request.form.get(
            "category",
            ""
        )

        description = request.form.get(
            "description",
            ""
        )

        amount = request.form.get(
            "amount"
        ) or "0"

        expense_date = request.form.get(
            "expense_date"
        ) or date.today().isoformat()

        if not category.strip():
            return "Expense category is required.", 400
        try:
            amount = parse_nonnegative_money(amount)
        except ValueError as exc:
            return str(exc), 400
        try:
            expense_date = date.fromisoformat(expense_date).isoformat()
        except (ValueError, TypeError):
            return "Enter a valid expense date.", 400

        db = get_firestore_db()

        pid = get_current_portfolio_id()

        docs = get_portfolio_docs(
            "expenses"
        )

        serials = []

        for d in docs:

            d_dict = d.to_dict() or {}

            if d_dict.get(
                "serial_id"
            ):

                try:

                    serials.append(
                        int(
                            d_dict[
                                "serial_id"
                            ]
                        )
                    )

                except (
                    ValueError,
                    TypeError
                ):

                    pass

        next_serial = (
            max(
                serials,
                default=len(docs)
            ) + 1
        )

        db.collection(
            "expenses"
        ).add({

            "portfolio_id": pid,

            "serial_id":
                next_serial,

            "category":
                category,

            "description":
                description,

            "amount":
                amount,

            "expense_date":
                expense_date,

        })

        return redirect(
            url_for("expenses")
        )

    return render_template(

        "add_expense.html",

        default_date=
            date.today().isoformat()

    )


@app.route(
    "/expenses/delete/<expense_id>",
    methods=["POST"]
)
@admin_required
def delete_expense(expense_id):

    db = get_firestore_db()

    ref = (
        db.collection(
            "expenses"
        )
        .document(
            expense_id
        )
    )

    doc = ref.get()

    if (
        not doc.exists
        or not is_doc_in_portfolio(
            doc.to_dict()
        )
    ):

        return "Expense record not found", 404

    ref.delete()

    return redirect(
        url_for("expenses")
    )


# ==========================================================
# RUN APPLICATION
# ==========================================================



# ==========================================================
# LMS PORTAL
# ==========================================================
# Registered after the legacy routes so the existing fee/challan
# workflow remains unchanged while the LMS is added as a modular feature.
from lms_portal import lms_bp
app.register_blueprint(lms_bp)

from lms_plus import plus_bp
from lms_enterprise import enterprise_bp
app.register_blueprint(plus_bp)
app.register_blueprint(enterprise_bp)

# Register the existing Excel backup routes on this same Flask app.
import backup  # noqa: F401

if __name__ == "__main__":

    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")