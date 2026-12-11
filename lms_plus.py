from flask import Blueprint, render_template, request, redirect, url_for, session, g
from datetime import date, datetime
from firebase_config import get_firestore_db
from werkzeug.security import check_password_hash, generate_password_hash

plus_bp = Blueprint("lms_plus", __name__)

FEATURES = [
    ("Academic Year & Terms", "academic", "Manage sessions, terms and active academic period."),
    ("Subjects", "subjects", "Central subject catalogue with class mapping."),
    ("Timetable", "timetable", "Build class schedules by day, period, room and teacher."),
    ("Assignment Submissions", "submissions", "Students submit work; teachers grade and return it."),
    ("Performance Analytics", "analytics", "Attendance, grades, completion and risk indicators."),
    ("Notifications", "notifications", "School-wide, class and student notifications."),
    ("Messaging", "messages", "Simple role-based internal communication."),
    ("Digital Library", "library", "Notes, links, documents and learning resources."),
    ("Online Quizzes", "quizzes", "Create quizzes and record student attempts."),
    ("Achievements", "achievements", "Badges and academic/co-curricular recognition."),
    ("Parent Portal", "parents", "Parent accounts and linked student progress."),
    ("Fee Integration", "fees", "LMS view of the existing fee/payment records."),
    ("Digital Student ID", "student-id", "Printable student identity card view."),
    ("Command Centre", "command", "School-wide operational overview."),
    ("Early Warning", "early-warning", "Identify attendance, grade and submission risks."),
    ("Permissions", "permissions", "Per-account feature permissions."),
    ("Audit Log", "audit", "Track important LMS administration actions."),
    ("Portfolios / Campuses", "portfolios", "Multi-campus/portfolio structure using existing portfolio_id.")
]

def _pid():
    return session.get("portfolio_id", "default_portfolio")

def _in_portfolio(row):
    """Return True when a Firestore row belongs to the active portfolio."""
    row = row or {}
    pid = _pid()
    if pid == "default_portfolio":
        return row.get("portfolio_id") in (None, "", "default_portfolio")
    return row.get("portfolio_id") == pid

def _admin():
    return session.get("admin_logged_in") is True

def _staff():
    return session.get("staff_logged_in") is True

def _student():
    return session.get("student_logged_in") is True

def _staff_class_ids():
    if not _staff():
        return set()
    teacher_id = session.get("teacher_id", "")
    ids = {
        row.get("class_id") for row in _docs("class_teachers")
        if row.get("teacher_id") == teacher_id and row.get("class_id")
    }
    ids.update(
        row.get("id") for row in _docs("classes")
        if row.get("teacher_id") == teacher_id and row.get("id")
    )
    return ids

def _staff_student_ids():
    class_ids = _staff_class_ids()
    return {
        row.get("id") for row in _docs("students")
        if row.get("id") and row.get("class_id") in class_ids
    }

def _staff_can_manage(row):
    row = row or {}
    if not _staff():
        return False
    # Explicit class/student ownership takes precedence over who created the
    # record. A former teacher must not retain access after reassignment.
    if row.get("class_id"):
        return row.get("class_id") in _staff_class_ids()
    if row.get("student_id"):
        return row.get("student_id") in _staff_student_ids()
    return row.get("created_by") == session.get("username")

def _allowed():
    return _admin() or _staff() or _student()

def _docs(name):
    """Read each LMS+ collection once per request and reuse the result."""
    cache = getattr(g, "_lms_plus_docs_cache", None)
    if cache is None:
        cache = {}
        g._lms_plus_docs_cache = cache
    key = (name, _pid())
    if key in cache:
        return cache[key]

    db = get_firestore_db()
    pid = _pid()
    out = []
    for d in db.collection(name).get():
        row = d.to_dict() or {}
        if pid == "default_portfolio":
            ok = row.get("portfolio_id") in (None, "", "default_portfolio")
        else:
            ok = row.get("portfolio_id") == pid
        if ok:
            row["id"] = d.id
            out.append(row)
    cache[key] = out
    return out

