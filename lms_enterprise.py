from flask import Blueprint, render_template, request, redirect, url_for, session, g
from datetime import datetime
import math
import csv, io
from firebase_config import get_firestore_db

enterprise_bp=Blueprint("lms_enterprise",__name__)

def db(): return get_firestore_db()
def pid(): return session.get("portfolio_id","default_portfolio")
def in_portfolio(row):
    row = row or {}
    active = pid()
    if active == "default_portfolio":
        return row.get("portfolio_id") in (None, "", "default_portfolio")
    return row.get("portfolio_id") == active

def score_percent(row):
    try:
        marks = float(row.get("marks", row.get("score", 0)) or 0)
        maximum = float(row.get("max_marks", 100) or 100)
        if not math.isfinite(marks) or not math.isfinite(maximum) or maximum <= 0 or marks < 0 or marks > maximum:
            return None
        return (marks / maximum) * 100
    except (TypeError, ValueError, OverflowError):
        return None

def admin(): return session.get("admin_logged_in") is True
def staff(): return session.get("staff_logged_in") is True
def allowed(): return admin() or staff()

def safe_float(value, default=0.0):
    try:
        number = float(str(value).strip())
        return number if math.isfinite(number) else default
    except (TypeError, ValueError, OverflowError):
        return default

def docs(col, archived=False):
    """Read each collection once per request and scope it to the active portfolio."""
    cache=getattr(g, "_enterprise_docs_cache", {})
    key=(col, archived, pid())
    if key in cache:
        return cache[key]

    if pid()!="default_portfolio":
        snapshots=db().collection(col).where("portfolio_id","==",pid()).get()
    else:
        snapshots=db().collection(col).get()

    out=[]
    for d in snapshots:
        r=d.to_dict() or {}
        if pid()=="default_portfolio" and r.get("portfolio_id") not in (None,"",pid()):
            continue
        if not archived and r.get("archived") is True:
            continue
        r["id"]=d.id
        out.append(r)

    cache[key]=out
    g._enterprise_docs_cache=cache
    return out
def audit(action,target,target_id="",details=""):
    db().collection("lms_audit_logs").add({"portfolio_id":pid(),"action":action,"target":target,"target_id":target_id,"details":details,"actor":session.get("username",session.get("display_name","system")),"role":"admin" if admin() else "staff","created_at":datetime.utcnow().isoformat(timespec="seconds")+"Z"})
def class_ids():
    cached=getattr(g, "_enterprise_class_ids", None)
    if cached is not None:
        return cached
    tid=session.get("teacher_id","")
    cached={r.get("class_id") for r in docs("class_teachers")
            if r.get("teacher_id")==tid and r.get("class_id")}
    # Retain compatibility with older class.teacher_id assignments.
    cached.update(r.get("id") for r in docs("classes")
                  if r.get("teacher_id")==tid and r.get("id"))
    g._enterprise_class_ids=cached
    return cached
def students():
    cached=getattr(g, "_enterprise_students", None)
    if cached is not None:
        return cached
    rows=docs("students")
    cached=[r for r in rows if r.get("class_id") in class_ids()] if staff() else rows
    g._enterprise_students=cached
    return cached

def records(col):
    cache=getattr(g, "_enterprise_records_cache", {})
    if col in cache:
        return cache[col]
    rows=docs(col)
    if not staff():
        cache[col]=rows
        g._enterprise_records_cache=cache
        return rows
    ids={r["id"] for r in students()}
    cids=class_ids()
    username = session.get("username")
    filtered=[r for r in rows
              if r.get("class_id") in cids
              or r.get("student_id") in ids
              or (
                  r.get("created_by") == username
                  and not r.get("class_id")
                  and not r.get("student_id")
              )]
    cache[col]=filtered
    g._enterprise_records_cache=cache
    return filtered
def save(col,data):
    data=dict(data); data["portfolio_id"]=pid(); data["created_by"]=session.get("username",""); data["created_at"]=datetime.utcnow().isoformat(timespec="seconds")+"Z"; db().collection(col).add(data)

