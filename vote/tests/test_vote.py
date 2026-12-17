import threading
from unittest import mock, skipUnless

from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase

from vote.models import Poll, Token
from vote.tests.helpers import make_poll, url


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
