"""Request-scoped helpers: the database session, the signed-in user, form parsing."""

from __future__ import annotations

import hmac
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .. import security
from ..db import LoginSession, User
from ..services import UserError
from .app import LoginRequired, Services

COOKIE = "l1check_session"


def services(request: Request) -> Services:
    return request.app.state.services


Svc = Annotated[Services, Depends(services)]


def db_session(svc: Svc) -> Iterator[Session]:
    with svc.db.session() as s:
        yield s


# "function" scope: the transaction commits before the response goes out, so a redirect to a page that
# reads the new data always finds it.
DB = Annotated[Session, Depends(db_session, scope="function")]


@dataclass
class Web:
    session: LoginSession

    @property
    def user(self) -> User:
        return self.session.user


def client_ip(request: Request, svc: Services) -> str:
    hops = svc.settings.trusted_proxies
    if hops:
        chain = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        if len(chain) >= hops:
            return chain[-hops]
    return request.client.host if request.client else "unknown"


async def web_user(request: Request, db: DB) -> Web:
    s = security.find_session(db, request.cookies.get(COOKIE))
    if s is None:
        raise LoginRequired
    if request.method not in ("GET", "HEAD"):
        form = await request.form()
        sent = form.get("csrf") or request.headers.get("x-csrf-token") or ""
        if not hmac.compare_digest(str(sent), s.csrf):
            raise HTTPException(403, "This form has expired. Go back, reload the page and try again.")
    if s.user.must_change_password and request.url.path not in ("/settings", "/settings/password", "/logout"):
        raise HTTPException(303, headers={"Location": "/settings"})
    return Web(s)


WebUser = Annotated[Web, Depends(web_user)]


def web_owner(web: WebUser) -> Web:
    if not web.user.is_owner:
        raise HTTPException(403, "Only a workspace owner can do this.")
    return web


WebOwner = Annotated[Web, Depends(web_owner)]

_bearer = HTTPBearer(auto_error=False, description="An API key made under Settings")


def api_user(db: DB, cred: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> User:
    user = security.find_api_user(db, cred.credentials) if cred else None
    if user is None:
        raise HTTPException(
            401, "Send a valid API key as 'Authorization: Bearer <key>'.", headers={"WWW-Authenticate": "Bearer"}
        )
    return user


ApiUser = Annotated[User, Depends(api_user)]


def form_date(value: str, what: str = "date") -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise UserError(f"Enter the {what} as YYYY-MM-DD.") from None


def form_amount(value: str) -> Decimal:
    v = value.strip().replace(",", "")
    if not v:
        return Decimal(0)
    try:
        d = Decimal(v)
    except InvalidOperation:
        raise UserError(f"'{value}' is not an amount.") from None
    if not d.is_finite() or abs(d) >= Decimal(10) ** 15:
        raise UserError(f"'{value}' is not an amount.")
    return d


def form_count(value: str | None) -> int | None:
    v = (value or "").strip()
    if not v:
        return None
    if not v.isdigit() or int(v) > 99:
        raise UserError("Originals and copies must be whole numbers from 0 to 99.")
    return int(v)