def _add(name, data):
    data = dict(data)
    data.setdefault("portfolio_id", _pid())
    data.setdefault("created_by", session.get("username", session.get("student_user", {}).get("username", "user")))
    data.setdefault("created_at", datetime.utcnow().isoformat())
    return get_firestore_db().collection(name).add(data)

def _audit(action, target="", detail=""):
    if not _allowed():
        return
    try:
        _add("lms_audit_logs", {
            "actor": session.get("username", session.get("student_user", {}).get("username", "user")),
            "role": "admin" if _admin() else ("staff" if _staff() else "student"),
            "action": action, "target": target, "detail": detail,
        })
    except Exception:
        pass

def _role_required():
    if not _allowed():
        return redirect(url_for("home"))
    return None

def _student_allowed_features():
    return {"submissions", "analytics", "notifications", "messages", "library",
            "quizzes", "achievements", "fees", "student-id"}

def _feature_allowed_for_current_user(feature):
    if _admin():
        return True
    if _staff():
        return feature not in {"parents", "permissions", "audit", "portfolios", "fees", "command", "student-id"}
    if _student():
        return feature in _student_allowed_features()
    return False

@plus_bp.route("/lms-plus")
def dashboard():
    guard = _role_required()
    if guard: return guard
    if _student():
        return redirect(url_for("lms.student_dashboard"))
    counts = {
        "students": len(_docs("students")), "teachers": len(_docs("teachers")),
        "classes": len(_docs("classes")), "subjects": len(_docs("subjects")),
        "assignments": len(_docs("assignments")), "submissions": len(_docs("assignment_submissions")),
        "notifications": len(_docs("lms_notifications")), "quizzes": len(_docs("lms_quizzes")),
        "materials": len(_docs("lms_library")), "messages": len(_docs("lms_messages")),
    }
    return render_template("lms_plus.html", mode="dashboard", features=FEATURES, counts=counts, rows=[])

