import email
import email.policy
import re
import socketserver
import threading
from contextlib import redirect_stdout
from io import StringIO

from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import Choice, Poll, Token


class FakeSMTPServer(socketserver.ThreadingTCPServer):
    """A minimal SMTP server on a free local port that records what it receives.

    It speaks just enough SMTP for smtplib: no TLS and no authentication. Recipients
    listed in ``rejected`` get a 550 on RCPT TO, as a real server answers an unknown
    mailbox.
    """

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), FakeSMTPHandler)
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
        self.wfile.write(line.encode() + b'\r\n')

    def handle(self):
        self.reply('220 fake ESMTP')
        sender, recipients = None, []
        while line := self.rfile.readline():
            command = line.decode('ascii', 'replace').strip()
            verb = command.split(' ', 1)[0].upper()
            if verb in ('EHLO', 'HELO'):
                self.reply('250 fake')
            elif verb == 'MAIL':
                sender, recipients = command.split(':', 1)[1].strip().strip('<>'), []
                self.reply('250 OK')
            elif verb == 'RCPT':
                recipient = command.split(':', 1)[1].strip().strip('<>')
                if recipient in self.server.rejected:
                    self.reply('550 No such user here')
                else:
                    recipients.append(recipient)
                    self.reply('250 OK')
            elif verb == 'DATA':
                self.reply('354 End data with <CR><LF>.<CR><LF>')
                data = []
                while (line := self.rfile.readline()) not in (b'.\r\n', b''):
                    data.append(line[1:] if line.startswith(b'..') else line)
                self.server.messages.append({
                    'from': sender, 'to': recipients,
                    'message': email.message_from_bytes(b''.join(data), policy=email.policy.default),
                })
                self.reply('250 OK')
            elif verb == 'RSET':
                sender, recipients = None, []
                self.reply('250 OK')
            elif verb == 'NOOP':
                self.reply('250 OK')
            elif verb == 'QUIT':
                self.reply('221 Bye')
                return
            else:
                self.reply('502 Command not implemented')


def make_poll(type='simple_choice', choices=('A', 'B', 'C'), voters=2, **fields):
    fields.setdefault('title', 'Poll')
    poll = Poll.objects.create(type=type, question_text='Question?', num_tokens=voters, **fields)
    for text in choices:
        Choice.objects.create(poll=poll, choice_text=text)
    tokens = [Token.objects.create(poll=poll) for _ in range(voters)]
    return poll, tokens


def url(name, poll):
    return reverse('vote:polls:' + name, args=(poll.identifier,))


class ModelTests(TestCase):
    def test_generated_secrets_are_long_and_alphanumeric(self):
        poll, (token,) = make_poll(voters=1)
        for value, length in ((poll.identifier, 64), (poll.creator_token, 256),
                              (token.token_string, 128)):
            self.assertEqual(len(value), length)
            self.assertRegex(value, r'^[A-Za-z0-9]+$')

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
        Choice.objects.filter(poll=poll, choice_text='A').update(votes=1)
        tokens[0].delete()
        self.assertEqual(poll.get_amount_used_unused(), (1, 2, 3))

    def test_deleting_a_poll_deletes_choices_and_tokens(self):
        poll, _ = make_poll()
        poll.delete()
        self.assertFalse(Choice.objects.exists())
        self.assertFalse(Token.objects.exists())


