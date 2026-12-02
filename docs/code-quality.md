# Code quality checks

Install the backend dependencies and the pinned quality tools, then run the same
checks as CI from the repository root:

```sh
python -m pip install -r backend/requirements.txt -r backend/requirements-quality.txt
python -m ruff check --select E,F,B --ignore E501 .
python -m mypy --ignore-missing-imports backend
```

Ruff checks pycodestyle, Pyflakes and bugbear rules (except line length).
Mypy checks the backend with missing third-party imports ignored; it is not a
strict type-checking configuration. The quality tools are also included in
`backend/requirements-dev.txt`.
