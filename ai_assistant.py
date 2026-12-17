import json
import os
import sqlite3
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path


def load_env_file(env_path: Path) -> None:
    """Load key=value pairs from .env into os.environ without extra dependencies."""
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(dotenv_path=env_path)
        return
    except ImportError:
        pass

    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def is_gemini_configured() -> bool:
    """Return True if a non-empty GEMINI_API_KEY is available."""
    return bool(os.environ.get("GEMINI_API_KEY", "").strip())


def _build_db_snapshot(conn: sqlite3.Connection) -> dict:
    """Collect a compact, complete snapshot of the SQLite database for AI answers."""
    events = [
        dict(row)
        for row in conn.execute(
            """
            SELECT e.*,
                   COALESCE((SELECT SUM(ex.amount) FROM expenses ex WHERE ex.event_id = e.id), 0) AS total_spent
            FROM events e
            ORDER BY e.event_date ASC
            """
        ).fetchall()
    ]
    for ev in events:
        budget = float(ev["budget"] or 0)
        spent = float(ev["total_spent"] or 0)
        ev["remaining"] = round(budget - spent, 2)
        ev["utilization_pct"] = round((spent / budget * 100), 1) if budget > 0 else 0.0

    guests = [
        dict(row)
        for row in conn.execute(
            """
            SELECT g.*, e.name AS event_name
            FROM guests g
            JOIN events e ON e.id = g.event_id
            ORDER BY e.event_date ASC, g.name ASC
            """
        ).fetchall()
    ]
    tasks = [
        dict(row)
        for row in conn.execute(
            """
            SELECT t.*, e.name AS event_name
            FROM tasks t
            JOIN events e ON e.id = t.event_id
            ORDER BY t.is_completed ASC, t.due_date ASC
            """
        ).fetchall()
    ]
    vendors = [
        dict(row)
        for row in conn.execute(
            """
            SELECT v.*, e.name AS event_name
            FROM vendors v
            LEFT JOIN events e ON e.id = v.event_id
            ORDER BY v.agreed_cost DESC
            """
        ).fetchall()
    ]
    expenses = [
        dict(row)
        for row in conn.execute(
            """
            SELECT ex.*, e.name AS event_name, c.name AS category_name, v.name AS vendor_name
            FROM expenses ex
            JOIN events e ON e.id = ex.event_id
            JOIN expense_categories c ON c.id = ex.category_id
            LEFT JOIN vendors v ON v.id = ex.vendor_id
            ORDER BY ex.expense_date DESC
            """
        ).fetchall()
    ]
    category_totals = [
        dict(row)
        for row in conn.execute(
            """
            SELECT c.name AS category, COALESCE(SUM(ex.amount), 0) AS total_spent, COUNT(ex.id) AS count
            FROM expense_categories c
            LEFT JOIN expenses ex ON ex.category_id = c.id
            GROUP BY c.id
            ORDER BY total_spent DESC
            """
        ).fetchall()
    ]

    return {
        "today": date.today().isoformat(),
        "events": events,
        "guests": guests,
        "tasks": tasks,
        "vendors": vendors,
        "expenses": expenses,
        "category_totals": category_totals,
    }


