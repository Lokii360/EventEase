import csv
import io
import os
from datetime import date
from pathlib import Path

from flask import (
    Flask,
    Response,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from ai_assistant import answer_query, is_gemini_configured, load_env_file
from database import BASE_DIR, DB_PATH, get_db_connection, init_db

load_env_file(BASE_DIR / ".env")

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "eventease-dev-secret-key")

EVENT_STATUSES = ["Draft", "Planning", "Confirmed", "Completed", "Cancelled"]
RSVP_STATUSES = ["Invited", "Confirmed", "Maybe", "Declined"]

init_db(DB_PATH)


def get_db():
    if "db" not in g:
        g.db = get_db_connection(DB_PATH)
    return g.db


@app.teardown_appcontext
def close_db(_exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.context_processor
def inject_globals():
    return {
        "today_iso": date.today().isoformat(),
        "event_statuses": EVENT_STATUSES,
        "rsvp_statuses": RSVP_STATUSES,
        "gemini_enabled": is_gemini_configured(),
    }


def _safe_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _compute_budget_meta(budget: float, spent: float) -> dict:
    remaining = round(budget - spent, 2)
    utilization = round((spent / budget * 100), 1) if budget > 0 else (100.0 if spent > 0 else 0.0)
    if budget <= 0 and spent > 0:
        bar_class = "bg-danger"
        status_label = "No Budget Set"
    elif utilization >= 100:
        bar_class = "bg-danger"
        status_label = "Over Budget"
    elif utilization >= 75:
        bar_class = "bg-warning"
        status_label = "Near Limit"
    else:
        bar_class = "bg-success"
        status_label = "On Track"
    return {
        "budget": round(budget, 2),
        "spent": round(spent, 2),
        "remaining": remaining,
        "utilization": utilization,
        "bar_width": min(utilization, 100.0),
        "bar_class": bar_class,
        "status_label": status_label,
    }


def _fetch_events_with_stats(db, search="", status="", date_from="", date_to=""):
    clauses = []
    params = []
    if search:
        clauses.append("(LOWER(e.name) LIKE ? OR LOWER(e.location) LIKE ? OR LOWER(e.description) LIKE ?)")
        like_term = f"%{search.lower()}%"
        params.extend([like_term, like_term, like_term])
    if status and status != "All":
        clauses.append("e.status = ?")
        params.append(status)
    if date_from:
        clauses.append("e.event_date >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("e.event_date <= ?")
        params.append(date_to)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = db.execute(
        f"""
        SELECT e.*,
               COALESCE((SELECT SUM(ex.amount) FROM expenses ex WHERE ex.event_id = e.id), 0) AS total_spent,
               (SELECT COUNT(*) FROM guests g WHERE g.event_id = e.id) AS guest_count,
               (SELECT COUNT(*) FROM guests g WHERE g.event_id = e.id AND g.rsvp_status = 'Confirmed') AS confirmed_guests,
               (SELECT COUNT(*) FROM tasks t WHERE t.event_id = e.id) AS task_count,
               (SELECT COUNT(*) FROM tasks t WHERE t.event_id = e.id AND t.is_completed = 0) AS pending_tasks
        FROM events e
        {where_sql}
        ORDER BY e.event_date ASC
        """,
        params,
    ).fetchall()

    enriched = []
    for row in rows:
        item = dict(row)
        item.update(_compute_budget_meta(float(item["budget"]), float(item["total_spent"])))
        enriched.append(item)
    return enriched


@app.route("/")
def dashboard():
    db = get_db()
    events = _fetch_events_with_stats(db)

    total_budget = sum(e["budget"] for e in events)
    total_spent = sum(e["spent"] for e in events)
    portfolio = _compute_budget_meta(total_budget, total_spent)

    guest_totals = db.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN rsvp_status = 'Confirmed' THEN 1 ELSE 0 END) AS confirmed
        FROM guests
        """
    ).fetchone()

    pending_tasks = db.execute(
        """
        SELECT t.*, e.name AS event_name
        FROM tasks t
        JOIN events e ON e.id = t.event_id
        WHERE t.is_completed = 0
        ORDER BY CASE WHEN t.due_date = '' THEN 1 ELSE 0 END, t.due_date ASC
        LIMIT 6
        """
    ).fetchall()

    category_breakdown = [
        dict(r)
        for r in db.execute(
            """
            SELECT c.name, c.color, COALESCE(SUM(ex.amount), 0) AS total
            FROM expense_categories c
            LEFT JOIN expenses ex ON ex.category_id = c.id
            GROUP BY c.id
            HAVING total > 0
            ORDER BY total DESC
            """
        ).fetchall()
    ]

    recent_expenses = db.execute(
        """
        SELECT ex.*, e.name AS event_name, c.name AS category_name, c.color AS category_color
        FROM expenses ex
        JOIN events e ON e.id = ex.event_id
        JOIN expense_categories c ON c.id = ex.category_id
        ORDER BY ex.expense_date DESC, ex.id DESC
        LIMIT 5
        """
    ).fetchall()

    chart_events = {
        "labels": [e["name"] for e in events],
        "budgets": [e["budget"] for e in events],
        "spent": [e["spent"] for e in events],
    }
    chart_categories = {
        "labels": [c["name"] for c in category_breakdown],
        "values": [round(float(c["total"]), 2) for c in category_breakdown],
        "colors": [c["color"] for c in category_breakdown],
    }

    return render_template(
        "dashboard.html",
        events=events,
        portfolio=portfolio,
        guest_totals=guest_totals,
        pending_tasks=pending_tasks,
        recent_expenses=recent_expenses,
        chart_events=chart_events,
        chart_categories=chart_categories,
    )


@app.route("/events")
def events_list():
    db = get_db()
    search = request.args.get("q", "").strip()
    status = request.args.get("status", "All").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()

    events = _fetch_events_with_stats(
        db, search=search, status=status, date_from=date_from, date_to=date_to
    )
    return render_template(
        "events.html",
        events=events,
        filters={
            "q": search,
            "status": status,
            "date_from": date_from,
            "date_to": date_to,
        },
    )


@app.route("/events/create", methods=["POST"])
def create_event():
    name = request.form.get("name", "").strip()
    event_date = request.form.get("event_date", "").strip()
    location = request.form.get("location", "").strip()
    description = request.form.get("description", "").strip()
    status = request.form.get("status", "Planning").strip()
    budget = max(0.0, _safe_float(request.form.get("budget"), 0.0))

    if not name or not event_date or not location:
        flash("Event name, date, and location are required.", "danger")
        return redirect(url_for("events_list"))

    if status not in EVENT_STATUSES:
        status = "Planning"

    db = get_db()
    cur = db.execute(
        """
        INSERT INTO events (name, event_date, location, description, status, budget)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (name, event_date, location, description, status, budget),
    )
    db.commit()
    flash(f'Event "{name}" created successfully.', "success")
    return redirect(url_for("event_detail", event_id=cur.lastrowid))


