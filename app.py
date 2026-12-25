"""
FinDisci — Personal Finance Tracker
A local, web-based expense tracker built with Flask & SQLite.
"""

import os
import sqlite3
import csv
import io
from datetime import date
from flask import Flask, g, render_template, request, redirect, url_for, flash, Response

# ---------------------------------------------------------------------------
# App configuration
# ---------------------------------------------------------------------------
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATABASE = os.path.join(BASE_DIR, "finance.db")

app = Flask(__name__)
app.config["SECRET_KEY"] = os.urandom(24)

# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_db() -> sqlite3.Connection:
    """Open a new database connection if one doesn't exist for the
    current application context and return it."""
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row          # return dict-like rows
        g.db.execute("PRAGMA foreign_keys = ON") # enforce FK constraints
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    """Close the database connection at the end of each request."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    """Create the database tables if they don't already exist."""
    db = get_db()
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS expenses (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            date        TEXT    NOT NULL,
            description TEXT    NOT NULL,
            category    TEXT    NOT NULL,
            amount      REAL    NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS goals (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            goal_name     TEXT    NOT NULL,
            target_amount REAL    NOT NULL,
            current_saved REAL    NOT NULL DEFAULT 0.0
        )
        """
    )
    db.commit()

# ---------------------------------------------------------------------------
# Ensure DB tables exist on first request
# ---------------------------------------------------------------------------

@app.before_request
def ensure_tables():
    """Lazily initialise the database on the very first request."""
    if not getattr(app, "_db_initialised", False):
        init_db()
        app._db_initialised = True

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    """Home page — lists all recorded expenses with a spending total."""
    db = get_db()
    
    # ---- Setup list of available months -----------------------------------
    distinct_months_query = db.execute(
        "SELECT DISTINCT strftime('%Y-%m', date) as month_val FROM expenses ORDER BY month_val DESC"
    ).fetchall()
    
    from datetime import datetime
    available_months = []
    for row in distinct_months_query:
        if row["month_val"]:
            m_val = row["month_val"]
            m_label = datetime.strptime(m_val, "%Y-%m").strftime("%B %Y")
            available_months.append({"value": m_val, "label": m_label})

    # ---- Determine selected month -----------------------------------------
    selected_month = request.args.get("month")
    
    if selected_month == "all":
        query_condition = ""
        params = ()
        selected_month_label = "All Time"
    else:
        if not selected_month:
            selected_month = available_months[0]["value"] if available_months else date.today().strftime("%Y-%m")
            
        query_condition = "WHERE strftime('%Y-%m', date) = ?"
        params = (selected_month,)
        try:
            selected_month_label = datetime.strptime(selected_month, "%Y-%m").strftime("%B %Y")
        except ValueError:
            selected_month_label = selected_month

    expenses = db.execute(
        f"SELECT * FROM expenses {query_condition} ORDER BY date DESC, id DESC", params
    ).fetchall()
    
    total = db.execute(
        f"SELECT COALESCE(SUM(amount), 0) FROM expenses {query_condition}", params
    ).fetchone()[0]

    # ---- chart data -------------------------------------------------------
    category_summary = db.execute(
        f"SELECT category, SUM(amount) as total FROM expenses {query_condition} GROUP BY category", params
    ).fetchall()
    chart_labels = [row["category"] for row in category_summary]
    chart_data = [row["total"] for row in category_summary]

    # ---- budget logic -----------------------------------------------------
    row = db.execute(
        "SELECT value FROM settings WHERE key = 'monthly_budget'"
    ).fetchone()
    budget = float(row["value"]) if row else 0.0

    daily_allowance = None
    if budget > 0:
        ratio = total / budget
        if ratio >= 1.0:
            budget_status = "exceeded"   # > 100 %
        elif ratio >= 0.8:
            budget_status = "warning"    # > 80 %
        else:
            budget_status = "normal"
            
        import calendar
        today = date.today()
        if selected_month == today.strftime("%Y-%m"):
            days_in_month = calendar.monthrange(today.year, today.month)[1]
            days_remaining = days_in_month - today.day + 1
            if days_remaining > 0:
                daily_allowance = max(0.0, budget - total) / days_remaining
            else:
                daily_allowance = 0.0
    else:
        budget_status = "normal"

    # ---- goals ------------------------------------------------------------
    goals = db.execute("SELECT * FROM goals ORDER BY id ASC").fetchall()

    return render_template(
        "index.html",
        expenses=expenses,
        total=total,
        budget=budget,
        budget_status=budget_status,
        chart_labels=chart_labels,
        chart_data=chart_data,
        available_months=available_months,
        selected_month=selected_month,
        selected_month_label=selected_month_label,
        goals=goals,
        daily_allowance=daily_allowance,
    )


@app.route("/add", methods=["POST"])
def add_expense():
    """Accept form data and insert a new expense row."""
    description = request.form.get("description", "").strip()
    category    = request.form.get("category", "").strip()
    amount      = request.form.get("amount", "").strip()

    # ---- basic validation ------------------------------------------------
    if not description or not category or not amount:
        flash("All fields are required.", "error")
        return redirect(url_for("index"))

    try:
        amount = float(amount)
    except ValueError:
        flash("Amount must be a valid number.", "error")
        return redirect(url_for("index"))

    # ---- insert -----------------------------------------------------------
    db = get_db()
    db.execute(
        "INSERT INTO expenses (date, description, category, amount) VALUES (?, ?, ?, ?)",
        (date.today().isoformat(), description, category, amount),
    )
    db.commit()
    flash("Expense added successfully!", "success")
    return redirect(url_for("index"))


@app.route("/delete/<int:expense_id>", methods=["POST"])
def delete_expense(expense_id):
    """Delete an expense by its ID."""
    db = get_db()
    result = db.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    db.commit()
    if result.rowcount:
        flash("Expense deleted.", "success")
    else:
        flash("Expense not found.", "error")
    return redirect(url_for("index"))


@app.route("/edit_expense/<int:expense_id>", methods=["POST"])
def edit_expense(expense_id):
    """Edit an existing expense."""
    category = request.form.get("category", "").strip()
    amount   = request.form.get("amount", "").strip()
    
    if not category or not amount:
        flash("Category and amount are required.", "error")
        return redirect(url_for("index"))

    try:
        amount = float(amount)
    except ValueError:
        flash("Amount must be a valid number.", "error")
        return redirect(url_for("index"))

    db = get_db()
    result = db.execute(
        "UPDATE expenses SET category = ?, amount = ? WHERE id = ?",
        (category, amount, expense_id)
    )
    db.commit()
    
    if result.rowcount:
        flash("Expense updated.", "success")
    else:
        flash("Expense not found.", "error")
        
    return redirect(url_for("index"))


@app.route("/set-budget", methods=["POST"])
def set_budget():
    """Set or update the monthly budget limit."""
    raw = request.form.get("budget", "").strip()
    if not raw:
        flash("Please enter a budget amount.", "error")
        return redirect(url_for("index"))

    try:
        budget = float(raw)
        if budget < 0:
            raise ValueError
    except ValueError:
        flash("Budget must be a positive number.", "error")
        return redirect(url_for("index"))

    db = get_db()
    db.execute(
        """
        INSERT INTO settings (key, value) VALUES ('monthly_budget', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(budget),),
    )
    db.commit()
    flash(f"Monthly budget set to ₹{budget:,.2f}", "success")
    return redirect(url_for("index"))