@override_settings(VOTE_SEND_MAILS=True, VOTE_BASE_URL='https://vote.example.org')
class CreateTests(TestCase):
    def post_create(self, **overrides):
        data = {
            'title': 'Lunch', 'type': 'simple_choice', 'description': 'Where?',
            'choices': 'Pizza\n\n  Sushi  \n', 'creator_mail': 'admin@example.org',
            'voter_mails': 'a@example.org\n\nb@example.org\n',
        }
        data.update(overrides)
        return self.client.post(reverse('vote:create'), data)

    def test_index_shows_the_create_form(self):
        response = self.client.get(reverse('vote:index'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'action="%s"' % reverse('vote:create'))

    def test_root_redirects_to_index(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], 'vote/')

    def test_create_stores_poll_choices_and_one_token_per_voter(self):
        response = self.post_create()
        self.assertEqual(response.status_code, 200)
        poll = Poll.objects.get()
        self.assertEqual((poll.title, poll.type, poll.question_text, poll.num_tokens, poll.is_active),
                         ('Lunch', 'simple_choice', 'Where?', 2, True))
        self.assertEqual(list(poll.choice_set.order_by('id').values_list('choice_text', flat=True)),
                         ['Pizza', 'Sushi'])
        self.assertEqual(Token.objects.filter(poll=poll).count(), 2)

    def test_create_mails_the_creator_the_manage_link_and_admin_token(self):
        self.post_create()
        poll = Poll.objects.get()
        creator_mail = mail.outbox[0]
        self.assertEqual(creator_mail.to, ['admin@example.org'])
        self.assertIn('Lunch', creator_mail.subject)
        self.assertIn('https://vote.example.org' + url('manage', poll), creator_mail.body)
        self.assertIn(poll.creator_token, creator_mail.body)

    def test_create_mails_each_voter_a_different_existing_token(self):
        self.post_create()
        poll = Poll.objects.get()
        voter_mails = mail.outbox[1:]
        self.assertEqual(sorted(m.to[0] for m in voter_mails), ['a@example.org', 'b@example.org'])
        link = re.escape('https://vote.example.org' + url('poll', poll)) + r'\?token=([A-Za-z0-9]+)'
        sent = [re.search(link, m.body).group(1) for m in voter_mails]
        self.assertEqual(sorted(sent),
                         sorted(Token.objects.filter(poll=poll).values_list('token_string', flat=True)))
        for m in voter_mails:
            self.assertNotIn(poll.creator_token, m.body)

    @override_settings(VOTE_SEND_MAILS=False)
    def test_create_only_prints_mails_when_sending_is_off(self):
        out = StringIO()
        with redirect_stdout(out):
            self.post_create()
        self.assertEqual(mail.outbox, [])
        self.assertIn('a@example.org', out.getvalue())

    def assert_rejected(self, address, **overrides):
        response = self.post_create(**overrides)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'Mail %s invalid' % address, status_code=400)
        self.assertFalse(Poll.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_create_rejects_a_voter_address_with_a_non_ascii_local_part(self):
        self.assert_rejected('jürgen@example.org', voter_mails='a@example.org\njürgen@example.org')

    def test_create_rejects_a_creator_address_with_a_non_ascii_local_part(self):
        self.assert_rejected('jürgen@example.org', creator_mail='jürgen@example.org')

    def test_create_rejects_malformed_voter_addresses(self):
        for address in ('no-at.example.org', 'two@@example.org', 'a@b@example.org',
                        'a@localhost', 'a@example.', 'with space@example.org'):
            with self.subTest(address=address):
                self.assert_rejected(address, voter_mails=address)

    def test_create_rejects_a_missing_creator_address(self):
        self.assert_rejected('', creator_mail='  ')

    def test_create_accepts_plus_addresses_and_non_ascii_domains(self):
        response = self.post_create(voter_mails='first.last+poll@example.org\na@exämple.org')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Poll.objects.get().num_tokens, 2)

    def test_create_requires_csrf_token(self):
        response = Client(enforce_csrf_checks=True).post(reverse('vote:create'), {'title': 'x'})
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
            VOTE_SEND_MAILS=True, VOTE_BASE_URL='https://vote.example.org',
            EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend',
            EMAIL_HOST='127.0.0.1', EMAIL_PORT=self.smtp.port, EMAIL_USE_TLS=False,
        )
        smtp_settings.enable()
        self.addCleanup(smtp_settings.disable)

    def post_create(self, voters):
        return self.client.post(reverse('vote:create'), {
            'title': 'Grillfest', 'type': 'simple_choice', 'description': 'Wann?',
            'choices': 'Samstag\nSonntag', 'creator_mail': 'admin@example.org',
            'voter_mails': '\n'.join(voters),
        })

    def test_every_mail_reaches_the_server(self):
        response = self.post_create(['a@example.org', 'b@example.org'])
        self.assertEqual(response.status_code, 200)
        recipients = [m['to'] for m in self.smtp.messages]
        self.assertEqual(recipients[0], ['admin@example.org'])
        self.assertCountEqual(recipients[1:], [['a@example.org'], ['b@example.org']])
        self.assertEqual({m['from'] for m in self.smtp.messages}, {'wahlleitung@demo.ckrazy'})

    def test_mails_arrive_decodable_with_umlauts(self):
        self.post_create(['a@example.org'])
        voter_message = self.smtp.messages[1]['message']
        self.assertEqual(voter_message['Subject'], "[demockrazy] Deine Stimme für 'Grillfest'")
        body = voter_message.get_content()
        self.assertIn('Du wurdest eingeladen', body)
        token = Token.objects.get().token_string
        poll = Poll.objects.get()
        self.assertIn('https://vote.example.org%s?token=%s' % (url('poll', poll), token), body)

    def test_a_non_ascii_domain_is_sent_as_punycode(self):
        self.post_create(['a@exämple.org'])
        self.assertEqual(self.smtp.messages[1]['to'], ['a@xn--exmple-cua.org'])

    def test_a_refused_voter_is_reported_and_the_others_still_get_mail(self):
        self.smtp.rejected.add('b@example.org')
        response = self.post_create(['a@example.org', 'b@example.org', 'c@example.org'])
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'b@example.org')
        self.assertContains(response, 'No such user here')
        delivered = [m['to'][0] for m in self.smtp.messages]
        self.assertEqual(sorted(delivered), ['a@example.org', 'admin@example.org', 'c@example.org'])
        # The poll still exists with one token per voter, including the unreachable one.
        self.assertEqual(Token.objects.count(), 3)


