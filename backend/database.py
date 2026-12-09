from sqlalchemy import create_engine, text, inspect
from sqlalchemy.orm import declarative_base, sessionmaker
import os

from pathlib import Path

# Default SQLite file lives in the project root regardless of the working
# directory (as_posix keeps the URL valid on Windows).
_DEFAULT_DB = (Path(__file__).resolve().parent.parent / "mailgenie.db").as_posix()
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{_DEFAULT_DB}")
# Some hosts hand out legacy "postgres://" URLs, which SQLAlchemy 2 rejects.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql+psycopg2://" + DATABASE_URL[len("postgres://"):]

_IS_SQLITE = DATABASE_URL.startswith("sqlite")

engine = create_engine(
    DATABASE_URL,
    **({"connect_args": {"check_same_thread": False, "timeout": 15}} if _IS_SQLITE else {"pool_pre_ping": True})
)

if _IS_SQLITE:
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(conn, _):
        # WAL lets reads run during writes (sync/scheduler jobs); NORMAL is still crash-safe with WAL.
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA temp_store=MEMORY")
        cur.close()

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine
)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    Base.metadata.create_all(bind=engine)
    _migrate_add_missing_columns()
    _ensure_indexes()
    _backfill_owners()


# Composite indexes for the queries the app runs constantly (all rows are tenant-scoped by owner_email).
_INDEXES = [
    ("ix_emails_owner_created", "emails", "owner_email, created_at"),
    ("ix_emails_owner_status_sent", "emails", "owner_email, status, sent_at"),
    ("ix_emails_owner_status_updated", "emails", "owner_email, status_updated_at"),
    ("ix_emails_campaign", "emails", "campaign_id"),
    ("ix_emails_thread", "emails", "thread_id"),
    ("ix_emails_recipient", "emails", "owner_email, recipient_email"),
    ("ix_followups_owner_status", "followup_sequences", "owner_email, status, next_action_at"),
    ("ix_followups_source_email", "followup_sequences", "source_email_id"),
    ("ix_inbox_owner_received", "inbox_messages", "owner_email, received_at"),
    ("ix_inbox_owner_analysis", "inbox_messages", "owner_email, analysis_status"),
    ("ix_scheduled_owner_status", "scheduled_emails", "owner_email, status"),
]


def _ensure_indexes():
    """Idempotent: create_all() never adds indexes to tables that already exist."""
    existing = set(inspect(engine).get_table_names())
    with engine.begin() as conn:
        for name, table, cols in _INDEXES:
            if table in existing:
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({cols})"))


def _backfill_owners():
    """Idempotent. Rows created before multi-user support belonged to the one
    connected account; hand them to it. With several accounts (or none) there
    is no safe owner, so rows stay unowned and are invisible to everyone."""
    from backend.tenancy import legacy_owner_email

    db = SessionLocal()
    try:
        owner = legacy_owner_email(db)

        # Derivable owners first (no guessing needed).
        stmts = [
            # Accounts connected before AutoMail logins existed: the Gmail
            # address was the identity, so it stays the owner key.
            "UPDATE gmail_accounts SET owner_email = email WHERE owner_email IS NULL",
            "UPDATE emails SET owner_email = sender_email WHERE owner_email IS NULL AND sender_email IS NOT NULL",
            "UPDATE email_campaigns SET owner_email = (SELECT e.sender_email FROM emails e "
            "WHERE e.campaign_id = email_campaigns.id AND e.sender_email IS NOT NULL LIMIT 1) "
            "WHERE owner_email IS NULL",
            "UPDATE followup_sequences SET owner_email = (SELECT e.sender_email FROM emails e "
            "WHERE e.id = followup_sequences.source_email_id) "
            "WHERE owner_email IS NULL AND source_email_id IS NOT NULL",
        ]
        for sql in stmts:
            db.execute(text(sql))
        # Link Gmail connections to the user row that owns them (idempotent).
        db.execute(text(
            "UPDATE gmail_accounts SET user_id = (SELECT u.id FROM user_accounts u "
            "WHERE u.email = gmail_accounts.owner_email) "
            "WHERE user_id IS NULL AND owner_email IS NOT NULL"))

        if owner:
            for table in ("email_campaigns", "scheduled_emails", "followup_sequences"):
                db.execute(text(f"UPDATE {table} SET owner_email = :o WHERE owner_email IS NULL"), {"o": owner})
            db.execute(text("UPDATE emails SET sender_email = :o WHERE sender_email IS NULL"), {"o": owner})
            db.execute(text("UPDATE emails SET owner_email = :o WHERE owner_email IS NULL"), {"o": owner})
        db.commit()
    except Exception as exc:  # never block startup on a backfill
        db.rollback()
        print(f"[startup] owner backfill skipped: {exc}")
    finally:
        db.close()


def _migrate_add_missing_columns():
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    tables_and_columns = {
        "emails": {
            "cc": "VARCHAR(1000)",
            "bcc": "VARCHAR(1000)",
            "attachment_names": "TEXT",
            "thread_id": "VARCHAR(255)",
            "replied_at": "DATETIME",
            "bounced_at": "DATETIME",
            "bounce_reason": "TEXT",
            "tracked_at": "DATETIME",
            "sender_email": "VARCHAR(255)",
            "delivered_at": "DATETIME",
            "delivered_source": "VARCHAR(30)",
            "opened_at": "DATETIME",
            "opened_source": "VARCHAR(30)",
            "replied_source": "VARCHAR(30)",
            "replied_message_id": "VARCHAR(255)",
            "open_tracking": "BOOLEAN DEFAULT 0",
            "track_token": "VARCHAR(64)",
            "status_updated_at": "DATETIME",
            "owner_email": "VARCHAR(255)"
        },
        "followup_sequences": {
            "first_followup_at": "DATETIME",
            "owner_email": "VARCHAR(255)"
        },
        "email_campaigns": {
            "owner_email": "VARCHAR(255)"
        },
        "gmail_accounts": {
            "display_name": "VARCHAR(255)",
            "picture_url": "TEXT",
            "owner_email": "VARCHAR(255)",
            "user_id": "INTEGER"
        },
        "user_accounts": {
            "picture_url": "TEXT"
        },
        "inbox_messages": {
            "analysis_claimed_at": "DATETIME"
        },
        "smartreach_campaigns": {
            "attachments": "TEXT"
        },
        "scheduled_emails": {
            "enable_followup": "BOOLEAN",
            "followup_max": "INTEGER",
            "followup_wait_hours": "INTEGER",
            "followup_interval_hours": "INTEGER",
            "owner_email": "VARCHAR(255)"
        }
    }

    with engine.connect() as conn:
        for table_name, new_cols in tables_and_columns.items():
            if table_name not in existing_tables:
                continue

            existing_cols = {col["name"] for col in inspector.get_columns(table_name)}

            for col_name, col_type in new_cols.items():
                if col_name not in existing_cols:
                    conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}"))
        for table_name in ("emails", "email_campaigns", "scheduled_emails", "followup_sequences", "gmail_accounts"):
            if table_name in existing_tables:
                unique = "UNIQUE " if table_name == "gmail_accounts" else ""
                conn.execute(text(
                    f"CREATE {unique}INDEX IF NOT EXISTS ix_{table_name}_owner_email ON {table_name} (owner_email)"))
        conn.commit()