@plus_bp.route("/lms-plus/<feature>")
def feature(feature):
    guard = _role_required()
    if guard: return guard
    allowed = {f[1]: f[0] for f in FEATURES}
    if feature not in allowed: return "Feature not found", 404
    if not _feature_allowed_for_current_user(feature):
        return "Permission denied", 403
    rows = []
    if feature == "academic": rows = _docs("academic_terms")
    elif feature == "subjects": rows = _docs("subjects")
    elif feature == "timetable": rows = _docs("lms_timetable")
    elif feature == "submissions": rows = _docs("assignment_submissions")
    elif feature == "notifications": rows = _docs("lms_notifications")
    elif feature == "messages": rows = _docs("lms_messages")
    elif feature == "library": rows = _docs("lms_library")
    elif feature == "quizzes": rows = _docs("lms_quizzes")
    elif feature == "achievements": rows = _docs("lms_achievements")
    elif feature == "parents":
        # Never pass stored password hashes into a template or browser response.
        rows = [
            {key: value for key, value in row.items() if key != "password"}
            for row in _docs("parent_accounts")
        ]
    elif feature == "permissions": rows = _docs("lms_permissions")
    elif feature == "audit":
        rows = []
        for row in _docs("lms_audit_logs"):
            safe_row = dict(row)
            for detail_key in ("detail", "details"):
                detail_value = str(safe_row.get(detail_key, ""))
                if "password" in detail_value.lower():
                    safe_row[detail_key] = "[sensitive details redacted]"
            rows.append(safe_row)
    elif feature == "portfolios": rows = _docs("lms_portfolios")
    elif feature == "analytics": rows = _analytics()
    elif feature == "fees": rows = _fee_rows()
    elif feature == "early-warning": rows = _risk_rows()
    elif feature == "command": rows = _command_rows()
    elif feature == "student-id": rows = [_student_card()] if _student() else _docs("students")

    if _staff():
        assigned_ids = _staff_student_ids()
        assigned_classes = _staff_class_ids()
        if feature == "submissions":
            rows = [
                r for r in rows
                if r.get("student_id") in assigned_ids
                or r.get("class_id") in assigned_classes
                or r.get("created_by") == session.get("username")
            ]
        elif feature == "timetable":
            rows = [
                r for r in rows
                if r.get("class_id") in assigned_classes
                or str(r.get("teacher", "")).strip().lower() in {
                    str(session.get("display_name", "")).strip().lower(),
                    str(session.get("username", "")).strip().lower()
                }
            ]
        elif feature == "messages":
            rows = [
                r for r in rows
                if r.get("created_by") == session.get("username")
                or str(r.get("recipient", "")).strip().lower() == str(session.get("username", "")).lower()
            ]
        elif feature == "achievements":
            rows = [
                r for r in rows
                if r.get("student_id") in assigned_ids
                or r.get("created_by") == session.get("username")
            ]

    if _student():
        sid = session.get("student_user", {}).get("student_id", "")
        username = session.get("student_user", {}).get("username", "")
        student = next((s for s in _docs("students") if s.get("id") == sid), {})
        class_id = student.get("class_id", "")
        if feature == "submissions":
            rows = [r for r in rows if r.get("student_id") == sid]
        elif feature == "analytics":
            rows = [r for r in rows if r.get("student_id") == sid]
        elif feature == "notifications":
            allowed_audiences = {"all", "all students", str(sid).lower(), str(username).lower(),
                                 str(student.get("class_name", "")).strip().lower(), str(class_id).lower()}
            rows = [r for r in rows if str(r.get("audience", "")).strip().lower() in allowed_audiences]
        elif feature == "messages":
            allowed_recipients = {str(username).lower(), str(sid).lower(), "all", "all students"}
            rows = [r for r in rows if str(r.get("recipient", "")).strip().lower() in allowed_recipients]
        elif feature == "achievements":
            rows = [r for r in rows if r.get("student_id") == sid]
        elif feature == "quizzes":
            rows = [
                r for r in rows
                if (r.get("student_id") == sid)
                or (r.get("class_id") and r.get("class_id") == class_id)
                or (not r.get("student_id") and not r.get("class_id"))
            ]
        elif feature == "library":
            rows = [
                r for r in rows
                if (r.get("student_id") == sid)
                or (r.get("class_id") and r.get("class_id") == class_id)
                or (not r.get("student_id") and not r.get("class_id"))
            ]

    return render_template("lms_plus.html", mode="feature", feature=feature,
                           feature_title=allowed[feature], features=FEATURES,
                           rows=rows, counts={}, student=session.get("student_user", {}))

def _analytics():
    """Build analytics with indexed record maps instead of scanning every row for every student."""
    students = _docs("students")
    if _staff():
        assigned = _staff_student_ids()
        students = [s for s in students if s.get("id") in assigned]
    results_by_student = {}
    for r in _docs("results"):
        results_by_student.setdefault(r.get("student_id"), []).append(r)

    attendance_by_student = {}
    for a in _docs("attendance"):
        attendance_by_student.setdefault(a.get("student_id"), []).append(a)

    out = []
    for s in students:
        sid = s.get("id")
        rr = results_by_student.get(sid, [])
        aa = attendance_by_student.get(sid, [])
        marks = []
        for r in rr:
            try:
                mark = float(r.get("marks", r.get("score", 0)) or 0)
                maximum = float(r.get("max_marks", 100) or 100)
                if math.isfinite(mark) and math.isfinite(maximum) and maximum > 0 and 0 <= mark <= maximum:
                    marks.append((mark / maximum) * 100)
            except (TypeError, ValueError, OverflowError):
                continue
        present = sum(1 for a in aa if str(a.get("status","")).upper() in ("PRESENT","P","1","TRUE","LATE"))
        ar = round(present / len(aa) * 100) if aa else 0
        avg = round(sum(marks) / len(marks), 1) if marks else 0
        out.append({
            "student_id": sid,
            "student": s.get("student_name", s.get("name","Student")),
            "class": s.get("class_name","—"),
            "attendance": ar,
            "average": avg,
            "results": len(rr)
        })
    return sorted(out, key=lambda x: (x["attendance"], x["average"]))

