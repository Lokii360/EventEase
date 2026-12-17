import os
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "eventease.db"


def get_db_connection(db_path: str | os.PathLike = DB_PATH) -> sqlite3.Connection:
    """Create a SQLite connection with row_factory and foreign keys enabled."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: str | os.PathLike = DB_PATH) -> None:
    """Initialize all database tables and seed realistic sample data if empty."""
    conn = get_db_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                event_date TEXT NOT NULL,
                location TEXT NOT NULL,
                description TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Planning',
                budget REAL NOT NULL DEFAULT 0.0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS guests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                email TEXT DEFAULT '',
                phone TEXT DEFAULT '',
                rsvp_status TEXT NOT NULL DEFAULT 'Invited',
                notes TEXT DEFAULT '',
                FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                due_date TEXT DEFAULT '',
                is_completed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS vendors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER,
                name TEXT NOT NULL,
                service_type TEXT NOT NULL,
                contact TEXT NOT NULL DEFAULT '',
                agreed_cost REAL NOT NULL DEFAULT 0.0,
                FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS expense_categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                color TEXT NOT NULL DEFAULT '#6366f1'
            );

            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL,
                category_id INTEGER NOT NULL,
                vendor_id INTEGER,
                description TEXT DEFAULT '',
                amount REAL NOT NULL,
                expense_date TEXT NOT NULL,
                FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE,
                FOREIGN KEY (category_id) REFERENCES expense_categories(id) ON DELETE RESTRICT,
                FOREIGN KEY (vendor_id) REFERENCES vendors(id) ON DELETE SET NULL
            );
            """
        )
        conn.commit()

        existing_events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        if existing_events == 0:
            _seed_sample_data(conn)
    finally:
        conn.close()


