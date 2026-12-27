"""The admin log: who changed what on the server, and when. Kept in accounts.db for a year.

ACTIONS names every request that is recorded, by its method and route. An endpoint adds what it was about, such as
request.state.about = "maria", or None when nothing changed after all. Request bodies are never recorded, since they can
hold passwords and keys."""
import sqlite3
import time

KEEP_DAYS, KEEP_ROWS = 365, 20_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_log(
    n INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, username TEXT NOT NULL, ip TEXT NOT NULL,
    action TEXT NOT NULL, about TEXT NOT NULL DEFAULT '');
"""
ACTIONS = {
    ("POST", "/api/users"): "Added an account", ("PATCH", "/api/users/{uid}"): "Changed an account",
    ("DELETE", "/api/users/{uid}"): "Deleted an account",
    ("POST", "/api/roles"): "Added a role", ("PATCH", "/api/roles/{rid}"): "Changed a role", ("DELETE", "/api/roles/{rid}"): "Deleted a role",
    ("POST", "/api/keys"): "Created an API key", ("DELETE", "/api/keys/{kid}"): "Deleted an API key",
    ("POST", "/api/settings"): "Changed settings",
    ("POST", "/api/connect/lan"): "Set network access",
    ("POST", "/api/connect/tailscale"): "Set network access",
    ("PATCH", "/api/tools/{name}"): "Switched a tool", ("POST", "/api/tools/reload"): "Reloaded the tools folder",
    ("PUT", "/api/database"): "Connected SQL Server tables", ("DELETE", "/api/database"): "Removed the SQL Server connection",
    ("POST", "/api/search"): "Changed the web index",
    ("POST", "/api/backups"): "Made a backup",
    ("POST", "/api/models/activate"): "Switched the model", ("POST", "/api/models/delete"): "Deleted a model",
    ("POST", "/api/downloads"): "Started a model download", ("POST", "/api/downloads/{did}/cancel"): "Cancelled a model download",
    ("POST", "/api/kb/collections"): "Added a document collection", ("DELETE", "/api/kb/collections/{name}"): "Deleted a document collection",
    ("PATCH", "/api/kb/collections/{name}"): "Changed a document collection",
    ("POST", "/api/kb/upload"): "Added documents", ("DELETE", "/api/kb/docs/{did}"): "Deleted a document",
    ("POST", "/api/kb/docs/{did}/reindex"): "Read a document again",
    # Every account, since these decide who gets in.
    ("POST", "/api/me/password"): "Changed their password",
    ("POST", "/api/me/second-step"): "Turned on the second sign-in step",
    ("DELETE", "/api/me/second-step"): "Turned off the second sign-in step",
    ("POST", "/login"): "Signed in",
}
# Requests of the admin area that change nothing.
READS = {("POST", "/api/settings/check-update"), ("POST", "/api/database/check"), ("POST", "/api/me/second-step/new")}




def record(accounts, request, status, ip):
    """After a request: writes it down if it changed something and worked."""
    path = getattr(request.scope.get("route"), "path", "")
    action = ACTIONS.get((request.method, path))
    about = getattr(request.state, "about", "")
    if not action or status >= 400 or about is None:
        return
    user = request.state.user
    if path == "/login" and user["role"] != "admin":    # members' sign-ins are their own business
        return
    try:
        accounts.log_admin(user["username"], ip, action, about)
    except sqlite3.Error as e:      # e.g. a full disk: the change itself is done
        print(f"Couldn't write the admin log: {e}", flush=True)


def write(db, username, ip, action, about="", once_in=0):
    """The caller holds the lock and commits. once_in: seconds in which the same line isn't repeated."""
    now = time.time()
    if once_in and db.execute("SELECT 1 FROM admin_log WHERE t>? AND ip=? AND action=? AND about=?",
                              (now - once_in, ip, action, about)).fetchone():
        return
    n = db.execute("INSERT INTO admin_log(t,username,ip,action,about) VALUES(?,?,?,?,?)",
                   (now, username, ip, action, " ".join(str(about).split())[:200])).lastrowid
    db.execute("DELETE FROM admin_log WHERE n<=? OR t<?", (n - KEEP_ROWS, now - KEEP_DAYS * 86400))


def read(db, before=None, limit=100):
    rows = db.execute("SELECT n,t,username,ip,action,about FROM admin_log WHERE n<? ORDER BY n DESC LIMIT ?",
                      (min(before or 2**62, 2**62), limit)).fetchall()
    return [dict(zip(("n", "t", "username", "ip", "action", "about"), r)) for r in rows]
