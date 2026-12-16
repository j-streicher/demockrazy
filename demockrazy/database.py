"""Pick the database from environment variables.

DEMOCKRAZY_DB_ENGINE selects ``sqlite`` (the default) or ``postgresql``.
Without any of these variables set this returns the development SQLite
database and never raises, because deployments import the settings first
and override DATABASES afterwards.
"""

import os

from django.core.exceptions import ImproperlyConfigured

PREFIX = 'DEMOCKRAZY_DB_'


def _password(environ):
    password = environ.get(PREFIX + 'PASSWORD')
    password_file = environ.get(PREFIX + 'PASSWORD_FILE')
    if password is not None and password_file is not None:
        raise ImproperlyConfigured(
            f'Set only one of {PREFIX}PASSWORD and {PREFIX}PASSWORD_FILE.')
    if password_file is not None:
        with open(password_file) as f:
            return f.read().rstrip('\r\n')
    return password or ''


def database_from_env(environ, base_dir):
    engine = environ.get(PREFIX + 'ENGINE', 'sqlite').strip().lower()

    if engine == 'sqlite':
        return {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': environ.get(PREFIX + 'NAME') or os.path.join(base_dir, 'db.sqlite3'),
        }

    if engine == 'postgresql':
        name = environ.get(PREFIX + 'NAME')
        if not name:
            raise ImproperlyConfigured(
                f'{PREFIX}NAME is required when {PREFIX}ENGINE is postgresql.')
        return {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': name,
            'USER': environ.get(PREFIX + 'USER', ''),
            'PASSWORD': _password(environ),
            'HOST': environ.get(PREFIX + 'HOST', ''),
            'PORT': environ.get(PREFIX + 'PORT') or '5432',
        }

    raise ImproperlyConfigured(
        f"{PREFIX}ENGINE must be 'sqlite' or 'postgresql', not {engine!r}.")