@app.route("/events/<int:event_id>")
def event_detail(event_id: int):
    db = get_db()
    row = db.execute(
        """
        SELECT e.*,
               COALESCE((SELECT SUM(ex.amount) FROM expenses ex WHERE ex.event_id = e.id), 0) AS total_spent
        FROM events e
        WHERE e.id = ?
        """,
        (event_id,),
    ).fetchone()
    if row is None:
        flash("Event not found.", "warning")
        return redirect(url_for("events_list"))

    event = dict(row)
    event.update(_compute_budget_meta(float(event["budget"]), float(event["total_spent"])))

    guests = db.execute(
        "SELECT * FROM guests WHERE event_id = ? ORDER BY rsvp_status ASC, name ASC",
        (event_id,),
    ).fetchall()
    guest_counts = {s: 0 for s in RSVP_STATUSES}
    for gst in guests:
        guest_counts[gst["rsvp_status"]] = guest_counts.get(gst["rsvp_status"], 0) + 1

    tasks = db.execute(
        """
        SELECT * FROM tasks
        WHERE event_id = ?
        ORDER BY is_completed ASC, CASE WHEN due_date = '' THEN 1 ELSE 0 END, due_date ASC
        """,
        (event_id,),
    ).fetchall()

    vendors = db.execute(
        """
        SELECT v.*,
               COALESCE((SELECT SUM(ex.amount) FROM expenses ex WHERE ex.vendor_id = v.id AND ex.event_id = ?), 0) AS paid_amount
        FROM vendors v
        WHERE v.event_id = ?
        ORDER BY v.name ASC
        """,
        (event_id, event_id),
    ).fetchall()

    selectable_vendors = db.execute(
        "SELECT * FROM vendors WHERE event_id = ? OR event_id IS NULL ORDER BY name ASC",
        (event_id,),
    ).fetchall()

    categories = db.execute("SELECT * FROM expense_categories ORDER BY name ASC").fetchall()

    expenses = db.execute(
        """
        SELECT ex.*, c.name AS category_name, c.color AS category_color, v.name AS vendor_name
        FROM expenses ex
        JOIN expense_categories c ON c.id = ex.category_id
        LEFT JOIN vendors v ON v.id = ex.vendor_id
        WHERE ex.event_id = ?
        ORDER BY ex.expense_date DESC, ex.id DESC
        """,
        (event_id,),
    ).fetchall()

    category_rows = db.execute(
        """
        SELECT c.name, c.color, COALESCE(SUM(ex.amount), 0) AS total
        FROM expense_categories c
        JOIN expenses ex ON ex.category_id = c.id
        WHERE ex.event_id = ?
        GROUP BY c.id
        ORDER BY total DESC
        """,
        (event_id,),
    ).fetchall()

    chart_data = {
        "labels": [r["name"] for r in category_rows],
        "values": [round(float(r["total"]), 2) for r in category_rows],
        "colors": [r["color"] for r in category_rows],
    }

    return render_template(
        "event_detail.html",
        event=event,
        guests=guests,
        guest_counts=guest_counts,
        tasks=tasks,
        vendors=vendors,
        selectable_vendors=selectable_vendors,
        categories=categories,
        expenses=expenses,
        chart_data=chart_data,
        active_tab=request.args.get("tab", "overview"),
    )