@enterprise_bp.route("/lms-enterprise")
def home():
    if not allowed(): return redirect(url_for("home"))
    s=students(); a=records("attendance"); r=records("results"); ass=records("assignments")
    present=sum(1 for x in a if str(x.get("status","")).upper() in ("PRESENT","P","1","TRUE","LATE"))
    marks=[value for x in r if (value := score_percent(x)) is not None]
    return render_template("lms_enterprise.html",page="home",metrics={"students":len(s),"classes":len(class_ids()) if staff() else len(docs("classes")),"attendance":round(present*100/len(a)) if a else 0,"pending":sum(1 for x in ass if str(x.get("status","")).lower() not in ("submitted","graded","complete")),"average":round(sum(marks)/len(marks),1) if marks else 0},rows=[],analytics=[],timeline=[])

@enterprise_bp.route("/lms-enterprise/analytics")
def analytics():
    if not allowed(): return redirect(url_for("home"))
    s=students(); a=records("attendance"); r=records("results"); ass=records("assignments"); out=[]
    for st in s:
        sid=st.get("id",""); aa=[x for x in a if x.get("student_id")==sid]; rr=[value for x in r if x.get("student_id")==sid and (value := score_percent(x)) is not None]
        ap=sum(1 for x in aa if str(x.get("status","")).upper() in ("PRESENT","P","1","TRUE","LATE")); pct=round(ap*100/len(aa),1) if aa else 0
        avg=round(sum(rr)/len(rr),1) if rr else 0; pending=sum(1 for x in ass if x.get("student_id")==sid and str(x.get("status","")).lower() not in ("submitted","graded","complete"))
        risk="High" if pct<70 or avg<50 else ("Watch" if pct<80 or avg<65 or pending>=3 else "Healthy")
        out.append({"student":st.get("student_name",st.get("name","Student")),"class":st.get("class_name",""),"attendance":pct,"average":avg,"pending":pending,"risk":risk})
    risk_filter=request.args.get("risk","").strip().title()
    if risk_filter in {"High","Watch","Healthy"}:
        out=[x for x in out if x["risk"]==risk_filter]
    return render_template("lms_enterprise.html",page="analytics",metrics={},rows=[],timeline=[],analytics=out)

@enterprise_bp.route("/lms-enterprise/timeline")
def timeline():
    if not allowed(): return redirect(url_for("home"))
    sid=request.args.get("student_id",""); events=[]
    for col,label in [("attendance","Attendance"),("assignments","Assignment"),("results","Result"),("lms_feedback","Feedback"),("lms_achievements","Achievement")]:
        for r in records(col):
            if sid and r.get("student_id")!=sid: continue
            events.append({"type":label,"date":r.get("date",r.get("due_date",r.get("created_at",""))),"title":r.get("title",r.get("subject",label)),"detail":r.get("feedback",r.get("remarks",r.get("status",r.get("marks",""))))})
    events.sort(key=lambda x:str(x["date"]),reverse=True)
    return render_template("lms_enterprise.html",page="timeline",metrics={},rows=[],analytics=[],timeline=events[:150])

@enterprise_bp.route("/lms-enterprise/search")
def search():
    if not allowed(): return redirect(url_for("home"))
    q=request.args.get("q","").lower().strip(); out=[]
    for col,label,fields in [("students","Student",["student_name","name","roll_no","class_name","class_code"]),("teachers","Faculty",["teacher_name","name","email"]),("classes","Class",["class_name","class_code"]),("subjects","Subject",["name","code"])]:
        if staff() and col=="teachers": continue
        source_rows = students() if staff() and col == "students" else docs(col)
        if staff() and col == "classes":
            source_rows = [r for r in source_rows if r.get("id") in class_ids()]
        if staff() and col == "subjects":
            # Subjects are a shared catalogue; only assigned class records are
            # searched in class-specific modules.
            source_rows = source_rows
        for r in source_rows:
            if q and any(q in str(r.get(f,"")).lower() for f in fields):
                out.append({"type":label,"name":r.get(fields[0],r.get("name","")),"detail":r.get("class_name",r.get("email",r.get("code","")))})
    return render_template("lms_enterprise.html",page="search",metrics={},rows=out,analytics=[],timeline=[],query=q)

