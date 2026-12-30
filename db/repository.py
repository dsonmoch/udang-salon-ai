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
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS scheduler_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            enabled INTEGER NOT NULL DEFAULT 0,
            interval_minutes INTEGER NOT NULL DEFAULT 1440,
            inactive_days INTEGER NOT NULL DEFAULT 30,
            cutoff_date_override TEXT,
            cooldown_days INTEGER NOT NULL DEFAULT 14,
            max_visits_per_client INTEGER NOT NULL DEFAULT 3,
            last_run_at TEXT,
            last_run_summary TEXT,
            header_image_url TEXT,
            header_media_id TEXT,
            header_media_phone_id TEXT,
            header_media_uploaded_at TEXT,
            header_image_path TEXT
        )
        ''')
        # Safely migrate existing DBs created before header image columns existed.
        existing_cols = {
            row["name"]
            for row in cursor.execute("PRAGMA table_info(scheduler_settings)").fetchall()
        }
        for col_name in (
            "header_image_url",
            "header_media_id",
            "header_media_phone_id",
            "header_media_uploaded_at",
            "header_image_path",
        ):
            if col_name not in existing_cols:
                cursor.execute(
                    f"ALTER TABLE scheduler_settings ADD COLUMN {col_name} TEXT"
                )
        cursor.execute(
            "INSERT OR IGNORE INTO scheduler_settings (id) VALUES (1)"
        )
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

    def get_client_offer_history(self, client_id: int) -> list[dict[str, Any]]:
        """Retrieve all drafted and sent offer messages for a specific client."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM offer_messages WHERE client_id = ? ORDER BY created_at DESC, id DESC",
            (client_id,),
        )
        messages = [dict(message) for message in cursor.fetchall()]
        conn.close()
        return messages

    def get_pending_thank_you_visits(self) -> list[dict[str, Any]]:
        """Retrieve visits for opted-in clients that still need a thank-you message."""
        conn = self._connect()
        cursor = conn.cursor()
        rows = cursor.execute(
            '''
            SELECT
                v.id AS visit_id,
                v.client_id,
                c.name,
                c.phone,
                v.visit_date,
                v.services,
                v.total_amount,
                v.payment_method,
                v.thank_you_status
            FROM client_visits v
            JOIN clients c ON v.client_id = c.id
            WHERE v.thank_you_status = 'pending'
              AND c.consent = 1
            ORDER BY v.visit_date ASC
            '''
        ).fetchall()
        visits = [dict(row) for row in rows]
        conn.close()
        return visits

    def get_approved_unsent_offers(self) -> list[dict[str, Any]]:
        """Retrieve approved offer messages for opted-in clients that have not been sent yet."""
        conn = self._connect()
        cursor = conn.cursor()
        rows = cursor.execute(
            '''
            SELECT
                o.id AS message_id,
                o.client_id,
                c.name,
                c.phone,
                o.message_text,
                o.approval_status,
                o.created_at,
                o.reviewed_at
            FROM offer_messages o
            JOIN clients c ON o.client_id = c.id
            WHERE o.approval_status = 'approved'
              AND o.sent_at IS NULL
              AND c.consent = 1
            ORDER BY o.reviewed_at ASC, o.id ASC
            '''
        ).fetchall()
        offers = [dict(row) for row in rows]
        conn.close()
        return offers

    def mark_offer_message_sent(self, message_id: int) -> bool:
        """Mark an approved, unsent offer message as sent. Returns True if updated."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            UPDATE offer_messages
            SET sent_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND approval_status = 'approved'
              AND sent_at IS NULL
            ''',
            (message_id,),
        )
        updated = cursor.rowcount > 0
        conn.commit()
        conn.close()
        return updated

    def update_client_consent(self, client_id: int, consent: int) -> bool:
        """Update a client's promotional messaging consent (1 = opted in, 0 = opted out)."""
        if consent not in (0, 1):
            raise ValueError("Invalid consent value. Must be 0 or 1.")
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE clients SET consent = ? WHERE id = ?",
            (consent, client_id),
        )
        updated = cursor.rowcount > 0
        conn.commit()
        conn.close()
        return updated

    def get_all_visits(self) -> list[dict[str, Any]]:
        """Retrieve all visits joined with basic client info, newest first."""
        conn = self._connect()
        cursor = conn.cursor()
        rows = cursor.execute(
            '''
            SELECT
                v.id,
                v.client_id,
                c.name AS client_name,
                c.phone AS client_phone,
                c.gender AS client_gender,
                v.visit_date,
                v.services,
                v.total_amount,
                v.payment_method,
                v.thank_you_status
            FROM client_visits v
            JOIN clients c ON v.client_id = c.id
            ORDER BY v.visit_date DESC, v.id DESC
            '''
        ).fetchall()
        visits = [dict(row) for row in rows]
        conn.close()
        return visits

    def get_all_offer_messages(self) -> list[dict[str, Any]]:
        """Retrieve all offer messages joined with basic client info, newest first."""
        conn = self._connect()
        cursor = conn.cursor()
        rows = cursor.execute(
            '''
            SELECT
                o.id,
                o.client_id,
                c.name AS client_name,
                c.phone AS client_phone,
                o.message_text,
                o.approval_status,
                o.created_at,
                o.reviewed_at,
                o.sent_at
            FROM offer_messages o
            JOIN clients c ON o.client_id = c.id
            ORDER BY o.created_at DESC, o.id DESC
            '''
        ).fetchall()
        messages = [dict(row) for row in rows]
        conn.close()
        return messages

    def delete_client(self, client_id: int) -> bool:
        """Delete a client (and cascaded visits/offers) by ID. Returns True if deleted."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM clients WHERE id = ?", (client_id,))
        deleted = cursor.rowcount > 0
        conn.commit()
        conn.close()
        return deleted

    def delete_offer_message(self, message_id: int) -> bool:
        """Delete an offer message by ID. Returns True if deleted."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM offer_messages WHERE id = ?", (message_id,))
        deleted = cursor.rowcount > 0
        conn.commit()
        conn.close()
        return deleted

    def add_approved_offer_message(self, client_id: int, message_text: str) -> int:
        """Insert an auto-approved offer message (for automated scheduler runs)."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            INSERT INTO offer_messages (client_id, message_text, approval_status, reviewed_at)
            VALUES (?, ?, 'approved', CURRENT_TIMESTAMP)
            ''',
            (client_id, message_text),
        )
        conn.commit()
        message_id = cursor.lastrowid
        conn.close()
        return message_id

    def was_client_messaged_recently(self, client_id: int, cooldown_days: int) -> bool:
        """Return True if the client was sent an offer within the last cooldown_days."""
        if cooldown_days <= 0:
            return False
        conn = self._connect()
        cursor = conn.cursor()
        row = cursor.execute(
            '''
            SELECT 1 FROM offer_messages
            WHERE client_id = ?
              AND sent_at IS NOT NULL
              AND sent_at >= datetime('now', ?)
            LIMIT 1
            ''',
            (client_id, f"-{int(cooldown_days)} days"),
        ).fetchone()
        conn.close()
        return row is not None

    def get_scheduler_settings(self) -> dict[str, Any]:
        """Retrieve the persisted auto-campaign scheduler settings."""
        conn = self._connect()
        cursor = conn.cursor()
        row = cursor.execute("SELECT * FROM scheduler_settings WHERE id = 1").fetchone()
        conn.close()
        return dict(row) if row else {}

    def update_scheduler_settings(
        self,
        enabled: bool,
        interval_minutes: int,
        inactive_days: int,
        cutoff_date_override: Optional[str],
        cooldown_days: int,
        max_visits_per_client: int,
    ) -> dict[str, Any]:
        """Update and return the auto-campaign scheduler settings."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            UPDATE scheduler_settings
            SET enabled = ?,
                interval_minutes = ?,
                inactive_days = ?,
                cutoff_date_override = ?,
                cooldown_days = ?,
                max_visits_per_client = ?
            WHERE id = 1
            ''',
            (
                int(enabled),
                max(1, int(interval_minutes)),
                max(0, int(inactive_days)),
                cutoff_date_override or None,
                max(0, int(cooldown_days)),
                max(1, int(max_visits_per_client)),
            ),
        )
        conn.commit()
        conn.close()
        return self.get_scheduler_settings()

    def record_scheduler_run(self, summary: str) -> None:
        """Record the timestamp and summary of the latest scheduler execution."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            UPDATE scheduler_settings
            SET last_run_at = CURRENT_TIMESTAMP,
                last_run_summary = ?
            WHERE id = 1
            ''',
            (summary,),
        )
        conn.commit()
        conn.close()

    def save_header_media(
        self,
        image_path: str,
        media_id: Optional[str],
        phone_id: Optional[str],
    ) -> dict[str, Any]:
        """Persist the uploaded campaign header image path and Meta media ID."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            UPDATE scheduler_settings
            SET header_image_path = ?,
                header_media_id = ?,
                header_media_phone_id = ?,
                header_media_uploaded_at = CASE WHEN ? IS NOT NULL THEN CURRENT_TIMESTAMP ELSE NULL END
            WHERE id = 1
            ''',
            (image_path, media_id, phone_id, media_id),
        )
        conn.commit()
        conn.close()
        return self.get_scheduler_settings()

    def save_header_image_url(self, image_url: Optional[str]) -> dict[str, Any]:
        """Persist a default public URL for WhatsApp template image headers."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE scheduler_settings SET header_image_url = ? WHERE id = 1",
            ((image_url or "").strip() or None,),
        )
        conn.commit()
        conn.close()
        return self.get_scheduler_settings()

    def clear_header_media(self) -> dict[str, Any]:
        """Clear saved header image path, Meta media ID, and default URL."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            UPDATE scheduler_settings
            SET header_image_url = NULL,
                header_media_id = NULL,
                header_media_phone_id = NULL,
                header_media_uploaded_at = NULL,
                header_image_path = NULL
            WHERE id = 1
            '''
        )
        conn.commit()
        conn.close()
        return self.get_scheduler_settings()

    

if __name__ == "__main__":
    repo = DatabaseRepository()
    repo.create_tables()
    clients = repo.get_all_clients()
    candidates = repo.get_campaign_canditates_with_visits(cutoff_date="2026-12-01T00:00:00", max_visits_per_client=3)

    print(candidates)
    for candidate in candidates:
        print(candidate)

