"""Turning the second sign-in step on and off (Settings > Second sign-in step)."""
import binascii

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from . import second_step
from .api_accounts import confirm_password, stay_signed_in


def register(app, deps):
    auth, user_of = deps.auth, deps.user_of

    def own_account(request):
        if getattr(request.state, "via", "") == "key":
            raise HTTPException(status_code=403, detail="Not with an API key")
        u = user_of(request)
        if not u.get("pw_hash"):
            raise HTTPException(status_code=400, detail="Set a password first. The second step comes after it.")
        return u

    @app.post("/api/me/second-step/new")
    def offer(request: Request):
        """A new secret for the authenticator app. Nothing changes until a code made with it comes back."""
        u = own_account(request)
        secret = second_step.new_secret()
        return JSONResponse({"secret": secret, "link": second_step.link(secret, u["username"])},
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/me/second-step")
    def turn_on(body: dict, request: Request):
        """{secret, code, current: the password} -> recovery codes, shown once. Signs out the account's other devices."""
        u = own_account(request)
        confirm_password(request, auth, u, body)
        try:
            step = second_step.matching_step(str(body.get("secret", "")), str(body.get("code", "")))
        except (binascii.Error, ValueError):
            step = None
        if step is None or len(str(body["secret"])) != 32:
            raise HTTPException(status_code=400, detail="That code isn't right. Check that your phone's clock is set automatically, "
                                                        "then enter the code it shows now.")
        saved, codes = second_step.start(str(body["secret"]), step)
        auth.accounts.set_second_step(u["id"], saved, sign_out=True)
        return stay_signed_in(JSONResponse({"ok": True, "recovery": codes}, headers={"Cache-Control": "no-store"}),
                              request, auth, u["id"])

    @app.delete("/api/me/second-step")
    def turn_off(body: dict, request: Request):
        u = own_account(request)
        confirm_password(request, auth, u, body)
        auth.accounts.set_second_step(u["id"], None)
        return {"ok": True}
