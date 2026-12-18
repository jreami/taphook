# Security

taphook is a local development tool. It has no user accounts or password, and
it is not meant to be run as a public service.

## Supported versions

Only the latest release receives fixes.

## Reporting a vulnerability

Please do not open a public issue. Use [**Report a vulnerability**](https://github.com/jreami/taphook/security/advisories/new)
under the repository's Security tab. Include steps to reproduce and the version you used.

## Worth knowing

- Captured requests are stored unencrypted in `~/.taphook/requests.db`.
- They can contain tokens and personal data. Press **Clear** or delete the file
  when you are done.
- Signing secrets are never written to disk or sent to the browser.
- WebSocket messages and streamed responses are stored like any other body.