@enterprise_bp.route("/lms-enterprise/save",methods=["POST"])
def save_feature():
    if not allowed(): return "Permission denied",403
    f=request.form.get("feature",""); maps={"calendar":("lms_calendar",["title","event_date","event_type","description","audience"]),"rooms":("lms_rooms",["name","capacity","type"]),"substitution":("lms_substitutions",["date","class_id","absent_teacher","substitute_teacher","subject","status"]),"feedback":("lms_feedback",["student_id","class_id","subject","feedback","rating"]),"goals":("lms_goals",["student_id","title","target","due_date","status"]),"badges":("lms_achievements",["student_id","title","description","date"])}
    if f not in maps:return redirect(url_for("lms_enterprise.home"))
    col,fields=maps[f]
    data={k:request.form.get(k,"").strip() for k in fields}

    # Validate references for Admin and Faculty alike so records cannot point
    # at missing or cross-portfolio classes/students.
    if data.get("class_id"):
        class_doc = db().collection("classes").document(data["class_id"]).get()
        if not class_doc.exists or not in_portfolio(class_doc.to_dict() or {}):
            return "Select a valid class in this portfolio.", 400
    if data.get("student_id"):
        student_doc = db().collection("students").document(data["student_id"]).get()
        if not student_doc.exists or not in_portfolio(student_doc.to_dict() or {}):
            return "Select a valid student in this portfolio.", 400
        student_row = student_doc.to_dict() or {}
        if data.get("class_id") and student_row.get("class_id") != data["class_id"]:
            return "The selected student does not belong to that class.", 400

    for date_field in ("event_date", "date", "due_date"):
        if data.get(date_field):
            try:
                data[date_field] = datetime.fromisoformat(data[date_field]).date().isoformat()
            except (TypeError, ValueError):
                return "Enter valid dates.", 400

    if f == "rooms":
        try:
            capacity = int(data.get("capacity", ""))
            if capacity <= 0:
                raise ValueError
            data["capacity"] = capacity
        except (TypeError, ValueError, OverflowError):
            return "Room capacity must be a positive whole number.", 400
    if f == "feedback" and data.get("rating"):
        try:
            rating = float(data["rating"])
            if not math.isfinite(rating) or not 1 <= rating <= 5:
                raise ValueError
            data["rating"] = rating
        except (TypeError, ValueError, OverflowError):
            return "Feedback rating must be between 1 and 5.", 400

    if staff():
        if f in {"rooms", "substitution"}:
            return "Permission denied",403
        if f == "calendar":
            audience = data.get("audience", "").strip().lower()
            allowed_audiences = {str(x).lower() for x in class_ids()}
            allowed_audiences.update(str(x.get("id", "")).lower() for x in students())
            allowed_audiences.update(str(x.get("class_name", "")).lower() for x in students())
            if not audience or audience in {"all", "all students"} or audience not in allowed_audiences:
                return "Faculty calendar events must target an assigned class or student.",403
        if data.get("class_id") and data["class_id"] not in class_ids():
            return "You can only manage your assigned classes.",403
        assigned_student_rows = {r.get("id"): r for r in students()}
        if data.get("student_id") and data["student_id"] not in assigned_student_rows:
            return "You can only manage students in your assigned classes.",403
        if data.get("student_id") and data.get("class_id"):
            if assigned_student_rows[data["student_id"]].get("class_id") != data["class_id"]:
                return "The selected student does not belong to that class.",403
        if f in {"feedback", "goals", "badges"} and not data.get("student_id"):
            return "Select a student from your assigned classes.",400
    save(col,data); audit("create",col,details=f); return redirect(url_for("lms_enterprise.home"))

@enterprise_bp.route("/lms-enterprise/import",methods=["POST"])
def import_csv():
    if not admin(): return "Permission denied",403
    col=request.form.get("collection",""); allowed_cols={"students","teachers","classes","subjects","assignments","attendance","results","materials","announcements"}
    if col not in allowed_cols:return "Unsupported import target",400
    f=request.files.get("csv_file")
    if not f:return "CSV file required",400
    try:
        csv_text = f.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        return "CSV must be a UTF-8 encoded file.",400
    reader=csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames:
        return "CSV file must include a header row.",400
    n=0
    for row in reader:
        d={k:(v or "").strip() for k,v in row.items() if k}; d["portfolio_id"]=pid(); d["created_by"]=session.get("username",""); db().collection(col).add(d); n+=1
    audit("bulk_import",col,details=str(n)); return redirect(url_for("lms_enterprise.home"))

