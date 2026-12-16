"""Pick the database from environment variables.

DEMOCKRAZY_DB_ENGINE selects ``sqlite`` (the default) or ``postgresql``.
Without any of these variables set this returns the development SQLite
database and never raises, because deployments import the settings first
and override DATABASES afterwards.
"""

import os

from django.core.exceptions import ImproperlyConfigured

PREFIX = 'DEMOCKRAZY_DB_'


def _get(environ, key):
    """An empty variable counts as unset, as systemd and NixOS easily set empty values."""
    return environ.get(PREFIX + key) or None


def _password(environ):
    password = _get(environ, 'PASSWORD')
    password_file = _get(environ, 'PASSWORD_FILE')
    if password is not None and password_file is not None:
        raise ImproperlyConfigured(
            f'Set only one of {PREFIX}PASSWORD and {PREFIX}PASSWORD_FILE.')
    if password_file is not None:
        with open(password_file) as f:
            return f.read().rstrip('\r\n')
    return password or ''


def database_from_env(environ, base_dir):
    engine = (_get(environ, 'ENGINE') or '').strip().lower() or 'sqlite'

    if engine == 'sqlite':
        return {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': _get(environ, 'NAME') or os.path.join(base_dir, 'db.sqlite3'),
        }

    if engine == 'postgresql':
        name = _get(environ, 'NAME')
        if not name:
            raise ImproperlyConfigured(
                f'{PREFIX}NAME is required when {PREFIX}ENGINE is postgresql.')
        return {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': name,
            'USER': _get(environ, 'USER') or '',
            'PASSWORD': _password(environ),
            'HOST': _get(environ, 'HOST') or '',
            'PORT': _get(environ, 'PORT') or '5432',
        }

    raise ImproperlyConfigured(
        f"{PREFIX}ENGINE must be 'sqlite' or 'postgresql', not {engine!r}.")