@app.route("/events/<int:event_id>/update", methods=["POST"])
def update_event(event_id: int):
    name = request.form.get("name", "").strip()
    event_date = request.form.get("event_date", "").strip()
    location = request.form.get("location", "").strip()
    description = request.form.get("description", "").strip()
    status = request.form.get("status", "Planning").strip()
    budget = max(0.0, _safe_float(request.form.get("budget"), 0.0))

    if not name or not event_date or not location:
        flash("Event name, date, and location cannot be empty.", "danger")
        return redirect(url_for("event_detail", event_id=event_id))

    if status not in EVENT_STATUSES:
        status = "Planning"

    db = get_db()
    db.execute(
        """
        UPDATE events
        SET name = ?, event_date = ?, location = ?, description = ?, status = ?, budget = ?
        WHERE id = ?
        """,
        (name, event_date, location, description, status, budget, event_id),
    )
    db.commit()
    flash("Event details updated.", "success")
    return redirect(url_for("event_detail", event_id=event_id))


@app.route("/events/<int:event_id>/budget", methods=["POST"])
def set_event_budget(event_id: int):
    budget = max(0.0, _safe_float(request.form.get("budget"), 0.0))
    db = get_db()
    db.execute("UPDATE events SET budget = ? WHERE id = ?", (budget, event_id))
    db.commit()
    flash(f"Event budget updated to ${budget:,.2f}.", "success")

    next_url = request.form.get("next", "").strip()
    if next_url == "budgets":
        return redirect(url_for("budgets_view"))
    return redirect(url_for("event_detail", event_id=event_id))


@app.route("/events/<int:event_id>/delete", methods=["POST"])
def delete_event(event_id: int):
    db = get_db()
    db.execute("DELETE FROM events WHERE id = ?", (event_id,))
    db.commit()
    flash("Event deleted.", "info")
    return redirect(url_for("events_list"))