@enterprise_bp.route("/lms-enterprise/bulk",methods=["POST"])
def bulk():
    if not admin(): return "Permission denied",403
    col=request.form.get("collection",""); action=request.form.get("action",""); ids=request.form.getlist("ids")
    if col not in {"students","teachers","classes","subjects","assignments","attendance","results","materials","announcements"}: return "Unsupported",400
    for i in ids:
        i = str(i or "").strip()
        if not i:
            continue
        ref=db().collection(col).document(i); d=ref.get()
        if not d.exists: continue
        row=d.to_dict() or {}
        if not in_portfolio(row): continue
        if action=="archive": ref.update({"archived":True,"archived_at":datetime.utcnow().isoformat(timespec="seconds")+"Z","archived_by":session.get("username")})
        elif action=="restore": ref.update({"archived":False})
        audit(action,col,i)
    return redirect(url_for("lms_enterprise.restore" if action=="restore" else "lms_enterprise.home"))

@enterprise_bp.route("/lms-enterprise/audit")
def audit_page():
    if not admin(): return redirect(url_for("home"))
    rows = []
    for row in docs("lms_audit_logs", True):
        safe_row = dict(row)
        for detail_key in ("detail", "details"):
            detail_value = str(safe_row.get(detail_key, ""))
            if "password" in detail_value.lower():
                safe_row[detail_key] = "[sensitive details redacted]"
        rows.append(safe_row)
    return render_template("lms_enterprise.html",page="audit",metrics={},rows=rows,analytics=[],timeline=[])

@enterprise_bp.route("/lms-enterprise/permissions")
def permissions():
    if not admin(): return redirect(url_for("home"))
    return render_template("lms_enterprise.html",page="permissions",metrics={},rows=docs("users"),analytics=[],timeline=[])

@enterprise_bp.route("/lms-enterprise/permissions/save",methods=["POST"])
def permission_save():
    if not admin(): return "Permission denied",403
    uid=request.form.get("user_id","").strip()
    if not uid:
        return "Select a user account.",400
    ref=db().collection("users").document(uid)
    d=ref.get()
    if d.exists:
        row=d.to_dict() or {}
        if not in_portfolio(row):
            return "User not found in this portfolio.",404
        new_role=request.form.get("role","staff").strip().lower()
        if new_role not in {"admin","staff","student"}:
            return "Invalid role.",400
        if new_role == "admin" and row.get("role") != "admin":
            return "New Admin accounts must be created through the approved account setup process.",403
        if str(row.get("username", "")).strip().lower() == str(session.get("username", "")).strip().lower() and new_role != "admin":
            return "You cannot remove your own Admin access.",403
        ref.update({
            "role":new_role,
            "permissions":[x.strip() for x in request.form.get("permissions","").split(",") if x.strip()]
        })
        audit("permission_change","users",uid)
    return redirect(url_for("lms_enterprise.permissions"))

@enterprise_bp.route("/lms-enterprise/validation")
def validation():
    if not allowed(): return redirect(url_for("home"))
    conflicts=[]
    tt=records("lms_timetable") if staff() else docs("lms_timetable")
    for i,a in enumerate(tt):
        for b in tt[i+1:]:
            same_time=a.get("day")==b.get("day") and a.get("period")==b.get("period")
            if same_time and a.get("teacher") and a.get("teacher")==b.get("teacher"):
                conflicts.append({"type":"Teacher conflict","detail":f"{a.get('teacher')} is assigned to {a.get('subject')} and {b.get('subject')} at the same time."})
            if same_time and a.get("room") and a.get("room")==b.get("room"):
                conflicts.append({"type":"Room conflict","detail":f"Room {a.get('room')} is double-booked."})
            if same_time and a.get("class_id") and a.get("class_id")==b.get("class_id"):
                conflicts.append({"type":"Class conflict","detail":f"Class {a.get('class_id')} has overlapping lessons."})
    return render_template("lms_enterprise.html",page="validation",metrics={},rows=conflicts,analytics=[],timeline=[],validation_total=len(tt))

@enterprise_bp.route("/lms-enterprise/security")
def security():
    if not allowed(): return redirect(url_for("home"))
    return render_template("lms_enterprise.html",page="security",metrics={},rows=[],analytics=[],timeline=[])

@enterprise_bp.route("/lms-enterprise/restore")
def restore():
    if not admin(): return redirect(url_for("home"))
    rows=[]
    for col in ["students","teachers","classes","subjects","assignments","attendance","results","materials","announcements"]:
        rows += [{"collection":col,**r} for r in docs(col,True) if r.get("archived")]
    return render_template("lms_enterprise.html",page="restore",metrics={},rows=rows,analytics=[],timeline=[])
