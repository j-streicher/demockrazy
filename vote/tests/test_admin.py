from django.contrib.auth.models import User
from django.test import TestCase

from vote.models import Choice, Poll
from vote.tests.helpers import make_poll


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
