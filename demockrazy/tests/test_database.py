import os
import tempfile

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from demockrazy.database import database_from_env


class DatabaseFromEnvUnitTests(SimpleTestCase):
    def test_defaults_to_sqlite_in_base_dir(self):
        self.assertEqual(
            database_from_env({}, "/srv/app"),
            {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": os.path.join("/srv/app", "db.sqlite3"),
            },
        )

    def test_sqlite_with_own_path(self):
        db = database_from_env(
            {"DEMOCKRAZY_DB_ENGINE": "sqlite", "DEMOCKRAZY_DB_NAME": "/var/lib/x/db.sqlite3"},
            "/srv/app",
        )
        self.assertEqual(db["ENGINE"], "django.db.backends.sqlite3")
        self.assertEqual(db["NAME"], "/var/lib/x/db.sqlite3")

    def test_postgresql(self):
        db = database_from_env(
            {
                "DEMOCKRAZY_DB_ENGINE": "postgresql",
                "DEMOCKRAZY_DB_NAME": "vote",
                "DEMOCKRAZY_DB_USER": "demo",
                "DEMOCKRAZY_DB_PASSWORD": "pw",
                "DEMOCKRAZY_DB_HOST": "db.example.org",
                "DEMOCKRAZY_DB_PORT": "6543",
            },
            "/srv/app",
        )
        self.assertEqual(
            db,
            {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": "vote",
                "USER": "demo",
                "PASSWORD": "pw",
                "HOST": "db.example.org",
                "PORT": "6543",
            },
        )

    def test_postgresql_default_port_and_empty_credentials(self):
        db = database_from_env(
            {"DEMOCKRAZY_DB_ENGINE": "postgresql", "DEMOCKRAZY_DB_NAME": "vote"}, "/srv/app"
        )
        self.assertEqual((db["USER"], db["PASSWORD"], db["HOST"], db["PORT"]), ("", "", "", "5432"))

    def test_password_from_file_strips_trailing_newline(self):
        with tempfile.NamedTemporaryFile("w", suffix=".pw") as f:
            f.write("s3cret\n")
            f.flush()
            db = database_from_env(
                {
                    "DEMOCKRAZY_DB_ENGINE": "postgresql",
                    "DEMOCKRAZY_DB_NAME": "vote",
                    "DEMOCKRAZY_DB_PASSWORD_FILE": f.name,
                },
                "/srv/app",
            )
        self.assertEqual(db["PASSWORD"], "s3cret")

    def test_engine_is_case_and_whitespace_insensitive(self):
        db = database_from_env(
            {"DEMOCKRAZY_DB_ENGINE": " PostgreSQL ", "DEMOCKRAZY_DB_NAME": "vote"}, "/srv/app"
        )
        self.assertEqual(db["ENGINE"], "django.db.backends.postgresql")

    def test_empty_variables_count_as_unset(self):
        self.assertEqual(
            database_from_env({"DEMOCKRAZY_DB_ENGINE": " ", "DEMOCKRAZY_DB_NAME": ""}, "/srv/app"),
            database_from_env({}, "/srv/app"),
        )
        with tempfile.NamedTemporaryFile("w", suffix=".pw") as f:
            f.write("s3cret")
            f.flush()
            db = database_from_env(
                {
                    "DEMOCKRAZY_DB_ENGINE": "postgresql",
                    "DEMOCKRAZY_DB_NAME": "vote",
                    "DEMOCKRAZY_DB_PASSWORD": "",
                    "DEMOCKRAZY_DB_PASSWORD_FILE": f.name,
                },
                "/srv/app",
            )
        self.assertEqual(db["PASSWORD"], "s3cret")

    def test_rejects_invalid_configurations(self):
        for environ in (
            {"DEMOCKRAZY_DB_ENGINE": "postgresql"},
            {"DEMOCKRAZY_DB_ENGINE": "mysql"},
            {
                "DEMOCKRAZY_DB_ENGINE": "postgresql",
                "DEMOCKRAZY_DB_NAME": "vote",
                "DEMOCKRAZY_DB_PASSWORD": "pw",
                "DEMOCKRAZY_DB_PASSWORD_FILE": "/run/pw",
            },
        ):
            with self.subTest(environ=environ), self.assertRaises(ImproperlyConfigured):
                database_from_env(environ, "/srv/app")
