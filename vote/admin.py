"""The admin, cut back so that a staff account cannot break the voting guarantees.

Whoever reads a voter token can vote with it, and whoever reads the creator token can close the
poll; neither is shown. What a poll counts cannot be changed: choices appear only as a read-only
table on their poll, so they cannot be edited, moved, added or deleted one by one. Tokens are
not registered at all: the poll pages already show how many are left. Deleting a whole poll and
switching `is_active` stay possible.
"""

from django.contrib import admin

from .models import Choice, Poll


class ChoiceInline(admin.TabularInline):
    model = Choice
    fields = readonly_fields = ("choice_text", "votes")
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Poll)
class PollAdmin(admin.ModelAdmin):
    list_display = ("title", "type", "is_active", "pub_date", "num_tokens")
    list_filter = ("is_active", "type")
    search_fields = ("title", "identifier")
    inlines = (ChoiceInline,)
    # `exclude`, not `readonly_fields`: a read-only field would still be displayed.
    exclude = ("creator_token",)
    # Invitation links point at the identifier; num_tokens is the basis of the turnout figures;
    # the type decides how the votes already cast were counted.
    readonly_fields = ("identifier", "num_tokens", "type")
