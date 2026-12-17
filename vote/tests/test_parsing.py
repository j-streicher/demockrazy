from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from vote.views import parse_choices, parse_mails, validate_mail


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
