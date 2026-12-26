"""Named roles, for admins only (ADMIN_PATHS in api_guard.py). What a role is stands in roles.py."""
from fastapi import HTTPException, Request

from . import state as shared


def register(app, deps):
    accounts = deps.auth.accounts

    def change(action, *args):
        try:
            return action(*args)
        except LookupError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    def manages(body, old=()):
        """body["manages"], once its collections exist. Else whoever makes a collection with that name later hands it over."""
        given = body.get("manages")
        named = given.get("documents") if isinstance(given, dict) else None
        known = {*old, *(c["name"] for c in shared.KB.collections())} if shared.KB else set(old)
        for name in named if isinstance(named, list) else ():
            if isinstance(name, str) and name not in known:
                raise HTTPException(status_code=400, detail=f"There is no collection called {name[:80]}")
        return given

    @app.get("/api/roles")
    def list_roles():
        return {"roles": accounts.all_roles()}

    @app.post("/api/roles")
    def add_role(body: dict, request: Request):
        role = change(accounts.save_role, None, body.get("name"), body.get("limits"), manages(body))
        request.state.about = role["name"]
        return role

    @app.patch("/api/roles/{rid}")
    def change_role(rid: str, body: dict, request: Request):
        """{name?, limits?, manages?}: what is left out stays as it is. It counts from each member's next request."""
        old = next((r for r in accounts.all_roles() if r["id"] == rid), None)
        role = change(accounts.save_role, rid, body.get("name"), body.get("limits"), manages(body, old["manages"]["documents"] if old else ()))
        changed = [f"now called {role['name']}"] if role["name"] != old["name"] else []
        changed += [f"limits, for {role['members']} member{'' if role['members'] == 1 else 's'}"] if role["limits"] != old["limits"] else []
        changed += ["what it manages"] if role["manages"] != old["manages"] else []
        request.state.about = f"{old['name']}: {', '.join(changed)}" if changed else None
        return role

    @app.delete("/api/roles/{rid}")
    def delete_role(rid: str, request: Request):
        """Its members keep their access: the role's limits become their own. They manage nothing from now on."""
        request.state.about = change(accounts.delete_role, rid)["name"]
        return {"ok": True}