# ---------------- GUESTS ----------------
@app.route("/events/<int:event_id>/guests/add", methods=["POST"])
def add_guest(event_id: int):
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    rsvp_status = request.form.get("rsvp_status", "Invited").strip()
    notes = request.form.get("notes", "").strip()

    if not name:
        flash("Guest name is required.", "danger")
        return redirect(url_for("event_detail", event_id=event_id, tab="guests"))
    if rsvp_status not in RSVP_STATUSES:
        rsvp_status = "Invited"

    db = get_db()
    db.execute(
        """
        INSERT INTO guests (event_id, name, email, phone, rsvp_status, notes)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (event_id, name, email, phone, rsvp_status, notes),
    )
    db.commit()
    flash(f'Guest "{name}" added.', "success")
    return redirect(url_for("event_detail", event_id=event_id, tab="guests"))


@app.route("/guests/<int:guest_id>/update", methods=["POST"])
def update_guest(guest_id: int):
    db = get_db()
    guest = db.execute("SELECT * FROM guests WHERE id = ?", (guest_id,)).fetchone()
    if guest is None:
        flash("Guest not found.", "warning")
        return redirect(url_for("events_list"))

    name = request.form.get("name", guest["name"]).strip() or guest["name"]
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    rsvp_status = request.form.get("rsvp_status", guest["rsvp_status"]).strip()
    notes = request.form.get("notes", "").strip()
    if rsvp_status not in RSVP_STATUSES:
        rsvp_status = guest["rsvp_status"]

    db.execute(
        """
        UPDATE guests
        SET name = ?, email = ?, phone = ?, rsvp_status = ?, notes = ?
        WHERE id = ?
        """,
        (name, email, phone, rsvp_status, notes, guest_id),
    )
    db.commit()
    flash(f'Guest "{name}" updated.', "success")
    return redirect(url_for("event_detail", event_id=guest["event_id"], tab="guests"))


@app.route("/guests/<int:guest_id>/delete", methods=["POST"])
def delete_guest(guest_id: int):
    db = get_db()
    guest = db.execute("SELECT event_id FROM guests WHERE id = ?", (guest_id,)).fetchone()
    if guest:
        db.execute("DELETE FROM guests WHERE id = ?", (guest_id,))
        db.commit()
        flash("Guest removed.", "info")
        return redirect(url_for("event_detail", event_id=guest["event_id"], tab="guests"))
    return redirect(url_for("events_list"))


# ---------------- TASKS ----------------
@app.route("/events/<int:event_id>/tasks/add", methods=["POST"])
def add_task(event_id: int):
    title = request.form.get("title", "").strip()
    due_date = request.form.get("due_date", "").strip()
    if not title:
        flash("Task title is required.", "danger")
        return redirect(url_for("event_detail", event_id=event_id, tab="tasks"))

    db = get_db()
    db.execute(
        "INSERT INTO tasks (event_id, title, due_date, is_completed) VALUES (?, ?, ?, 0)",
        (event_id, title, due_date),
    )
    db.commit()
    flash("Task added.", "success")
    return redirect(url_for("event_detail", event_id=event_id, tab="tasks"))


@app.route("/tasks/<int:task_id>/toggle", methods=["POST"])
def toggle_task(task_id: int):
    db = get_db()
    task = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if task is None:
        if request.is_json:
            return jsonify({"error": "Task not found"}), 404
        flash("Task not found.", "warning")
        return redirect(url_for("dashboard"))

    new_state = 0 if task["is_completed"] else 1
    db.execute("UPDATE tasks SET is_completed = ? WHERE id = ?", (new_state, task_id))
    db.commit()

    if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"id": task_id, "is_completed": bool(new_state)})

    next_url = request.form.get("next", "").strip()
    if next_url == "dashboard":
        return redirect(url_for("dashboard"))
    return redirect(url_for("event_detail", event_id=task["event_id"], tab="tasks"))


@app.route("/tasks/<int:task_id>/delete", methods=["POST"])
def delete_task(task_id: int):
    db = get_db()
    task = db.execute("SELECT event_id FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if task:
        db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        db.commit()
        flash("Task deleted.", "info")
        return redirect(url_for("event_detail", event_id=task["event_id"], tab="tasks"))
    return redirect(url_for("events_list"))


# ---------------- VENDORS ----------------
@app.route("/vendors")
def vendors_view():
    db = get_db()
    event_filter = request.args.get("event_id", "").strip()
    clauses = []
    params = []
    if event_filter == "general":
        clauses.append("v.event_id IS NULL")
    elif event_filter.isdigit():
        clauses.append("v.event_id = ?")
        params.append(int(event_filter))

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    vendors = db.execute(
        f"""
        SELECT v.*, e.name AS event_name,
               COALESCE((SELECT SUM(ex.amount) FROM expenses ex WHERE ex.vendor_id = v.id), 0) AS total_paid
        FROM vendors v
        LEFT JOIN events e ON e.id = v.event_id
        {where_sql}
        ORDER BY v.name ASC
        """,
        params,
    ).fetchall()

    events = db.execute("SELECT id, name FROM events ORDER BY event_date ASC").fetchall()
    categories = db.execute("SELECT name FROM expense_categories ORDER BY name ASC").fetchall()
    return render_template(
        "vendors.html",
        vendors=vendors,
        events=events,
        categories=categories,
        event_filter=event_filter,
    )


@app.route("/vendors/add", methods=["POST"])
def add_vendor():
    name = request.form.get("name", "").strip()
    service_type = request.form.get("service_type", "").strip()
    contact = request.form.get("contact", "").strip()
    agreed_cost = max(0.0, _safe_float(request.form.get("agreed_cost"), 0.0))
    event_id_raw = request.form.get("event_id", "").strip()
    event_id = int(event_id_raw) if event_id_raw.isdigit() else None

    if not name or not service_type:
        flash("Vendor name and service type are required.", "danger")
        return redirect(request.referrer or url_for("vendors_view"))

    db = get_db()
    db.execute(
        """
        INSERT INTO vendors (event_id, name, service_type, contact, agreed_cost)
        VALUES (?, ?, ?, ?, ?)
        """,
        (event_id, name, service_type, contact, agreed_cost),
    )
    db.commit()
    flash(f'Vendor "{name}" added.', "success")

    redirect_target = request.form.get("next", "").strip()
    if redirect_target == "event_detail" and event_id:
        return redirect(url_for("event_detail", event_id=event_id, tab="vendors"))
    return redirect(url_for("vendors_view"))


@app.route("/vendors/<int:vendor_id>/update", methods=["POST"])
def update_vendor(vendor_id: int):
    db = get_db()
    vendor = db.execute("SELECT * FROM vendors WHERE id = ?", (vendor_id,)).fetchone()
    if vendor is None:
        flash("Vendor not found.", "warning")
        return redirect(url_for("vendors_view"))

    name = request.form.get("name", vendor["name"]).strip() or vendor["name"]
    service_type = request.form.get("service_type", vendor["service_type"]).strip() or vendor["service_type"]
    contact = request.form.get("contact", "").strip()
    agreed_cost = max(0.0, _safe_float(request.form.get("agreed_cost"), vendor["agreed_cost"]))
    event_id_raw = request.form.get("event_id", "").strip()
    event_id = int(event_id_raw) if event_id_raw.isdigit() else None

    db.execute(
        """
        UPDATE vendors
        SET event_id = ?, name = ?, service_type = ?, contact = ?, agreed_cost = ?
        WHERE id = ?
        """,
        (event_id, name, service_type, contact, agreed_cost, vendor_id),
    )
    db.commit()
    flash(f'Vendor "{name}" updated.', "success")
    return redirect(request.referrer or url_for("vendors_view"))


@app.route("/vendors/<int:vendor_id>/delete", methods=["POST"])
def delete_vendor(vendor_id: int):
    db = get_db()
    db.execute("DELETE FROM vendors WHERE id = ?", (vendor_id,))
    db.commit()
    flash("Vendor deleted.", "info")
    return redirect(request.referrer or url_for("vendors_view"))


# ---------------- CATEGORIES & EXPENSES ----------------
@app.route("/expenses")
def expenses_view():
    db = get_db()
    event_filter = request.args.get("event_id", "").strip()
    category_filter = request.args.get("category_id", "").strip()

    clauses = []
    params = []
    if event_filter.isdigit():
        clauses.append("ex.event_id = ?")
        params.append(int(event_filter))
    if category_filter.isdigit():
        clauses.append("ex.category_id = ?")
        params.append(int(category_filter))

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    expenses = db.execute(
        f"""
        SELECT ex.*, e.name AS event_name, c.name AS category_name, c.color AS category_color, v.name AS vendor_name
        FROM expenses ex
        JOIN events e ON e.id = ex.event_id
        JOIN expense_categories c ON c.id = ex.category_id
        LEFT JOIN vendors v ON v.id = ex.vendor_id
        {where_sql}
        ORDER BY ex.expense_date DESC, ex.id DESC
        """,
        params,
    ).fetchall()

    categories = db.execute(
        """
        SELECT c.*, COUNT(ex.id) AS expense_count, COALESCE(SUM(ex.amount), 0) AS total_amount
        FROM expense_categories c
        LEFT JOIN expenses ex ON ex.category_id = c.id
        GROUP BY c.id
        ORDER BY c.name ASC
        """
    ).fetchall()

    events = db.execute("SELECT id, name FROM events ORDER BY event_date ASC").fetchall()
    vendors = db.execute("SELECT id, name, event_id FROM vendors ORDER BY name ASC").fetchall()
    total_filtered = sum(float(ex["amount"]) for ex in expenses)

    return render_template(
        "expenses.html",
        expenses=expenses,
        categories=categories,
        events=events,
        vendors=vendors,
        total_filtered=total_filtered,
        filters={"event_id": event_filter, "category_id": category_filter},
    )


@app.route("/categories/add", methods=["POST"])
def add_category():
    name = request.form.get("name", "").strip()
    color = request.form.get("color", "#6366f1").strip() or "#6366f1"
    if not name:
        flash("Category name is required.", "danger")
        return redirect(url_for("expenses_view"))

    db = get_db()
    existing = db.execute(
        "SELECT id FROM expense_categories WHERE LOWER(name) = LOWER(?)", (name,)
    ).fetchone()
    if existing:
        flash(f'Category "{name}" already exists.', "warning")
        return redirect(url_for("expenses_view"))

    db.execute("INSERT INTO expense_categories (name, color) VALUES (?, ?)", (name, color))
    db.commit()
    flash(f'Category "{name}" created.', "success")
    return redirect(url_for("expenses_view"))


@app.route("/categories/<int:category_id>/delete", methods=["POST"])
def delete_category(category_id: int):
    db = get_db()
    used = db.execute(
        "SELECT COUNT(*) FROM expenses WHERE category_id = ?", (category_id,)
    ).fetchone()[0]
    if used > 0:
        flash("Cannot delete a category that is linked to existing expenses.", "warning")
        return redirect(url_for("expenses_view"))

    db.execute("DELETE FROM expense_categories WHERE id = ?", (category_id,))
    db.commit()
    flash("Category deleted.", "info")
    return redirect(url_for("expenses_view"))


@app.route("/expenses/add", methods=["POST"])
def add_expense():
    event_id_raw = request.form.get("event_id", "").strip()
    category_id_raw = request.form.get("category_id", "").strip()
    vendor_id_raw = request.form.get("vendor_id", "").strip()
    description = request.form.get("description", "").strip()
    amount = _safe_float(request.form.get("amount"), -1.0)
    expense_date = request.form.get("expense_date", "").strip() or date.today().isoformat()

    if not event_id_raw.isdigit() or not category_id_raw.isdigit() or amount <= 0:
        flash("Please select an event, category, and enter a positive amount.", "danger")
        return redirect(request.referrer or url_for("expenses_view"))

    event_id = int(event_id_raw)
    category_id = int(category_id_raw)
    vendor_id = int(vendor_id_raw) if vendor_id_raw.isdigit() else None

    db = get_db()
    db.execute(
        """
        INSERT INTO expenses (event_id, category_id, vendor_id, description, amount, expense_date)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (event_id, category_id, vendor_id, description, amount, expense_date),
    )
    db.commit()
    flash(f"Expense of ${amount:,.2f} recorded.", "success")

    redirect_target = request.form.get("next", "").strip()
    if redirect_target == "event_detail":
        return redirect(url_for("event_detail", event_id=event_id, tab="expenses"))
    return redirect(url_for("expenses_view"))