def _risk_rows():
    rows = _analytics()
    for r in rows:
        r["risk"] = "High" if r["attendance"] < 60 or (r["results"] and r["average"] < 40) else ("Watch" if r["attendance"] < 75 or (r["results"] and r["average"] < 55) else "Healthy")
    return [r for r in rows if r["risk"] != "Healthy"]

def _fee_rows():
    if not _student(): return _docs("fee_payments")
    sid = session.get("student_user", {}).get("student_id")
    return [r for r in _docs("fee_payments") if r.get("student_id") == sid]

def _student_card():
    u = session.get("student_user", {})
    sid = u.get("student_id")
    for s in _docs("students"):
        if s.get("id") == sid:
            return {"id": sid, "student_name": s.get("student_name", s.get("name","Student")),
                    "student_id": s.get("serial_id", sid[:8]), "class_name": s.get("class_name","—"),
                    "class_code": s.get("class_code","—"), "school": session.get("school_name","Irshad Educational Academy")}
    return u

def _command_rows():
    return [{"metric":"Students","value":len(_docs("students"))},{"metric":"Teachers","value":len(_docs("teachers"))},
            {"metric":"Classes","value":len(_docs("classes"))},{"metric":"Subjects","value":len(_docs("subjects"))},
            {"metric":"Assignments","value":len(_docs("assignments"))},{"metric":"Submissions","value":len(_docs("assignment_submissions"))},
            {"metric":"Quiz Bank","value":len(_docs("lms_quizzes"))},{"metric":"Notifications","value":len(_docs("lms_notifications"))}]

@plus_bp.route("/lms-plus/<feature>/save", methods=["POST"])
def save(feature):
    guard = _role_required()
    if guard: return guard
    if not (_admin() or _staff()): return "Permission denied", 403
    if not _feature_allowed_for_current_user(feature):
        return "Permission denied", 403
    maps = {
      "academic": ("academic_terms", ["name","start_date","end_date","status"]),
      "subjects": ("subjects", ["name","code","description"]),
      "timetable": ("lms_timetable", ["class_id","subject","teacher","day","period","room"]),
      "notifications": ("lms_notifications", ["title","message","audience"]),
      "messages": ("lms_messages", ["recipient","subject","message"]),
      "library": ("lms_library", ["title","subject","description","resource_url"]),
      "quizzes": ("lms_quizzes", ["title","subject","class_id","total_marks","duration_minutes"]),
      "achievements": ("lms_achievements", ["student_id","title","description","date"]),
      "parents": ("parent_accounts", ["parent_name","username","student_id"]),
      "permissions": ("lms_permissions", ["username","role","permissions"]),
      "portfolios": ("lms_portfolios", ["name","code","status"]),
    }
    if feature not in maps: return redirect(url_for("lms_plus.feature", feature=feature))
    collection, fields = maps[feature]
    data = {k: request.form.get(k,"").strip() for k in fields}
    if not data.get(fields[0]): return redirect(url_for("lms_plus.feature", feature=feature))
    if feature == "permissions": data["permissions"] = [x.strip() for x in data["permissions"].split(",") if x.strip()]
    if feature == "parents":
        parent_password = request.form.get("password", "").strip()
        if not parent_password or not data.get("username"):
            return redirect(url_for("lms_plus.feature", feature=feature))
        if len(data["username"]) > 150 or len(parent_password) < 8 or len(parent_password) > 128:
            return "Use a parent username up to 150 characters and a password between 8 and 128 characters.", 400
        if not any(student.get("id") == data.get("student_id") for student in _docs("students")):
            return "Select a valid student from this portfolio.", 400
        existing_parents = get_firestore_db().collection("parent_accounts").get()
        if any(
            str((doc.to_dict() or {}).get("username", "")).strip().lower() == data["username"].lower()
            for doc in existing_parents
        ):
            return "That parent username is already in use.", 409
        data["username"] = data["username"].lower()
        data["password"] = generate_password_hash(parent_password)
        data["is_active"] = True
    if _staff():
        assigned_classes = _staff_class_ids()
        assigned_students = _staff_student_ids()
        if feature in {"quizzes", "timetable"} and not data.get("class_id"):
            return "Choose one of your assigned classes.", 400
        if feature == "achievements" and not data.get("student_id"):
            return "Select a student from your assigned classes.", 400
        if data.get("class_id") and data["class_id"] not in assigned_classes:
            return "You can only manage your assigned classes.", 403
        if data.get("student_id") and data["student_id"] not in assigned_students:
            return "You can only manage students in your assigned classes.", 403
        if data.get("student_id") and data.get("class_id"):
            student_row = next((row for row in _docs("students") if row.get("id") == data["student_id"]), {})
            if student_row.get("class_id") != data["class_id"]:
                return "The selected student does not belong to that class.", 403
        if feature == "messages":
            allowed_recipients = {str(x).lower() for x in assigned_students}
            allowed_recipients.add(str(session.get("username", "")).lower())
            for user in _docs("users"):
                if user.get("student_id") in assigned_students and user.get("username"):
                    allowed_recipients.add(str(user["username"]).lower())
            if data.get("recipient", "").lower() not in allowed_recipients:
                return "You can only message your assigned students or your own account.", 403
        if feature == "notifications":
            allowed_audiences = {str(x).lower() for x in assigned_students}
            allowed_audiences.update(str(x).lower() for x in assigned_classes)
            for student in _docs("students"):
                if student.get("id") in assigned_students:
                    allowed_audiences.add(str(student.get("class_name", "")).lower())
            audience = data.get("audience", "").strip().lower()
            if audience in {"", "all", "all students"} or audience not in allowed_audiences:
                return "Faculty notifications must target an assigned class or student.", 403
    if feature == "quizzes":
        try:
            total_marks = float(data.get("total_marks", "100"))
            duration = int(data.get("duration_minutes", "30"))
            if not math.isfinite(total_marks) or total_marks <= 0 or duration <= 0 or duration > 600:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            return "Quiz marks and duration must be valid positive values.", 400
        data["total_marks"] = total_marks
        data["duration_minutes"] = duration
    _add(collection, data)
    # Audit metadata must never contain credential material or full record data.
    _audit("create", collection, f"Created {feature} record")
    return redirect(url_for("lms_plus.feature", feature=feature))

