import json
import sqlite3


def get_connection(db_path: str = "data/salon.db") -> sqlite3.Connection:
    """Create a connection to the SQLite database."""
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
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
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS offer_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        client_id INTEGER NOT NULL,
        message_text TEXT NOT NULL,
        approval_status TEXT NOT NULL DEFAULT 'pending'
            CHECK (approval_status IN ('pending', 'approved', 'rejected')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        reviewed_at TEXT,
        sent_at TEXT,
        CHECK (sent_at IS NULL OR approval_status = 'approved'),
        FOREIGN KEY (client_id) REFERENCES clients (id) ON DELETE CASCADE
    )
    ''')
    conn.commit()

SAMPLE_CLIENTS_AND_VISITS = [
    (
        "Rohan Daimary",
        "9854011223",
        "rohan.daimary@example.com",
        "male",
        1,
        [
            ("2026-08-15T11:30:00", ["Haircut", "Beard Trim"], 350.0, "UPI", "sent"),
            ("2026-09-22T15:10:00", ["Haircut", "Head Massage"], 550.0, "Cash", "sent"),
        ],
    ),
    (
        "Ananya Bora",
        "9864022334",
        "ananya.bora@example.com",
        "female",
        1,
        [
            ("2026-09-10T13:00:00", ["Hair Spa", "Threading"], 1150.0, "UPI", "sent"),
            ("2026-10-18T16:45:00", ["Facial", "Cleanup"], 1600.0, "UPI", "sent"),
            ("2026-11-25T12:20:00", ["Haircut", "Blow Dry"], 700.0, "Cash", "sent"),
        ],
    ),
    (
        "Bikash Nath",
        "9706033445",
        None,
        "male",
        1,
        [
            ("2026-07-28T10:15:00", ["Haircut"], 200.0, "Cash", "sent"),
        ],
    ),
    (
        "Meghali Goswami",
        "9954044556",
        "meghali.g@example.com",
        "female",
        0,  # Opted out of WhatsApp promotions
        [
            ("2026-08-05T14:00:00", ["Manicure", "Pedicure"], 1300.0, "UPI", "sent"),
        ],
    ),
    (
        "Debajit Kalita",
        "9101055667",
        "debajit.k@example.com",
        "male",
        1,
        [
            ("2026-12-02T17:00:00", ["Haircut", "Beard Trim", "Detan"], 750.0, "UPI", "pending"),
        ],
    ),
    (
        "Nandini Brahma",
        "8638066778",
        None,
        "female",
        1,
        [],  # Never visited yet
    ),
]

def populate_sample_data(conn: sqlite3.Connection) -> None:
    """Populate realistic clients and matching visits without duplicating on re-runs."""
    cursor = conn.cursor()

    for name, phone, email, gender, consent, visits in SAMPLE_CLIENTS_AND_VISITS:
        sorted_visits = sorted(visits, key=lambda v: v[0])
        visit_count = len(sorted_visits)
        last_visit_at = sorted_visits[-1][0] if sorted_visits else None

        cursor.execute(
            '''
            INSERT OR IGNORE INTO clients
                (name, phone, email, gender, consent, visit_count, last_visit_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ''',
            (name, phone, email, gender, consent, visit_count, last_visit_at),
        )

        row = cursor.execute("SELECT id FROM clients WHERE phone = ?", (phone,)).fetchone()
        if not row:
            continue
        client_id = row["id"]

        # Keep visit_count and last_visit_at synced even if client already existed
        cursor.execute(
            '''
            UPDATE clients
            SET visit_count = ?, last_visit_at = ?
            WHERE id = ?
            ''',
            (visit_count, last_visit_at, client_id),
        )

        existing_dates = {
            r["visit_date"]
            for r in cursor.execute(
                "SELECT visit_date FROM client_visits WHERE client_id = ?",
                (client_id,),
            ).fetchall()
        }

        for visit_date, services, total_amount, payment_method, thank_you_status in sorted_visits:
            if visit_date not in existing_dates:
                cursor.execute(
                    '''
                    INSERT INTO client_visits
                        (client_id, visit_date, services, total_amount, payment_method, thank_you_status)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ''',
                    (
                        client_id,
                        visit_date,
                        json.dumps(services),
                        total_amount,
                        payment_method,
                        thank_you_status,
                    ),
                )

    conn.commit()


if __name__ == "__main__":
    conn = get_connection()
    create_tables(conn)
    populate_sample_data(conn)
    conn.close()