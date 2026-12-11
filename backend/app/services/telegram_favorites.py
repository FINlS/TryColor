from hashlib import sha256
import json
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from app.core.database import connect_database
from app.repositories import projects

COMMANDS = {"/favorite", "/favorites", "/unfavorite"}
_HELP = "Commands: /favorite #809070, /favorites [page], /unfavorite ID."


def save_favorite(db, owner, color):
    sample = {"hex": color.hex, "srgb": color.srgb, "xyz": color.xyz, "lab": color.effective_lab,
              "profile": color.profile, "source": "digital_input", "in_srgb_gamut": color.in_srgb_gamut,
              "requested_space": color.requested_space, "requested_value": color.requested_value}
    if color.requested_space == "hex":
        sample["requested_value"] = color.hex
    key = sha256(json.dumps(sample, sort_keys=True).encode()).hexdigest()
    db.execute("SELECT id FROM public.users WHERE id = %s FOR UPDATE", (owner,))
    row = db.execute("SELECT id FROM public.telegram_color_favorites WHERE owner_id = %s AND sample_key = %s", (owner, key)).fetchone()
    if row is None:
        count = db.execute("SELECT count(*) AS n FROM public.telegram_color_favorites WHERE owner_id = %s", (owner,)).fetchone()["n"]
        if count >= 500:
            return None
        row = db.execute(
            "INSERT INTO public.telegram_color_favorites (owner_id, sample_key, sample) VALUES (%s, %s, %s) RETURNING id",
            (owner, key, Jsonb(sample)),
        ).fetchone()
    return row["id"]


def favorite_reply(settings, telegram_id, command, args, parse_color):
    try:
        if command == "/favorite":
            color = parse_color(args)
        elif command == "/unfavorite":
            favorite_id = UUID(args.strip())
        else:
            page = int(args or "1")
            if not 1 <= page <= 1000:
                raise ValueError
    except ValueError:
        return _HELP

    try:
        with connect_database(settings) as db:
            owner = projects.telegram_owner(db, telegram_id, create_if_missing=command == "/favorite")
            if command == "/favorite":
                identifier = save_favorite(db, owner, color)
                if identifier is None:
                    return "Favorites limit reached. Remove a favorite first."
                warning = " (mapped into sRGB)" if not color.in_srgb_gamut else ""
                return f"Favorite: {color.hex}{warning}\nID: {identifier}"
            if command == "/unfavorite":
                removed = db.execute("DELETE FROM public.telegram_color_favorites WHERE id = %s AND owner_id = %s", (favorite_id, owner))
                return "Favorite removed." if removed.rowcount else "Favorite not found."
            rows = db.execute(
                """SELECT id, sample->>'hex' AS hex FROM public.telegram_color_favorites WHERE owner_id = %s
                   ORDER BY created_at DESC, id DESC LIMIT 11 OFFSET %s""", (owner, (page - 1) * 10),
            ).fetchall()
            lines = [f"{row['hex']} · {row['id']}" for row in rows[:10]]
            if len(rows) > 10:
                lines.append(f"Next: /favorites {page + 1}")
            return "\n".join(lines) or "No favorites on this page."
    except psycopg.Error:
        return "Favorites are temporarily unavailable."