@app.route("/expenses/<int:expense_id>/delete", methods=["POST"])
def delete_expense(expense_id: int):
    db = get_db()
    row = db.execute("SELECT event_id FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    if row:
        db.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
        db.commit()
        flash("Expense deleted.", "info")
        if request.form.get("next") == "event_detail":
            return redirect(url_for("event_detail", event_id=row["event_id"], tab="expenses"))
    return redirect(url_for("expenses_view"))


# ---------------- BUDGETS MONITOR ----------------
@app.route("/budgets")
def budgets_view():
    db = get_db()
    events = _fetch_events_with_stats(db)
    total_budget = sum(e["budget"] for e in events)
    total_spent = sum(e["spent"] for e in events)
    portfolio = _compute_budget_meta(total_budget, total_spent)

    category_totals = [
        dict(r)
        for r in db.execute(
            """
            SELECT c.name, c.color, COALESCE(SUM(ex.amount), 0) AS total
            FROM expense_categories c
            LEFT JOIN expenses ex ON ex.category_id = c.id
            GROUP BY c.id
            HAVING total > 0
            ORDER BY total DESC
            """
        ).fetchall()
    ]

    chart_data = {
        "event_labels": [e["name"] for e in events],
        "event_budgets": [e["budget"] for e in events],
        "event_spent": [e["spent"] for e in events],
        "event_remaining": [max(0.0, e["remaining"]) for e in events],
        "cat_labels": [c["name"] for c in category_totals],
        "cat_values": [round(float(c["total"]), 2) for c in category_totals],
        "cat_colors": [c["color"] for c in category_totals],
    }

    return render_template(
        "budgets.html",
        events=events,
        portfolio=portfolio,
        category_totals=category_totals,
        chart_data=chart_data,
    )


# ---------------- FINANCIAL REPORTS & CSV ----------------
@app.route("/reports")
def reports_view():
    db = get_db()
    selected_event_id = request.args.get("event_id", "").strip()
    all_events = _fetch_events_with_stats(db)

    selected_event = None
    event_expenses = []
    event_categories = []
    event_vendors = []

    if selected_event_id.isdigit():
        eid = int(selected_event_id)
        selected_event = next((e for e in all_events if e["id"] == eid), None)
        if selected_event:
            event_expenses = db.execute(
                """
                SELECT ex.*, c.name AS category_name, c.color AS category_color, v.name AS vendor_name
                FROM expenses ex
                JOIN expense_categories c ON c.id = ex.category_id
                LEFT JOIN vendors v ON v.id = ex.vendor_id
                WHERE ex.event_id = ?
                ORDER BY ex.expense_date DESC
                """,
                (eid,),
            ).fetchall()
            event_categories = [
                dict(r)
                for r in db.execute(
                    """
                    SELECT c.name, c.color, COALESCE(SUM(ex.amount), 0) AS total, COUNT(ex.id) AS count
                    FROM expense_categories c
                    JOIN expenses ex ON ex.category_id = c.id
                    WHERE ex.event_id = ?
                    GROUP BY c.id
                    ORDER BY total DESC
                    """,
                    (eid,),
                ).fetchall()
            ]
            event_vendors = db.execute(
                """
                SELECT v.*,
                       COALESCE((SELECT SUM(ex.amount) FROM expenses ex WHERE ex.vendor_id = v.id AND ex.event_id = ?), 0) AS paid_amount
                FROM vendors v
                WHERE v.event_id = ?
                ORDER BY v.agreed_cost DESC
                """,
                (eid, eid),
            ).fetchall()

    total_budget = sum(e["budget"] for e in all_events)
    total_spent = sum(e["spent"] for e in all_events)
    portfolio = _compute_budget_meta(total_budget, total_spent)

    chart_payload = {
        "labels": [c["name"] for c in event_categories] if selected_event else [e["name"] for e in all_events],
        "values": (
            [round(float(c["total"]), 2) for c in event_categories]
            if selected_event
            else [e["spent"] for e in all_events]
        ),
        "budgets": [] if selected_event else [e["budget"] for e in all_events],
        "colors": [c["color"] for c in event_categories] if selected_event else [],
        "is_single": bool(selected_event),
    }

    return render_template(
        "reports.html",
        all_events=all_events,
        portfolio=portfolio,
        selected_event=selected_event,
        event_expenses=event_expenses,
        event_categories=event_categories,
        event_vendors=event_vendors,
        chart_payload=chart_payload,
    )


@app.route("/reports/export.csv")
def export_report_csv():
    db = get_db()
    event_id_raw = request.args.get("event_id", "").strip()
    output = io.StringIO()
    writer = csv.writer(output)

    if event_id_raw.isdigit():
        eid = int(event_id_raw)
        events = [e for e in _fetch_events_with_stats(db) if e["id"] == eid]
        if not events:
            flash("Event not found for CSV export.", "warning")
            return redirect(url_for("reports_view"))
        ev = events[0]
        filename = f"eventease_financial_report_event_{eid}.csv"

        writer.writerow(["EventEase Financial Report"])
        writer.writerow(["Event Name", ev["name"]])
        writer.writerow(["Date", ev["event_date"]])
        writer.writerow(["Location", ev["location"]])
        writer.writerow(["Status", ev["status"]])
        writer.writerow(["Total Budget", f"{ev['budget']:.2f}"])
        writer.writerow(["Total Spent", f"{ev['spent']:.2f}"])
        writer.writerow(["Remaining Budget", f"{ev['remaining']:.2f}"])
        writer.writerow(["Utilization (%)", f"{ev['utilization']:.1f}%"])
        writer.writerow([])

        writer.writerow(["Category Breakdown"])
        writer.writerow(["Category", "Transactions", "Total Spent"])
        cats = db.execute(
            """
            SELECT c.name, COUNT(ex.id) AS cnt, COALESCE(SUM(ex.amount), 0) AS total
            FROM expense_categories c
            JOIN expenses ex ON ex.category_id = c.id
            WHERE ex.event_id = ?
            GROUP BY c.id
            ORDER BY total DESC
            """,
            (eid,),
        ).fetchall()
        for c in cats:
            writer.writerow([c["name"], c["cnt"], f"{float(c['total']):.2f}"])
        writer.writerow([])

        writer.writerow(["Itemized Expenses"])
        writer.writerow(["Date", "Category", "Vendor", "Description", "Amount"])
        expenses = db.execute(
            """
            SELECT ex.expense_date, c.name AS category_name, COALESCE(v.name, '-') AS vendor_name,
                   ex.description, ex.amount
            FROM expenses ex
            JOIN expense_categories c ON c.id = ex.category_id
            LEFT JOIN vendors v ON v.id = ex.vendor_id
            WHERE ex.event_id = ?
            ORDER BY ex.expense_date DESC
            """,
            (eid,),
        ).fetchall()
        for ex in expenses:
            writer.writerow(
                [
                    ex["expense_date"],
                    ex["category_name"],
                    ex["vendor_name"],
                    ex["description"],
                    f"{float(ex['amount']):.2f}",
                ]
            )
    else:
        filename = "eventease_all_events_financial_report.csv"
        events = _fetch_events_with_stats(db)
        writer.writerow(["EventEase Portfolio Financial Summary"])
        writer.writerow(
            ["Event ID", "Event Name", "Date", "Location", "Status", "Budget", "Spent", "Remaining", "Utilization (%)"]
        )
        for ev in events:
            writer.writerow(
                [
                    ev["id"],
                    ev["name"],
                    ev["event_date"],
                    ev["location"],
                    ev["status"],
                    f"{ev['budget']:.2f}",
                    f"{ev['spent']:.2f}",
                    f"{ev['remaining']:.2f}",
                    f"{ev['utilization']:.1f}%",
                ]
            )
        writer.writerow([])
        writer.writerow(["All Itemized Expenses"])
        writer.writerow(["Event", "Date", "Category", "Vendor", "Description", "Amount"])
        all_expenses = db.execute(
            """
            SELECT e.name AS event_name, ex.expense_date, c.name AS category_name,
                   COALESCE(v.name, '-') AS vendor_name, ex.description, ex.amount
            FROM expenses ex
            JOIN events e ON e.id = ex.event_id
            JOIN expense_categories c ON c.id = ex.category_id
            LEFT JOIN vendors v ON v.id = ex.vendor_id
            ORDER BY ex.expense_date DESC
            """
        ).fetchall()
        for ex in all_expenses:
            writer.writerow(
                [
                    ex["event_name"],
                    ex["expense_date"],
                    ex["category_name"],
                    ex["vendor_name"],
                    ex["description"],
                    f"{float(ex['amount']):.2f}",
                ]
            )

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------- AI ASSISTANT ----------------
@app.route("/assistant")
def assistant_view():
    db = get_db()
    events = db.execute("SELECT id, name FROM events ORDER BY event_date ASC").fetchall()
    return render_template("assistant.html", events=events)


@app.route("/api/assistant", methods=["POST"])
def assistant_api():
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify({"error": "Please enter a question."}), 400

    db = get_db()
    result = answer_query(db, question)
    return jsonify(result)


if __name__ == "__main__":
    init_db(DB_PATH)
    app.run(debug=False, port=5001)
