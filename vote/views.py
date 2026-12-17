from django.db import transaction
from django.http import HttpResponseRedirect, HttpResponse, HttpResponseBadRequest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db.models import F
from django.shortcuts import render, get_object_or_404
from django.views.decorators.cache import never_cache
from django.urls import reverse
from smtplib import SMTPException
import re

from .models import POLL_TYPES, Poll, Choice, Token

# ASCII local part, since Django would send a non-ASCII one RFC 2047-encoded, which no
# server delivers. The domain may be non-ASCII: Django converts it to punycode. Its labels
# must not be empty, or send_mail raises ValueError after the poll has been saved.
MAIL_ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@(?:[^@\s.]+\.)+[^@\s.]+")


def validate_mail(mail):
    if not MAIL_ADDRESS.fullmatch(mail):
        raise ValidationError("Mail %s invalid" % mail)
    return mail


@never_cache
def poll(request, poll_identifier):
    poll = get_object_or_404(Poll, identifier=poll_identifier)
    token = request.GET.get("token", "")
    error_message = None
    if token:
        try:
            token_object = Token.objects.get(token_string=token)
        except Token.DoesNotExist:
            error_message = "This token is invalid. Maybe you voted already?"
    amount_redeemed_tokens, amount_remaining_tokens, amount_tokens_total = (
        poll.get_amount_used_unused()
    )
    if poll.is_active:
        return render(
            request,
            "vote/poll.html",
            {
                "poll": poll,
                "token": token,
                "amount_redeemed_tokens": amount_redeemed_tokens,
                "amount_remaining_tokens": amount_remaining_tokens,
                "amount_tokens_total": amount_tokens_total,
                "error_message": error_message,
            },
        )
    else:
        return HttpResponseRedirect(reverse("vote:polls:result", args=(poll_identifier,)))


def index(request):
    return render(request, "vote/index.html")


def parse_mails(mails):
    result = []
    for mail in mails.split("\n"):
        mail = mail.strip()
        if not mail:
            continue
        result.append(validate_mail(mail))
    return result


def parse_choices(choices):
    result = []
    for choice in choices.split("\n"):
        choice = choice.strip()
        if not choice:
            continue
        result.append(choice)
    return result


def create(request):
    def create_choice_objects(choices, poll):
        result = []
        for choice in choices:
            choice_obj = Choice(poll=poll, choice_text=choice)
            choice_obj.save()
            result.append(choice_obj)
        return result

    def create_token_objects(poll, amount):
        result = []
        for i in range(amount):
            token = Token(poll=poll)
            token.save()
            result.append(token)
        return result

    def send_mail_or_print(args, print_only=False):
        if print_only:
            print(*args)
        else:
            send_mail(*args, fail_silently=False)

    def send_creator_mail(poll, creator_mail, creator_token, print_only=False):
        manage_url = settings.VOTE_BASE_URL + reverse("vote:polls:manage", args=(poll.identifier,))
        args = (
            settings.VOTE_ADMIN_MAIL_SUBJECT % {"title": poll.title},
            settings.VOTE_ADMIN_MAIL_TEXT
            % {"title": poll.title, "manage_url": manage_url, "creator_token": creator_token},
            settings.VOTE_MAIL_FROM,
            [creator_mail],
        )
        send_mail_or_print(args, print_only)

    def send_mails_with_tokens(poll, voter_mails, tokens, print_only=False):
        token_strings = [token.token_string for token in tokens]
        errors = []
        for voter_mail in voter_mails:
            poll_url_with_token = (
                settings.VOTE_BASE_URL
                + reverse("vote:polls:poll", args=(poll.identifier,))
                + "?token="
                + token_strings.pop()
            )
            args = (
                settings.VOTE_MAIL_SUBJECT % {"title": poll.title},
                settings.VOTE_MAIL_TEXT
                % {
                    "title": poll.title,
                    "poll_url_with_token": poll_url_with_token,
                    "vote_base_url": settings.VOTE_BASE_URL,
                },
                settings.VOTE_MAIL_FROM,
                [voter_mail],
            )
            try:
                send_mail_or_print(args, print_only)
            except SMTPException as e:
                errors.append(str(e))
            except UnicodeEncodeError as e:
                errors.append("%s " % voter_mail + str(e))
        return errors

    p_title = request.POST["title"]
    p_type = request.POST["type"]
    if p_type not in POLL_TYPES:
        raise Exception("Invalid poll type")
    p_description = request.POST["description"]
    creator_mail = request.POST["creator_mail"].strip()
    voter_mails = request.POST["voter_mails"]
    choices = request.POST["choices"]
    try:
        validate_mail(creator_mail)
        voter_mails = parse_mails(voter_mails)
    except ValidationError as e:
        return render(request, "vote/index.html", {"error_message": e.message}, status=400)
    choices = parse_choices(choices)
    poll = Poll(
        title=p_title, type=p_type, num_tokens=len(voter_mails), question_text=p_description
    )
    poll.save()
    choice_objects = create_choice_objects(choices, poll)
    tokens = create_token_objects(poll, len(voter_mails))
    send_creator_mail(poll, creator_mail, poll.creator_token, not settings.VOTE_SEND_MAILS)
    errors = send_mails_with_tokens(poll, voter_mails, tokens, not settings.VOTE_SEND_MAILS)
    context = {"errors": errors}
    return render(request, "vote/create.html", context)


