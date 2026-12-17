import email
import email.policy
import json
import os
import re
import socketserver
import tempfile
import threading
from contextlib import redirect_stdout
from io import StringIO
from unittest import mock, skipUnless

from django.contrib.auth.models import User
from django.core import mail
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import connection, connections
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from demockrazy.database import database_from_env

from . import models
from .models import POLL_TYPES, Choice, Poll, Token
from .views import parse_choices, parse_mails, validate_mail


class FakeSMTPServer(socketserver.ThreadingTCPServer):
    """A minimal SMTP server on a free local port that records what it receives.

    It speaks just enough SMTP for smtplib: no TLS and no authentication. Recipients
    listed in ``rejected`` get a 550 on RCPT TO, as a real server answers an unknown
    mailbox.
    """

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeSMTPHandler)
        self.messages = []
        self.rejected = set()
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def port(self):
        return self.server_address[1]

    def start(self):
        self.thread.start()

    def stop(self):
        self.shutdown()
        self.server_close()


class FakeSMTPHandler(socketserver.StreamRequestHandler):
    def reply(self, line):
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self):
        self.reply("220 fake ESMTP")
        sender, recipients = None, []
        while line := self.rfile.readline():
            command = line.decode("ascii", "replace").strip()
            verb = command.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                self.reply("250 fake")
            elif verb == "MAIL":
                sender, recipients = command.split(":", 1)[1].strip().strip("<>"), []
                self.reply("250 OK")
            elif verb == "RCPT":
                recipient = command.split(":", 1)[1].strip().strip("<>")
                if recipient in self.server.rejected:
                    self.reply("550 No such user here")
                else:
                    recipients.append(recipient)
                    self.reply("250 OK")
            elif verb == "DATA":
                self.reply("354 End data with <CR><LF>.<CR><LF>")
                data = []
                while (line := self.rfile.readline()) not in (b".\r\n", b""):
                    data.append(line[1:] if line.startswith(b"..") else line)
                self.server.messages.append(
                    {
                        "from": sender,
                        "to": recipients,
                        "message": email.message_from_bytes(
                            b"".join(data), policy=email.policy.default
                        ),
                    }
                )
                self.reply("250 OK")
            elif verb == "RSET":
                sender, recipients = None, []
                self.reply("250 OK")
            elif verb == "NOOP":
                self.reply("250 OK")
            elif verb == "QUIT":
                self.reply("221 Bye")
                return
            else:
                self.reply("502 Command not implemented")


def make_poll(type="simple_choice", choices=("A", "B", "C"), voters=2, **fields):
    fields.setdefault("title", "Poll")
    poll = Poll.objects.create(type=type, question_text="Question?", num_tokens=voters, **fields)
    for text in choices:
        Choice.objects.create(poll=poll, choice_text=text)
    tokens = [Token.objects.create(poll=poll) for _ in range(voters)]
    return poll, tokens


def url(name, poll):
    return reverse("vote:polls:" + name, args=(poll.identifier,))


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


class ValidateMailUnitTests(SimpleTestCase):
    def test_accepts_common_addresses(self):
        for address in (
            "a@example.org",
            "first.last@example.org",
            "first.last+poll@example.org",
            "o'brien@example.org",
            "x_y-z@sub.example.co.uk",
            "A1@EXAMPLE.ORG",
            "a@exämple.org",
        ):
            with self.subTest(address=address):
                self.assertEqual(validate_mail(address), address)

    def test_rejects_malformed_and_non_ascii_local_parts(self):
        for address in (
            "",
            "a",
            "a@",
            "@example.org",
            "example.org",
            "a@example",
            "a@example.",
            "a@.",
            "a@example..org",
            "a@.example.org",
            "a@@example.org",
            "a@b@example.org",
            "a b@example.org",
            "a@exa mple.org",
            " a@example.org",
            "a@example.org\n",
            "jürgen@example.org",
            "ä@example.org",
            "<a@example.org>",
            "Name <a@example.org>",
            "a@example.org,b@example.org",
        ):
            with self.subTest(address=address):
                with self.assertRaises(ValidationError):
                    validate_mail(address)

    def test_error_names_the_address(self):
        with self.assertRaises(ValidationError) as caught:
            validate_mail("jürgen@example.org")
        self.assertEqual(caught.exception.message, "Mail jürgen@example.org invalid")