class PollPageTests(TestCase):
    def test_poll_page_prefills_the_token(self):
        poll, (token, _) = make_poll()
        response = self.client.get(url('poll', poll), {'token': token.token_string})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="%s"' % token.token_string)
        self.assertNotContains(response, 'This token is invalid')

    def test_poll_page_warns_about_an_unknown_token(self):
        poll, _ = make_poll()
        response = self.client.get(url('poll', poll), {'token': 'bogus'})
        self.assertContains(response, 'This token is invalid')

    def test_unknown_poll_is_404(self):
        self.assertEqual(self.client.get('/vote/doesnotexist/').status_code, 404)

    def test_results_of_an_active_poll_redirect_to_the_poll(self):
        poll, _ = make_poll()
        self.assertRedirects(self.client.get(url('result', poll)), url('poll', poll))

    def test_closed_poll_redirects_to_results(self):
        poll, _ = make_poll(is_active=False)
        self.assertRedirects(self.client.get(url('poll', poll)), url('result', poll))


class VoteTests(TestCase):
    def vote(self, poll, token_string, **ballot):
        return self.client.post(url('vote', poll), {'token': token_string, **ballot})

    def votes(self, poll):
        return dict(poll.choice_set.values_list('choice_text', 'votes'))

    def test_simple_choice_vote_counts_and_consumes_the_token(self):
        poll, (token, _) = make_poll()
        choice = poll.choice_set.get(choice_text='B')
        response = self.vote(poll, token.token_string, choice=choice.pk)
        self.assertRedirects(response, url('success', poll))
        self.assertEqual(self.votes(poll), {'A': 0, 'B': 1, 'C': 0})
        self.assertFalse(Token.objects.filter(pk=token.pk).exists())

    def test_multiple_choice_vote_counts_every_yes(self):
        poll, (token, _) = make_poll(type='multiple_choice')
        a, b, c = poll.choice_set.order_by('id')
        response = self.vote(poll, token.token_string, **{
            'choice%d' % a.pk: 'yes', 'choice%d' % b.pk: 'no', 'choice%d' % c.pk: 'yes'})
        self.assertRedirects(response, url('success', poll))
        self.assertEqual(self.votes(poll), {'A': 1, 'B': 0, 'C': 1})

    def test_a_token_can_only_be_used_once(self):
        poll, (token, _) = make_poll()
        choice = poll.choice_set.first()
        self.vote(poll, token.token_string, choice=choice.pk)
        response = self.vote(poll, token.token_string, choice=choice.pk)
        self.assertContains(response, 'invalid token.')
        self.assertEqual(self.votes(poll)[choice.choice_text], 1)

    def test_a_token_of_another_poll_is_rejected_and_kept(self):
        poll, _ = make_poll()
        other, (foreign_token, _) = make_poll()
        response = self.vote(poll, foreign_token.token_string, choice=poll.choice_set.first().pk)
        self.assertContains(response, 'invalid token.')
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
        self.assertContains(response, 'Please fill out all fields.')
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
        self.assertRedirects(response, url('result', poll))
        self.assertTrue(Token.objects.filter(pk=token.pk).exists())

    def test_vote_requires_csrf_token(self):
        poll, (token, _) = make_poll()
        response = Client(enforce_csrf_checks=True).post(
            url('vote', poll), {'token': token.token_string, 'choice': poll.choice_set.first().pk})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Token.objects.filter(pk=token.pk).exists())


class ManageTests(TestCase):
    def test_wrong_management_token_keeps_the_poll_open(self):
        poll, _ = make_poll()
        response = self.client.post(url('manage', poll), {'token': 'wrong'})
        self.assertContains(response, 'Wrong management token')
        poll.refresh_from_db()
        self.assertTrue(poll.is_active)

    def test_voter_token_cannot_close_the_poll(self):
        poll, (token, _) = make_poll()
        self.client.post(url('manage', poll), {'token': token.token_string})
        poll.refresh_from_db()
        self.assertTrue(poll.is_active)

    def test_creator_token_closes_the_poll(self):
        poll, _ = make_poll()
        response = self.client.post(url('manage', poll), {'token': poll.creator_token})
        self.assertRedirects(response, url('result', poll))
        poll.refresh_from_db()
        self.assertFalse(poll.is_active)


class ResultsTests(TestCase):
    def test_results_show_votes_and_abstentions(self):
        poll, (token, _) = make_poll(choices=('Yes', 'No'))
        Choice.objects.filter(poll=poll, choice_text='Yes').update(votes=1)
        token.delete()
        Poll.objects.filter(pk=poll.pk).update(is_active=False)
        response = self.client.get(url('result', poll))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<td>Yes</td>\n            <td>1</td>', html=False)
        self.assertContains(response, '<td>Abstentions</td>\n        <td>1</td>', html=False)

    def test_results_escape_user_input_in_the_html(self):
        poll, _ = make_poll(choices=('<b>bold</b>',), title='<script>x</script>', is_active=False)
        response = self.client.get(url('result', poll))
        self.assertContains(response, '&lt;script&gt;x&lt;/script&gt;')
        self.assertContains(response, '<td>&lt;b&gt;bold&lt;/b&gt;</td>')
        self.assertNotContains(response, '<script>x</script>')
