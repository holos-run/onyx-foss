"""The trusted header sign-in route: off unless the header is named, refused
without a valid address, and otherwise a session cookie and a redirect to a
safe ``next``. The user is found or created by the real
``UserManager.magic_link_login`` over a stand-in user table."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from importlib import import_module
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from onyx.auth.session_tokens import cookie_transport
from onyx.auth.users import UserManager, auth_backend, get_user_manager
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError, register_onyx_exception_handlers
from onyx.server.auth.trusted_header_api import router

_MODULE = "onyx.server.auth.trusted_header_api"
_USERS = "onyx.auth.users"
HEADER = "X-Auth-Request-Email"
NAME_HEADER = "X-Auth-Request-Preferred-Username"
EMAIL = "Someone@Example.com"
TOKEN = "session-token"


class _Users:
    """The user table and the hooks that a sign-up runs, as stand-ins."""

    def __init__(self) -> None:
        self.user_db = MagicMock()
        self.user_db.get_by_email = AsyncMock(return_value=None)
        self.user_db.update = AsyncMock(side_effect=lambda user, _update: user)
        self.insert = AsyncMock()
        self.on_after_register = AsyncMock()
        self.on_after_login = AsyncMock()
        self.whitelist = MagicMock()
        self.manager = UserManager(self.user_db)


@pytest.fixture
def users() -> Iterator[_Users]:
    users = _Users()

    @asynccontextmanager
    async def session(_self: UserManager, _tenant_id: str) -> AsyncIterator[Any]:
        yield MagicMock()

    def ee(_module: str, attribute: str, *_args: Any) -> Any:
        if attribute == "get_or_provision_tenant":
            return AsyncMock(return_value="public")
        return MagicMock()

    settings = MagicMock()
    settings.valid_email_domains = ()
    with (
        patch(f"{_USERS}.fetch_ee_implementation_or_noop", side_effect=ee),
        patch.object(UserManager, "_tenant_session_with_bound_user_db", session),
        patch.object(UserManager, "_insert_web_user", users.insert),
        patch.object(UserManager, "on_after_register", users.on_after_register),
        patch.object(UserManager, "on_after_login", users.on_after_login),
        patch(f"{_USERS}.seed_pinned_personas_from_featured", AsyncMock()),
        patch(f"{_USERS}.get_security_settings", return_value=settings),
        patch(f"{_USERS}.verify_email_in_whitelist") as whitelist,
        patch(f"{_USERS}.verify_email_domain"),
        patch(f"{_USERS}.remove_user_from_invited_users_after_login"),
    ):
        users.whitelist = whitelist
        yield users


@pytest.fixture
def strategy() -> MagicMock:
    strategy = MagicMock()
    strategy.write_token = AsyncMock(return_value=TOKEN)
    return strategy


def _client(users: _Users, strategy: MagicMock) -> TestClient:
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_user_manager] = lambda: users.manager
    app.dependency_overrides[auth_backend.get_strategy] = lambda: strategy
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def client(users: _Users, strategy: MagicMock) -> Iterator[TestClient]:
    with (
        patch(f"{_MODULE}.ONYX_TRUSTED_IDENTITY_HEADER", HEADER),
        patch(f"{_MODULE}.ONYX_TRUSTED_NAME_HEADER", NAME_HEADER),
    ):
        yield _client(users, strategy)


def _row(*, personal_name: str | None = "Some One") -> MagicMock:
    row = MagicMock()
    row.email = EMAIL.lower()
    row.is_active = True
    row.is_verified = True
    row.oidc_expiry = None
    row.personal_name = personal_name
    row.account_type.is_web_login.return_value = True
    return row


def _session_cookie(response: Any) -> str | None:
    for set_cookie in response.headers.get_list("set-cookie"):
        if set_cookie.startswith(f"{cookie_transport.cookie_name}="):
            return set_cookie
    return None


def test_without_the_setting_the_route_refuses_and_reads_no_header(
    users: _Users, strategy: MagicMock
) -> None:
    with patch(f"{_MODULE}.ONYX_TRUSTED_IDENTITY_HEADER", ""):
        response = _client(users, strategy).get(
            "/auth/trusted-header/login", headers={HEADER: EMAIL}
        )

    assert response.status_code == 404
    users.user_db.get_by_email.assert_not_awaited()
    strategy.write_token.assert_not_awaited()
    assert _session_cookie(response) is None


@pytest.mark.parametrize(
    "headers",
    [{}, {HEADER: ""}, {HEADER: "   "}, {HEADER: "not-an-address"}],
    ids=["missing", "empty", "blank", "invalid"],
)
def test_without_a_valid_address_nobody_is_signed_in(
    client: TestClient, users: _Users, strategy: MagicMock, headers: dict[str, str]
) -> None:
    response = client.get("/auth/trusted-header/login", headers=headers)

    assert response.status_code == 401
    users.user_db.get_by_email.assert_not_awaited()
    users.insert.assert_not_awaited()
    strategy.write_token.assert_not_awaited()
    assert _session_cookie(response) is None


def test_an_existing_user_gets_a_session_and_goes_to_next(
    client: TestClient, users: _Users, strategy: MagicMock
) -> None:
    existing = _row()
    users.user_db.get_by_email.return_value = existing

    response = client.get(
        "/auth/trusted-header/login",
        params={"next": "/app?chatId=1"},
        headers={HEADER: EMAIL, NAME_HEADER: "someone"},
    )

    assert response.status_code == 302
    assert response.headers["location"] == "/app?chatId=1"
    cookie = _session_cookie(response)
    assert cookie is not None and TOKEN in cookie
    users.user_db.get_by_email.assert_awaited_once_with(EMAIL.lower())
    users.insert.assert_not_awaited()
    users.on_after_register.assert_not_awaited()
    strategy.write_token.assert_awaited_once_with(existing)
    users.on_after_login.assert_awaited_once()
    # An existing display name is kept.
    users.user_db.update.assert_not_awaited()


def test_a_new_user_is_created_verified_then_signed_in(
    client: TestClient, users: _Users, strategy: MagicMock
) -> None:
    created = _row(personal_name=None)
    users.insert.return_value = created

    response = client.get(
        "/auth/trusted-header/login",
        headers={HEADER: EMAIL, NAME_HEADER: "someone"},
    )

    assert response.status_code == 302
    assert response.headers["location"] == "/"
    assert _session_cookie(response) is not None
    users.insert.assert_awaited_once_with(EMAIL.lower(), is_verified=True)
    # The sign-up hook makes the first user an admin, as for any sign-up.
    users.on_after_register.assert_awaited_once()
    users.user_db.update.assert_awaited_once_with(created, {"personal_name": "someone"})
    strategy.write_token.assert_awaited_once_with(created)


def test_a_disabled_account_is_not_signed_in(
    client: TestClient, users: _Users, strategy: MagicMock
) -> None:
    disabled = _row()
    disabled.is_active = False
    users.user_db.get_by_email.return_value = disabled

    response = client.get("/auth/trusted-header/login", headers={HEADER: EMAIL})

    assert response.status_code == 403
    strategy.write_token.assert_not_awaited()
    assert _session_cookie(response) is None


@pytest.mark.parametrize(
    "next_url",
    [
        "https://evil.example.com/",
        "//evil.example.com/",
        "/\\evil.example.com",
        "javascript:alert(1)",
        "app",
    ],
)
def test_an_unsafe_next_goes_to_the_root(
    client: TestClient, users: _Users, next_url: str
) -> None:
    users.user_db.get_by_email.return_value = _row()

    response = client.get(
        "/auth/trusted-header/login",
        params={"next": next_url},
        headers={HEADER: EMAIL},
    )

    assert response.status_code == 302
    assert response.headers["location"] == "/"


def test_a_repeated_address_header_is_refused(
    client: TestClient, users: _Users, strategy: MagicMock
) -> None:
    response = client.get(
        "/auth/trusted-header/login",
        headers=[(HEADER, "a@example.com"), (HEADER, "b@example.com")],
    )

    assert response.status_code == 401
    users.user_db.get_by_email.assert_not_awaited()
    strategy.write_token.assert_not_awaited()
    assert _session_cookie(response) is None


def test_a_browser_that_is_refused_goes_to_the_error_page(
    client: TestClient, strategy: MagicMock
) -> None:
    response = client.get("/auth/trusted-header/login", headers={"Accept": "text/html"})

    assert response.status_code == 302
    assert response.headers["location"].startswith(f"{WEB_DOMAIN}/auth/error?error=")
    strategy.write_token.assert_not_awaited()
    assert _session_cookie(response) is None


def test_an_uninvited_address_is_not_signed_in(
    client: TestClient, users: _Users, strategy: MagicMock
) -> None:
    users.whitelist.side_effect = OnyxError(
        OnyxErrorCode.UNAUTHORIZED,
        "This workspace is invite-only. Please ask your admin to invite you.",
    )

    response = client.get("/auth/trusted-header/login", headers={HEADER: EMAIL})

    assert response.status_code == 403
    users.insert.assert_not_awaited()
    strategy.write_token.assert_not_awaited()
    assert _session_cookie(response) is None


def test_the_user_name_is_read_as_utf8(client: TestClient, users: _Users) -> None:
    created = _row(personal_name=None)
    users.insert.return_value = created

    response = client.get(
        "/auth/trusted-header/login",
        headers=[
            (HEADER.encode(), EMAIL.encode()),
            (NAME_HEADER.encode(), "Zoë".encode()),
        ],
    )

    assert response.status_code == 302
    users.user_db.update.assert_awaited_once_with(created, {"personal_name": "Zoë"})


def test_a_repeated_name_header_is_ignored(client: TestClient, users: _Users) -> None:
    users.insert.return_value = _row(personal_name=None)

    response = client.get(
        "/auth/trusted-header/login",
        headers=[(HEADER, EMAIL), (NAME_HEADER, "one"), (NAME_HEADER, "two")],
    )

    assert response.status_code == 302
    assert _session_cookie(response) is not None
    users.user_db.update.assert_not_awaited()


def test_a_next_with_a_query_and_a_fragment_is_kept(
    client: TestClient, users: _Users
) -> None:
    users.user_db.get_by_email.return_value = _row()

    response = client.get(
        "/auth/trusted-header/login",
        params={"next": "/app?chatId=1&x=2#part"},
        headers={HEADER: EMAIL},
    )

    assert response.status_code == 302
    assert response.headers["location"] == "/app?chatId=1&x=2#part"


@pytest.mark.parametrize("header", ["", HEADER])
def test_the_app_mounts_the_route_only_with_the_setting(header: str) -> None:
    onyx_main = import_module("onyx.main")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(onyx_main, "ONYX_TRUSTED_IDENTITY_HEADER", header)
        mp.setattr(onyx_main, "APP_API_PREFIX", "")
        app = onyx_main.get_application()

    mounted = any(
        isinstance(route, APIRoute)
        and route.path == "/auth/trusted-header/login"
        and "GET" in route.methods
        for route in app.routes
    )
    assert mounted is bool(header)
