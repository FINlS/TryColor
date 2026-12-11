from uuid import UUID

from psycopg import Connection


def create_account(db: Connection, email: str, password_hash: str) -> UUID | None:
    user = db.execute(
        "INSERT INTO public.users (email, password_hash) VALUES (%s, %s) ON CONFLICT (email) DO NOTHING RETURNING id",
        (email, password_hash),
    ).fetchone()
    if user is None:
        return None
    db.execute("INSERT INTO public.user_settings (user_id) VALUES (%s)", (user["id"],))
    return user["id"]


def find_account(db: Connection, email: str):
    return db.execute("SELECT id, password_hash FROM public.users WHERE email = %s", (email,)).fetchone()


def open_session(db: Connection, session_id: UUID, user_id: UUID, days: int) -> None:
    db.execute(
        "INSERT INTO public.auth_sessions (id, user_id, expires_at) VALUES (%s, %s, now() + make_interval(days => %s))",
        (session_id, user_id, days),
    )


def add_refresh_token(db: Connection, session_id: UUID, digest: bytes) -> None:
    db.execute("INSERT INTO public.refresh_tokens (token_hash, session_id) VALUES (%s, %s)", (digest, session_id))


def lock_refresh_session(db: Connection, digest: bytes):
    return db.execute(
        """SELECT s.id, s.user_id FROM public.refresh_tokens AS t
           JOIN public.auth_sessions AS s ON s.id = t.session_id
           WHERE t.token_hash = %s AND s.revoked_at IS NULL AND s.expires_at > clock_timestamp()
           FOR UPDATE OF s""",
        (digest,),
    ).fetchone()


def consume_refresh_token(db: Connection, digest: bytes) -> bool:
    return db.execute(
        "UPDATE public.refresh_tokens SET used_at = clock_timestamp() WHERE token_hash = %s AND used_at IS NULL",
        (digest,),
    ).rowcount == 1


def revoke_session(db: Connection, session_id: UUID) -> None:
    db.execute(
        "UPDATE public.auth_sessions SET revoked_at = clock_timestamp() WHERE id = %s AND revoked_at IS NULL",
        (session_id,),
    )


def active_session(db: Connection, user_id: UUID, session_id: UUID) -> bool:
    return db.execute(
        """SELECT 1 FROM public.auth_sessions
           WHERE id = %s AND user_id = %s AND revoked_at IS NULL AND expires_at > clock_timestamp()""",
        (session_id, user_id),
    ).fetchone() is not None


def get_settings(db: Connection, user_id: UUID):
    return db.execute(
        "SELECT theme, onboarding_complete FROM public.user_settings WHERE user_id = %s", (user_id,),
    ).fetchone()


def update_settings(db: Connection, user_id: UUID, theme: str | None, onboarding_complete: bool | None):
    return db.execute(
        """UPDATE public.user_settings SET theme = coalesce(%s, theme),
           onboarding_complete = coalesce(%s, onboarding_complete), updated_at = clock_timestamp()
           WHERE user_id = %s RETURNING theme, onboarding_complete""",
        (theme, onboarding_complete, user_id),
    ).fetchone()
