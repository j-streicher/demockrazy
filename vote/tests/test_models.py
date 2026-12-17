from unittest import mock

from django.test import SimpleTestCase, TestCase

from vote import models
from vote.models import POLL_TYPES, Choice, Poll, Token
from vote.tests.helpers import make_poll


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