@app.route("/add_goal", methods=["POST"])
def add_goal():
    """Add a new savings goal."""
    goal_name = request.form.get("goal_name", "").strip()
    target_amount = request.form.get("target_amount", "").strip()

    if not goal_name or not target_amount:
        flash("Goal name and target are required.", "error")
        return redirect(url_for("index"))

    try:
        target_amount = float(target_amount)
    except ValueError:
        flash("Target amount must be a number.", "error")
        return redirect(url_for("index"))

    db = get_db()
    db.execute(
        "INSERT INTO goals (goal_name, target_amount, current_saved) VALUES (?, ?, 0)",
        (goal_name, target_amount),
    )
    db.commit()
    flash("Goal added successfully!", "success")
    return redirect(url_for("index"))


@app.route("/update_goal/<int:goal_id>", methods=["POST"])
def update_goal(goal_id):
    """Add amount to current saved for a goal."""
    add_amount = request.form.get("add_amount", "").strip()
    
    if not add_amount:
        return redirect(url_for("index"))

    try:
        add_amount = float(add_amount)
    except ValueError:
        flash("Amount must be a valid number.", "error")
        return redirect(url_for("index"))

    db = get_db()
    db.execute(
        "UPDATE goals SET current_saved = current_saved + ? WHERE id = ?",
        (add_amount, goal_id)
    )
    db.commit()
    flash("Goal updated successfully!", "success")
    return redirect(url_for("index"))


@app.route("/delete_goal/<int:goal_id>", methods=["POST"])
def delete_goal(goal_id):
    """Delete a goal."""
    db = get_db()
    db.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
    db.commit()
    flash("Goal deleted.", "success")
    return redirect(url_for("index"))


@app.route("/export")
def export_expenses():
    """Export all expenses to a downloadable CSV file."""
    db = get_db()
    expenses = db.execute(
        "SELECT * FROM expenses ORDER BY date DESC, id DESC"
    ).fetchall()

    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(["ID", "Date", "Description", "Category", "Amount"])
    for e in expenses:
        cw.writerow([e["id"], e["date"], e["description"], e["category"], f'{e["amount"]:.2f}'])

    output = si.getvalue()
    si.close()

    return Response(
        output,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment;filename=expenses.csv"}
    )

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app.run(debug=True, port=5001)
