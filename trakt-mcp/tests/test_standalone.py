import asyncio
import json
from pathlib import Path
import stat
import tempfile
import time

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
import pytest

from auth import Auth
from errors import TraktError
from server import create_app
from standalone import LocalAuthorization, authorize, docker_options

ENV = {'TRAKT_CLIENT_ID': 'client-id', 'TRAKT_MCP_AUTH_TOKEN': 'x' * 48,
       'TRAKT_CACHE_TTL_SECONDS': '0'}


def test_docker_options():
    options, permissions = docker_options({**ENV, 'TRAKT_ALLOWED_NETWORKS': '192.168.1.0/24, ::1/128',
                                           'TRAKT_WRITE_LIST': 'true'})
    assert options['allowed_networks'] == ['192.168.1.0/24', '::1/128']
    assert options['cache_ttl_seconds'] == 0
    assert {key for key, enabled in permissions.items() if enabled} == {'list'}
    with pytest.raises(TraktError, match='TRAKT_WRITE_LIST'):
        docker_options({**ENV, 'TRAKT_WRITE_LIST': 'maybe'})


def device_code(number, expires=60):
    return {'verification_url': 'https://auth.trakt.tv/activate', 'user_code': f'CODE-{number}',
            'device_code': f'private-device-{number}', 'interval': 1, 'expires_in': expires}


@pytest.mark.asyncio
async def test_container_authorization_reuses_code_and_persists_tokens(capsys, caplog):
    issued = 0
    stored = {'access_token': 'private-access', 'refresh_token': 'private-refresh',
              'created_at': int(time.time()), 'expires_in': 3600}

    def upstream(request):
        nonlocal issued
        if request.url.path.endswith('/device/code'):
            issued += 1
            return httpx.Response(200, json=device_code(issued))
        assert json.loads(request.content)['code'] == 'private-device-1'
        return httpx.Response(200, json=stored)

    # AF_UNIX paths have a low platform-dependent length limit.
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='trakt-') as directory:
        data = Path(directory)
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            auth = Auth(http, 'client-id', '', data / 'oauth.json')
            local = LocalAuthorization(auth, data)
            async with local.serve():
                assert stat.S_IMODE(local.socket.stat().st_mode) == 0o600
                assert await authorize(data) == 0
                assert issued == 1
                await asyncio.wait_for(asyncio.shield(local.task), 3)
                assert Auth(http, 'client-id', '', data / 'oauth.json').tokens == stored
                assert 'CODE-1' in capsys.readouterr().out
                assert 'CODE-1' in caplog.text
                assert 'Trakt connected successfully' in caplog.text
                assert 'private-' not in caplog.text
            assert not local.socket.exists()


@pytest.mark.asyncio
async def test_expired_code_can_be_restarted_with_existing_credentials(caplog):
    issued = 0

    def upstream(request):
        nonlocal issued
        if request.url.path.endswith('/device/code'):
            issued += 1
            return httpx.Response(200, json=device_code(issued, expires=1))
        return httpx.Response(400)

    with tempfile.TemporaryDirectory(dir='/tmp', prefix='trakt-') as directory:
        data = Path(directory)
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            auth = Auth(http, 'client-id', '', data / 'oauth.json')
            auth._save({'access_token': 'old', 'refresh_token': 'refresh',
                        'created_at': int(time.time()), 'expires_in': 3600})
            local = LocalAuthorization(auth, data)
            async with local.serve():
                assert issued == 0
                assert 'CODE-1' in await local.begin()
                await asyncio.wait_for(asyncio.shield(local.task), 3)
                assert 'authorization expired' in caplog.text
                assert 'CODE-2' in await local.begin()
                assert Auth(http, 'client-id', '', data / 'oauth.json').tokens['access_token'] == 'old'


@pytest.mark.asyncio
async def test_docker_mcp_ignores_saved_ha_write_permissions():
    options, permissions = docker_options(ENV)
    # ASGITransport uses a synthetic client address.
    options['allowed_networks'] = []
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='trakt-') as directory:
        data = Path(directory)
        (data / 'write-permissions.json').write_text(json.dumps(dict.fromkeys(permissions, True)))
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=device_code(1)))) as upstream:
            app = create_app(options, data, upstream, docker_permissions=permissions)
            assert app.dashboard is None
            async with app.app.router.lifespan_context(app.app), httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app), base_url='http://testserver') as http:
                assert (await http.get('/health')).status_code == 200
                assert (await http.get('/mcp')).status_code == 401
                http.headers['Authorization'] = 'Bearer ' + ENV['TRAKT_MCP_AUTH_TOKEN']
                async with Client(streamable_http_client('http://testserver/mcp', http_client=http)) as client:
                    tools = (await client.list_tools()).tools
                    assert 'trakt_remove_from_private_list' not in {tool.name for tool in tools}
                    status = await client.call_tool('trakt_get_status', {})
                    assert not status.is_error
                    assert status.structured_content['trakt_tokens_stored'] is False
