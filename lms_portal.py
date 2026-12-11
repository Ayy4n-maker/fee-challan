from flask import Blueprint, render_template, request, redirect, url_for, session, g, make_response
from datetime import date
import math
from urllib.parse import urlparse
from werkzeug.security import generate_password_hash
from firebase_config import get_firestore_db
from account_utils import generate_iesc_credentials, generate_iesc_password

# LMS is deliberately separated from the legacy fee routes so the existing
# challan/payment workflow remains intact while new learning features grow.
lms_bp = Blueprint("lms", __name__)

def _portfolio_id():
    return session.get("portfolio_id", "default_portfolio")

def _in_portfolio(data):
    pid = _portfolio_id()
    dp = (data or {}).get("portfolio_id")
    return dp in (None, "", "default_portfolio") if pid == "default_portfolio" else dp == pid

def _docs(collection):
    # Reuse each collection read during the current request. Several dashboards
    # and management pages need the same records more than once; fetching them
    # repeatedly adds avoidable Firestore latency and read costs.
    cache = getattr(g, "_lms_docs_cache", None)
    if cache is None:
        cache = {}
        g._lms_docs_cache = cache

    if collection not in cache:
        db = get_firestore_db()
        cache[collection] = [
            doc for doc in db.collection(collection).get()
            if _in_portfolio(doc.to_dict() or {})
        ]

    return cache[collection]

def _staff_classes():
    """Return every class allocated to the logged-in teacher.

    New allocations live in class_teachers so one teacher can teach multiple
    subjects/classes. The old teacher_id field is kept as a backwards-compatible
    class-teacher assignment for existing records.
    """
    teacher_id = session.get("teacher_id", "")
    if not teacher_id:
        return []

    assigned_ids = {
        (d.to_dict() or {}).get("class_id")
        for d in _docs("class_teachers")
        if (d.to_dict() or {}).get("teacher_id") == teacher_id
    }
    assigned_ids.discard(None)
    assigned_ids.discard("")

    classes = [
        d for d in _docs("classes")
        if d.id in assigned_ids or (d.to_dict() or {}).get("teacher_id") == teacher_id
    ]
    return classes

def _staff_class_ids():
    return {d.id for d in _staff_classes()}

def _staff_students():
    ids = _staff_class_ids()
    if not ids:
        return []
    return [d for d in _docs("students") if (d.to_dict() or {}).get("class_id") in ids]

def _staff_student_ids():
    return {d.id for d in _staff_students()}

def _staff_record_visible(row, collection):
    if row.get("class_id"):
        return row.get("class_id") in _staff_class_ids()
    if row.get("student_id"):
        return row.get("student_id") in _staff_student_ids()
    return collection in ("subjects", "materials", "announcements") and row.get("created_by") == session.get("username")

def _student_user():
    if session.get("student_logged_in") is not True:
        return None
    return session.get("student_user")

def _student_record():
    u = _student_user()
    if not u:
        return None
    sid = u.get("student_id")
    if sid:
        doc = get_firestore_db().collection("students").document(sid).get()
        if doc.exists and _in_portfolio(doc.to_dict() or {}):
            d = doc.to_dict() or {}
            d["id"] = doc.id
            serial = d.get("serial_id")
            try:
                d["display_id"] = "%03d" % int(serial)
            except (ValueError,TypeError,OverflowError):
                d["display_id"] = str(serial or doc.id[:8]).upper()
            return d
    return None

def _student_required(view):
    from functools import wraps
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not _student_user():
            return redirect(url_for("lms.student_login"))
        return view(*args, **kwargs)
    return wrapped

