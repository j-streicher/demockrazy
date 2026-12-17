import json
import re

from django.test import TestCase

from vote.models import Choice, Poll
from vote.tests.helpers import make_poll, url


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