def _call_gemini(question: str, snapshot: dict) -> str:
    """Query Google Gemini REST API using the live SQLite snapshot."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )

    system_instruction = (
        "You are EventEase AI, a helpful personal event and budget assistant. "
        "Answer the user's question accurately using ONLY the live SQLite database snapshot provided below. "
        "Format amounts in USD ($X,XXX.XX), use concise bullet points when listing items, "
        "and highlight any budget risks or overdue tasks clearly. "
        "If data is missing from the snapshot, say so honestly."
    )
    prompt_text = (
        f"{system_instruction}\n\n"
        f"Live Database Snapshot (JSON):\n{json.dumps(snapshot, default=str)}\n\n"
        f"User Question: {question}"
    )

    payload = {
        "contents": [{"parts": [{"text": prompt_text}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 900},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    candidates = data.get("candidates") or []
    if not candidates:
        raise ValueError("No response candidates returned by Gemini API.")
    parts = candidates[0].get("content", {}).get("parts", [])
    text = "".join(part.get("text", "") for part in parts).strip()
    if not text:
        raise ValueError("Empty response text returned by Gemini API.")
    return text


def _find_matching_event(question: str, events: list[dict]) -> dict | None:
    """Find the best matching event mentioned in the user's question."""
    q_lower = question.lower()
    best_event = None
    best_score = 0

    stop_words = {
        "event", "events", "budget", "cost", "spent", "guest", "guests", "task", "tasks",
        "vendor", "vendors", "expense", "expenses", "for", "the", "and", "what", "how",
        "much", "many", "show", "list", "about", "status", "summary", "remaining", "report",
    }

    for ev in events:
        name_lower = ev["name"].lower()
        if name_lower in q_lower:
            return ev
        tokens = [
            tok.strip("',.?!:")
            for tok in name_lower.split()
            if len(tok.strip("',.?!:")) >= 3 and tok.strip("',.?!:") not in stop_words
        ]
        score = sum(1 for tok in tokens if tok in q_lower)
        loc_tokens = [
            tok.strip(",.") for tok in ev["location"].lower().split() if len(tok.strip(",.")) >= 4
        ]
        score += sum(1 for tok in loc_tokens if tok in q_lower)
        if score > best_score:
            best_score = score
            best_event = ev

    return best_event if best_score > 0 else None


def _fmt_money(amount: float) -> str:
    return f"${amount:,.2f}"


