# demockrazy

A simple token based voting system


# Setup

clone the repository

## on nixOS
in root directory

run `nix develop` (or `direnv allow`, `.envrc` loads the flake)


run `./manage.py makemigrations`

run `./manage.py migrate`

run `./manage.py runserver`


app can be found on localhost, port 8000

run `./manage.py test` for the tests (after `makemigrations`; they send mail to a local fake SMTP server)

# Tests

`nix flake check` is the CI for now: it builds the package and runs the whole test suite twice, once on SQLite and once on a throwaway PostgreSQL started inside the build sandbox.

# Database

SQLite is the default (`db.sqlite3` in the project directory). The database is chosen with environment variables:

| Variable | Meaning |
|---|---|
| `DEMOCKRAZY_DB_ENGINE` | `sqlite` (default) or `postgresql` |
| `DEMOCKRAZY_DB_NAME` | SQLite: path to the file (optional); PostgreSQL: database name (required) |
| `DEMOCKRAZY_DB_USER` | PostgreSQL user |
| `DEMOCKRAZY_DB_PASSWORD` | PostgreSQL password |
| `DEMOCKRAZY_DB_PASSWORD_FILE` | file holding the password, instead of `DEMOCKRAZY_DB_PASSWORD` |
| `DEMOCKRAZY_DB_HOST` | PostgreSQL host, or the directory of its Unix socket |
| `DEMOCKRAZY_DB_PORT` | PostgreSQL port (default `5432`) |

Only the database is configured this way. `SECRET_KEY`, `DEBUG`, `ALLOWED_HOSTS` and the mail settings belong to the deployment's own settings module, which imports `demockrazy.settings` and overrides them. Such a module may also set `DATABASES` itself, which takes precedence over these variables.

# Deployment

Production runs on NixOS, from a NixOS module that lives outside this repository. That module provides its own Python environment and uwsgi, and its own settings module (`demockrazy_config`), which imports `demockrazy.settings` and overrides what it needs.

This flake offers the application source as `packages.default`, laid out as `share/demockrazy` (with `manage.py` and `demockrazy/wsgi.py`), so such a module can use it in place of fetching the source itself. Python, Django and (for PostgreSQL) psycopg2 have to come from the deployment, matching its uwsgi.

Migrations are not committed: a deployment has to run `makemigrations` before `migrate`, or ship its own.