class ParseUnitTests(SimpleTestCase):
    def test_parse_mails_strips_skips_blank_lines_and_keeps_order(self):
        self.assertEqual(
            parse_mails("  b@example.org \n\n\na@example.org\n"), ["b@example.org", "a@example.org"]
        )

    def test_parse_mails_handles_windows_line_endings(self):
        # Browsers submit textarea contents with CRLF line endings.
        self.assertEqual(
            parse_mails("a@example.org\r\nb@example.org\r\n"), ["a@example.org", "b@example.org"]
        )

    def test_parse_mails_of_nothing_is_empty(self):
        self.assertEqual(parse_mails(""), [])
        self.assertEqual(parse_mails(" \r\n \n"), [])

    def test_parse_mails_keeps_duplicates(self):
        self.assertEqual(
            parse_mails("a@example.org\na@example.org"), ["a@example.org", "a@example.org"]
        )

    def test_parse_mails_raises_on_the_first_invalid_line(self):
        with self.assertRaises(ValidationError) as caught:
            parse_mails("a@example.org\nbroken\nalso broken")
        self.assertEqual(caught.exception.message, "Mail broken invalid")

    def test_parse_choices_strips_and_skips_blank_lines(self):
        self.assertEqual(parse_choices(" Pizza \r\n\r\n Sushi\n"), ["Pizza", "Sushi"])

    def test_parse_choices_keeps_inner_whitespace_and_markup(self):
        self.assertEqual(parse_choices("New  York\n<b>bold</b>"), ["New  York", "<b>bold</b>"])

    def test_parse_choices_of_nothing_is_empty(self):
        self.assertEqual(parse_choices(""), [])


class RandomStringUnitTests(SimpleTestCase):
    def test_rand_string_has_the_requested_length_and_alphabet(self):
        for length in (0, 1, 64, 300):
            with self.subTest(length=length):
                value = models.rand_string(length)
                self.assertEqual(len(value), length)
                self.assertRegex(value, r"^[A-Za-z0-9]*$")

    def test_rand_string_uses_the_system_random_source(self):
        with mock.patch.object(models.random, "SystemRandom") as system_random:
            system_random.return_value.choice.return_value = "x"
            self.assertEqual(models.rand_string(3), "xxx")

    def test_rand_string_varies(self):
        self.assertEqual(len({models.rand_string(32) for _ in range(50)}), 50)

    def test_admin_token_is_256_characters(self):
        self.assertEqual(len(models.mk_admin_token()), 256)

    def test_poll_types(self):
        self.assertEqual(POLL_TYPES, ["simple_choice", "multiple_choice"])


class UniqueSecretUnitTests(TestCase):
    def test_mk_identifier_draws_again_on_a_collision(self):
        existing, _ = make_poll(voters=0)
        with mock.patch.object(
            models, "rand_string", side_effect=[existing.identifier, "fresh"]
        ) as rand_string:
            self.assertEqual(models.mk_identifier(), "fresh")
        self.assertEqual(rand_string.call_count, 2)
        rand_string.assert_called_with(64)

    def test_mk_token_draws_again_on_a_collision(self):
        _, (existing,) = make_poll(voters=1)
        with mock.patch.object(
            models,
            "rand_string",
            side_effect=[existing.token_string, existing.token_string, "fresh"],
        ) as rand_string:
            self.assertEqual(models.mk_token(), "fresh")
        self.assertEqual(rand_string.call_count, 3)
        rand_string.assert_called_with(128)

    def test_tokens_of_other_polls_count_as_collisions(self):
        # Token strings must be unique across all polls, since vote() looks them up globally.
        _, (existing,) = make_poll(voters=1)
        with mock.patch.object(models, "rand_string", side_effect=[existing.token_string, "fresh"]):
            self.assertEqual(models.mk_token(), "fresh")


class StrUnitTests(SimpleTestCase):
    def test_str_of_poll_choice_and_token(self):
        # An explicit identifier keeps the mk_identifier default from querying the database.
        poll = Poll(title="Lunch", identifier="x")
        self.assertEqual(str(poll), "Lunch")
        self.assertEqual(str(Choice(poll=poll, choice_text="Pizza")), "Lunch - Pizza")
        self.assertEqual(str(Token(poll=poll, token_string="x")), "Lunch Token")