def _smart_sql_answer(question: str, snapshot: dict) -> str:
    """Deterministic natural-language query engine backed by live SQLite data."""
    q = question.lower().strip()
    events = snapshot["events"]
    guests = snapshot["guests"]
    tasks = snapshot["tasks"]
    vendors = snapshot["vendors"]
    expenses = snapshot["expenses"]
    categories = snapshot["category_totals"]
    today_str = snapshot["today"]

    matched_event = _find_matching_event(question, events)

    # 1. Over-budget / budget alert questions
    if any(k in q for k in ("over budget", "overbudget", "exceed", "overspent", "warning", "alert", "risk")):
        over = [e for e in events if float(e["total_spent"]) > float(e["budget"]) and float(e["budget"]) > 0]
        near = [
            e for e in events
            if float(e["budget"]) > 0 and 80.0 <= float(e["utilization_pct"]) <= 100.0
        ]
        lines = []
        if over:
            lines.append("**Events Over Budget:**")
            for e in over:
                diff = float(e["total_spent"]) - float(e["budget"])
                lines.append(
                    f"- **{e['name']}** ({e['event_date']}): Spent {_fmt_money(e['total_spent'])} "
                    f"vs Budget {_fmt_money(e['budget'])} (**{_fmt_money(diff)} over**, {e['utilization_pct']}%)"
                )
        else:
            lines.append("Good news: **no events are currently over budget.**")
        if near:
            lines.append("\n**Events Approaching Limit (80%–100%):**")
            for e in near:
                lines.append(
                    f"- **{e['name']}**: {_fmt_money(e['total_spent'])} / {_fmt_money(e['budget'])} "
                    f"({e['utilization_pct']}% used, {_fmt_money(e['remaining'])} remaining)"
                )
        return "\n".join(lines)

    # 2. Guest / RSVP queries
    if any(k in q for k in ("guest", "rsvp", "attend", "invited", "confirmed", "declined", "maybe", "coming")):
        scoped_guests = (
            [g for g in guests if g["event_id"] == matched_event["id"]]
            if matched_event
            else guests
        )
        title = f"for **{matched_event['name']}**" if matched_event else "across **all events**"
        if not scoped_guests:
            return f"There are currently no guests recorded {title}."

        counts = {"Confirmed": 0, "Invited": 0, "Maybe": 0, "Declined": 0}
        for g in scoped_guests:
            counts[g["rsvp_status"]] = counts.get(g["rsvp_status"], 0) + 1

        lines = [
            f"**Guest & RSVP Summary {title}** ({len(scoped_guests)} total):",
            f"- Confirmed: **{counts['Confirmed']}** | Invited (Pending): **{counts['Invited']}** | "
            f"Maybe: **{counts['Maybe']}** | Declined: **{counts['Declined']}**",
        ]

        filter_status = None
        for status_key in ("confirmed", "invited", "declined", "maybe"):
            if status_key in q:
                filter_status = status_key.capitalize()
                break
        if "pending" in q or "hasn't" in q or "not rsvp" in q:
            filter_status = "Invited"

        shown = (
            [g for g in scoped_guests if g["rsvp_status"] == filter_status]
            if filter_status
            else scoped_guests[:10]
        )
        if shown:
            label = f"{filter_status} Guests" if filter_status else "Guest List"
            lines.append(f"\n**{label}:**")
            for g in shown:
                ev_suffix = "" if matched_event else f" — *{g['event_name']}*"
                note = f" ({g['notes']})" if g.get("notes") else ""
                lines.append(f"- **{g['name']}** [{g['rsvp_status']}]{ev_suffix}{note}")
            if not filter_status and len(scoped_guests) > 10:
                lines.append(f"- *...and {len(scoped_guests) - 10} more guests.*")
        return "\n".join(lines)

    # 3. Task / Todo / Overdue queries
    if any(k in q for k in ("task", "todo", "to-do", "overdue", "pending", "checklist", "due", "complete")):
        scoped_tasks = (
            [t for t in tasks if t["event_id"] == matched_event["id"]]
            if matched_event
            else tasks
        )
        title = f"for **{matched_event['name']}**" if matched_event else "across **all events**"
        pending = [t for t in scoped_tasks if not t["is_completed"]]
        completed = [t for t in scoped_tasks if t["is_completed"]]
        overdue = [t for t in pending if t["due_date"] and t["due_date"] < today_str]

        lines = [
            f"**Task Summary {title}:** {len(pending)} pending ({len(overdue)} overdue), {len(completed)} completed."
        ]
        if "completed" in q or "done" in q:
            target = completed
            heading = "Completed Tasks"
        elif "overdue" in q:
            target = overdue
            heading = "Overdue Tasks"
        else:
            target = pending
            heading = "Pending Tasks"

        if target:
            lines.append(f"\n**{heading}:**")
            for t in target[:12]:
                ev_suffix = "" if matched_event else f" ({t['event_name']})"
                due = f"Due {t['due_date']}" if t["due_date"] else "No due date"
                flag = " **[OVERDUE]**" if (not t["is_completed"] and t["due_date"] and t["due_date"] < today_str) else ""
                lines.append(f"- {t['title']}{ev_suffix} — {due}{flag}")
        else:
            lines.append(f"No {heading.lower()} found {title}.")
        return "\n".join(lines)

    # 4. Vendor queries
    if any(k in q for k in ("vendor", "supplier", "caterer", "photographer", "florist", "service")):
        scoped_vendors = (
            [v for v in vendors if v["event_id"] == matched_event["id"]]
            if matched_event
            else vendors
        )
        title = f"for **{matched_event['name']}**" if matched_event else "in your directory"
        if not scoped_vendors:
            return f"No vendors found {title}."
        total_agreed = sum(float(v["agreed_cost"] or 0) for v in scoped_vendors)
        lines = [
            f"**Vendors {title}** ({len(scoped_vendors)} total, Combined Agreed Cost: **{_fmt_money(total_agreed)}**):"
        ]
        for v in scoped_vendors:
            ev_name = v["event_name"] or "General / Unassigned"
            lines.append(
                f"- **{v['name']}** ({v['service_type']}) — Agreed: **{_fmt_money(v['agreed_cost'])}** "
                f"| Event: {ev_name} | Contact: {v['contact'] or 'N/A'}"
            )
        return "\n".join(lines)

    # 5. Category / Expense breakdown queries
    if any(k in q for k in ("categor", "highest spend", "most expensive", "biggest expense", "expense", "spending", "spent", "paid")):
        if matched_event:
            ev_expenses = [ex for ex in expenses if ex["event_id"] == matched_event["id"]]
            budget = float(matched_event["budget"] or 0)
            spent = float(matched_event["total_spent"] or 0)
            remaining = budget - spent
            lines = [
                f"**Expenses for {matched_event['name']}:**",
                f"- Budget: **{_fmt_money(budget)}** | Spent: **{_fmt_money(spent)}** ({matched_event['utilization_pct']}%) | "
                f"Remaining: **{_fmt_money(remaining)}**",
            ]
            if ev_expenses:
                lines.append("\n**Itemized Expenses:**")
                for ex in ev_expenses:
                    vend = f" (Vendor: {ex['vendor_name']})" if ex.get("vendor_name") else ""
                    lines.append(
                        f"- {ex['expense_date']} — **{ex['category_name']}**: {_fmt_money(ex['amount'])} "
                        f"— {ex['description'] or 'No description'}{vend}"
                    )
            else:
                lines.append("\nNo expenses recorded for this event yet.")
            return "\n".join(lines)

        total_spent = sum(float(c["total_spent"] or 0) for c in categories)
        total_budget = sum(float(e["budget"] or 0) for e in events)
        lines = [
            f"**Overall Spending Breakdown:** Total Spent **{_fmt_money(total_spent)}** out of **{_fmt_money(total_budget)}** total budget.",
            "\n**By Category (Highest to Lowest):**",
        ]
        for c in categories:
            pct = round((float(c["total_spent"]) / total_spent * 100), 1) if total_spent > 0 else 0.0
            lines.append(
                f"- **{c['category']}**: {_fmt_money(c['total_spent'])} ({pct}%, {c['count']} transactions)"
            )
        if expenses and ("recent" in q or "latest" in q or "biggest" in q or "largest" in q):
            top = sorted(expenses, key=lambda x: float(x["amount"]), reverse=True)[:5]
            lines.append("\n**Top 5 Largest Expenses:**")
            for ex in top:
                lines.append(
                    f"- **{_fmt_money(ex['amount'])}** — {ex['category_name']} for *{ex['event_name']}* ({ex['description']})"
                )
        return "\n".join(lines)

    # 6. Budget / Remaining / Utilization queries
    if any(k in q for k in ("budget", "remaining", "left", "utilization", "financial", "money", "total")):
        if matched_event:
            return (
                f"**Budget Status for {matched_event['name']}** ({matched_event['status']}, {matched_event['event_date']}):\n"
                f"- Total Budget: **{_fmt_money(matched_event['budget'])}**\n"
                f"- Total Spent: **{_fmt_money(matched_event['total_spent'])}**\n"
                f"- Remaining: **{_fmt_money(matched_event['remaining'])}**\n"
                f"- Utilization: **{matched_event['utilization_pct']}%**"
            )
        total_budget = sum(float(e["budget"] or 0) for e in events)
        total_spent = sum(float(e["total_spent"] or 0) for e in events)
        total_rem = total_budget - total_spent
        util = round((total_spent / total_budget * 100), 1) if total_budget > 0 else 0.0
        lines = [
            f"**Portfolio Budget Overview:** Budget **{_fmt_money(total_budget)}** | "
            f"Spent **{_fmt_money(total_spent)}** ({util}%) | Remaining **{_fmt_money(total_rem)}**\n",
            "**Event-by-Event Breakdown:**",
        ]
        for e in events:
            status_note = " (OVER BUDGET)" if e["remaining"] < 0 else ""
            lines.append(
                f"- **{e['name']}**: {_fmt_money(e['total_spent'])} / {_fmt_money(e['budget'])} "
                f"({e['utilization_pct']}% — {_fmt_money(e['remaining'])} left){status_note}"
            )
        return "\n".join(lines)

    # 7. Specific event deep-dive summary
    if matched_event:
        ev_guests = [g for g in guests if g["event_id"] == matched_event["id"]]
        confirmed = sum(1 for g in ev_guests if g["rsvp_status"] == "Confirmed")
        ev_tasks = [t for t in tasks if t["event_id"] == matched_event["id"]]
        pending_tasks = sum(1 for t in ev_tasks if not t["is_completed"])
        ev_vendors = [v for v in vendors if v["event_id"] == matched_event["id"]]
        return (
            f"**Event Overview: {matched_event['name']}**\n"
            f"- **Date & Location:** {matched_event['event_date']} at {matched_event['location']}\n"
            f"- **Status:** {matched_event['status']}\n"
            f"- **Budget:** {_fmt_money(matched_event['total_spent'])} spent of {_fmt_money(matched_event['budget'])} "
            f"({matched_event['utilization_pct']}%, {_fmt_money(matched_event['remaining'])} remaining)\n"
            f"- **Guests:** {confirmed} confirmed / {len(ev_guests)} invited\n"
            f"- **Tasks:** {pending_tasks} pending / {len(ev_tasks)} total\n"
            f"- **Vendors:** {len(ev_vendors)} linked"
        )

    # 8. Upcoming / All events overview
    if any(k in q for k in ("upcoming", "next", "schedule", "event", "summary", "overview", "all")):
        upcoming = [e for e in events if e["event_date"] >= today_str and e["status"] != "Completed"]
        lines = [f"**EventEase Summary** ({len(events)} total events, {len(upcoming)} upcoming):"]
        for e in events:
            lines.append(
                f"- **{e['name']}** — {e['event_date']} | {e['location']} | Status: *{e['status']}* | "
                f"Budget: {_fmt_money(e['total_spent'])} / {_fmt_money(e['budget'])} ({e['utilization_pct']}%)"
            )
        return "\n".join(lines)

    # 9. Helpful general fallback
    total_budget = sum(float(e["budget"] or 0) for e in events)
    total_spent = sum(float(e["total_spent"] or 0) for e in events)
    pending_tasks = sum(1 for t in tasks if not t["is_completed"])
    return (
        f"Here is a quick snapshot of your EventEase data:\n"
        f"- **Events:** {len(events)} total\n"
        f"- **Total Budget vs Spent:** {_fmt_money(total_spent)} / {_fmt_money(total_budget)}\n"
        f"- **Guests Tracked:** {len(guests)} | **Pending Tasks:** {pending_tasks} | **Vendors:** {len(vendors)}\n\n"
        "Try asking specific questions such as:\n"
        "- *\"Which event is over budget?\"*\n"
        "- *\"How many guests are confirmed for Elena & Marcus Wedding Reception?\"*\n"
        "- *\"What tasks are overdue or pending?\"*\n"
        "- *\"Which expense category has the highest spending?\"*"
    )


def answer_query(conn: sqlite3.Connection, question: str) -> dict:
    """Answer an event/budget question using Gemini API if configured, else Smart SQL Engine."""
    snapshot = _build_db_snapshot(conn)
    if is_gemini_configured():
        try:
            reply = _call_gemini(question, snapshot)
            return {"answer": reply, "engine": "Gemini AI (Live SQLite Context)"}
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, KeyError) as exc:
            fallback = _smart_sql_answer(question, snapshot)
            return {
                "answer": f"{fallback}\n\n*(Note: Gemini API unavailable [{exc}]; answered via Built-in Smart SQL Engine.)*",
                "engine": "Built-in Smart SQL Engine (Fallback)",
            }

    return {
        "answer": _smart_sql_answer(question, snapshot),
        "engine": "Built-in Smart SQL Engine",
    }
