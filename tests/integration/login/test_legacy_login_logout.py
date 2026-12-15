# -*- Mode:Python; indent-tabs-mode:nil; tab-width:4 -*-
#
# Copyright 2026 Canonical Ltd.
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU Lesser General Public
# License version 3 as published by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
# Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

"""Integration tests for legacy StoreClient login and logout."""

import os
from urllib.parse import urlparse

import keyring
import pytest
from craft_store import StoreClient, auth, creds, endpoints, errors, publisher
from craft_store.auth import MemoryKeyring
from craft_store.login import UbuntuOneLogin


@pytest.fixture(autouse=True)
def _test_keyring():
    """In-memory keyring backend for testing."""
    current_keyring = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(current_keyring)


@pytest.fixture
def charmhub_login_url() -> str:
    """Get the login URL for Charmhub."""
    return os.getenv("CRAFT_LOGIN_URL", "https://login.staging.ubuntu.com")


@pytest.fixture
def staging_sso_credentials():
    """Get staging SSO credentials from environment."""
    email = os.getenv("STAGING_SSO_USERNAME")
    password = os.getenv("STAGING_SSO_PASSWORD")
    if not email or not password:
        pytest.skip("STAGING_SSO_USERNAME and STAGING_SSO_PASSWORD are not set")
    return email, password


@pytest.fixture
def snapcraft_base_url() -> str:
    """Get the base URL for Snapcraft Publisher Gateway."""
    return os.getenv("CRAFT_STORE_SNAPCRAFT", "https://api.staging.snapcraft.io")


@pytest.mark.slow
@pytest.mark.timeout(30)
@pytest.mark.parametrize("store", ["charmhub", "snapcraft"])
def test_store_client_logout_revokes_macaroon_real(
    store: str,
    charmhub_login_url: str,
    charmhub_base_url: str,
    snapcraft_base_url: str,
    staging_sso_credentials,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Login via Ubuntu One, use StoreClient, logout, and verify macaroon is revoked."""
    email, password = staging_sso_credentials
    if store == "charmhub":
        base_url = charmhub_base_url
        namespace = "charm"
    else:
        base_url = snapcraft_base_url
        namespace = "snap"
    test_app_name = f"store-client-logout-revokes-{store}-test"
    host = urlparse(base_url).netloc

    u1_auth = auth.Auth(
        application_name=test_app_name,
        host=host,
        ephemeral=True,
    )
    try:
        UbuntuOneLogin.login_with(
            email,
            password,
            base_url=base_url,
            login_url=charmhub_login_url,
            application_name=test_app_name,
            store_auth=u1_auth,
            otp=None,
            ttl=60,
        )
    except Exception as exc:
        if "otp" in str(exc).lower() or "two.factor" in str(exc).lower():
            pytest.skip(f"OTP required: {exc}")
        raise

    gateway = publisher.PublisherGateway.with_ubuntu_one(
        base_url=base_url,
        namespace=namespace,
        auth=u1_auth,
    )
    gateway.whoami()
    store_token = u1_auth.get_credentials()
    encoded_creds = auth.Auth.encode_credentials(
        creds.marshal_candid_credentials(store_token)
    )
    monkeypatch.setenv("TEST_STORE_CLIENT_LOGOUT_AUTH", encoded_creds)

    # api.staging.snapcraft.io is the Publisher Gateway (/v1/tokens/...), not dashboard.snapcraft.io (/api/v2/tokens/...).
    client = StoreClient(
        base_url=base_url,
        storage_base_url="https://storage.staging.snapcraftcontent.com",
        endpoints=endpoints.CHARMHUB,
        application_name=test_app_name,
        user_agent="craft-store-integration-tests",
        environment_auth="TEST_STORE_CLIENT_LOGOUT_AUTH",
    )
    assert client.whoami()["account"]["email"] == email

    client.logout()

    # Reusing the same macaroon after logout must fail with StoreServerError (Unauthorized).
    stolen_client = StoreClient(
        base_url=base_url,
        storage_base_url="https://storage.staging.snapcraftcontent.com",
        endpoints=endpoints.CHARMHUB,
        application_name=f"{test_app_name}-stolen",
        user_agent="craft-store-integration-tests",
        environment_auth="TEST_STORE_CLIENT_LOGOUT_AUTH",
    )
    with pytest.raises(errors.StoreServerError) as exc_info:
        stolen_client.whoami()
    assert exc_info.value.response.status_code == 401
