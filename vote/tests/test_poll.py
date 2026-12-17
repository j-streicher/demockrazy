from django.test import TestCase
from django.urls import reverse

from vote.tests.helpers import make_poll, url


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
