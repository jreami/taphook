# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com), and versions follow
[Semantic Versioning](https://semver.org).

## 0.2.2 - 2027-01-01

### Added
- A live demo on GitHub Pages: the real dashboard and Python code run in the browser with sample requests, so people can try taphook without installing it.
- The new logo, in the dashboard, the README and the social preview image.
- Python 3.14 is tested and listed as supported.

### Changed
- Bug reports and feature requests use issue forms.
- The README screenshots and demo animation show the new logo. The animation is about a sixth of its old size.

## 0.2.1 - 2026-12-19

### Added

- Install with `pipx install taphook`, `uvx taphook` or `pip install taphook`
- Release workflow that publishes to PyPI with trusted publishing

## 0.2.0 - 2026-12-18

### Security

- Exports now also hide session, JWT, password and credential style headers and
  query values, and secrets placed in the URL path.
- Imported requests can no longer be signed with the saved environment secret,
  whichever client asks. A secret typed for one replay still works.
- `--allow-remote-dashboard` is documented as exactly what it does, with the
  real risk stated, and every access case is tested.
- The database file and its WAL files from an earlier run are made owner-only.
- A startup warning explains that webhook endpoints have no password or rate
  limit when listening beyond localhost.

### Fixed

- A client that hangs up no longer prints a traceback.
- Imports sent with chunked encoding may use the 20 MiB import limit.
- An edited Standard Webhooks replay gets a new message id.

### Added

- `--max-storage MB` caps stored captures by size (default 512), alongside
  `--max-requests`. The oldest captures are removed first.
- Search reads the first 256 KiB of each body and reuses results until a change.
- Code of conduct, code owners and an issue chooser.

## 0.1.0 - 2026-12-17

First release.

- Capture any HTTP request and optionally forward it to your app
- Web dashboard with search, filters, analytics, help and a night mode switch
- Replay and edit-and-replay, with re-signing for ten webhook providers
- Custom replies, request comparison, export and import
- Readable gzip and deflate bodies
- Live relay of streaming responses and WebSocket connections
- Start files for Windows and macOS
- SQLite storage with automatic pruning, no third-party dependencies