@plus_bp.route("/lms-plus/<feature>/delete", methods=["POST"])
def delete_feature_record(feature):
    if not session.get("admin_logged_in") and not session.get("staff_logged_in"):
        return redirect(url_for("home"))
    if not _feature_allowed_for_current_user(feature):
        return redirect(url_for("lms_plus.feature", feature=feature))
    maps = {
        "academic": "academic_terms", "subjects": "subjects", "timetable": "lms_timetable",
        "notifications": "lms_notifications", "messages": "lms_messages", "library": "lms_library",
        "quizzes": "lms_quizzes", "achievements": "lms_achievements", "parents": "parent_accounts",
        "permissions": "lms_permissions", "audit": "lms_audit_logs", "portfolios": "lms_portfolios",
        "submissions": "assignment_submissions"
    }
    collection = maps.get(feature)
    if not collection:
        return redirect(url_for("lms_plus.feature", feature=feature))
    doc_id = request.form.get("doc_id", "").strip()
    if doc_id:
        ref = get_firestore_db().collection(collection).document(doc_id)
        doc = ref.get()
        row = doc.to_dict() or {} if doc.exists else {}
        can_delete = doc.exists and _in_portfolio(row) and (
            _admin() or _staff_can_manage(row)
        )
        if can_delete:
            ref.delete()
            _audit("delete", collection, doc_id)
    return redirect(url_for("lms_plus.feature", feature=feature))


