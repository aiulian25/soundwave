"""Shared controls for the two ends of an ordinary playlist membership."""

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404


class PlaylistMemberAdmin(admin.ModelAdmin):
    membership_relation = None

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj and getattr(obj, self.membership_relation).exists():
            return (*fields, 'owner')
        return fields

    def save_model(self, request, obj, form, change):
        if change:
            # A membership could have been added while an owner edit was in flight.
            # Django wraps the change form in a transaction. Lock before checking again.
            current = get_object_or_404(self.model.objects.select_for_update(), pk=obj.pk)
            if current.owner_id != obj.owner_id and getattr(current, self.membership_relation).exists():
                raise PermissionDenied('Cannot reassign an owner while playlist memberships exist.')
        super().save_model(request, obj, form, change)
