"""The no-network guard is active for every test without opting in."""
import socket

import httpx
import pytest

from backend.app.providers.calls.vapi import VapiCallProvider
from backend.tests.helpers import make_lead

# The guard lives in conftest.py; its message names what was blocked.
GUARD = r"^(Non-mocked HTTP request|External network connection) attempted"


def test_network_guard_blocks_real_httpx_request():
    with pytest.raises(AssertionError, match=GUARD):
        httpx.Client().get("https://api.vapi.ai/call")


def test_network_guard_blocks_external_socket():
    sock = socket.socket()
    try:
        with pytest.raises(AssertionError, match=GUARD):
            sock.connect(("203.0.113.10", 443))  # TEST-NET-3, never routable
    finally:
        sock.close()


def test_network_guard_blocks_unmocked_vapi_provider(db_session):
    provider = VapiCallProvider(api_key="vapi-test-key", assistant_id="a", phone_number_id="pn_test")
    with pytest.raises(AssertionError, match=GUARD):
        provider.start_qualification_call(make_lead(db_session))


def test_mock_transport_still_works():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(204)))
    assert client.get("https://api.vapi.ai/call").status_code == 204