@plus_bp.route("/lms-plus/<feature>/delete-all", methods=["POST"])
def delete_all_feature_records(feature):
    if not session.get("admin_logged_in") and not session.get("staff_logged_in"):
        return redirect(url_for("home"))
    if not _feature_allowed_for_current_user(feature):
        return redirect(url_for("lms_plus.feature", feature=feature))
    maps = {
        "academic": "academic_terms", "subjects": "subjects", "timetable": "lms_timetable",
        "notifications": "lms_notifications", "messages": "lms_messages", "library": "lms_library",
        "quizzes": "lms_quizzes", "achievements": "lms_achievements", "parents": "parent_accounts",
        "permissions": "lms_permissions", "audit": "lms_audit_logs", "portfolios": "lms_portfolios",
        "submissions": "assignment_submissions"
    }
    collection = maps.get(feature)
    if not collection:
        return redirect(url_for("lms_plus.feature", feature=feature))
    docs = _docs(collection)
    if _staff():
        docs = [row for row in docs if _staff_can_manage(row)]
    for row in docs:
        get_firestore_db().collection(collection).document(row["id"]).delete()
    _audit("delete_all", collection, str(len(docs)))
    return redirect(url_for("lms_plus.feature", feature=feature))


@plus_bp.route("/lms-plus/submissions/<submission_id>/grade", methods=["POST"])
def grade_submission(submission_id):
    if not (_admin() or _staff()): return "Permission denied", 403
    ref = get_firestore_db().collection("assignment_submissions").document(submission_id)
    doc = ref.get()
    if not doc.exists or not _in_portfolio(doc.to_dict() or {}):
        return "Submission not found", 404
    submission = doc.to_dict() or {}
    if _staff() and submission.get("student_id") not in _staff_student_ids():
        return "You can only grade submissions from your assigned classes.", 403
    try:
        marks = float(request.form.get("marks", "0"))
        if not math.isfinite(marks) or marks < 0:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        return "Enter a valid non-negative mark.", 400
    assignment_id = submission.get("assignment_id", "")
    if assignment_id:
        assignment_doc = get_firestore_db().collection("assignments").document(assignment_id).get()
        if assignment_doc.exists and _in_portfolio(assignment_doc.to_dict() or {}):
            maximum = (assignment_doc.to_dict() or {}).get("max_marks")
            if maximum not in (None, ""):
                try:
                    maximum_value = float(maximum)
                    if not math.isfinite(maximum_value) or maximum_value <= 0:
                        raise ValueError
                    if marks > maximum_value:
                        return "Marks cannot exceed the assignment maximum.", 400
                except (TypeError, ValueError, OverflowError):
                    return "The assignment maximum marks are invalid. Correct the assignment first.", 400
    ref.update({"marks": marks, "feedback": request.form.get("feedback","").strip(), "status":"Graded", "graded_at":datetime.utcnow().isoformat()})
    _audit("grade", submission_id, request.form.get("marks","0"))
    return redirect(url_for("lms_plus.feature", feature="submissions"))

@plus_bp.route("/lms-plus/assignments/<assignment_id>/submit", methods=["POST"])
def submit_assignment(assignment_id):
    if not _student(): return redirect(url_for("lms.student_login"))
    student_id = session.get("student_user", {}).get("student_id")
    student = next((row for row in _docs("students") if row.get("id") == student_id), None)
    assignment_ref = get_firestore_db().collection("assignments").document(assignment_id)
    assignment_doc = assignment_ref.get()
    if not student or not assignment_doc.exists or not _in_portfolio(assignment_doc.to_dict() or {}):
        return "Assignment not found.", 404
    assignment = assignment_doc.to_dict() or {}
    if assignment.get("student_id") and assignment.get("student_id") != student_id:
        return "This assignment is not assigned to your account.", 403
    if assignment.get("class_id") and assignment.get("class_id") != student.get("class_id"):
        return "This assignment is not assigned to your class.", 403
    submission_text = request.form.get("submission_text", "").strip()
    if not submission_text:
        return "Submission cannot be empty.", 400
    _add("assignment_submissions", {"assignment_id":assignment_id,"student_id":student_id,
                                    "class_id":student.get("class_id", ""),
                                    "submission_text":submission_text,
                                    "status":"Submitted","submitted_at":datetime.utcnow().isoformat()})
    _audit("submit", assignment_id, student_id or "")
    return redirect(url_for("lms_plus.feature", feature="submissions"))

