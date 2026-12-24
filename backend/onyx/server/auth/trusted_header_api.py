"""Sign in the person that a trusted proxy names in a request header.

A fork patch (deployment/holos/README.md, "Sign-in behind the Holos gate"). Off
unless ``ONYX_TRUSTED_IDENTITY_HEADER`` names a header. Then
``GET /auth/trusted-header/login`` reads the person's email from that header,
finds or creates the user as a magic link sign-in does, sets the session cookie
and redirects to ``next``.

The header is trusted as is. Turn this on only when a proxy that signs the
person in, and strips any client-sent copy of the header, is the only path to
the app. Nothing else reads the header.

A browser that is refused goes to the web's ``/auth/error`` page; other
clients get the JSON error.
"""

import uuid

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from fastapi_users.authentication import Strategy
from fastapi_users.router.common import ErrorCode
from pydantic import EmailStr, TypeAdapter, ValidationError
from starlette.responses import Response

from onyx.auth.sso_web_error import redirect_sso_errors_to_web
from onyx.auth.users import UserManager, auth_backend, get_user_manager
from onyx.configs.app_configs import (
    ONYX_TRUSTED_IDENTITY_HEADER,
    ONYX_TRUSTED_NAME_HEADER,
)
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from onyx.utils.url import sanitize_next_url

logger = setup_logger()

router = APIRouter(prefix="/auth/trusted-header")

_EMAIL = TypeAdapter(EmailStr)
_MAX_NAME_LENGTH = 255


def _single_header(request: Request, header_name: str) -> str | None:
    """The header's value, or None when it is absent or sent more than once."""
    values = request.headers.getlist(header_name)
    if len(values) != 1:
        return None
    return values[0].strip() or None


def _trusted_email(request: Request, header_name: str) -> str:
    raw = _single_header(request, header_name)
    if raw is None:
        raise OnyxError(
            OnyxErrorCode.UNAUTHENTICATED,
            "The trusted identity header is missing or repeated.",
        )
    try:
        return _EMAIL.validate_python(raw).lower()
    except ValidationError as e:
        raise OnyxError(
            OnyxErrorCode.UNAUTHENTICATED,
            "The trusted identity header does not hold a valid email address.",
        ) from e


def _trusted_name(request: Request) -> str | None:
    if not ONYX_TRUSTED_NAME_HEADER:
        return None
    name = _single_header(request, ONYX_TRUSTED_NAME_HEADER)
    if name is None:
        return None
    # HTTP headers arrive decoded as latin-1; the proxy sends UTF-8.
    name = name.encode("latin-1").decode("utf-8", "replace")
    return name[:_MAX_NAME_LENGTH] or None


@router.get("/login")
async def trusted_header_login(
    request: Request,
    next_url: str | None = Query(default=None, alias="next"),
    user_manager: UserManager = Depends(get_user_manager),
    strategy: Strategy[User, uuid.UUID] = Depends(auth_backend.get_strategy),
) -> Response:
    # The router is mounted only when the header is set; check again so the
    # route never trusts a header that the deployment did not name.
    if not ONYX_TRUSTED_IDENTITY_HEADER:
        raise OnyxError(OnyxErrorCode.NOT_FOUND)
    return await _sign_in(
        request=request,
        next_url=next_url,
        user_manager=user_manager,
        strategy=strategy,
    )


@redirect_sso_errors_to_web(None)
async def _sign_in(
    *,
    request: Request,
    next_url: str | None,
    user_manager: UserManager,
    strategy: Strategy[User, uuid.UUID],
) -> Response:
    email = _trusted_email(request, ONYX_TRUSTED_IDENTITY_HEADER)

    # The proxy proved the address, as the click on a magic link does: find
    # the user, or create a verified one with a password nobody holds. The
    # sign-up rules and the first user's admin role apply as for a sign-up.
    user = await user_manager.magic_link_login(email, request)
    if not user.is_active:
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, ErrorCode.LOGIN_BAD_CREDENTIALS)

    name = _trusted_name(request)
    if name and not user.personal_name:
        try:
            user = await user_manager.user_db.update(user, {"personal_name": name})
        except Exception:
            # The name is a nicety; the sign-in goes on without it.
            logger.exception("Could not set the name of %s", email)

    login_response = await auth_backend.login(strategy, user)
    await user_manager.on_after_login(user, request, login_response)

    redirect = RedirectResponse(sanitize_next_url(next_url), status_code=302)
    # Set-Cookie may repeat, so append each rather than assign.
    for header_name, header_value in login_response.headers.items():
        if header_name.lower() == "set-cookie":
            redirect.headers.append(header_name, header_value)
    return redirect
