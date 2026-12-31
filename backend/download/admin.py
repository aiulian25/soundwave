"""Download admin"""

from django import forms
from django.contrib import admin

from audio.storage_service import lock_storage_owner
from download.claims import COMPLETED_STATUS, QueueLimitReached, require_queue_room
from download.models import DownloadQueue


class DownloadQueueForm(forms.ModelForm):
    def clean(self):
        data = super().clean()
        if 'owner' not in data or 'status' not in data or data['status'] == COMPLETED_STATUS:
            return data
        # The admin holds its change-form transaction through save. Check the destination
        # account, including a move between accounts or an edit of a completed row.
        account = lock_storage_owner(data['owner'].pk)
        if account is None:
            raise forms.ValidationError('The destination account no longer exists.')
        row = None
        if self.instance.pk:
            row = DownloadQueue.objects.select_for_update().filter(pk=self.instance.pk).first()
        try:
            require_queue_room(account, [row])
        except QueueLimitReached as refusal:
            raise forms.ValidationError(str(refusal)) from refusal
        return data


@admin.register(DownloadQueue)
class DownloadQueueAdmin(admin.ModelAdmin):
    """Download queue admin"""
    form = DownloadQueueForm
    list_display = ('title', 'channel_name', 'status', 'added_date', 'auto_start')
    list_filter = ('status', 'auto_start', 'added_date')
    search_fields = ('title', 'url', 'youtube_id')
