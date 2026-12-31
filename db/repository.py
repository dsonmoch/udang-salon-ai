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
            header_image_path TEXT,
            offer_mode TEXT NOT NULL DEFAULT 'template',
            offer_wa_template_name TEXT,
            offer_wa_template_lang TEXT NOT NULL DEFAULT 'en',
            offer_use_ai INTEGER NOT NULL DEFAULT 1,
            offer_system_prompt TEXT,
            offer_fallback_message TEXT,
            thank_you_enabled INTEGER NOT NULL DEFAULT 0,
            thank_you_delay_minutes INTEGER NOT NULL DEFAULT 45,
            thank_you_check_interval_minutes INTEGER NOT NULL DEFAULT 5,
            thank_you_new_clients_only INTEGER NOT NULL DEFAULT 0,
            thank_you_message_template TEXT,
            thank_you_wa_template_name TEXT,
            thank_you_wa_template_lang TEXT NOT NULL DEFAULT 'en',
            thank_you_google_review_url TEXT,
            thank_you_instagram_url TEXT,
            thank_you_last_run_at TEXT,
            thank_you_last_run_summary TEXT
        )
        ''')
        # Safely migrate existing DBs created before newer scheduler/message columns existed.
        existing_cols = {
            row["name"]
            for row in cursor.execute("PRAGMA table_info(scheduler_settings)").fetchall()
        }
        migrations = [
            ("header_image_url", "TEXT"),
            ("header_media_id", "TEXT"),
            ("header_media_phone_id", "TEXT"),
            ("header_media_uploaded_at", "TEXT"),
            ("header_image_path", "TEXT"),
            ("offer_mode", "TEXT NOT NULL DEFAULT 'template'"),
            ("offer_wa_template_name", "TEXT"),
            ("offer_wa_template_lang", "TEXT NOT NULL DEFAULT 'en'"),
            ("offer_use_ai", "INTEGER NOT NULL DEFAULT 1"),
            ("offer_system_prompt", "TEXT"),
            ("offer_fallback_message", "TEXT"),
            ("thank_you_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("thank_you_delay_minutes", "INTEGER NOT NULL DEFAULT 45"),
            ("thank_you_check_interval_minutes", "INTEGER NOT NULL DEFAULT 5"),
            ("thank_you_new_clients_only", "INTEGER NOT NULL DEFAULT 0"),
            ("thank_you_message_template", "TEXT"),
            ("thank_you_wa_template_name", "TEXT"),
            ("thank_you_wa_template_lang", "TEXT NOT NULL DEFAULT 'en'"),
            ("thank_you_google_review_url", "TEXT"),
            ("thank_you_instagram_url", "TEXT"),
            ("thank_you_last_run_at", "TEXT"),
            ("thank_you_last_run_summary", "TEXT"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                cursor.execute(
                    f"ALTER TABLE scheduler_settings ADD COLUMN {col_name} {col_def}"
                )
        cursor.execute(
            "INSERT OR IGNORE INTO scheduler_settings (id) VALUES (1)"
        )
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS promo_offers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            discount_label TEXT,
            description TEXT NOT NULL,
            banner_image_url TEXT,
            banner_image_path TEXT,
            banner_media_id TEXT,
            banner_media_phone_id TEXT,
            banner_media_uploaded_at TEXT,
            expires_at TEXT,
            interval_minutes INTEGER NOT NULL DEFAULT 1440,
            cooldown_days INTEGER NOT NULL DEFAULT 14,
            inactive_days INTEGER NOT NULL DEFAULT 0,
            use_ai INTEGER NOT NULL DEFAULT 1,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_run_at TEXT,
            last_run_summary TEXT
        )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS promo_offer_sends (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            offer_id INTEGER NOT NULL,
            client_id INTEGER NOT NULL,
            sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (offer_id) REFERENCES promo_offers (id) ON DELETE CASCADE,
            FOREIGN KEY (client_id) REFERENCES clients (id) ON DELETE CASCADE
        )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS admin_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS admin_sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES admin_users (id) ON DELETE CASCADE
        )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS knowledge_documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            file_type TEXT NOT NULL,
            file_path TEXT NOT NULL,
            file_size INTEGER NOT NULL DEFAULT 0,
            chunk_count INTEGER NOT NULL DEFAULT 0,
            uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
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
        offer_mode: Optional[str] = None,
        offer_wa_template_name: Optional[str] = None,
        offer_wa_template_lang: Optional[str] = None,
        offer_use_ai: Optional[bool] = None,
        offer_system_prompt: Optional[str] = None,
        offer_fallback_message: Optional[str] = None,
    ) -> dict[str, Any]:
        """Update and return the auto-campaign offer scheduler settings."""
        conn = self._connect()
        cursor = conn.cursor()
        fields = [
            "enabled = ?",
            "interval_minutes = ?",
            "inactive_days = ?",
            "cutoff_date_override = ?",
            "cooldown_days = ?",
            "max_visits_per_client = ?",
        ]
        params: list[Any] = [
            int(enabled),
            max(1, int(interval_minutes)),
            max(0, int(inactive_days)),
            cutoff_date_override or None,
            max(0, int(cooldown_days)),
            max(1, int(max_visits_per_client)),
        ]
        if offer_mode is not None:
            mode = "text" if offer_mode.lower() == "text" else "template"
            fields.append("offer_mode = ?")
            params.append(mode)
        if offer_wa_template_name is not None:
            fields.append("offer_wa_template_name = ?")
            params.append(offer_wa_template_name.strip() or None)
        if offer_wa_template_lang is not None:
            fields.append("offer_wa_template_lang = ?")
            params.append(offer_wa_template_lang.strip() or "en")
        if offer_use_ai is not None:
            fields.append("offer_use_ai = ?")
            params.append(int(offer_use_ai))
        if offer_system_prompt is not None:
            fields.append("offer_system_prompt = ?")
            params.append(offer_system_prompt.strip() or None)
        if offer_fallback_message is not None:
            fields.append("offer_fallback_message = ?")
            params.append(offer_fallback_message.strip() or None)

        cursor.execute(
            f"UPDATE scheduler_settings SET {', '.join(fields)} WHERE id = 1",
            params,
        )
        conn.commit()
        conn.close()
        return self.get_scheduler_settings()

    def update_thank_you_settings(
        self,
        thank_you_enabled: bool,
        thank_you_delay_minutes: int,
        thank_you_check_interval_minutes: int,
        thank_you_new_clients_only: bool,
        thank_you_message_template: Optional[str],
        thank_you_wa_template_name: Optional[str],
        thank_you_wa_template_lang: Optional[str],
        thank_you_google_review_url: Optional[str],
        thank_you_instagram_url: Optional[str],
    ) -> dict[str, Any]:
        """Update and return the post-visit / new-client thank-you automation settings."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            UPDATE scheduler_settings
            SET thank_you_enabled = ?,
                thank_you_delay_minutes = ?,
                thank_you_check_interval_minutes = ?,
                thank_you_new_clients_only = ?,
                thank_you_message_template = ?,
                thank_you_wa_template_name = ?,
                thank_you_wa_template_lang = ?,
                thank_you_google_review_url = ?,
                thank_you_instagram_url = ?
            WHERE id = 1
            ''',
            (
                int(thank_you_enabled),
                max(0, int(thank_you_delay_minutes)),
                max(1, int(thank_you_check_interval_minutes)),
                int(thank_you_new_clients_only),
                (thank_you_message_template or "").strip() or None,
                (thank_you_wa_template_name or "").strip() or None,
                (thank_you_wa_template_lang or "").strip() or "en",
                (thank_you_google_review_url or "").strip() or None,
                (thank_you_instagram_url or "").strip() or None,
            ),
        )
        conn.commit()
        conn.close()
        return self.get_scheduler_settings()

    def get_due_thank_you_visits(
        self,
        delay_minutes: int,
        new_clients_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Retrieve pending opted-in visits eligible for automated thank-you messages."""
        from datetime import timedelta

        conn = self._connect()
        cursor = conn.cursor()
        query = '''
            SELECT
                v.id AS visit_id,
                v.client_id,
                c.name,
                c.phone,
                c.visit_count,
                v.visit_date,
                v.services,
                v.total_amount,
                v.payment_method,
                v.thank_you_status
            FROM client_visits v
            JOIN clients c ON v.client_id = c.id
            WHERE v.thank_you_status = 'pending'
              AND c.consent = 1
        '''
        if new_clients_only:
            query += " AND c.visit_count = 1"
        query += " ORDER BY v.visit_date ASC"
        rows = [dict(row) for row in cursor.execute(query).fetchall()]
        conn.close()

        cutoff = datetime.now() - timedelta(minutes=max(0, int(delay_minutes)))
        due: list[dict[str, Any]] = []
        for row in rows:
            raw_date = str(row.get("visit_date") or "").strip()
            if not raw_date:
                continue
            try:
                visit_dt = datetime.fromisoformat(raw_date.replace("Z", ""))
            except ValueError:
                continue
            if visit_dt <= cutoff:
                due.append(row)
        return due

    def record_thank_you_run(self, summary: str) -> None:
        """Record the timestamp and summary of the latest thank-you scheduler execution."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            UPDATE scheduler_settings
            SET thank_you_last_run_at = CURRENT_TIMESTAMP,
                thank_you_last_run_summary = ?
            WHERE id = 1
            ''',
            (summary,),
        )
        conn.commit()
        conn.close()

    def set_scheduler_enabled(self, job_type: str, enabled: bool) -> dict[str, Any]:
        """Enable or stop a specific scheduler ('offer' or 'thank_you')."""
        conn = self._connect()
        cursor = conn.cursor()
        if job_type == "offer":
            cursor.execute("UPDATE scheduler_settings SET enabled = ? WHERE id = 1", (int(enabled),))
        elif job_type == "thank_you":
            cursor.execute("UPDATE scheduler_settings SET thank_you_enabled = ? WHERE id = 1", (int(enabled),))
        else:
            conn.close()
            raise ValueError(f"Unknown scheduler job type: {job_type}")
        conn.commit()
        conn.close()
        return self.get_scheduler_settings()

    def reset_scheduler_job(self, job_type: str) -> dict[str, Any]:
        """Stop and reset a scheduler's config and run history back to defaults."""
        conn = self._connect()
        cursor = conn.cursor()
        if job_type == "offer":
            cursor.execute(
                '''
                UPDATE scheduler_settings
                SET enabled = 0,
                    interval_minutes = 1440,
                    inactive_days = 30,
                    cutoff_date_override = NULL,
                    cooldown_days = 14,
                    max_visits_per_client = 3,
                    last_run_at = NULL,
                    last_run_summary = NULL
                WHERE id = 1
                '''
            )
        elif job_type == "thank_you":
            cursor.execute(
                '''
                UPDATE scheduler_settings
                SET thank_you_enabled = 0,
                    thank_you_delay_minutes = 45,
                    thank_you_check_interval_minutes = 5,
                    thank_you_new_clients_only = 0,
                    thank_you_last_run_at = NULL,
                    thank_you_last_run_summary = NULL
                WHERE id = 1
                '''
            )
        else:
            conn.close()
            raise ValueError(f"Unknown scheduler job type: {job_type}")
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

    @staticmethod
    def _is_offer_expired(expires_at: Optional[str]) -> bool:
        if not expires_at:
            return False
        try:
            exp_dt = datetime.fromisoformat(str(expires_at).strip().replace("Z", ""))
        except ValueError:
            return False
        return exp_dt <= datetime.now()

    def create_promo_offer(
        self,
        title: str,
        description: str,
        discount_label: Optional[str] = None,
        banner_image_url: Optional[str] = None,
        expires_at: Optional[str] = None,
        interval_minutes: int = 1440,
        cooldown_days: int = 14,
        inactive_days: int = 0,
        use_ai: bool = True,
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Create a promotional offer and return the stored offer record."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            INSERT INTO promo_offers (
                title, discount_label, description, banner_image_url,
                expires_at, interval_minutes, cooldown_days, inactive_days,
                use_ai, enabled
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (
                title.strip(),
                (discount_label or "").strip() or None,
                description.strip(),
                (banner_image_url or "").strip() or None,
                (expires_at or "").strip() or None,
                max(1, int(interval_minutes)),
                max(0, int(cooldown_days)),
                max(0, int(inactive_days)),
                int(use_ai),
                int(enabled),
            ),
        )
        offer_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return self.get_promo_offer(offer_id) or {}

    def get_all_promo_offers(self) -> list[dict[str, Any]]:
        """Retrieve all promo offers with computed expiry status and send counts."""
        conn = self._connect()
        cursor = conn.cursor()
        rows = cursor.execute(
            '''
            SELECT
                p.*,
                (SELECT COUNT(*) FROM promo_offer_sends s WHERE s.offer_id = p.id) AS send_count
            FROM promo_offers p
            ORDER BY p.id DESC
            '''
        ).fetchall()
        conn.close()
        offers = []
        for row in rows:
            item = dict(row)
            item["is_expired"] = self._is_offer_expired(item.get("expires_at"))
            offers.append(item)
        return offers

    def get_promo_offer(self, offer_id: int) -> Optional[dict[str, Any]]:
        """Retrieve a single promo offer by ID."""
        conn = self._connect()
        cursor = conn.cursor()
        row = cursor.execute(
            '''
            SELECT
                p.*,
                (SELECT COUNT(*) FROM promo_offer_sends s WHERE s.offer_id = p.id) AS send_count
            FROM promo_offers p
            WHERE p.id = ?
            ''',
            (offer_id,),
        ).fetchone()
        conn.close()
        if not row:
            return None
        item = dict(row)
        item["is_expired"] = self._is_offer_expired(item.get("expires_at"))
        return item

    def get_active_promo_offers(self) -> list[dict[str, Any]]:
        """Retrieve enabled, non-expired promo offers for WhatsApp support & display."""
        return [
            offer
            for offer in self.get_all_promo_offers()
            if offer.get("enabled") and not offer.get("is_expired")
        ]

    def update_promo_offer_banner(
        self,
        offer_id: int,
        banner_image_path: Optional[str],
        banner_media_id: Optional[str],
        banner_media_phone_id: Optional[str],
    ) -> Optional[dict[str, Any]]:
        """Persist the uploaded banner path and Meta media ID for a promo offer."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            UPDATE promo_offers
            SET banner_image_path = ?,
                banner_media_id = ?,
                banner_media_phone_id = ?,
                banner_media_uploaded_at = CASE WHEN ? IS NOT NULL THEN CURRENT_TIMESTAMP ELSE NULL END
            WHERE id = ?
            ''',
            (banner_image_path, banner_media_id, banner_media_phone_id, banner_media_id, offer_id),
        )
        conn.commit()
        conn.close()
        return self.get_promo_offer(offer_id)

    def set_promo_offer_enabled(self, offer_id: int, enabled: bool) -> Optional[dict[str, Any]]:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE promo_offers SET enabled = ? WHERE id = ?",
            (int(enabled), offer_id),
        )
        conn.commit()
        conn.close()
        return self.get_promo_offer(offer_id)

    def delete_promo_offer(self, offer_id: int) -> Optional[dict[str, Any]]:
        """Delete a promo offer by ID and return the deleted record (or None)."""
        existing = self.get_promo_offer(offer_id)
        if not existing:
            return None
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM promo_offers WHERE id = ?", (offer_id,))
        conn.commit()
        conn.close()
        return existing

    def record_promo_offer_send(self, offer_id: int, client_id: int) -> None:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO promo_offer_sends (offer_id, client_id) VALUES (?, ?)",
            (offer_id, client_id),
        )
        conn.commit()
        conn.close()

    def was_client_sent_promo_offer(
        self,
        offer_id: int,
        client_id: int,
        cooldown_days: int,
    ) -> bool:
        """Return True if this offer was already sent to the client within cooldown_days."""
        conn = self._connect()
        cursor = conn.cursor()
        if cooldown_days <= 0:
            row = cursor.execute(
                "SELECT 1 FROM promo_offer_sends WHERE offer_id = ? AND client_id = ? LIMIT 1",
                (offer_id, client_id),
            ).fetchone()
        else:
            row = cursor.execute(
                '''
                SELECT 1 FROM promo_offer_sends
                WHERE offer_id = ?
                  AND client_id = ?
                  AND sent_at >= datetime('now', ?)
                LIMIT 1
                ''',
                (offer_id, client_id, f"-{int(cooldown_days)} days"),
            ).fetchone()
        conn.close()
        return row is not None

    def record_promo_offer_run(self, offer_id: int, summary: str) -> None:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            UPDATE promo_offers
            SET last_run_at = CURRENT_TIMESTAMP,
                last_run_summary = ?
            WHERE id = ?
            ''',
            (summary, offer_id),
        )
        conn.commit()
        conn.close()

    def get_opted_in_clients_with_visits(
        self,
        inactive_days: int = 0,
        max_visits_per_client: int = 3,
    ) -> list[dict[str, Any]]:
        """Retrieve opted-in clients (optionally inactive >= inactive_days) with recent visits."""
        from datetime import timedelta

        if inactive_days > 0:
            cutoff = (datetime.now() - timedelta(days=int(inactive_days))).isoformat(
                timespec="seconds"
            )
            return self.get_campaign_canditates_with_visits(
                cutoff_date=cutoff,
                max_visits_per_client=max_visits_per_client,
            )

        conn = self._connect()
        cursor = conn.cursor()
        rows = cursor.execute(
            '''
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
            ORDER BY c.id ASC, v.visit_date DESC
            '''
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
                    "recent_visits": [],
                }
            if row["visit_date"] and len(grouped[cid]["recent_visits"]) < max_visits_per_client:
                grouped[cid]["recent_visits"].append(
                    {
                        "visit_date": row["visit_date"],
                        "services": row["services"],
                        "total_amount": row["total_amount"],
                    }
                )
        conn.close()
        return list(grouped.values())

    def has_admin_user(self) -> bool:
        conn = self._connect()
        cursor = conn.cursor()
        row = cursor.execute("SELECT 1 FROM admin_users LIMIT 1").fetchone()
        conn.close()
        return row is not None

    def create_admin_user(self, username: str, password_hash: str) -> dict[str, Any]:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO admin_users (username, password_hash) VALUES (?, ?)",
            (username.strip().lower(), password_hash),
        )
        user_id = cursor.lastrowid
        conn.commit()
        row = cursor.execute(
            "SELECT id, username, created_at FROM admin_users WHERE id = ?",
            (user_id,),
        ).fetchone()
        conn.close()
        return dict(row) if row else {}

    def get_admin_by_username(self, username: str) -> Optional[dict[str, Any]]:
        conn = self._connect()
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT * FROM admin_users WHERE username = ?",
            (username.strip().lower(),),
        ).fetchone()
        conn.close()
        return dict(row) if row else None

    def get_admin_by_id(self, user_id: int) -> Optional[dict[str, Any]]:
        conn = self._connect()
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT * FROM admin_users WHERE id = ?",
            (user_id,),
        ).fetchone()
        conn.close()
        return dict(row) if row else None

    def update_admin_password(self, user_id: int, password_hash: str) -> None:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE admin_users SET password_hash = ? WHERE id = ?",
            (password_hash, user_id),
        )
        conn.commit()
        conn.close()

    def create_admin_session(self, token_hash: str, user_id: int, expires_at: str) -> None:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM admin_sessions WHERE expires_at <= ?",
            (datetime.utcnow().isoformat(timespec="seconds"),),
        )
        cursor.execute(
            "INSERT INTO admin_sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (token_hash, user_id, expires_at),
        )
        conn.commit()
        conn.close()

    def get_admin_by_session_hash(self, token_hash: str) -> Optional[dict[str, Any]]:
        conn = self._connect()
        cursor = conn.cursor()
        row = cursor.execute(
            '''
            SELECT u.id, u.username, s.expires_at
            FROM admin_sessions s
            JOIN admin_users u ON s.user_id = u.id
            WHERE s.token_hash = ?
            ''',
            (token_hash,),
        ).fetchone()
        conn.close()
        if not row:
            return None
        try:
            exp_dt = datetime.fromisoformat(str(row["expires_at"]))
        except ValueError:
            return None
        if exp_dt <= datetime.utcnow():
            self.delete_admin_session(token_hash)
            return None
        return {"id": row["id"], "username": row["username"], "expires_at": row["expires_at"]}

    def delete_admin_session(self, token_hash: str) -> None:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (token_hash,))
        conn.commit()
        conn.close()

    def delete_user_sessions(self, user_id: int, keep_token_hash: Optional[str] = None) -> None:
        conn = self._connect()
        cursor = conn.cursor()
        if keep_token_hash:
            cursor.execute(
                "DELETE FROM admin_sessions WHERE user_id = ? AND token_hash != ?",
                (user_id, keep_token_hash),
            )
        else:
            cursor.execute("DELETE FROM admin_sessions WHERE user_id = ?", (user_id,))
        conn.commit()
        conn.close()

    def add_knowledge_document(
        self,
        filename: str,
        file_type: str,
        file_path: str,
        file_size: int,
        chunk_count: int = 0,
    ) -> dict[str, Any]:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            '''
            INSERT INTO knowledge_documents (filename, file_type, file_path, file_size, chunk_count)
            VALUES (?, ?, ?, ?, ?)
            ''',
            (filename, file_type, file_path, int(file_size), int(chunk_count)),
        )
        doc_id = cursor.lastrowid
        conn.commit()
        row = cursor.execute(
            "SELECT * FROM knowledge_documents WHERE id = ?",
            (doc_id,),
        ).fetchone()
        conn.close()
        return dict(row) if row else {}

    def update_knowledge_document_chunks(self, doc_id: int, chunk_count: int) -> None:
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE knowledge_documents SET chunk_count = ? WHERE id = ?",
            (int(chunk_count), doc_id),
        )
        conn.commit()
        conn.close()

    def get_all_knowledge_documents(self) -> list[dict[str, Any]]:
        conn = self._connect()
        cursor = conn.cursor()
        rows = cursor.execute(
            "SELECT * FROM knowledge_documents ORDER BY id DESC"
        ).fetchall()
        conn.close()
        return [dict(row) for row in rows]

    def get_knowledge_document(self, doc_id: int) -> Optional[dict[str, Any]]:
        conn = self._connect()
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT * FROM knowledge_documents WHERE id = ?",
            (doc_id,),
        ).fetchone()
        conn.close()
        return dict(row) if row else None

    def delete_knowledge_document(self, doc_id: int) -> Optional[dict[str, Any]]:
        existing = self.get_knowledge_document(doc_id)
        if not existing:
            return None
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM knowledge_documents WHERE id = ?", (doc_id,))
        conn.commit()
        conn.close()
        return existing


if __name__ == "__main__":
    repo = DatabaseRepository()
    repo.create_tables()
    clients = repo.get_all_clients()
    candidates = repo.get_campaign_canditates_with_visits(cutoff_date="2026-12-01T00:00:00", max_visits_per_client=3)

    print(candidates)
    for candidate in candidates:
        print(candidate)

