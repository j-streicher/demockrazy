from django.test import TestCase

from vote.tests.helpers import make_poll, url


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
