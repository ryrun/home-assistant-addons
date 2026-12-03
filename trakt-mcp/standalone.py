"""Docker configuration and local device authorization control."""
import asyncio
from contextlib import asynccontextmanager, suppress
import fcntl
import logging
import math
import time

from errors import TraktError
from writes import PERMISSIONS

LOGGER = logging.getLogger('trakt_mcp.device_setup')
SOCKET_NAME = 'authorize.sock'


def docker_options(env):
    def boolean(name, default):
        value = env.get(name, str(default)).lower()
        if value not in ('true', 'false'):
            raise TraktError(f'{name} must be true or false.')
        return value == 'true'

    try:
        ttl = int(env.get('TRAKT_CACHE_TTL_SECONDS', '3600'))
    except ValueError:
        raise TraktError('TRAKT_CACHE_TTL_SECONDS must be an integer.') from None

    options = {
        'trakt_client_id': env.get('TRAKT_CLIENT_ID', ''),
        'trakt_client_secret': env.get('TRAKT_CLIENT_SECRET', ''),
        'mcp_auth_token': env.get('TRAKT_MCP_AUTH_TOKEN', ''),
        'log_level': env.get('TRAKT_LOG_LEVEL', 'info'),
        'cache_ttl_seconds': ttl,
        'personal_cache_enabled': boolean('TRAKT_PERSONAL_CACHE_ENABLED', True),
    }
    for key in ('allowed_networks', 'allowed_hosts'):
        value = env.get(f'TRAKT_{key.upper()}', '')
        if value.strip():
            options[key] = [entry.strip() for entry in value.split(',')]
    permissions = {key: boolean(f'TRAKT_WRITE_{key.upper()}', False) for key in PERMISSIONS}
    return options, permissions


class LocalAuthorization:
    def __init__(self, auth, data_dir):
        self.auth = auth
        self.socket = data_dir / SOCKET_NAME
        self.lock = asyncio.Lock()
        self.handlers = set()
        self.task = None
        self.activation = None
        self.expires = 0

    async def begin(self):
        async with self.lock:
            if self.task and not self.task.done():
                remaining = math.ceil(self.expires - time.monotonic())
                if remaining > 0:
                    return f'{self.activation} Valid for about {remaining} more seconds.'
                self.task.cancel()
                with suppress(asyncio.CancelledError):
                    await self.task
            codes = await self.auth.start()
            self.activation = f"Open {codes['verification_url']} and enter code {codes['user_code']}."
            self.expires = time.monotonic() + codes['expires_in']
            self.task = asyncio.create_task(self.poll())
            return f'{self.activation} Valid for {codes["expires_in"]} seconds.'

    async def poll(self):
        try:
            while time.monotonic() < self.expires:
                result = await self.auth.poll()
                if result['status'] == 'authorized':
                    LOGGER.warning('Trakt connected successfully.')
                    return
                await asyncio.sleep(min(result['retry_after_seconds'], max(0, self.expires - time.monotonic())))
            LOGGER.warning('Trakt authorization expired. Restart the container or run trakt-mcp authorize.')
        except TraktError as error:
            LOGGER.warning('Trakt authorization: %s Run trakt-mcp authorize to try again.', error)
        except Exception:
            LOGGER.error('Trakt authorization failed. Check connectivity and persistent storage.')

    async def report(self):
        try:
            LOGGER.warning('Trakt authorization: %s', await self.begin())
        except TraktError as error:
            LOGGER.warning('Trakt authorization: %s Run trakt-mcp authorize to try again.', error)
        except Exception:
            LOGGER.error('Trakt authorization failed. Check connectivity and persistent storage.')

    async def handle(self, _reader, writer):
        task = asyncio.current_task()
        self.handlers.add(task)
        try:
            try:
                message = 'OK ' + await self.begin()
            except TraktError as error:
                message = f'ERROR {error}'
            except Exception:
                message = 'ERROR Trakt authorization failed. Check connectivity and persistent storage.'
            writer.write((message + '\n').encode())
            await writer.drain()
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            try:
                writer.close()
                with suppress(ConnectionError):
                    await writer.wait_closed()
            finally:
                self.handlers.discard(task)

    @asynccontextmanager
    async def serve(self):
        # A second container using the same volume must not replace the live socket.
        with self.socket.with_suffix('.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise TraktError('Another standalone server is using this data volume.') from None
            self.socket.unlink(missing_ok=True)
            async with await asyncio.start_unix_server(self.handle, path=self.socket, backlog=4) as listener:
                self.socket.chmod(0o600)
                setup = asyncio.create_task(self.report()) if not self.auth.tokens else None
                try:
                    yield
                finally:
                    listener.close()
                    listener.abort_clients()
                    tasks = [*self.handlers, *([setup] if setup else [])]
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    async with self.lock:
                        if self.task:
                            self.task.cancel()
                            await asyncio.gather(self.task, return_exceptions=True)
                    await listener.wait_closed()


async def authorize(data_dir):
    try:
        async with asyncio.timeout(30):
            reader, writer = await asyncio.open_unix_connection(data_dir / SOCKET_NAME)
            try:
                response = (await reader.readline()).decode().strip()
            finally:
                writer.close()
                await writer.wait_closed()
    except (OSError, TimeoutError):
        print('Could not reach the local authorization service. Check the container logs.')
        return 1
    success, _, message = response.partition(' ')
    print(message or 'No response from the local authorization service.')
    if success == 'OK':
        print('Check the container logs for the result.')
        return 0
    return 1