def _seed_sample_data(conn: sqlite3.Connection) -> None:
    """Populate realistic sample data so the dashboard looks rich out of the box."""
    categories = [
        ("Venue", "#4f46e5"),
        ("Catering", "#0ea5e9"),
        ("Decor & Florals", "#ec4899"),
        ("Photography & Video", "#f59e0b"),
        ("Entertainment & AV", "#10b981"),
        ("Invitations & Print", "#8b5cf6"),
        ("Logistics & Transport", "#64748b"),
    ]
    conn.executemany(
        "INSERT INTO expense_categories (name, color) VALUES (?, ?)",
        categories,
    )
    cat_map = {
        row["name"]: row["id"]
        for row in conn.execute("SELECT id, name FROM expense_categories").fetchall()
    }

    events = [
        (
            "Elena & Marcus Wedding Reception",
            "2027-02-14",
            "Grand Botanical Conservatory, Austin",
            "Evening garden reception with plated dinner, live string quartet, and floral arch installation.",
            "Planning",
            18000.00,
        ),
        (
            "TechPulse Annual Summit 2027",
            "2027-03-22",
            "Downtown Convention Center, Seattle",
            "Full-day developer conference with 3 breakout tracks, keynote AV setup, and networking lunch.",
            "Confirmed",
            12000.00,
        ),
        (
            "Mom's 60th Golden Jubilee",
            "2027-01-10",
            "The Rosewood Bistro, Chicago",
            "Intimate family dinner celebration with custom cake, slideshow tribute, and portrait photography.",
            "Confirmed",
            4500.00,
        ),
        (
            "Autumn Harvest Charity Gala",
            "2026-11-18",
            "Harborview Hall, Boston",
            "Annual fundraising dinner and silent auction supporting local youth arts programs.",
            "Completed",
            9500.00,
        ),
        (
            "Summer Rooftop Product Launch",
            "2027-05-08",
            "Skyline Terrace, New York",
            "Press preview and VIP cocktail evening for the Q2 hardware showcase.",
            "Draft",
            7500.00,
        ),
    ]
    conn.executemany(
        """
        INSERT INTO events (name, event_date, location, description, status, budget)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        events,
    )
    event_map = {
        row["name"]: row["id"]
        for row in conn.execute("SELECT id, name FROM events").fetchall()
    }

    wedding_id = event_map["Elena & Marcus Wedding Reception"]
    summit_id = event_map["TechPulse Annual Summit 2027"]
    jubilee_id = event_map["Mom's 60th Golden Jubilee"]
    gala_id = event_map["Autumn Harvest Charity Gala"]
    launch_id = event_map["Summer Rooftop Product Launch"]

    vendors = [
        (wedding_id, "Botanical Events Co.", "Venue", "events@botanicalaustin.com | (512) 555-0142", 6500.00),
        (wedding_id, "Saffron & Thyme Catering", "Catering", "chef@saffronthyme.com | (512) 555-0198", 5800.00),
        (wedding_id, "Lumiere Floral Studio", "Decor & Florals", "claire@lumiereflorals.com | (512) 555-0174", 2400.00),
        (summit_id, "Apex AV & Stage", "Entertainment & AV", "support@apexav.io | (206) 555-0119", 4800.00),
        (summit_id, "Cascade Gourmet Kitchen", "Catering", "bookings@cascadegourmet.com | (206) 555-0166", 5200.00),
        (jubilee_id, "Rosewood Private Dining", "Venue", "private@rosewoodchicago.com | (312) 555-0181", 2200.00),
        (jubilee_id, "Golden Hour Studios", "Photography & Video", "marco@goldenhour.studio | (312) 555-0133", 1400.00),
        (gala_id, "Harborview Hospitality", "Catering", "catering@harborviewboston.com | (617) 555-0155", 4900.00),
        (None, "Velvet Press Studio", "Invitations & Print", "orders@velvetpress.co | (415) 555-0120", 650.00),
    ]
    conn.executemany(
        """
        INSERT INTO vendors (event_id, name, service_type, contact, agreed_cost)
        VALUES (?, ?, ?, ?, ?)
        """,
        vendors,
    )
    vendor_map = {
        row["name"]: row["id"]
        for row in conn.execute("SELECT id, name FROM vendors").fetchall()
    }

    guests = [
        (wedding_id, "Sophia Alvarez", "sophia.alvarez@example.com", "(512) 555-0201", "Confirmed", "Vegetarian"),
        (wedding_id, "Liam O'Connor", "liam.oconnor@example.com", "(512) 555-0202", "Confirmed", "Table 1"),
        (wedding_id, "Priya Patel", "priya.patel@example.com", "(512) 555-0203", "Maybe", "Arriving from Dallas"),
        (wedding_id, "Noah Takahashi", "noah.t@example.com", "(512) 555-0204", "Invited", "Plus one pending"),
        (wedding_id, "Hannah Brooks", "hannah.b@example.com", "(512) 555-0205", "Declined", "Sent gift"),
        (summit_id, "Dr. Maya Lin", "maya.lin@techmail.org", "(206) 555-0301", "Confirmed", "Keynote speaker"),
        (summit_id, "Carlos Mendez", "cmendez@cloudops.io", "(206) 555-0302", "Confirmed", "Panelist"),
        (summit_id, "Avery Chen", "avery.chen@devlabs.co", "(206) 555-0303", "Confirmed", "VIP pass"),
        (summit_id, "Jordan Wright", "jwright@enterprise.net", "(206) 555-0304", "Invited", "Sponsor rep"),
        (jubilee_id, "Uncle Robert Vance", "robert.vance@example.com", "(312) 555-0401", "Confirmed", "Toast speaker"),
        (jubilee_id, "Cousin Chloe Kim", "chloe.kim@example.com", "(312) 555-0402", "Confirmed", "Gluten-free"),
        (jubilee_id, "David Miller", "dmiller@example.com", "(312) 555-0403", "Maybe", "Confirming flight"),
        (jubilee_id, "Evelyn Hart", "evelyn.h@example.com", "(312) 555-0404", "Confirmed", "Family table"),
        (gala_id, "Victoria Sterling", "v.sterling@philanthropy.org", "(617) 555-0501", "Confirmed", "Auction donor"),
        (gala_id, "Samuel Park", "spark@bostonarts.org", "(617) 555-0502", "Confirmed", "Board member"),
        (launch_id, "Taylor Reed", "treed@techreview.media", "(212) 555-0601", "Invited", "Press invite"),
        (launch_id, "Morgan Ellis", "mellis@ventures.vc", "(212) 555-0602", "Confirmed", "VIP guest"),
    ]
    conn.executemany(
        """
        INSERT INTO guests (event_id, name, email, phone, rsvp_status, notes)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        guests,
    )

    tasks = [
        (wedding_id, "Finalize conservatory seating chart", "2027-01-20", 0),
        (wedding_id, "Confirm floral centerpiece mockups", "2026-12-28", 0),
        (wedding_id, "Pay venue 50% booking deposit", "2026-11-15", 1),
        (wedding_id, "Send printed invitations", "2026-12-10", 1),
        (summit_id, "Test stage projector & wireless mics", "2027-03-10", 0),
        (summit_id, "Finalize conference attendee badges", "2026-12-15", 0),
        (summit_id, "Lock in keynote AV rider", "2026-12-01", 1),
        (jubilee_id, "Confirm birthday cake inscription", "2026-12-22", 0),
        (jubilee_id, "Collect family photos for tribute video", "2026-12-14", 0),
        (jubilee_id, "Book private dining room", "2026-10-30", 1),
        (gala_id, "Send thank-you notes to auction donors", "2026-11-28", 1),
        (launch_id, "Reserve Skyline Terrace rain backup", "2027-02-01", 0),
    ]
    conn.executemany(
        """
        INSERT INTO tasks (event_id, title, due_date, is_completed)
        VALUES (?, ?, ?, ?)
        """,
        tasks,
    )

    expenses = [
        (wedding_id, cat_map["Venue"], vendor_map["Botanical Events Co."], "Conservatory hall booking & security deposit", 6500.00, "2026-10-12"),
        (wedding_id, cat_map["Catering"], vendor_map["Saffron & Thyme Catering"], "50% catering deposit for 120 guests", 3900.00, "2026-11-05"),
        (wedding_id, cat_map["Decor & Florals"], vendor_map["Lumiere Floral Studio"], "Floral arch and table arrangement retainer", 2400.00, "2026-11-24"),
        (wedding_id, cat_map["Invitations & Print"], vendor_map["Velvet Press Studio"], "Letterpress invitation suite & RSVP cards", 650.00, "2026-12-02"),

        (summit_id, cat_map["Venue"], None, "Convention Center main auditorium & 3 rooms", 3200.00, "2026-10-20"),
        (summit_id, cat_map["Entertainment & AV"], vendor_map["Apex AV & Stage"], "Stage lighting, LED wall & recording crew", 4800.00, "2026-11-12"),
        (summit_id, cat_map["Catering"], vendor_map["Cascade Gourmet Kitchen"], "All-day coffee bar and networking lunch", 4250.00, "2026-12-01"),
        (summit_id, cat_map["Logistics & Transport"], None, "Speaker airport shuttles & signage freight", 600.00, "2026-12-09"),

        (jubilee_id, cat_map["Venue"], vendor_map["Rosewood Private Dining"], "Private dining suite deposit", 1100.00, "2026-11-01"),
        (jubilee_id, cat_map["Photography & Video"], vendor_map["Golden Hour Studios"], "3-hour event photography retainer", 750.00, "2026-11-18"),
        (jubilee_id, cat_map["Decor & Florals"], None, "Gold centerpieces, balloons & table runners", 300.00, "2026-12-06"),

        (gala_id, cat_map["Venue"], None, "Harborview Ballroom evening rental", 2800.00, "2026-10-05"),
        (gala_id, cat_map["Catering"], vendor_map["Harborview Hospitality"], "3-course banquet dinner service", 4900.00, "2026-11-10"),
        (gala_id, cat_map["Entertainment & AV"], None, "Live jazz trio & auction PA system", 1220.00, "2026-11-18"),

        (launch_id, cat_map["Venue"], None, "Rooftop hold fee", 850.00, "2026-12-11"),
    ]
    conn.executemany(
        """
        INSERT INTO expenses (event_id, category_id, vendor_id, description, amount, expense_date)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        expenses,
    )
    conn.commit()


if __name__ == "__main__":
    init_db()
    print(f"Database initialized at {DB_PATH}")
