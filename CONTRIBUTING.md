# Contributing

Bug reports and pull requests are welcome.

## Getting started

```bash
git clone https://github.com/jreami/taphook.git
cd taphook
python -m unittest discover -v -s tests -t .
python -m taphook --in-memory
```

The optional checks that CI also runs:

```bash
pip install ruff mypy playwright && playwright install chromium firefox webkit
ruff check .
mypy taphook tests
BROWSER=firefox python -m unittest discover -v -s browser_tests -t .
```

Test coverage is about 95% (81 unit tests plus browser tests). To measure it:

```bash
pip install coverage
coverage run -m unittest discover -s tests -t . && coverage report
```

## Guidelines

- At runtime use only the Python standard library.
- Keep type hints complete (`mypy taphook tests` runs in strict mode).
- Add a test for any change in behaviour.
- The dashboard lives in `taphook/web/`; `ui.py` joins it into one page. There is
  no build step. Never insert captured data as HTML.
- A new signing provider is one function and one entry in `signing.py`, plus a
  test.
- Never log or store signing secrets.

## Licensing of contributions

By opening a pull request you confirm that you wrote the change (or may share it)
and agree that it is licensed under the Apache License 2.0, as described in
section 5 of that license.

Be respectful in issues and reviews; see the
[code of conduct](CODE_OF_CONDUCT.md). Every change is reviewed by the maintainer
before it is merged.
