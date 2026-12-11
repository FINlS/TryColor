from uuid import UUID

from psycopg import Connection


def telegram_owner(db: Connection, telegram_id: int, *, create_if_missing: bool = False) -> UUID | None:
    existing = db.execute("SELECT id FROM public.users WHERE telegram_user_id = %s", (telegram_id,)).fetchone()
    if existing is not None:
        return existing["id"]
    if not create_if_missing:
        return None
    row = db.execute(
        """INSERT INTO public.users (telegram_user_id) VALUES (%s)
           ON CONFLICT (telegram_user_id) DO UPDATE SET telegram_user_id = EXCLUDED.telegram_user_id
           RETURNING id""",
        (telegram_id,),
    ).fetchone()
    db.execute("INSERT INTO public.user_settings (user_id) VALUES (%s) ON CONFLICT DO NOTHING", (row["id"],))
    return row["id"]


def create(db: Connection, owner: UUID, name: str):
    return db.execute(
        "INSERT INTO public.projects (user_id, name) VALUES (%s, %s) RETURNING id, name",
        (owner, name),
    ).fetchone()


def list_projects(db: Connection, owner: UUID, limit: int, offset: int):
    return db.execute(
        """SELECT id, name FROM public.projects WHERE user_id = %s
           ORDER BY updated_at DESC, id DESC LIMIT %s OFFSET %s""",
        (owner, limit, offset),
    ).fetchall()


def get(db: Connection, owner: UUID, project_id: UUID):
    return db.execute("SELECT id, name FROM public.projects WHERE user_id = %s AND id = %s", (owner, project_id)).fetchone()


def rename(db: Connection, owner: UUID, project_id: UUID, name: str):
    return db.execute(
        """UPDATE public.projects SET name = %s, updated_at = clock_timestamp()
           WHERE user_id = %s AND id = %s RETURNING id, name""",
        (name, owner, project_id),
    ).fetchone()


def delete(db: Connection, owner: UUID, project_id: UUID) -> bool:
    return db.execute("DELETE FROM public.projects WHERE user_id = %s AND id = %s", (owner, project_id)).rowcount == 1
