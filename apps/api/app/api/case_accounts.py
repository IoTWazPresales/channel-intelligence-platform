"""My accounts for the routes that read CPOR cases.

A read is filtered for the whole request. A write works on the whole case and filters what it sends
back (``account_view``). The rule itself is in ``db/case_line_scope.py``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.core.my_accounts import bind_my_accounts, request_account_view_ids, request_my_account_ids
from app.core.security import get_current_user


async def case_accounts(
    request: Request, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> AsyncIterator[None]:
    await bind_my_accounts(db, user, request.headers)
    if request.method not in ("GET", "HEAD"):
        request_account_view_ids.set(request_my_account_ids.get())
        request_my_account_ids.set(None)
    try:
        yield
    finally:
        # Each request runs in its own context; clearing covers a caller that reuses one.
        request_my_account_ids.set(None)
        request_account_view_ids.set(None)
