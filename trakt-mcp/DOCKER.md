# Trakt MCP on a NAS or Docker host

Use the `trakt-mcp` directory as the Docker Compose project, including the
Dockerfile and its build context. The same image supports ARM64 and AMD64.
Home Assistant users can continue to install and configure the add-on through
Supervisor. The Docker deployment has no dashboard.

## Create the project

1. Download the repository and make the `trakt-mcp` folder available to the NAS
   Docker manager. Create a Compose project with `compose.yaml` and use this
   folder as the project directory so that the local build context is available.
2. Enter the variables from `.env.example` in the project editor if it supports
   Compose interpolation variables. Otherwise copy the example to `.env`,
   fill it in, and place it next to `compose.yaml` before importing the project.
   If your editor supports neither option, use a Compose project import that
   preserves the project directory. Keep the environment file private.
3. Set `TRAKT_CLIENT_ID` from [your Trakt API application](https://trakt.tv/oauth/applications).
   Set `TRAKT_CLIENT_SECRET` if Trakt issued one. Set `TRAKT_MCP_AUTH_TOKEN` to
   your own random password of at least 32 printable ASCII characters without spaces.
4. For a client on another computer, set `TRAKT_BIND_IP` to the NAS's LAN IP,
   for example `192.168.1.20`. The default `127.0.0.1` accepts connections from
   the Docker host. Optionally change `TRAKT_HOST_PORT` (default `8765`).
   Build and start the project in the NAS Docker manager.

The Docker volume `trakt-data` stores OAuth credentials and the public cache.
Retain it when rebuilding or recreating the container. Treat backups of this
volume as sensitive. The server refreshes Trakt tokens automatically.

## Connect Trakt without SSH

On first start, open the container logs in the Docker manager. Open the official
activation link printed there, enter the short-lived code, and approve access
in Trakt. Look for `Trakt connected successfully.` in the logs.

After a code expires, restart the container to request another code if no
credentials are stored. To request a new code or reconnect an existing account,
open the **running container's terminal** in the Docker manager and enter:

```sh
trakt-mcp authorize
```

Open the link printed in the terminal and enter the code. If an attempt is
already active, this command displays its current code. Check the container
logs for the result. The terminal and the logs show only the user-facing device
code. Keep it private until it expires. For clients, `trakt_get_status` reports
whether credentials are stored.

## Connect an MCP client

Use `http://<nas-ip>:8765/mcp` with an
`Authorization: Bearer <TRAKT_MCP_AUTH_TOKEN>` header. Use the configured host
port if you changed it. See [client configuration examples](DOCS.md).
Avoid forwarding this port from the internet. Use HTTPS or a trusted VPN when
traffic crosses an untrusted network.

- `TRAKT_ALLOWED_NETWORKS` accepts comma-separated CIDRs for the addresses the
  container actually sees. If omitted, the built-in private, local, and
  loopback ranges apply. Docker forwarding may affect the observed source.
- `TRAKT_ALLOWED_HOSTS` accepts comma-separated HTTP host values, including the
  port when the client sends it. Leave empty to use the default behavior.
- `TRAKT_CACHE_TTL_SECONDS=0` disables the persistent public cache.
  `TRAKT_PERSONAL_CACHE_ENABLED=false` disables personal in-memory caching.
- `TRAKT_WRITE_*` categories are all disabled by default. Enable only the
  desired categories using `true`. Confirm individual changes in the MCP
  client's chat before executing them.
- After changing project variables, recreate the container with the new
  configuration and reconnect active MCP client sessions.