def _role_required(role_key):
    from functools import wraps
    def deco(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if session.get(role_key) is not True:
                return redirect(url_for("home"))
            return view(*args, **kwargs)
        return wrapped
    return deco

@lms_bp.route("/admin-lms")
@_role_required("admin_logged_in")
def admin_lms():
    return render_template("lms_admin.html",
        students=len(_docs("students")),
        teachers=len(_docs("teachers")),
        assignments=len(_docs("assignments")),
        subjects=len(_docs("subjects")),
        attendance=len(_docs("attendance")),
        results=len(_docs("results")),
        announcements=len(_docs("announcements")))

@lms_bp.route("/staff-lms")
@_role_required("staff_logged_in")
def staff_lms():
    visible = lambda name: [d for d in _docs(name) if _staff_record_visible(d.to_dict() or {}, name)]
    return render_template("lms_staff.html", students=len(_staff_student_ids()),
        classes=len(_staff_class_ids()), assignments=len(visible("assignments")),
        attendance=len(visible("attendance")), results=len(visible("results")),
        subjects=len(visible("subjects")))

@lms_bp.route("/faculty/select-class", methods=["POST"])
@_role_required("staff_logged_in")
def faculty_select_class():
    class_id = request.form.get("class_id", "").strip()
    subject = request.form.get("subject", "").strip()
    if class_id and class_id in _staff_class_ids():
        session["active_class_id"] = class_id
        allocation = _staff_allocation_for(class_id, subject)
        if allocation:
            session["active_subject"] = allocation.get("subject_name", allocation.get("subject", subject))
        else:
            available = [
                a.get("subject_name", a.get("subject", ""))
                for a in _staff_allocations()
                if a.get("class_id") == class_id
            ]
            session["active_subject"] = available[0] if available else ""
    else:
        session.pop("active_class_id", None)
        session.pop("active_subject", None)
    # Always return to the faculty class page; never trust a submitted redirect URL.
    return redirect(url_for("lms.faculty_classes"))


@lms_bp.route("/faculty/classes")
@_role_required("staff_logged_in")
def faculty_classes():
    classes = []
    teacher_id = session.get("teacher_id", "")
    student_docs = _staff_students()
    students_by_class = {}
    for sd in student_docs:
        student = sd.to_dict() or {}
        students_by_class.setdefault(student.get("class_id"), []).append({
            "name": student.get("student_name", student.get("name", "Student")),
            "id": sd.id,
        })

    subjects_by_class = {}
    for allocation_doc in _docs("class_teachers"):
        allocation = allocation_doc.to_dict() or {}
        subject_name = str(allocation.get("subject_name", allocation.get("subject", ""))).strip()
        if allocation.get("teacher_id") == teacher_id and subject_name.lower() != "class teacher":
            subjects_by_class.setdefault(allocation.get("class_id"), []).append(
                subject_name or "Subject"
            )

    for doc in _staff_classes():
        row = doc.to_dict() or {}
        row["id"] = doc.id
        row["students"] = students_by_class.get(doc.id, [])
        row["subjects"] = sorted(set(subjects_by_class.get(doc.id, [])))
        classes.append(row)

    active_id = session.get("active_class_id", "")
    if active_id not in {c["id"] for c in classes}:
        active_id = classes[0]["id"] if classes else ""
        if active_id:
            session["active_class_id"] = active_id
    classes.sort(key=lambda row: (0 if row["id"] == active_id else 1, str(row.get("class_name", ""))))
    active_subject = session.get("active_subject", "")
    if active_id:
        valid_subjects = next(
            (c.get("subjects", []) for c in classes if c.get("id") == active_id),
            []
        )
        if active_subject not in valid_subjects:
            active_subject = valid_subjects[0] if valid_subjects else ""
            if active_subject:
                session["active_subject"] = active_subject
            else:
                session.pop("active_subject", None)

    return render_template(
        "faculty_classes.html",
        classes=classes,
        teacher_name=session.get("display_name", "Faculty"),
        active_class_id=active_id,
        active_subject=active_subject
    )

@lms_bp.route("/student-login", methods=["GET","POST"])
def student_login():
    if request.method == "POST":
        username = request.form.get("username","").strip().lower()
        password = request.form.get("password","")
        if not username or not password or len(username) > 150 or len(password) > 128:
            return render_template("student_login.html", error="Invalid Student ID/username or password.")
        db = get_firestore_db()
        try:
            # Username lookup avoids downloading every student account at login.
            users = db.collection("users").where("username","==",username).get()
            if not users:
                # Support legacy accounts whose usernames were stored with
                # uppercase characters before username normalization.
                users = db.collection("users").where("role","==","student").get()
            for doc in users:
                u = doc.to_dict() or {}
                if u.get("role") != "student" or u.get("is_active") is False:
                    continue
                if str(u.get("username") or "").strip().lower() == username:
                    stored = u.get("password","")
                    from werkzeug.security import check_password_hash
                    ok = False
                    try: ok = check_password_hash(stored,password)
                    except (ValueError,TypeError): pass
                    if not ok and stored == password:
                        ok = True
                        doc.reference.update({"password": generate_password_hash(password)})
                    if ok:
                        u["id"] = doc.id
                        session.clear()
                        session.permanent = True
                        session["student_logged_in"] = True
                        session["student_user"] = {
                            "id": doc.id,
                            "student_id": u.get("student_id", ""),
                            "username": u.get("username", username),
                            "name": u.get("name", u.get("username", username)),
                            "portfolio_id": u.get("portfolio_id", "default_portfolio"),
                            "school_name": u.get("school_name", "Irshad Educational Academy"),
                        }
                        session["display_name"] = u.get("name", u.get("username", username))
                        session["username"] = u.get("username", username)
                        session["portfolio_id"] = u.get("portfolio_id","default_portfolio")
                        session["school_name"] = u.get("school_name","Irshad Educational Academy")
                        return redirect(url_for("lms.student_dashboard"))
        except Exception as exc:
            print(f"Student login lookup error: {exc}")
        return render_template("student_login.html", error="Invalid Student ID/username or password.")
    return render_template("student_login.html")

@lms_bp.route("/student-logout")
def student_logout():
    session.clear()
    return redirect(url_for("home"))

@lms_bp.route("/student")
@_student_required
def student_dashboard():
    student = _student_record() or {}
    assignments = _docs("assignments")
    results = _docs("results")
    announcements = _docs("announcements")
    attendance = _docs("attendance")
    subjects = _docs("subjects")
    student_id = student.get("id")
    student_class_id = student.get("class_id", "")
    if student_id:
        def visible_to_student(row, allow_global=False):
            if row.get("student_id"):
                return row.get("student_id") == student_id
            if row.get("class_id"):
                return bool(student_class_id) and row.get("class_id") == student_class_id
            return allow_global

        # Class-level assignments and shared announcements/materials may be
        # visible school-wide; attendance and results must be explicitly linked
        # to this student or their class.
        assignments = [d for d in assignments if visible_to_student(d, allow_global=True)]
        results = [d for d in results if visible_to_student(d)]
        attendance = [d for d in attendance if visible_to_student(d)]
        announcements = [
            d for d in announcements
            if visible_to_student(d, allow_global=True)
            and str(d.get("audience", "")).strip().lower() in (
                "", "all", "all students", str(student_id).lower(),
                str(student.get("class_name", "")).strip().lower(),
                str(student_class_id).lower()
            )
        ]
    attendance_rate = 0
    if attendance:
        present = sum(1 for a in attendance if str(a.get("status","")).upper() in ("PRESENT","P","1","TRUE","LATE"))
        attendance_rate = round((present / len(attendance)) * 100)
    return render_template("student.html", student=student, current_school_name=session.get("school_name","Irshad Educational Academy"), subjects_count=len(subjects), assignment_count=len(assignments), result_count=len(results), attendance_rate=attendance_rate, announcements=announcements)

def _simple_student_list(collection, title, description):
    student = _student_record() or {}
    student_id = student.get("id")
    rows = _docs(collection)
    if student_id:
        class_id = student.get("class_id", "")
        rows = [
            d for d in rows
            if (d.get("student_id") == student_id)
            or (d.get("class_id") and class_id and d.get("class_id") == class_id)
            or (
                not d.get("student_id")
                and not d.get("class_id")
                and collection in ("materials", "assignments")
            )
        ]
    return render_template("student_section.html", section_title=title, description=description, rows=rows, collection=collection, student=student)

@lms_bp.route("/student/assignments")
@_student_required
def student_assignments():
    return _simple_student_list("assignments","Assignments","Track homework, coursework and submission status.")

@lms_bp.route("/student/attendance")
@_student_required
def student_attendance():
    return _simple_student_list("attendance","Attendance","Review your daily attendance record.")

@lms_bp.route("/student/results")
@_student_required
def student_results():
    return _simple_student_list("results","Results & Grades","Review published marks, grades and academic performance.")

@lms_bp.route("/student/materials")
@_student_required
def student_materials():
    return _simple_student_list("materials","Study Materials","Access notes, files and learning resources shared by staff.")

@lms_bp.route("/student/fees")
@_student_required
def student_fees():
    student = _student_record() or {}
    rows = _docs("fee_payments")
    if student.get("id"):
        student_display_id = str(student.get("display_id") or "").strip()
        rows = [
            d for d in rows
            if d.get("student_id") == student.get("id")
            or (
                not d.get("student_id")
                and bool(student_display_id)
                and bool(str(d.get("student_display_id") or "").strip())
                and str(d.get("student_display_id")).strip().zfill(3)
                == student_display_id.zfill(3)
            )
        ]
    return render_template("student_section.html", section_title="Fee Status", description="Your existing IESC fee records are now available inside the LMS.", rows=rows, collection="fee_payments", student=student)

@lms_bp.route("/student/profile")
@_student_required
def student_profile():
    return render_template("student_section.html", section_title="My Profile", description="Your student information.", rows=[_student_record() or {}], collection="profile", student=_student_record() or {})

@lms_bp.route("/admin/student-account/<student_id>", methods=["GET","POST"])
def student_account(student_id):
    if session.get("admin_logged_in") is not True:
        return redirect(url_for("admin_login"))
    db = get_firestore_db()
    ref = db.collection("students").document(student_id)
    doc = ref.get()
    if not doc.exists or not _in_portfolio(doc.to_dict() or {}):
        return "Student not found",404
    student = doc.to_dict() or {}
    serial = student.get("serial_id")
    try:
        display_id = "%03d" % int(serial)
    except (TypeError, ValueError, OverflowError):
        display_id = student_id[:8].upper()
    if request.method == "POST":
        username = request.form.get("username","").strip().lower()
        password = request.form.get("password","").strip()
        if not username or not password:
            return render_template("student_account.html", student=student, display_id=display_id, error="Username and password are required.")
        if len(username) > 150 or len(password) < 8 or len(password) > 128:
            return render_template("student_account.html", student=student, display_id=display_id, error="Use a username up to 150 characters and a password between 8 and 128 characters.")
        existing = db.collection("users").get()
        users = [
            user_doc for user_doc in db.collection("users").where("student_id","==",student_id).get()
            if _in_portfolio(user_doc.to_dict() or {})
            and (user_doc.to_dict() or {}).get("role") == "student"
        ]
        if len(users) > 1:
            return "Multiple student accounts are linked to this record. Contact the system administrator.", 409
        current_account_id = users[0].id if users else None
        for udoc in existing:
            udata = udoc.to_dict() or {}
            if str(udata.get("username", "")).strip().lower() == username and udoc.id != current_account_id:
                return render_template("student_account.html", student=student, display_id=display_id, error="That username is already in use across IESC accounts.")
        account = {"username":username,"name":student.get("student_name", student.get("name", username)),"password":generate_password_hash(password),"role":"student","student_id":student_id,"portfolio_id":student.get("portfolio_id",_portfolio_id()),"school_name":session.get("school_name","Irshad Educational Academy"),"is_active":True,"updated_at":date.today().isoformat()}
        if users: users[0].reference.update(account)
        else: db.collection("users").add(account)
        return redirect(url_for("admin"))
    existing = [
        user_doc for user_doc in db.collection("users").where("student_id","==",student_id).get()
        if _in_portfolio(user_doc.to_dict() or {})
        and (user_doc.to_dict() or {}).get("role") == "student"
    ]
    current_username = (existing[0].to_dict() or {}).get("username","") if existing else ""
    return render_template("student_account.html", student=student, display_id=display_id, current_username=current_username)


# ----------------------------------------------------------
# Academic workspace: create and review LMS records.
# ----------------------------------------------------------
_LMS_MODULES = {
    "subjects": {"label": "Subjects", "roles": ("admin", "staff")},
    "assignments": {"label": "Assignments", "roles": ("admin", "staff")},
    "attendance": {"label": "Attendance", "roles": ("admin", "staff")},
    "results": {"label": "Results & Grades", "roles": ("admin", "staff")},
    "materials": {"label": "Study Materials", "roles": ("admin", "staff")},
    "announcements": {"label": "Announcements", "roles": ("admin", "staff")},
}

def _staff_allocations():
    teacher_id = session.get("teacher_id", "")
    if not teacher_id:
        return []
    return [
        d.to_dict() | {"id": d.id}
        for d in _docs("class_teachers")
        if (d.to_dict() or {}).get("teacher_id") == teacher_id
        and str((d.to_dict() or {}).get("subject_name", (d.to_dict() or {}).get("subject", ""))).strip().lower() != "class teacher"
    ]


def _staff_allocation_for(class_id, subject_name=""):
    return next(
        (
            row for row in _staff_allocations()
            if row.get("class_id") == class_id
            and (
                not subject_name
                or str(row.get("subject_name", row.get("subject", ""))).strip().lower()
                == subject_name.strip().lower()
            )
        ),
        None,
    )


@lms_bp.route("/lms/manage/<collection>", methods=["GET", "POST"])
def lms_manage(collection):
    module = _LMS_MODULES.get(collection)
    if not module:
        return "LMS module not found", 404

    role = "admin" if session.get("admin_logged_in") is True else (
        "staff" if session.get("staff_logged_in") is True else None
    )
    if role not in module["roles"]:
        return redirect(url_for("admin_login" if role is None and "admin" in module["roles"] else "staff_login"))

    is_staff = role == "staff"
    db = get_firestore_db()
    error = None
    classes = []
    if is_staff:
        allocation_rows = _staff_allocations()
        for class_doc in _staff_classes():
            class_row = class_doc.to_dict() or {}
            class_row["id"] = class_doc.id
            class_row["subjects"] = sorted({
                str(a.get("subject_name", a.get("subject", ""))).strip()
                for a in allocation_rows
                if a.get("class_id") == class_doc.id
                and str(a.get("subject_name", a.get("subject", ""))).strip()
            })
            classes.append(class_row)

        # The selected class/subject follows the teacher across Attendance,
        # Assignments and Results, so the teacher works inside the correct
        # timetable slot instead of repeatedly choosing from all classes.
        active_class_id = session.get("active_class_id", "")
        active_subject = session.get("active_subject", "")
        valid_class_ids = {c["id"] for c in classes}
        if active_class_id not in valid_class_ids:
            active_class_id = classes[0]["id"] if classes else ""
        if active_class_id:
            valid_subjects = next((c["subjects"] for c in classes if c["id"] == active_class_id), [])
            if active_subject not in valid_subjects:
                active_subject = valid_subjects[0] if valid_subjects else ""
        else:
            active_subject = ""
    if request.method == "POST":
        action = request.form.get("action", "create")
        if action == "delete":
            doc_id = request.form.get("doc_id", "").strip()
            if doc_id:
                ref = db.collection(collection).document(doc_id)
                doc = ref.get()
                row = (doc.to_dict() or {}) if doc.exists else {}
                if doc.exists and _in_portfolio(row) and (role == "admin" or _staff_record_visible(row, collection)):
                    ref.delete()
            return redirect(url_for("lms.lms_manage", collection=collection))

        if action == "delete_all":
            visible_docs = _docs(collection)
            if role == "staff":
                visible_docs = [
                    doc for doc in visible_docs
                    if _staff_record_visible(doc.to_dict() or {}, collection)
                ]
            for doc in visible_docs:
                doc.reference.delete()
            return redirect(url_for("lms.lms_manage", collection=collection))

        title = request.form.get("title", "").strip()
        selected_class_id = request.form.get("class_id", "").strip()
        selected_subject = request.form.get("subject", "").strip()
        selected_student_id = request.form.get("student_id", "").strip()
        file_url = request.form.get("file_url", "").strip()
        status_value = request.form.get("status", "Published").strip()
        record_date = request.form.get("date", "").strip() or date.today().isoformat()
        due_date_value = request.form.get("due_date", "").strip()
        try:
            parsed_record_date = date.fromisoformat(record_date)
            record_date = parsed_record_date.isoformat()
            if due_date_value:
                parsed_due_date = date.fromisoformat(due_date_value)
                due_date_value = parsed_due_date.isoformat()
                if parsed_due_date < parsed_record_date:
                    error = "Due date cannot be earlier than the record date."
        except (ValueError, TypeError):
            error = "Enter valid record and due dates."
        if collection == "attendance" and status_value.upper() not in {"PRESENT", "ABSENT", "LATE", "EXCUSED"}:
            error = "Choose Present, Absent, Late or Excused for attendance."
        marks_value = None
        max_marks_value = None
        if collection == "results":
            raw_marks = request.form.get("marks", "").strip()
            raw_max_marks = request.form.get("max_marks", "").strip()
            try:
                marks_value = float(raw_marks)
                max_marks_value = float(raw_max_marks)
                if (
                    not math.isfinite(marks_value)
                    or not math.isfinite(max_marks_value)
                    or marks_value < 0
                    or max_marks_value <= 0
                    or marks_value > max_marks_value
                ):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                error = "Enter valid marks between zero and the maximum marks."

        if file_url:
            try:
                parsed_file_url = urlparse(file_url)
                if parsed_file_url.scheme not in ("http", "https") or not parsed_file_url.netloc:
                    error = "Resource links must be valid http:// or https:// URLs."
            except ValueError:
                error = "Resource links must be valid http:// or https:// URLs."

        if is_staff and collection in ("materials", "announcements") and not selected_class_id and not error:
            error = "Choose one of your assigned classes for this record."
        if is_staff and selected_class_id and selected_class_id not in _staff_class_ids():
            error = "You can only create records for your assigned classes."

        if not is_staff and not error and selected_class_id:
            selected_class_doc = db.collection("classes").document(selected_class_id).get()
            if not selected_class_doc.exists or not _in_portfolio(selected_class_doc.to_dict() or {}):
                error = "Select a valid class."
        if not is_staff and not error and selected_student_id:
            selected_student_doc = db.collection("students").document(selected_student_id).get()
            if not selected_student_doc.exists or not _in_portfolio(selected_student_doc.to_dict() or {}):
                error = "Select a valid student."
            elif selected_class_id and (selected_student_doc.to_dict() or {}).get("class_id") != selected_class_id:
                error = "The selected student does not belong to that class."

        if is_staff and not error and collection in ("assignments", "attendance", "results"):
            active_class_id = selected_class_id or session.get("active_class_id", "")
            if active_class_id in _staff_class_ids():
                selected_class_id = active_class_id
                session["active_class_id"] = active_class_id
                allocation = _staff_allocation_for(active_class_id, selected_subject)
                if allocation:
                    selected_subject = allocation.get("subject_name", allocation.get("subject", selected_subject))
                    session["active_subject"] = selected_subject
                elif selected_subject:
                    error = "You are not assigned to teach this subject in that class."
            else:
                error = "Choose one of your assigned classes."

        if error:
            pass
        elif not title:
            error = "Please enter a title or record name."
        elif is_staff and collection in ("assignments", "attendance", "results") and selected_class_id not in _staff_class_ids():
            error = "Choose one of your assigned classes."
        elif is_staff and collection in ("assignments", "attendance", "results") and selected_subject and not _staff_allocation_for(selected_class_id, selected_subject):
            error = "You are not assigned to teach this subject in that class."
        elif is_staff and selected_student_id and selected_student_id not in _staff_student_ids():
            error = "You can only select students in your assigned classes."
        elif is_staff and selected_student_id and not any(d.id == selected_student_id and (d.to_dict() or {}).get("class_id") == selected_class_id for d in _staff_students()):
            error = "The selected student does not belong to that class."
        else:
            record = {
                "title": title,
                "subject": selected_subject,
                "student_id": selected_student_id,
                "class_id": selected_class_id,
                "class_name": request.form.get("class_name", "").strip(),
                "description": request.form.get("description", "").strip(),
                "date": record_date,
                "due_date": due_date_value,
                "status": status_value,
                "marks": marks_value if collection == "results" else request.form.get("marks", "").strip(),
                "max_marks": max_marks_value if collection == "results" else request.form.get("max_marks", "").strip(),
                "file_url": file_url,
                "message": request.form.get("message", "").strip(),
                "portfolio_id": _portfolio_id(),
                "created_by": session.get("username", role),
                "created_at": date.today().isoformat(),
            }
            if collection == "announcements":
                record["message"] = record["description"]
            db.collection(collection).add(record)
            return redirect(url_for("lms.lms_manage", collection=collection))

    docs = _docs(collection)
    if is_staff:
        docs = [doc for doc in docs if _staff_record_visible(doc.to_dict() or {}, collection)]
    records = []
    for doc in docs:
        row = doc.to_dict() or {}
        row["id"] = doc.id
        records.append(row)
    records.sort(key=lambda row: str(row.get("date", row.get("created_at", ""))), reverse=True)
    students = []
    if collection in ("assignments", "attendance", "results"):
        source_students = _staff_students() if is_staff else _docs("students")
        if is_staff and active_class_id:
            source_students = [
                doc for doc in source_students
                if (doc.to_dict() or {}).get("class_id") == active_class_id
            ]
        for doc in source_students:
            student = doc.to_dict() or {}
            students.append({"id": doc.id, "name": student.get("student_name", student.get("name", "Student")), "class_name": student.get("class_name", "")})

    return render_template(
        "lms_manage.html",
        module=module,
        collection=collection,
        records=records,
        students=students,
        classes=classes,
        error=error,
        is_admin=role == "admin",
        active_class_id=session.get("active_class_id", "") if is_staff else "",
        active_subject=session.get("active_subject", "") if is_staff else "",
    )


# ----------------------------------------------------------
# Admin-controlled individual accounts and performance review
# ----------------------------------------------------------
@lms_bp.route("/lms/accounts", methods=["GET", "POST"])
def lms_accounts():
    if session.get("admin_logged_in") is not True:
        return redirect(url_for("admin_login"))

    db = get_firestore_db()
    error = None
    created_credentials = None
    if request.method == "POST":
        action = request.form.get("action", "create")

        if action == "delete_account":
            account_id = request.form.get("account_id", "").strip()
            if account_id:
                ref = db.collection("users").document(account_id)
                doc = ref.get()
                row = (doc.to_dict() or {}) if doc.exists else {}
                if doc.exists and _in_portfolio(row) and row.get("role") in {"staff", "student"}:
                    ref.delete()
            return redirect(url_for("lms.lms_accounts"))

        if action == "delete_all_accounts":
            current_username = str(session.get("username", "")).strip().lower()
            for doc in _docs("users"):
                row = doc.to_dict() or {}
                if (
                    row.get("role") in {"staff", "student"}
                    and str(row.get("username", "")).strip().lower() != current_username
                ):
                    doc.reference.delete()
            return redirect(url_for("lms.lms_accounts"))

        if action == "reset_password":
            account_id = request.form.get("account_id", "").strip()
            account_ref = db.collection("users").document(account_id)
            account_doc = account_ref.get() if account_id else None
            account_data = (account_doc.to_dict() or {}) if account_doc and account_doc.exists else {}
            if not account_doc or not account_doc.exists or not _in_portfolio(account_data) or account_data.get("role") not in {"staff", "student"}:
                error = "Account not found or not eligible for password reset."
            else:
                new_password = generate_iesc_password()
                account_ref.update({
                    "password": generate_password_hash(new_password),
                    "password_updated_at": date.today().isoformat(),
                })
                created_credentials = {
                    "username": account_data.get("username", ""),
                    "password": new_password,
                    "role": account_data.get("role", ""),
                }

            users = []
            for doc in _docs("users"):
                row = doc.to_dict() or {}
                row["id"] = doc.id
                users.append(row)
            users.sort(key=lambda row: (str(row.get("role") or ""), str(row.get("name") or row.get("username") or "").lower()))
            classes = []
            for doc in _docs("classes"):
                row = doc.to_dict() or {}
                row["id"] = doc.id
                classes.append(row)
            classes.sort(key=lambda row: str(row.get("class_name", "")).lower())
            response = make_response(render_template(
                "lms_accounts.html",
                users=users,
                classes=classes,
                error=error,
                created=False,
                created_credentials=created_credentials,
            ))
            response.headers["Cache-Control"] = "no-store, private"
            return response

        role = request.form.get("role", "").strip().lower()
        name = request.form.get("full_name", "").strip()
        class_name = request.form.get("class_name", "").strip()
        class_id = request.form.get("class_id", "").strip()
        if role not in ("staff", "student"):
            error = "Choose a valid account type."
        elif not name:
            error = "Full name is required."
        else:
            selected_class = None
            if role == "student" and class_id:
                class_doc = db.collection("classes").document(class_id).get()
                if not class_doc.exists or not _in_portfolio(class_doc.to_dict() or {}):
                    error = "Select a valid class."
                else:
                    selected_class = class_doc.to_dict() or {}

            if not error:
                credentials = generate_iesc_credentials(db)
                batch = db.batch()
                account = {
                    "username": credentials["username"],
                    "password": credentials["password_hash"],
                    "role": role,
                    "name": name,
                    "email": credentials["username"],
                    "portfolio_id": _portfolio_id(),
                    "school_name": session.get("school_name", "Irshad Educational Academy"),
                    "is_active": True,
                    "created_by": session.get("username", "admin"),
                    "created_at": date.today().isoformat(),
                }
                if role == "student":
                    existing_student_docs = _docs("students")
                    serials = []
                    for existing_student_doc in existing_student_docs:
                        raw_serial = (existing_student_doc.to_dict() or {}).get("serial_id")
                        try:
                            if raw_serial not in (None, ""):
                                serials.append(int(raw_serial))
                        except (TypeError, ValueError, OverflowError):
                            continue
                    next_serial = max(max(serials, default=0), len(existing_student_docs)) + 1
                    student_ref = db.collection("students").document()
                    batch.set(student_ref, {
                        "student_name": name,
                        "name": name,
                        "email": credentials["username"],
                        "roll_no": "",
                        "monthly_fee": 0.0,
                        "serial_id": next_serial,
                        "class_name": (selected_class or {}).get("class_name", class_name),
                        "class_code": (selected_class or {}).get("class_code", ""),
                        "class_id": class_id,
                        "portfolio_id": _portfolio_id(),
                        "created_at": date.today().isoformat(),
                    })
                    account["student_id"] = student_ref.id
                    account["class_name"] = (selected_class or {}).get("class_name", class_name)
                else:
                    teacher_ref = db.collection("teachers").document()
                    batch.set(teacher_ref, {
                        "teacher_name": name,
                        "name": name,
                        "email": credentials["username"],
                        "portfolio_id": _portfolio_id(),
                        "created_at": date.today().isoformat(),
                    })
                    account["teacher_id"] = teacher_ref.id

                user_ref = db.collection("users").document()
                batch.set(user_ref, account)
                batch.commit()
                created_credentials = {
                    "username": credentials["username"],
                    "password": credentials["password"],
                    "role": role,
                }

    users = []
    for doc in _docs("users"):
        u = doc.to_dict() or {}
        u["id"] = doc.id
        users.append(u)
    users.sort(key=lambda u: (str(u.get("role") or ""), str(u.get("name") or u.get("username") or "").lower()))

    classes = []
    for doc in _docs("classes"):
        row = doc.to_dict() or {}
        row["id"] = doc.id
        classes.append(row)
    classes.sort(key=lambda row: str(row.get("class_name", "")).lower())

    response = make_response(render_template(
        "lms_accounts.html",
        users=users,
        classes=classes,
        error=error,
        created=request.args.get("created") == "1",
        created_credentials=created_credentials
    ))
    if created_credentials:
        response.headers["Cache-Control"] = "no-store, private"
    return response



# ----------------------------------------------------------
# Class and teacher allocation (admin controlled)
# ----------------------------------------------------------
@lms_bp.route("/lms/classes", methods=["GET", "POST"])
def lms_classes():
    if session.get("admin_logged_in") is not True:
        return redirect(url_for("admin_login"))

    db = get_firestore_db()
    error = None
    if request.method == "POST":
        action = request.form.get("action", "create_class")
        if action == "create_class":
            class_name = request.form.get("class_name", "").strip()
            class_code = request.form.get("class_code", "").strip().upper()
            if not class_name or not class_code:
                error = "Enter both a class name and a unique class code."
            else:
                existing = [d.to_dict() or {} for d in _docs("classes")]
                if any(str(c.get("class_code", "")).upper() == class_code for c in existing):
                    error = "That class code is already in use."
                else:
                    db.collection("classes").add({
                        "class_name": class_name,
                        "name": class_name,
                        "class_code": class_code,
                        "teacher_id": "",
                        "teacher_name": "",
                        "portfolio_id": _portfolio_id(),
                        "created_by": session.get("username", "admin"),
                        "created_at": date.today().isoformat(),
                    })
                    return redirect(url_for("lms.lms_classes", saved="class"))

        elif action == "assign_teacher":
            # Backwards-compatible single class-teacher assignment.
            class_id = request.form.get("class_id", "").strip()
            teacher_id = request.form.get("teacher_id", "").strip()
            class_ref = db.collection("classes").document(class_id)
            class_doc = class_ref.get()
            if not class_doc.exists or not _in_portfolio(class_doc.to_dict() or {}):
                error = "Class not found."
            else:
                teacher_name = ""
                if teacher_id:
                    teacher_ref = db.collection("teachers").document(teacher_id)
                    teacher_doc = teacher_ref.get()
                    if not teacher_doc.exists or not _in_portfolio(teacher_doc.to_dict() or {}):
                        error = "Select a valid faculty member."
                    else:
                        teacher_data = teacher_doc.to_dict() or {}
                        teacher_name = teacher_data.get("teacher_name", teacher_data.get("name", "Teacher"))
                if not error:
                    class_ref.update({"teacher_id": teacher_id, "teacher_name": teacher_name})
                    # Keep the legacy class-teacher field synchronized with
                    # exactly one matching allocation, without touching subject
                    # teacher assignments for the same class.
                    class_teacher_allocations = db.collection("class_teachers").where("class_id", "==", class_id).get()
                    for allocation in class_teacher_allocations:
                        allocation_data = allocation.to_dict() or {}
                        if (
                            _in_portfolio(allocation_data)
                            and str(allocation_data.get("subject_name", allocation_data.get("subject", ""))).strip().lower() == "class teacher"
                        ):
                            allocation.reference.delete()
                    if teacher_id:
                        db.collection("class_teachers").add({
                            "class_id": class_id,
                            "teacher_id": teacher_id,
                            "teacher_name": teacher_name,
                            "subject_name": "Class Teacher",
                            "portfolio_id": _portfolio_id(),
                            "created_at": date.today().isoformat(),
                        })
                    return redirect(url_for("lms.lms_classes", saved="teacher"))

        elif action == "assign_subject_teacher":
            class_id = request.form.get("class_id", "").strip()
            teacher_id = request.form.get("teacher_id", "").strip()
            subject_name = request.form.get("subject_name", "").strip()
            class_ref = db.collection("classes").document(class_id)
            teacher_ref = db.collection("teachers").document(teacher_id)

            class_doc = class_ref.get()
            teacher_doc = teacher_ref.get()
            if not class_doc.exists or not _in_portfolio(class_doc.to_dict() or {}):
                error = "Select a valid class."
            elif not teacher_doc.exists or not _in_portfolio(teacher_doc.to_dict() or {}):
                error = "Select a valid faculty member."
            elif not subject_name:
                error = "Enter or select a subject."
            else:
                existing = [
                    d.to_dict() or {} for d in _docs("class_teachers")
                    if (d.to_dict() or {}).get("teacher_id") == teacher_id
                ]
                subject_allocations = [
                    row for row in existing
                    if str(row.get("subject_name", row.get("subject", ""))).strip().lower() != "class teacher"
                ]
                duplicate = any(
                    row.get("class_id") == class_id
                    and str(row.get("subject_name", row.get("subject", ""))).strip().lower() == subject_name.lower()
                    for row in subject_allocations
                )
                if duplicate:
                    error = "This teacher is already assigned to this class for that subject."
                elif len(subject_allocations) >= 10:
                    error = "A teacher can have a maximum of 10 class/subject assignments."
                else:
                    teacher_data = teacher_doc.to_dict() or {}
                    db.collection("class_teachers").add({
                        "class_id": class_id,
                        "teacher_id": teacher_id,
                        "teacher_name": teacher_data.get("teacher_name", teacher_data.get("name", "Teacher")),
                        "subject_name": subject_name,
                        "portfolio_id": _portfolio_id(),
                        "created_at": date.today().isoformat(),
                    })
                    return redirect(url_for("lms.lms_classes", saved="allocation"))

        elif action == "delete_class":
            class_id = request.form.get("class_id", "").strip()
            class_ref = db.collection("classes").document(class_id)
            class_doc = class_ref.get()
            if not class_doc.exists or not _in_portfolio(class_doc.to_dict() or {}):
                error = "Class not found."
            else:
                for allocation in db.collection("class_teachers").where("class_id", "==", class_id).get():
                    if _in_portfolio(allocation.to_dict() or {}):
                        allocation.reference.delete()
                for student in db.collection("students").where("class_id", "==", class_id).get():
                    if _in_portfolio(student.to_dict() or {}):
                        student.reference.update({"class_id": "", "class_name": "", "class_code": ""})
                class_ref.delete()
                return redirect(url_for("lms.lms_classes", saved="deleted"))

        elif action == "delete_all_classes":
            for class_doc in _docs("classes"):
                class_id = class_doc.id
                for allocation in db.collection("class_teachers").where("class_id", "==", class_id).get():
                    if _in_portfolio(allocation.to_dict() or {}):
                        allocation.reference.delete()
                for student in db.collection("students").where("class_id", "==", class_id).get():
                    if _in_portfolio(student.to_dict() or {}):
                        student.reference.update({"class_id": "", "class_name": "", "class_code": ""})
                class_doc.reference.delete()
            return redirect(url_for("lms.lms_classes", saved="deleted_all"))

        elif action == "delete_all_allocations":
            for allocation in _docs("class_teachers"):
                allocation.reference.delete()
            for class_doc in _docs("classes"):
                class_doc.reference.update({"teacher_id": "", "teacher_name": ""})
            return redirect(url_for("lms.lms_classes", saved="deleted_all_allocations"))

        elif action == "unassign_student":
            student_id = request.form.get("student_id", "").strip()
            student_ref = db.collection("students").document(student_id)
            student_doc = student_ref.get()
            if student_doc.exists and _in_portfolio(student_doc.to_dict() or {}):
                student_ref.update({"class_id": "", "class_name": "", "class_code": ""})
                return redirect(url_for("lms.lms_classes", saved="unassigned"))

        elif action == "unassign_all_students":
            for student_doc in _docs("students"):
                student_doc.reference.update({"class_id": "", "class_name": "", "class_code": ""})
            return redirect(url_for("lms.lms_classes", saved="unassigned_all"))

        elif action == "remove_subject_teacher":
            allocation_id = request.form.get("allocation_id", "").strip()
            ref = db.collection("class_teachers").document(allocation_id)
            doc = ref.get()
            if doc.exists and _in_portfolio(doc.to_dict() or {}):
                allocation_data = doc.to_dict() or {}
                if str(allocation_data.get("subject_name", allocation_data.get("subject", ""))).strip().lower() == "class teacher":
                    class_ref = db.collection("classes").document(allocation_data.get("class_id", ""))
                    class_doc = class_ref.get()
                    if class_doc.exists and _in_portfolio(class_doc.to_dict() or {}):
                        class_data = class_doc.to_dict() or {}
                        if class_data.get("teacher_id") == allocation_data.get("teacher_id"):
                            class_ref.update({"teacher_id": "", "teacher_name": ""})
                ref.delete()
                return redirect(url_for("lms.lms_classes", saved="removed"))

        elif action == "assign_student":
            student_id = request.form.get("student_id", "").strip()
            class_id = request.form.get("class_id", "").strip()
            student_ref = db.collection("students").document(student_id)
            student_doc = student_ref.get()
            class_ref = db.collection("classes").document(class_id)
            class_doc = class_ref.get()
            if not student_doc.exists or not _in_portfolio(student_doc.to_dict() or {}):
                error = "Student not found."
            elif not class_doc.exists or not _in_portfolio(class_doc.to_dict() or {}):
                error = "Select a valid class."
            else:
                class_data = class_doc.to_dict() or {}
                student_ref.update({
                    "class_name": class_data.get("class_name", class_data.get("name", "")),
                    "class_code": class_data.get("class_code", ""),
                    "class_id": class_id,
                })
                return redirect(url_for("lms.lms_classes", saved="student"))

    classes = []
    all_students = _docs("students")
    student_counts = {}
    for student_doc in all_students:
        student = student_doc.to_dict() or {}
        class_id = student.get("class_id")
        if class_id:
            student_counts[class_id] = student_counts.get(class_id, 0) + 1
    class_codes = {}
    for student_doc in all_students:
        student = student_doc.to_dict() or {}
        class_code = student.get("class_code")
        if class_code:
            class_codes[class_code] = class_codes.get(class_code, 0) + 1
    for doc in _docs("classes"):
        row = doc.to_dict() or {}
        row["id"] = doc.id
        row["student_count"] = student_counts.get(doc.id, 0)
        if not row["student_count"] and row.get("class_code"):
            row["student_count"] = class_codes.get(row["class_code"], 0)
        classes.append(row)

    teachers = []
    for doc in _docs("teachers"):
        row = doc.to_dict() or {}
        row["id"] = doc.id
        teachers.append(row)

    subjects = []
    for doc in _docs("subjects"):
        row = doc.to_dict() or {}
        row["id"] = doc.id
        row["label"] = row.get("name", row.get("subject", row.get("title", "")))
        if row["label"]:
            subjects.append(row)

    allocations = []
    for doc in _docs("class_teachers"):
        row = doc.to_dict() or {}
        row["id"] = doc.id
        allocations.append(row)

    teacher_load = {}
    for row in allocations:
        subject = str(row.get("subject_name", row.get("subject", ""))).strip().lower()
        if subject == "class teacher":
            continue
        teacher_id = row.get("teacher_id")
        if teacher_id:
            teacher_load[teacher_id] = teacher_load.get(teacher_id, 0) + 1

    students = []
    for doc in _docs("students"):
        row = doc.to_dict() or {}
        row["id"] = doc.id
        row["student_name"] = row.get("student_name", row.get("name", "Student"))
        students.append(row)

    for row in allocations:
        row["teacher_load"] = teacher_load.get(row.get("teacher_id"), 0)

    return render_template(
        "lms_classes.html",
        classes=classes,
        teachers=teachers,
        students=students,
        subjects=subjects,
        allocations=allocations,
        teacher_load=teacher_load,
        error=error,
        saved=request.args.get("saved", "")
    )


@lms_bp.route("/lms/performance")
def lms_performance():
    if session.get("admin_logged_in") is not True:
        return redirect(url_for("admin_login"))

    # Build per-student and per-teacher aggregates in one pass through each
    # collection instead of rescanning every record for every person.
    attendance_by_student = {}
    for record in _docs("attendance"):
        sid = record.get("student_id")
        if sid:
            item = attendance_by_student.setdefault(sid, {"total": 0, "present": 0})
            item["total"] += 1
            if str(record.get("status", "")).upper() in ("PRESENT", "P", "1", "TRUE", "LATE"):
                item["present"] += 1

    results_by_student = {}
    for record in _docs("results"):
        sid = record.get("student_id")
        if not sid:
            continue
        item = results_by_student.setdefault(sid, {"count": 0, "percentages": []})
        item["count"] += 1
        try:
            marks = float(record.get("marks", record.get("score", 0)) or 0)
            maximum = float(record.get("max_marks", 100) or 100)
            if math.isfinite(marks) and math.isfinite(maximum) and maximum > 0 and 0 <= marks <= maximum:
                item["percentages"].append((marks / maximum) * 100)
        except (TypeError, ValueError, OverflowError):
            pass

    assignments_by_student = {}
    for record in _docs("assignments"):
        sid = record.get("student_id")
        if sid:
            assignments_by_student[sid] = assignments_by_student.get(sid, 0) + 1

    students = []
    for doc in _docs("students"):
        s = doc.to_dict() or {}
        sid = doc.id
        a = attendance_by_student.get(sid, {"total": 0, "present": 0})
        result = results_by_student.get(sid, {"count": 0, "percentages": []})
        percentages = result["percentages"]
        students.append({
            "name": s.get("student_name", s.get("name", "Student")),
            "class_name": s.get("class_name", "—"),
            "attendance": round((a["present"] / a["total"]) * 100) if a["total"] else None,
            "average": round(sum(percentages) / len(percentages), 1) if percentages else None,
            "results_count": result["count"],
            "assignments_count": assignments_by_student.get(sid, 0),
        })

    users_by_teacher = {}
    for user_doc in _docs("users"):
        user = user_doc.to_dict() or {}
        teacher_id = user.get("teacher_id")
        if teacher_id and user.get("role") in ("staff", "teacher"):
            users_by_teacher[teacher_id] = user

    created_counts = {}
    for collection in ("subjects", "assignments", "attendance", "results"):
        counts = {}
        for record in _docs(collection):
            creator = record.get("created_by")
            if creator:
                counts[creator] = counts.get(creator, 0) + 1
        created_counts[collection] = counts

    teachers = []
    for doc in _docs("teachers"):
        t = doc.to_dict() or {}
        linked = users_by_teacher.get(doc.id, {})
        username = linked.get("username", "")
        teachers.append({
            "name": t.get("teacher_name", t.get("name", "Teacher")),
            "username": username or "Account not linked",
            "subjects": created_counts["subjects"].get(username, 0),
            "assignments": created_counts["assignments"].get(username, 0),
            "attendance": created_counts["attendance"].get(username, 0),
            "results": created_counts["results"].get(username, 0),
        })

    return render_template("lms_performance.html", students=students, teachers=teachers)