class TokenCountUnitTests(TestCase):
    def test_poll_without_tokens_and_votes(self):
        poll, _ = make_poll(voters=0)
        self.assertEqual(poll.get_amount_used_unused(), (0, 0, 0))

    def test_all_tokens_redeemed(self):
        poll, tokens = make_poll(voters=2)
        for token in tokens:
            token.delete()
        self.assertEqual(poll.get_amount_used_unused(), (2, 0, 2))


class ModelTests(TestCase):
    def test_generated_secrets_are_long_and_alphanumeric(self):
        poll, (token,) = make_poll(voters=1)
        for value, length in (
            (poll.identifier, 64),
            (poll.creator_token, 256),
            (token.token_string, 128),
        ):
            self.assertEqual(len(value), length)
            self.assertRegex(value, r"^[A-Za-z0-9]+$")

    def test_generated_secrets_differ(self):
        first, first_tokens = make_poll()
        second, second_tokens = make_poll()
        self.assertNotEqual(first.identifier, second.identifier)
        self.assertNotEqual(first.creator_token, second.creator_token)
        token_strings = {t.token_string for t in first_tokens + second_tokens}
        self.assertEqual(len(token_strings), 4)

    def test_token_counts_with_num_tokens(self):
        poll, tokens = make_poll(voters=3)
        tokens[0].delete()
        self.assertEqual(poll.get_amount_used_unused(), (1, 2, 3))

    def test_token_counts_without_num_tokens_fall_back_to_votes(self):
        # Polls from before num_tokens existed have it NULL; redeemed tokens are then
        # derived from the vote counts.
        poll, tokens = make_poll(voters=3)
        Poll.objects.filter(pk=poll.pk).update(num_tokens=None)
        poll.refresh_from_db()
        Choice.objects.filter(poll=poll, choice_text="A").update(votes=1)
        tokens[0].delete()
        self.assertEqual(poll.get_amount_used_unused(), (1, 2, 3))

    def test_deleting_a_poll_deletes_choices_and_tokens(self):
        poll, _ = make_poll()
        poll.delete()
        self.assertFalse(Choice.objects.exists())
        self.assertFalse(Token.objects.exists())


