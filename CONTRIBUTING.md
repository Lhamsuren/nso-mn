# Contributing

Create a virtual environment with Python 3.10 or later. Run `python -m pip install -e . pytest` and `python -m pytest -q`.

Keep the core dependency-free. Add offline tests with a fake transport for behaviour changes. Preserve the original API fixtures and prefix new synthetic fixture filenames with `synthetic_`.