@plus_bp.route("/lms-plus/quizzes/<quiz_id>/attempt", methods=["POST"])
def quiz_attempt(quiz_id):
    if not _student(): return redirect(url_for("lms.student_login"))
    student_id = session.get("student_user", {}).get("student_id")
    student = next((row for row in _docs("students") if row.get("id") == student_id), None)
    quiz_ref = get_firestore_db().collection("lms_quizzes").document(quiz_id)
    quiz_doc = quiz_ref.get()
    if not student or not quiz_doc.exists or not _in_portfolio(quiz_doc.to_dict() or {}):
        return "Quiz not found.", 404
    quiz = quiz_doc.to_dict() or {}
    if quiz.get("student_id") and quiz.get("student_id") != student_id:
        return "This quiz is not assigned to your account.", 403
    if quiz.get("class_id") and quiz.get("class_id") != student.get("class_id"):
        return "This quiz is not assigned to your class.", 403
    answers = {k:v for k,v in request.form.items() if k.startswith("q_")}
    if not answers:
        return "Submit at least one answer.", 400
    _add("lms_quiz_attempts", {"quiz_id":quiz_id,"student_id":student_id,
                               "answers":answers,"submitted_at":datetime.utcnow().isoformat()})
    return redirect(url_for("lms_plus.feature", feature="quizzes"))

@plus_bp.route("/parent-login", methods=["GET","POST"])
def parent_login():
    if request.method == "POST":
        uname=request.form.get("username","").strip().lower(); password=request.form.get("password","")
        if not uname or not password or len(uname) > 150 or len(password) > 128:
            return render_template("lms_plus.html", mode="login", error="Invalid parent credentials.", features=FEATURES, rows=[])
        parent_collection = get_firestore_db().collection("parent_accounts")
        parent_docs = parent_collection.where("username", "==", uname).get()
        if not parent_docs:
            # Legacy parent usernames may have been saved with uppercase text.
            parent_docs = parent_collection.get()
        for parent_doc in parent_docs:
            p = parent_doc.to_dict() or {}
            p["id"] = parent_doc.id
            if p.get("is_active") is False or str(p.get("username") or "").strip().lower() != uname:
                continue
            stored_password = p.get("password", "")
            matched = False
            try:
                matched = check_password_hash(stored_password, password)
            except (ValueError, TypeError):
                matched = False
            if not matched and stored_password == password:
                matched = True
                try:
                    get_firestore_db().collection("parent_accounts").document(p["id"]).update({
                        "password": generate_password_hash(password)
                    })
                except Exception:
                    pass
            if matched:
                session.clear()
                session.permanent = True
                session["parent_logged_in"] = True
                session["parent_user"] = {
                    "id": parent_doc.id,
                    "parent_name": p.get("parent_name", p.get("username", uname)),
                    "username": p.get("username", uname),
                    "student_id": p.get("student_id", ""),
                    "portfolio_id": p.get("portfolio_id", _pid()),
                }
                session["display_name"] = p.get("parent_name", p.get("username", uname))
                session["username"] = p.get("username", uname)
                session["portfolio_id"] = p.get("portfolio_id", _pid())
                return redirect(url_for("lms_plus.parent_portal"))
        return render_template("lms_plus.html", mode="login", error="Invalid parent credentials.", features=FEATURES, rows=[])
    return render_template("lms_plus.html", mode="login", features=FEATURES, rows=[])

@plus_bp.route("/parent")
def parent_portal():
    if session.get("parent_logged_in") is not True: return redirect(url_for("lms_plus.parent_login"))
    p=session.get("parent_user",{}); sid=p.get("student_id")
    student=next((s for s in _docs("students") if s.get("id")==sid), {})
    results=[r for r in _docs("results") if r.get("student_id")==sid]
    attendance=[a for a in _docs("attendance") if a.get("student_id")==sid]
    return render_template("lms_plus.html", mode="parent", features=FEATURES, rows=results, student=student, attendance=attendance)

@plus_bp.route("/lms-plus/student-id")
def student_id():
    if not _student(): return redirect(url_for("lms.student_login"))
    return redirect(url_for("lms_plus.feature", feature="student-id"))

@plus_bp.route("/lms-plus/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))
