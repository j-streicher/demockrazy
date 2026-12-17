import re
from contextlib import redirect_stdout
from io import StringIO

from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from vote.models import Poll, Token
from vote.tests.helpers import FakeSMTPServer, url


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
            # Without it, a server that stops answering hangs the suite instead of failing it.
            EMAIL_TIMEOUT=5,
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
