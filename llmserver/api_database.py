"""The admin's connection to a SQL Server: try it, pick its tables, remove it."""
from fastapi import HTTPException, Request

from . import state as shared
from .sql_server import Unavailable


def register(app, deps):
    """Adds these endpoints to app. None of them ever returns the password."""

    def connection():
        if not shared.DATABASE:
            raise HTTPException(status_code=404, detail="This server keeps no settings")
        return shared.DATABASE

    def tried(action, body):
        try:
            return action(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except Unavailable as exc:
            raise HTTPException(status_code=502, detail=exc.detail) from None

    @app.get("/api/database")
    def get_database():
        return connection().public()

    @app.post("/api/database/check")
    def check_database(body: dict):
        """Signs in to the SQL Server and lists the tables that the login may read. Saves nothing."""
        return tried(connection().check, body)

    @app.put("/api/database")
    def save_database(body: dict, request: Request):
        tried(connection().save, body)
        request.state.about = ", ".join(shared.DATABASE.settings["tables"])
        return shared.DATABASE.public()

    @app.delete("/api/database")
    def forget_database():
        connection().forget()
        return shared.DATABASE.public()
