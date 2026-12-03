from asyncio.windows_events import NULL
import sqlite3

def get_connection(db_path: str = "data/salon.db") -> sqlite3.Connection:
    """Create a connection to the SQLite database."""
    conn = sqlite3.connect(db_path)
    return conn

def create_tables(conn: sqlite3.Connection) -> None:
    """Create the necessary tables in the database."""
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS clients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        phone TEXT UNIQUE NOT NULL,
        email TEXT,
        gender TEXT,
        consent INTEGER NOT NULL DEFAULT 1,
        visit_count INTEGER NOT NULL DEFAULT 0,
        last_visit_at TEXT
    )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS client_visits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        client_id INTEGER NOT NULL,
        visit_date TEXT NOT NULL,
        services TEXT NOT NULL,
        total_amount REAL NOT NULL,
        payment_method TEXT NOT NULL,
        thank_you_status TEXT NOT NULL DEFAULT 'pending',
        FOREIGN KEY (client_id) REFERENCES clients (id) ON DELETE CASCADE
    )
    ''')
    conn.commit()

client_data = [
    ("Alice Johnson", "1234567890", "alice@example.com", "female", 1, 5, "2026-11-18T14:30:00"),
    ("Bob Johnson", "0987654321", "bob@example.com", "male", 1, 2, "2026-10-04T11:00:00"),
    ("Charlie Brown", "5555555555", NULL, "nonbinary", 0, 0, NULL),
    ("Taylor Kim", "1111111111", "taylor@example.com", NULL, 1, 8, "2026-12-01T16:15:00"),
    ("Riley Patel", "2222222222", "riley@example.com", "female", 1, 1, "2026-11-29T09:45:00")
]

visit_data = [
    ("1234567890", "2026-11-18", "Haircut, Blowout", 65.00, "card", "sent"),
    ("0987654321", "2026-10-04", "Haircut", 35.00, "cash", "sent"),
    ("1111111111", "2026-12-01", "Coloring, Haircut, Blowout", 180.00, "card", "pending"),
    ("2222222222", "2026-11-29", "Manicure", 45.00, "cash", "pending"),
]

def populate_sample_data(conn: sqlite3.Connection) -> None:
    """Populate the database with sample data."""
    cursor = conn.cursor()
    cursor.executemany('''
        INSERT INTO clients (name, phone, email, gender, consent, visit_count, last_visit_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    ''', client_data)

    client_ids = dict(cursor.execute("SELECT phone, id FROM clients"))
    cursor.executemany('''
        INSERT INTO client_visits
            (client_id, visit_date, services, total_amount, payment_method, thank_you_status)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', [
        (client_ids[phone], visit_date, services, total_amount, payment_method, thank_you_status)
        for phone, visit_date, services, total_amount, payment_method, thank_you_status in visit_data
    ])