class VoteRejected(Exception):
    pass


class PollClosed(Exception):
    pass


@never_cache
def vote(request, poll_identifier):
    poll = get_object_or_404(Poll, identifier=poll_identifier)
    if not poll.is_active:
        return HttpResponseRedirect(reverse("vote:polls:result", args=(poll_identifier,)))
    token_string = request.POST.get("token", "")
    try:
        with transaction.atomic():
            # Every rejection below raises, so the rollback restores the token.
            # Deleting the token is the condition for counting: of two requests with the same
            # token, only one deletes a row. Starting with a write also makes SQLite take its
            # write lock at once, instead of failing a later upgrade with "database is locked".
            deleted, _ = Token.objects.filter(poll=poll, token_string=token_string).delete()
            if not deleted:
                raise VoteRejected("invalid token.")
            # The lock orders this vote against other votes and against closing the poll, so
            # whoever commits last sees all tokens gone.
            if not Poll.objects.select_for_update().filter(pk=poll.pk, is_active=True).exists():
                raise PollClosed
            if poll.type == "multiple_choice":
                selected = [
                    choice.pk
                    for choice in poll.choice_set.all()
                    if request.POST["choice%i" % choice.pk] == "yes"
                ]
            else:
                selected = [poll.choice_set.get(pk=request.POST["choice"]).pk]
            Choice.objects.filter(pk__in=selected).update(votes=F("votes") + 1)
            if not Token.objects.filter(poll=poll).exists():
                Poll.objects.filter(pk=poll.pk).update(is_active=False)
    except PollClosed:
        return HttpResponseRedirect(reverse("vote:polls:result", args=(poll_identifier,)))
    except VoteRejected as e:
        return vote_error(request, poll, str(e), token_string)
    except KeyError:
        return vote_error(request, poll, "Please fill out all fields.", token_string)
    except Choice.DoesNotExist:
        return vote_error(request, poll, "You didn't select a choice.", token_string)
    return HttpResponseRedirect(reverse("vote:polls:success", args=(poll_identifier,)))


def vote_error(request, poll, message, token_string):
    amount_redeemed_tokens, amount_remaining_tokens, amount_tokens_total = (
        poll.get_amount_used_unused()
    )
    return render(
        request,
        "vote/poll.html",
        {
            "poll": poll,
            "error_message": message,
            "token": token_string,
            "amount_redeemed_tokens": amount_redeemed_tokens,
            "amount_remaining_tokens": amount_remaining_tokens,
            "amount_tokens_total": amount_tokens_total,
        },
    )


@never_cache
def success(request, poll_identifier):
    poll = get_object_or_404(Poll, identifier=poll_identifier)
    return render(request, "vote/success.html", {"poll": poll})


@never_cache
def manage(request, poll_identifier):
    poll = get_object_or_404(Poll, identifier=poll_identifier)
    error_message = None
    if not poll.is_active:
        return HttpResponseRedirect(reverse("vote:polls:result", args=(poll_identifier,)))
    if request.method == "POST":
        token = request.POST["token"]
        if poll.creator_token == token:
            # update(), not save(): it waits for a vote holding the poll's row lock, and does not
            # write back a stale copy of the other fields.
            Poll.objects.filter(pk=poll.pk).update(is_active=False)
            return HttpResponseRedirect(reverse("vote:polls:result", args=(poll_identifier,)))
        error_message = "Wrong management token"
    amount_redeemed_tokens, amount_remaining_tokens, amount_tokens_total = (
        poll.get_amount_used_unused()
    )
    context = {
        "poll": poll,
        "amount_redeemed_tokens": amount_redeemed_tokens,
        "amount_remaining_tokens": amount_remaining_tokens,
        "amount_tokens_total": amount_tokens_total,
        "error_message": error_message,
    }
    return render(request, "vote/manage.html", context)


def results(request, poll_identifier):
    poll = get_object_or_404(Poll, identifier=poll_identifier)
    amount_redeemed_tokens, amount_remaining_tokens, amount_tokens_total = (
        poll.get_amount_used_unused()
    )
    if poll.is_active:
        return HttpResponseRedirect(reverse("vote:polls:poll", args=(poll_identifier,)))
    chart_data = [
        {"name": choice.choice_text, "y": choice.votes} for choice in poll.choice_set.all()
    ]
    if poll.type == "simple_choice":
        chart_data.append({"name": "Abstentions", "y": amount_remaining_tokens})
    return render(
        request,
        "vote/results.html",
        {
            "poll": poll,
            "chart_data": chart_data,
            "amount_redeemed_tokens": amount_redeemed_tokens,
            "amount_remaining_tokens": amount_remaining_tokens,
            "amount_tokens_total": amount_tokens_total,
        },
    )
