import os
import sqlite3
from datetime import datetime
from dotenv import load_dotenv
from typing import Any, List, Tuple, Optional

load_dotenv()

db_path = os.getenv("DATABASE_PATH").strip()
if not db_path:
    raise ValueError("DATABASE_PATH environment variable is not set or is empty.")

class DatabaseRepository:
    def __init__(self, db_path: str = db_path):
        self.db_path = db_path
        self.create_tables()

    def _connect(self) -> sqlite3.Connection:
        """Create a connection to the SQLite database."""
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    def create_tables(self) -> None:
        """Create the necessary tables in the database."""
        conn = self._connect()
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
        conn.close()

    def get_all_clients(self) -> list[dict[str, Any]]:
        """Retrieve all clients from the database."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM clients")
        clients = [dict(client) for client in cursor.fetchall()]
        conn.close()
        return clients

    def get_client_by_phone(self, phone: str) -> Optional[dict[str, Any]]:
        """Retrieve a client by phone number."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM clients WHERE phone = ?", (phone,))
        client = cursor.fetchone()
        conn.close()
        return dict(client) if client else None

    def record_visit_by_phone(
        self,
        phone: str,
        name: str,
        services: str,
        total_amount: float,
        payment_method: str,
        visit_date: Optional[str] = None,
        email: Optional[str] = None,
        gender: Optional[str] = None,
        consent: int = 1,
        ) -> List[dict[str, int]]:
        """Automatically creates and updates a client by phone and records a visit."""
        timestamp = visit_date or datetime.now().isoformat()
        initial_status = "pending" if consent else "opted_out"

        conn = self._connect()
        cursor = conn.cursor()
        try:
            row = cursor.execute("SELECT id FROM clients WHERE phone = ?", (phone,)).fetchone()
            if row:
                client_id = row["id"]
                cursor.execute(
                    '''
                    UPDATE clients 
                    SET name = ?, 
                        email = COALESCE(?, email), 
                        gender = COALESCE(?, gender), 
                        consent = ?,
                        visit_count = visit_count + 1,
                        last_visit_at = ?
                    WHERE id = ?''',
                    (name, email, gender, consent, timestamp, client_id)
                )
            else:
                result = cursor.execute(
                    '''INSERT INTO clients (name, phone, email, gender, consent, visit_count, last_visit_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)''',
                    (name, phone, email, gender, consent, timestamp)
                )
                client_id = result.lastrowid

            visit_result = cursor.execute(
                '''INSERT INTO client_visits (client_id, visit_date, services, total_amount, payment_method, thank_you_status)
                VALUES (?, ?, ?, ?, ?, ?)''',
                (client_id, timestamp, services, total_amount, payment_method, initial_status)
            )
            return [{"client_id": client_id, "visit_id": visit_result.lastrowid}]
        finally:
            conn.commit()
            conn.close()

    def add_client_visit(self, client_id: int, visit_date: str, services: str, total_amount: float, payment_method: str) -> int:
        """Add a new client visit to the database."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO client_visits (client_id, visit_date, services, total_amount, payment_method) VALUES (?, ?, ?, ?, ?)",
            (client_id, visit_date, services, total_amount, payment_method)
        )
        conn.commit()
        visit_id = cursor.lastrowid
        conn.close()
        return visit_id

    def update_client_visit_thank_you_status(self, visit_id: int, status: str) -> None:
        """Update the thank you status of a client visit."""
        if status not in ('pending', 'sent'):
            raise ValueError("Invalid status. Must be 'pending' or 'sent'.")
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE client_visits SET thank_you_status = ? WHERE id = ?",
            (status, visit_id)
        )
        conn.commit()
        conn.close()

    def update_client_visit_count_and_last_visit(self, client_id: int, visit_date: str) -> None:
        """Update the visit count and last visit date of a client."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE clients SET visit_count = visit_count + 1, last_visit_at = ? WHERE id = ?",
            (visit_date, client_id)
        )
        conn.commit()
        conn.close()

    def get_individual_client_visits(self, client_id: int) -> list[dict[str, Any]]:
        """Retrieve all visits for a specific client."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM client_visits WHERE client_id = ?", (client_id,))
        visits = [dict(visit) for visit in cursor.fetchall()]
        conn.close()
        return visits

    def add_offer_message(self, client_id: int, message_text: str) -> int:
        """Add a new offer message for a client."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO offer_messages (client_id, message_text) VALUES (?, ?)",
            (client_id, message_text)
        )
        conn.commit()
        message_id = cursor.lastrowid
        conn.close()
        return message_id

    def get_pending_offer_messages(self) -> list[dict[str, Any]]:
        """Retrieve all pending offer messages."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM offer_messages WHERE approval_status = 'pending'")
        messages = [dict(message) for message in cursor.fetchall()]
        conn.close()
        return messages

    def update_offer_message_status(self, message_id: int, status: str) -> None:
        """Update the approval status of an offer message."""
        if status not in ('pending', 'approved', 'rejected'):
            raise ValueError("Invalid status. Must be 'pending', 'approved', or 'rejected'.")
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE offer_messages SET approval_status = ?, reviewed_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status, message_id)
        )
        conn.commit()
        conn.close()

    def get_campaign_canditates_with_visits(self, cutoff_date: str, max_visits_per_client: int = 3) -> list[dict[str, Any]]:
        """Retrieve clients who have visited less than max_visits_per_client since cutoff_date."""
        conn = self._connect()
        cursor = conn.cursor()
        rows = cursor.execute('''
            SELECT
                c.id AS client_id,
                c.name,
                c.phone,
                c.email,
                c.gender,
                c.visit_count,
                c.last_visit_at,
                v.visit_date,
                v.services,
                v.total_amount
            FROM clients c
            LEFT JOIN client_visits v ON c.id = v.client_id
            WHERE c.consent = 1
                AND c.last_visit_at <= ?
            ORDER BY c.id ASC, v.visit_date DESC
            ''',
            (cutoff_date, )
        ).fetchall()
        grouped: dict[int, dict[str, Any]] = {}
        for row in rows:
            cid = row["client_id"]
            if cid not in grouped:
                grouped[cid] = {
                    "client_id": cid,
                    "name": row["name"],
                    "phone": row["phone"],
                    "email": row["email"],
                    "gender": row["gender"],
                    "visit_count": row["visit_count"],
                    "last_visit_at": row["last_visit_at"],
                    "recent_visits": []
                }
            if row["visit_date"] and len(grouped[cid]["recent_visits"]) < max_visits_per_client:
                grouped[cid]["recent_visits"].append({
                    "visit_date": row["visit_date"],
                    "services": row["services"],
                    "total_amount": row["total_amount"]
                })

        candidates = list(grouped.values())
        conn.close()
        return candidates

    

if __name__ == "__main__":
    repo = DatabaseRepository()
    repo.create_tables()
    clients = repo.get_all_clients()
    candidates = repo.get_campaign_canditates_with_visits(cutoff_date="2026-12-01T00:00:00", max_visits_per_client=3)

    print(candidates)
    for candidate in candidates:
        print(candidate)

