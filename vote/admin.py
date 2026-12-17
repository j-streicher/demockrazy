"""The admin, cut back so that a staff account cannot break the voting guarantees.

Whoever reads a voter token can vote with it, and whoever reads the creator token can close the
poll; neither is shown. Vote counts are read-only. Tokens are not registered at all: the poll
pages already show how many are left. Deleting polls and switching `is_active` stay possible.
"""

from django.contrib import admin

from .models import Choice, Poll


@admin.register(Poll)
class PollAdmin(admin.ModelAdmin):
    list_display = ('title', 'type', 'is_active', 'pub_date', 'num_tokens')
    list_filter = ('is_active', 'type')
    search_fields = ('title', 'identifier')
    # `exclude`, not `readonly_fields`: a read-only field would still be displayed.
    exclude = ('creator_token',)
    # Invitation links point at the identifier; num_tokens is the basis of the turnout figures.
    readonly_fields = ('identifier', 'num_tokens')


@admin.register(Choice)
class ChoiceAdmin(admin.ModelAdmin):
    list_display = ('choice_text', 'poll', 'votes')
    list_filter = ('poll',)
    readonly_fields = ('votes',)
