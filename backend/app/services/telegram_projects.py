from unicodedata import category
from uuid import UUID

import psycopg

from app.core.config import DatabaseSettings
from app.core.database import connect_database
from app.repositories import projects

COMMANDS = {"/newproject", "/projects", "/project", "/renameproject", "/deleteproject"}
_USAGE = (
    "/newproject Living room\n/projects [page]\n/project ID\n"
    "/renameproject ID New name\n/deleteproject ID confirm"
)
_NOT_FOUND = "Project not found."
_EMPTY = "No projects on this page. Use /newproject to create one."
_PAGE_SIZE = 10


def project_name(text: str) -> str:
    name = text.strip()
    if not 1 <= len(name) <= 120 or any(category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in name):
        raise ValueError
    return name


def _format(row: dict) -> str:
    return f"{row['name']}\nID: {row['id']}"


def project_reply(settings: DatabaseSettings, telegram_id: int, command: str, args: str) -> str:
    if command not in COMMANDS:
        return _USAGE
    try:
        if command == "/newproject":
            name = project_name(args)
        elif command == "/projects":
            page = int(args or "1")
            if not 1 <= page <= 1000:
                raise ValueError
        else:
            parts = args.split(maxsplit=1)
            project_id = UUID(parts[0] if parts else "")
            rest = parts[1].strip() if len(parts) > 1 else ""
            if command == "/renameproject":
                name = project_name(rest)
            elif (command == "/project" and rest) or (command == "/deleteproject" and rest not in {"", "confirm"}):
                raise ValueError
    except ValueError:
        return "Invalid project arguments.\n\n" + _USAGE

    try:
        with connect_database(settings) as db:
            owner = projects.telegram_owner(db, telegram_id, create_if_missing=command == "/newproject")
            if owner is None:
                return _EMPTY if command == "/projects" else _NOT_FOUND
            if command == "/newproject":
                return "Project created.\n" + _format(projects.create(db, owner, name))
            if command == "/projects":
                rows = projects.list_projects(db, owner, _PAGE_SIZE + 1, (page - 1) * _PAGE_SIZE)
                if not rows:
                    return _EMPTY
                result = f"Projects (page {page})\n\n" + "\n\n".join(map(_format, rows[:_PAGE_SIZE]))
                if len(rows) > _PAGE_SIZE and page < 1000:
                    result += f"\n\nNext page: /projects {page + 1}"
                return result
            if command == "/renameproject":
                row = projects.rename(db, owner, project_id, name)
                return "Project renamed.\n" + _format(row) if row else _NOT_FOUND
            if command == "/deleteproject" and rest == "confirm":
                return "Project deleted." if projects.delete(db, owner, project_id) else _NOT_FOUND
            row = projects.get(db, owner, project_id)
            if row is None:
                return _NOT_FOUND
            if command == "/deleteproject":
                return f"Delete {row['name']}? To confirm, send:\n/deleteproject {project_id} confirm"
            return _format(row)
    except psycopg.Error:
        return "Could not access projects. Check /projects before retrying a change."
