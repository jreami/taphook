<p align="center">
  <img src="https://raw.githubusercontent.com/jreami/taphook/main/docs/logo.png" width="112" alt="taphook logo">
</p>

# taphook

*See every webhook. Replay it until your handler works.*

**A local HTTP capture, inspection and replay debugger** that is one `python -m` away,
with no account, no cloud and no dependencies.

[![CI](https://github.com/jreami/taphook/actions/workflows/ci.yml/badge.svg)](https://github.com/jreami/taphook/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/taphook)](https://pypi.org/project/taphook/)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Dependencies: 0](https://img.shields.io/badge/dependencies-0-brightgreen)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue)](https://github.com/jreami/taphook/blob/main/LICENSE)
![Platforms: Windows, macOS, Linux](https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)

**[Try the live demo in your browser](https://jreami.github.io/taphook/)**: the real dashboard and code, running locally in the page, with sample requests to inspect and replay. Nothing to install.

![taphook demo: a webhook arrives, is inspected and replayed](https://raw.githubusercontent.com/jreami/taphook/main/docs/demo.gif)

![taphook dashboard](https://raw.githubusercontent.com/jreami/taphook/main/docs/dashboard.png)

![taphook analytics](https://raw.githubusercontent.com/jreami/taphook/main/docs/analytics.png)

## Why

Debugging a webhook usually means triggering the event again, adding a `print`,
and repeating. taphook records the exact bytes once so you can inspect, edit and
resend them as often as you like.

- **Capture** any method on any path, byte for byte (JSON, forms, binary)
- **Forward** to your app and see its response next to the request
- **Replay** in one click, or edit the method, URL, headers and body first
- **Search** by path, method or body, and copy any request as cURL
- **A dashboard that shows the route**: sender, taphook, then your app, with
  status and timing, in light or dark
- **Analytics**: success rate, latency percentiles, traffic over time, busiest paths
- **Built-in help**: setup steps, provider commands and keyboard shortcuts
- **Re-sign** replays for Stripe, GitHub, Shopify, Slack, Standard Webhooks
  (including Clerk), Paddle, Linear, Zoom, Dropbox and Typeform
- **Streaming and WebSockets**: server-sent events arrive live, and WebSocket
  messages are passed through and recorded
- **Custom replies**: answer with any status, body or delay to test senders
- **Compare** two requests line by line
- **Export and import** requests as files, with secrets removed from headers
- **Compressed bodies** (gzip, deflate) shown as readable text
- **Private**: data stays in a SQLite file on your machine

## Why not webhook.site, ngrok or the Stripe CLI?

Those are good tools, and taphook is meant to sit beside them, not replace them.
They solve different problems.

| | taphook | Hosted inspectors (webhook.site) | Tunnels (ngrok) | Stripe CLI |
|---|---|---|---|---|
| What it is | A local capture, inspect and replay tool | A public URL that records what it receives | A public URL that reaches your computer | Forwards Stripe events to your computer |
| Where your payloads go | Nowhere: they stay on your computer | To the service's servers | Through the provider's servers | Between Stripe and your computer |
| Account | None | Depends on the plan | Required | Stripe account |
| Senders | Anything that speaks HTTP | Anything | Anything | Stripe only |
| Reachable from the internet | Only if you put a tunnel in front | Yes | Yes | Not needed |

What taphook adds is the loop after the capture:

- **Fully local and private.** Real customer data and production secrets never
  leave your machine, and it works offline.
- **Zero dependencies.** Python 3.10 or newer is the only requirement.
- **Byte-for-byte replay with re-signing.** Edit the event, and taphook signs it
  again for ten providers so your handler's signature check still passes.

When a service must reach your computer, run a tunnel in front of taphook and
use both.

## Quickstart

You need [Python 3.10 or newer](https://www.python.org/downloads/). taphook has
no dependencies.

### Install

```bash
pipx install taphook        # recommended: installs a `taphook` command
taphook
```

Other ways to run it:

```bash
uvx taphook                 # run without installing, with uv
pip install taphook         # into the current environment
```

### Run from the source instead

1. Download this repository (**Code > Download ZIP**, then unzip) or clone it:
   `git clone https://github.com/jreami/taphook.git`
2. Double-click `start-windows.bat` on Windows, or `start-mac.command` on
   macOS. Both also open the dashboard. The first time on a Mac, right-click the
   file and choose **Open** (on newer versions, allow it under **System Settings >
   Privacy & Security**). Or start taphook from a terminal in that folder:

   ```bash
   python3 -m taphook     # macOS and Linux
   py -m taphook          # Windows
   ```

### Use it

Open <http://127.0.0.1:4040/_taphook> and press **Send a test request**.

To pass requests on to your own app, add its address:

```bash
taphook --forward http://localhost:3000
```

Press `Ctrl+C` to stop. Without `--forward`, taphook stores each request and
answers `200 {"status": "captured", ...}`.

## CLI reference

| Flag | Default | Description |
|---|---|---|
| `--port` | `4040` | Listen port (`0` picks a free one) |
| `--host` | `127.0.0.1` | Bind address |
| `--forward URL` | off | Forward captured requests to this base URL |
| `--db PATH` | `~/.taphook/requests.db` | SQLite database file |
| `--in-memory` | off | Keep nothing on disk (excludes `--db`) |
| `--max-requests N` | `500` | Retain only the newest N requests |
| `--max-storage MB` | `512` | Retain at most this many MB of captures; the oldest go first |
| `--timeout SECONDS` | `10.0` | Upstream socket timeout |
| `--reply-status CODE` | `200` | Status to answer with when not forwarding |
| `--reply-body TEXT` | | Body to answer with when not forwarding |
| `--allow-remote-dashboard` | off | Let other computers open the dashboard by IP address, with no password (see Security) |
| `--quiet` | off | No banner or request log |
| `--version` | | Print the version and exit |

Set `NO_COLOR` to disable colored logs. Color is also off when output is piped.

## REST API

| Method and path | Purpose |
|---|---|
| `GET /_taphook` | Dashboard |
| `GET /_taphook/api/requests?q=&method=` | List and search |
| `GET /_taphook/api/requests/<id>` | Headers, body and upstream response |
| `POST /_taphook/api/replay/<id>` | Replay; optional JSON overrides |
| `DELETE /_taphook/api/requests` | Delete everything |
| `GET /_taphook/api/stats?window=900\|3600\|86400\|all` | Analytics |
| `GET /_taphook/api/info` | Server settings |
| `GET, PUT, DELETE /_taphook/api/reply` | Custom reply |
| `GET /_taphook/api/export?id=&redact=0\|1` | Save requests (redacts by default) |
| `POST /_taphook/api/import` | Load an export file |

```bash
curl -X POST http://127.0.0.1:4040/_taphook/api/replay/<id> \
  -H 'Content-Type: application/json' \
  -d '{"target_url":"http://localhost:3000/hook","method":"POST",
       "headers":{"Content-Type":"application/json"},"body":"{\"retry\":true}"}'
```

To re-sign, add `"sign": true` (uses the environment variable) or
`"sign": {"provider": "github", "secret": "..."}`.

`headers`, when given, replaces the captured headers. A replay goes to
`target_url` if given. Otherwise it goes to the `--forward` target (a replay of
a replay reuses its own destination), or to the URL used originally.

## Signature re-signing

Choose **Edit & Replay**, pick the provider under *Signature*, and paste your
webhook secret. It is used for that one replay and never stored.

To have the **Replay** button sign automatically, set a variable before starting
taphook:

| Provider | Variable | Signature header |
|---|---|---|
| Stripe | `TAPHOOK_STRIPE_SECRET` | `Stripe-Signature` |
| GitHub | `TAPHOOK_GITHUB_SECRET` | `X-Hub-Signature-256` |
| Shopify | `TAPHOOK_SHOPIFY_SECRET` | `X-Shopify-Hmac-Sha256` |
| Slack | `TAPHOOK_SLACK_SECRET` | `X-Slack-Signature` |
| Standard Webhooks, Clerk | `TAPHOOK_STANDARD_SECRET` | `webhook-signature` or `svix-signature` |
| Paddle | `TAPHOOK_PADDLE_SECRET` | `Paddle-Signature` |
| Linear | `TAPHOOK_LINEAR_SECRET` | `Linear-Signature` |
| Zoom | `TAPHOOK_ZOOM_SECRET` | `X-Zm-Signature` |
| Dropbox | `TAPHOOK_DROPBOX_SECRET` | `X-Dropbox-Signature` |
| Typeform | `TAPHOOK_TYPEFORM_SECRET` | `Typeform-Signature` |

Timestamp headers that are part of a signature are refreshed too.

```bash
# macOS and Linux
export TAPHOOK_STRIPE_SECRET=whsec_your_secret
# Windows PowerShell
$env:TAPHOOK_STRIPE_SECRET = "whsec_your_secret"
```

Saved secrets are only used for targets on your own computer.

## Dashboard shortcuts

`1` `2` `3` switch views, `/` search, `J` `K` move, `R` replay, `E` edit,
`C` compare, `T` theme, `?` help, `Esc` back.

## How it works

```mermaid
flowchart LR
    sender["Stripe, GitHub, curl, a browser"] --> server["taphook server"]
    server -- "/_taphook" --> dashboard["Dashboard and REST API"]
    server -- "everything else" --> store[("SQLite, WAL mode")]
    server -- "--forward" --> app["Your app"]
    app -- "response, stream or WebSocket" --> server
    dashboard <--> store
```

| Module | Responsibility |
|---|---|
| `server.py` | Read requests, capture, relay responses, streams and WebSockets |
| `forwarding.py`, `websocket.py` | Talk to your app |
| `api.py`, `views.py`, `replay.py` | Dashboard API, access checks and replay |
| `signing.py` | Provider signatures |
| `db.py`, `transfer.py`, `stats.py` | Storage, import and export, analytics |
| `web/` | Dashboard markup, styles and scripts |

## Behavior worth knowing

- **Forwarding** preserves method, path, query, header casing and duplicates,
  and body bytes. Hop-by-hop headers are removed, `Host` and `Content-Length`
  are rewritten, redirects are not followed and proxy variables are ignored.
- **Failures**: an unreachable target yields `502`, a timeout `504`. The request
  is saved either way.
- **Limits**: request bodies up to 10 MiB, upstream responses up to 50 MiB.
  Stored captures are capped at 500 requests and 512 MB, oldest first (see
  `--max-requests` and `--max-storage`). The newest capture is always kept.
- **Search** reads the first 256 KiB of each body, and repeated searches reuse
  their result until something changes.
- **Streaming** (`text/event-stream`, NDJSON) is relayed as it arrives. The
  first 1 MiB is stored, and a stream that stays silent for 5 minutes is closed.
  Replaying a stream collects what arrives within `--timeout`.
- **WebSockets** need `--forward`. taphook stores the first 200 messages (16 KiB
  of each) and declines compression so they stay readable. Connections cannot
  be replayed.
- **Signatures**: a plain replay keeps the original signature headers. Some
  providers reject old timestamps, so use re-signing when needed.
- **Paths**: Python's `http.server` collapses leading `//` to `/`.

## Security

Captured requests can contain API keys and personal data, stored **unencrypted**
(the database file is created owner-readable only).

- The server listens on your computer only, unless you pass `--host`.
- The dashboard and API have **no password**. By default they accept only
  requests from this computer, even with `--host 0.0.0.0`. Webhooks themselves
  are accepted from anywhere.
- `--allow-remote-dashboard` lets other computers use the dashboard **by IP
  address**, for example `http://192.168.1.20:4040/_taphook`, which is what
  Docker needs. Anyone who can reach that port can then read every capture
  (including an unredacted export), delete them all, and use Replay to send
  requests to addresses on your network. Use it only on a network you trust.
- Even with that flag, `/_taphook` still rejects DNS host names other than
  `localhost`, requests that carry `X-Forwarded-*` or `Forwarded` headers, and
  requests started by other websites. A reverse proxy or a named tunnel in front
  of the dashboard therefore gets a 403. To reach the dashboard from another
  machine, use an SSH tunnel (`ssh -L 4040:localhost:4040 host`) instead.
- Webhook endpoints themselves have no password, rate limit or connection cap
  (each connection gets a thread, and custom replies can wait up to 30 seconds).
  Do not expose taphook to the open internet without a firewall or tunnel that
  limits who can connect. taphook prints a warning when it listens beyond
  localhost.
- A tunnel that rewrites `Host` **and** omits forwarding headers would look
  local. Do not use host-header rewriting when exposing taphook.
- Anyone who can send you webhooks can send a fake one. With a saved secret, the
  Replay button signs whatever you selected, so look before you replay.
- Exports remove sensitive headers and query values, but **not** bodies.

See [SECURITY.md](https://github.com/jreami/taphook/blob/main/SECURITY.md) to report a problem.

## Receiving webhooks from the internet

Services such as Stripe or GitHub cannot reach your computer directly. Point any
tunnel tool at port 4040 and use the public address it gives you as the webhook
URL.

## Development

```bash
python -m unittest discover -v -s tests -t .      # no installs needed
pip install ruff mypy playwright && playwright install chromium
ruff check . && mypy taphook tests
python -m unittest discover -v -s browser_tests -t .
```

See [CONTRIBUTING.md](https://github.com/jreami/taphook/blob/main/CONTRIBUTING.md) and the [changelog](https://github.com/jreami/taphook/blob/main/CHANGELOG.md).

## License

taphook is licensed under the [Apache License 2.0](https://github.com/jreami/taphook/blob/main/LICENSE).