@override_settings(VOTE_SEND_MAILS=True, VOTE_BASE_URL="https://vote.example.org")
class CreateTests(TestCase):
    def post_create(self, **overrides):
        data = {
            "title": "Lunch",
            "type": "simple_choice",
            "description": "Where?",
            "choices": "Pizza\n\n  Sushi  \n",
            "creator_mail": "admin@example.org",
            "voter_mails": "a@example.org\n\nb@example.org\n",
        }
        data.update(overrides)
        return self.client.post(reverse("vote:create"), data)

    def test_index_shows_the_create_form(self):
        response = self.client.get(reverse("vote:index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'action="{reverse("vote:create")}"')

    def test_root_redirects_to_index(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "vote/")

    def test_create_stores_poll_choices_and_one_token_per_voter(self):
        response = self.post_create()
        self.assertEqual(response.status_code, 200)
        poll = Poll.objects.get()
        self.assertEqual(
            (poll.title, poll.type, poll.question_text, poll.num_tokens, poll.is_active),
            ("Lunch", "simple_choice", "Where?", 2, True),
        )
        self.assertEqual(
            list(poll.choice_set.order_by("id").values_list("choice_text", flat=True)),
            ["Pizza", "Sushi"],
        )
        self.assertEqual(Token.objects.filter(poll=poll).count(), 2)

    def test_create_mails_the_creator_the_manage_link_and_admin_token(self):
        self.post_create()
        poll = Poll.objects.get()
        creator_mail = mail.outbox[0]
        self.assertEqual(creator_mail.to, ["admin@example.org"])
        self.assertIn("Lunch", creator_mail.subject)
        self.assertIn("https://vote.example.org" + url("manage", poll), creator_mail.body)
        self.assertIn(poll.creator_token, creator_mail.body)

    def test_create_mails_each_voter_a_different_existing_token(self):
        self.post_create()
        poll = Poll.objects.get()
        voter_mails = mail.outbox[1:]
        self.assertEqual(sorted(m.to[0] for m in voter_mails), ["a@example.org", "b@example.org"])
        link = re.escape("https://vote.example.org" + url("poll", poll)) + r"\?token=([A-Za-z0-9]+)"
        sent = [re.search(link, m.body).group(1) for m in voter_mails]
        self.assertEqual(
            sorted(sent),
            sorted(Token.objects.filter(poll=poll).values_list("token_string", flat=True)),
        )
        for m in voter_mails:
            self.assertNotIn(poll.creator_token, m.body)

    @override_settings(VOTE_SEND_MAILS=False)
    def test_create_only_prints_mails_when_sending_is_off(self):
        out = StringIO()
        with redirect_stdout(out):
            self.post_create()
        self.assertEqual(mail.outbox, [])
        self.assertIn("a@example.org", out.getvalue())

    def assert_rejected(self, address, **overrides):
        response = self.post_create(**overrides)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, f"Mail {address} invalid", status_code=400)
        self.assertFalse(Poll.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_create_rejects_a_voter_address_with_a_non_ascii_local_part(self):
        self.assert_rejected("jürgen@example.org", voter_mails="a@example.org\njürgen@example.org")

    def test_create_rejects_a_creator_address_with_a_non_ascii_local_part(self):
        self.assert_rejected("jürgen@example.org", creator_mail="jürgen@example.org")

    def test_create_rejects_malformed_voter_addresses(self):
        for address in (
            "no-at.example.org",
            "two@@example.org",
            "a@b@example.org",
            "a@localhost",
            "a@example.",
            "a@example..org",
            "a@.example.org",
            "with space@example.org",
        ):
            with self.subTest(address=address):
                self.assert_rejected(address, voter_mails=address)

    def test_create_rejects_a_missing_creator_address(self):
        self.assert_rejected("", creator_mail="  ")

    def test_create_accepts_plus_addresses_and_non_ascii_domains(self):
        response = self.post_create(voter_mails="first.last+poll@example.org\na@exämple.org")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Poll.objects.get().num_tokens, 2)

    def test_create_requires_csrf_token(self):
        response = Client(enforce_csrf_checks=True).post(reverse("vote:create"), {"title": "x"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Poll.objects.exists())


class SMTPDeliveryTests(TestCase):
    """Send the poll mails through Django's real SMTP backend to a local fake server."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.smtp = FakeSMTPServer()
        cls.smtp.start()
        cls.addClassCleanup(cls.smtp.stop)

    def setUp(self):
        self.smtp.messages.clear()
        self.smtp.rejected.clear()
        smtp_settings = override_settings(
            VOTE_SEND_MAILS=True,
            VOTE_BASE_URL="https://vote.example.org",
            EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
            EMAIL_HOST="127.0.0.1",
            EMAIL_PORT=self.smtp.port,
            EMAIL_USE_TLS=False,
        )
        smtp_settings.enable()
        self.addCleanup(smtp_settings.disable)

    def post_create(self, voters):
        return self.client.post(
            reverse("vote:create"),
            {
                "title": "Grillfest",
                "type": "simple_choice",
                "description": "Wann?",
                "choices": "Samstag\nSonntag",
                "creator_mail": "admin@example.org",
                "voter_mails": "\n".join(voters),
            },
        )

    def test_every_mail_reaches_the_server(self):
        response = self.post_create(["a@example.org", "b@example.org"])
        self.assertEqual(response.status_code, 200)
        recipients = [m["to"] for m in self.smtp.messages]
        self.assertEqual(recipients[0], ["admin@example.org"])
        self.assertCountEqual(recipients[1:], [["a@example.org"], ["b@example.org"]])
        self.assertEqual({m["from"] for m in self.smtp.messages}, {"wahlleitung@demo.ckrazy"})

    def test_mails_arrive_decodable_with_umlauts(self):
        self.post_create(["a@example.org"])
        voter_message = self.smtp.messages[1]["message"]
        self.assertEqual(voter_message["Subject"], "[demockrazy] Deine Stimme für 'Grillfest'")
        body = voter_message.get_content()
        self.assertIn("Du wurdest eingeladen", body)
        token = Token.objects.get().token_string
        poll = Poll.objects.get()
        self.assertIn(f"https://vote.example.org{url('poll', poll)}?token={token}", body)

    def test_a_non_ascii_domain_is_sent_as_punycode(self):
        self.post_create(["a@exämple.org"])
        self.assertEqual(self.smtp.messages[1]["to"], ["a@xn--exmple-cua.org"])

    def test_a_refused_voter_is_reported_and_the_others_still_get_mail(self):
        self.smtp.rejected.add("b@example.org")
        response = self.post_create(["a@example.org", "b@example.org", "c@example.org"])
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "b@example.org")
        self.assertContains(response, "No such user here")
        delivered = [m["to"][0] for m in self.smtp.messages]
        self.assertEqual(sorted(delivered), ["a@example.org", "admin@example.org", "c@example.org"])
        # The poll still exists with one token per voter, including the unreachable one.
        self.assertEqual(Token.objects.count(), 3)


class PollPageTests(TestCase):
    def test_poll_page_prefills_the_token(self):
        poll, (token, _) = make_poll()
        response = self.client.get(url("poll", poll), {"token": token.token_string})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'value="{token.token_string}"')
        self.assertNotContains(response, "This token is invalid")

    def test_poll_page_warns_about_an_unknown_token(self):
        poll, _ = make_poll()
        response = self.client.get(url("poll", poll), {"token": "bogus"})
        self.assertContains(response, "This token is invalid")

    def test_unknown_poll_is_404(self):
        self.assertEqual(self.client.get("/vote/doesnotexist/").status_code, 404)

    def test_urls_keep_their_paths(self):
        poll, _ = make_poll()
        base = f"/vote/{poll.identifier}/"
        expected = {
            "poll": base,
            "vote": base + "vote",
            "success": base + "success",
            "manage": base + "manage",
            "result": base + "results",
        }
        for name, path in expected.items():
            with self.subTest(name):
                self.assertEqual(url(name, poll), path)
        self.assertEqual(reverse("vote:index"), "/vote/")
        self.assertEqual(reverse("vote:create"), "/vote/create")
        self.assertRedirects(self.client.get("/"), "/vote/")

    def test_an_identifier_with_other_characters_matches_no_url(self):
        poll, _ = make_poll()
        for identifier in (
            poll.identifier + "-",
            poll.identifier + "_",
            poll.identifier + "%C3%A4",
        ):
            with self.subTest(identifier):
                self.assertEqual(self.client.get(f"/vote/{identifier}/").status_code, 404)

    def test_results_of_an_active_poll_redirect_to_the_poll(self):
        poll, _ = make_poll()
        self.assertRedirects(self.client.get(url("result", poll)), url("poll", poll))

    def test_closed_poll_redirects_to_results(self):
        poll, _ = make_poll(is_active=False)
        self.assertRedirects(self.client.get(url("poll", poll)), url("result", poll))


class VoteTests(TestCase):
    def vote(self, poll, token_string, **ballot):
        return self.client.post(url("vote", poll), {"token": token_string, **ballot})

    def votes(self, poll):
        return dict(poll.choice_set.values_list("choice_text", "votes"))

    def test_simple_choice_vote_counts_and_consumes_the_token(self):
        poll, (token, _) = make_poll()
        choice = poll.choice_set.get(choice_text="B")
        response = self.vote(poll, token.token_string, choice=choice.pk)
        self.assertRedirects(response, url("success", poll))
        self.assertEqual(self.votes(poll), {"A": 0, "B": 1, "C": 0})
        self.assertFalse(Token.objects.filter(pk=token.pk).exists())

    def test_multiple_choice_vote_counts_every_yes(self):
        poll, (token, _) = make_poll(type="multiple_choice")
        a, b, c = poll.choice_set.order_by("id")
        response = self.vote(
            poll,
            token.token_string,
            **{f"choice{a.pk}": "yes", f"choice{b.pk}": "no", f"choice{c.pk}": "yes"},
        )
        self.assertRedirects(response, url("success", poll))
        self.assertEqual(self.votes(poll), {"A": 1, "B": 0, "C": 1})

    def test_a_token_can_only_be_used_once(self):
        poll, (token, _) = make_poll()
        choice = poll.choice_set.first()
        self.vote(poll, token.token_string, choice=choice.pk)
        response = self.vote(poll, token.token_string, choice=choice.pk)
        self.assertContains(response, "invalid token.")
        self.assertEqual(self.votes(poll)[choice.choice_text], 1)

    def test_a_token_of_another_poll_is_rejected_and_kept(self):
        poll, _ = make_poll()
        other, (foreign_token, _) = make_poll()
        response = self.vote(poll, foreign_token.token_string, choice=poll.choice_set.first().pk)
        self.assertContains(response, "invalid token.")
        self.assertTrue(Token.objects.filter(pk=foreign_token.pk).exists())
        self.assertEqual(sum(self.votes(poll).values()), 0)

    def test_a_choice_of_another_poll_is_rejected(self):
        poll, (token, _) = make_poll()
        other, _ = make_poll()
        response = self.vote(poll, token.token_string, choice=other.choice_set.first().pk)
        self.assertContains(response, "You didn&#x27;t select a choice.")
        self.assertTrue(Token.objects.filter(pk=token.pk).exists())
        self.assertEqual(sum(self.votes(other).values()), 0)

    def test_a_vote_without_a_choice_keeps_the_token(self):
        poll, (token, _) = make_poll()
        response = self.vote(poll, token.token_string)
        self.assertContains(response, "Please fill out all fields.")
        self.assertTrue(Token.objects.filter(pk=token.pk).exists())

    def test_redeeming_the_last_token_closes_the_poll(self):
        poll, (first, second) = make_poll()
        choice = poll.choice_set.first()
        self.vote(poll, first.token_string, choice=choice.pk)
        poll.refresh_from_db()
        self.assertTrue(poll.is_active)
        self.vote(poll, second.token_string, choice=choice.pk)
        poll.refresh_from_db()
        self.assertFalse(poll.is_active)

    def test_voting_on_a_closed_poll_redirects_to_results(self):
        poll, (token, _) = make_poll(is_active=False)
        response = self.vote(poll, token.token_string, choice=poll.choice_set.first().pk)
        self.assertRedirects(response, url("result", poll))
        self.assertTrue(Token.objects.filter(pk=token.pk).exists())

    def test_a_poll_closed_during_the_vote_keeps_the_token(self):
        poll, (token, _) = make_poll()
        closed = Poll.objects.filter(pk=poll.pk, is_active=False)
        with mock.patch.object(Poll.objects, "select_for_update", return_value=closed):
            response = self.vote(poll, token.token_string, choice=poll.choice_set.first().pk)
        self.assertRedirects(response, url("result", poll), fetch_redirect_response=False)
        self.assertTrue(Token.objects.filter(pk=token.pk).exists())
        self.assertEqual(sum(self.votes(poll).values()), 0)

    def test_vote_requires_csrf_token(self):
        poll, (token, _) = make_poll()
        response = Client(enforce_csrf_checks=True).post(
            url("vote", poll), {"token": token.token_string, "choice": poll.choice_set.first().pk}
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Token.objects.filter(pk=token.pk).exists())


class ManageTests(TestCase):
    def test_manage_page_shows_the_form_and_token_state(self):
        poll, tokens = make_poll(voters=3)
        tokens[0].delete()
        response = self.client.get(url("manage", poll))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'action="{url("manage", poll)}"')
        self.assertNotContains(response, "Wrong management token")
        self.assertNotContains(response, poll.creator_token)
        self.assertEqual(
            (
                response.context["amount_redeemed_tokens"],
                response.context["amount_remaining_tokens"],
                response.context["amount_tokens_total"],
            ),
            (1, 2, 3),
        )

    def test_manage_page_of_a_closed_poll_redirects_to_results(self):
        poll, _ = make_poll(is_active=False)
        self.assertRedirects(self.client.get(url("manage", poll)), url("result", poll))
        response = self.client.post(url("manage", poll), {"token": poll.creator_token})
        self.assertRedirects(response, url("result", poll))

    def test_wrong_management_token_keeps_the_poll_open(self):
        poll, _ = make_poll()
        response = self.client.post(url("manage", poll), {"token": "wrong"})
        self.assertContains(response, "Wrong management token")
        poll.refresh_from_db()
        self.assertTrue(poll.is_active)

    def test_voter_token_cannot_close_the_poll(self):
        poll, (token, _) = make_poll()
        self.client.post(url("manage", poll), {"token": token.token_string})
        poll.refresh_from_db()
        self.assertTrue(poll.is_active)

    def test_creator_token_closes_the_poll(self):
        poll, _ = make_poll()
        response = self.client.post(url("manage", poll), {"token": poll.creator_token})
        self.assertRedirects(response, url("result", poll))
        poll.refresh_from_db()
        self.assertFalse(poll.is_active)


class ResultsTests(TestCase):
    def test_results_show_votes_and_abstentions(self):
        poll, (token, _) = make_poll(choices=("Yes", "No"))
        Choice.objects.filter(poll=poll, choice_text="Yes").update(votes=1)
        token.delete()
        Poll.objects.filter(pk=poll.pk).update(is_active=False)
        response = self.client.get(url("result", poll))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<td>Yes</td>\n            <td>1</td>", html=False)
        self.assertContains(response, "<td>Abstentions</td>\n        <td>1</td>", html=False)

    def test_results_escape_user_input_in_the_html(self):
        poll, _ = make_poll(choices=("<b>bold</b>",), title="<script>x</script>", is_active=False)
        response = self.client.get(url("result", poll))
        self.assertContains(response, "&lt;script&gt;x&lt;/script&gt;")
        self.assertContains(response, "<td>&lt;b&gt;bold&lt;/b&gt;</td>")
        self.assertNotContains(response, "<script>x</script>")

    def test_results_pass_choice_texts_to_the_chart_as_json(self):
        texts = ("ends in a backslash \\", "</script><script>alert('x')</script>")
        poll, _ = make_poll(choices=texts, is_active=False)
        response = self.client.get(url("result", poll))
        content = response.content.decode()
        self.assertNotIn("<script>alert('x')</script>", content)
        payload = re.search(
            r'<script id="results-data" type="application/json">(.*?)</script>', content, re.S
        )
        self.assertIsNotNone(payload)
        names = [point["name"] for point in json.loads(payload.group(1))]
        self.assertEqual(names, [*texts, "Abstentions"])


class TokenPagesAreNotCachedTests(TestCase):
    def test_pages_that_carry_a_token_send_no_store(self):
        poll, (token, _) = make_poll()
        responses = {
            "poll": self.client.get(url("poll", poll), {"token": token.token_string}),
            "vote": self.client.post(url("vote", poll), {"token": "wrong"}),
            "success": self.client.get(url("success", poll)),
            "manage": self.client.get(url("manage", poll)),
        }
        for name, response in responses.items():
            with self.subTest(name):
                self.assertIn("no-store", response.get("Cache-Control", ""))


class AdminTests(TestCase):
    """A staff account must neither read tokens nor change what a poll counts."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "pw"))
        self.poll, self.tokens = make_poll(choices=("Pizza",))
        self.choice = self.poll.choice_set.get()
        Choice.objects.filter(pk=self.choice.pk).update(votes=7)
        self.change_url = f"/admin/vote/poll/{self.poll.pk}/change/"

    def post_poll(self, **fields):
        data = {
            "title": "Poll",
            "type": "simple_choice",
            "question_text": "Q?",
            "pub_date_0": "2026-01-01",
            "pub_date_1": "00:00:00",
            "is_active": "on",
            "choice_set-TOTAL_FORMS": "1",
            "choice_set-INITIAL_FORMS": "1",
            "choice_set-MIN_NUM_FORMS": "0",
            "choice_set-MAX_NUM_FORMS": "1000",
            "choice_set-0-id": str(self.choice.pk),
            "choice_set-0-poll": str(self.poll.pk),
        }
        data.update(fields)
        return self.client.post(self.change_url, data)

    def test_tokens_and_choices_have_no_admin_pages(self):
        for page in (
            "/admin/vote/token/",
            "/admin/vote/choice/",
            f"/admin/vote/choice/{self.choice.pk}/change/",
        ):
            with self.subTest(page):
                self.assertEqual(self.client.get(page).status_code, 404)

    def test_no_token_is_shown(self):
        for page in ("/admin/vote/poll/", self.change_url):
            with self.subTest(page):
                content = self.client.get(page).content.decode()
                self.assertNotIn(self.poll.creator_token, content)
                for token in self.tokens:
                    self.assertNotIn(token.token_string, content)

    def test_choices_are_shown_read_only_on_the_poll(self):
        response = self.client.get(self.change_url)
        self.assertContains(response, "Pizza")
        self.assertContains(response, "7")
        self.assertNotContains(response, 'name="choice_set-0-choice_text"')
        self.assertNotContains(response, 'name="choice_set-0-votes"')
        self.assertNotContains(response, 'name="choice_set-__prefix__-')

    def test_posted_choice_fields_are_ignored(self):
        response = self.post_poll(
            **{
                "choice_set-0-choice_text": "Renamed",
                "choice_set-0-votes": "9999",
                "choice_set-0-DELETE": "on",
            }
        )
        self.assertEqual(response.status_code, 302)
        self.choice.refresh_from_db()
        self.assertEqual((self.choice.choice_text, self.choice.votes), ("Pizza", 7))

    def test_a_choice_cannot_be_moved_to_another_poll(self):
        other, _ = make_poll(choices=("Pasta",))
        self.post_poll(**{"choice_set-0-poll": str(other.pk)})
        self.choice.refresh_from_db()
        self.assertEqual(self.choice.poll_id, self.poll.pk)

    def test_posted_identifier_type_and_creator_token_are_ignored(self):
        before = Poll.objects.get(pk=self.poll.pk)
        response = self.post_poll(
            title="Renamed",
            type="multiple_choice",
            identifier="x" * 64,
            creator_token="y" * 256,
            num_tokens="99",
        )
        self.assertEqual(response.status_code, 302)
        after = Poll.objects.get(pk=self.poll.pk)
        self.assertEqual(after.title, "Renamed")
        self.assertEqual(
            (after.identifier, after.creator_token, after.num_tokens, after.type),
            (before.identifier, before.creator_token, before.num_tokens, before.type),
        )

    def test_a_poll_can_still_be_deleted(self):
        response = self.client.post(f"/admin/vote/poll/{self.poll.pk}/delete/", {"post": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Poll.objects.filter(pk=self.poll.pk).exists())
        self.assertFalse(Choice.objects.filter(pk=self.choice.pk).exists())


@skipUnless(connection.vendor == "postgresql", "needs row locks: SQLite has a single writer")
class ConcurrentVoteTests(TransactionTestCase):
    """Two vote requests overlap, in a fixed order rather than by chance.

    The first request is held just before it commits. The second then runs until it finishes or
    waits for a lock the first one holds, and only then is the first released.
    """

    def overlap(self, first, second):
        at_commit, release = threading.Event(), threading.Event()
        responses = {}

        def run(name, data, hold):
            try:
                if hold:
                    db = connections["default"]
                    commit = db.commit

                    def held_commit():
                        at_commit.set()
                        release.wait(10)
                        commit()

                    db.commit = held_commit
                responses[name] = Client().post(url("vote", self.poll), data)
            finally:
                connections.close_all()

        a = threading.Thread(target=run, args=("first", first, True))
        b = threading.Thread(target=run, args=("second", second, False))
        a.start()
        self.assertTrue(at_commit.wait(10), "the first request never reached its commit")
        b.start()
        for _ in range(200):
            if not b.is_alive() or self.waiting_for_a_lock():
                break
            threading.Event().wait(0.05)
        release.set()
        a.join(10)
        b.join(10)
        return responses["first"], responses["second"]

    def waiting_for_a_lock(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            return cursor.fetchone()[0] > 0

    def votes(self):
        return dict(self.poll.choice_set.values_list("choice_text", "votes"))

    def test_one_token_sent_twice_at_once_counts_once(self):
        self.poll, (token, _) = make_poll()
        ballot = {
            "token": token.token_string,
            "choice": self.poll.choice_set.get(choice_text="A").pk,
        }
        first, second = self.overlap(ballot, ballot)
        self.assertEqual(self.votes(), {"A": 1, "B": 0, "C": 0})
        self.assertRedirects(first, url("success", self.poll), fetch_redirect_response=False)
        self.assertContains(second, "invalid token.")

    def test_the_last_two_votes_at_once_close_the_poll(self):
        self.poll, (one, two) = make_poll()
        a, b = self.poll.choice_set.order_by("id")[:2]
        self.overlap(
            {"token": one.token_string, "choice": a.pk}, {"token": two.token_string, "choice": b.pk}
        )
        self.assertEqual(self.votes(), {"A": 1, "B": 1, "C": 0})
        self.poll.refresh_from_db()
        self.assertFalse(self.poll.is_active)
