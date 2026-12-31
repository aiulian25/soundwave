"""Admin interface for user management"""
from django import forms
from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.db import transaction
from django.http import HttpResponseRedirect
from django.template.response import TemplateResponse
from django.utils.html import format_html

from user.account_lifecycle import AccountChangeRefused, account_changes, delete_accounts, reset_factors, set_active
from user.models import Account, UserYouTubeAccount, UserConfig, APIKey
from user.player_settings import player_settings_errors


@admin.register(Account)
class AccountAdmin(BaseUserAdmin):
    """Enhanced admin for Account model with user management"""
    
    list_display = [
        'username',
        'email',
        'is_admin',
        'is_active',
        'storage_usage',
        'channel_count',
        'playlist_count',
        'date_joined',
        'last_login',
    ]
    
    list_filter = [
        'is_admin',
        'is_active',
        'is_staff',
        'is_superuser',
        'two_factor_enabled',
        'date_joined',
    ]
    
    search_fields = ['username', 'email']
    
    fieldsets = (
        ('Account Info', {
            'fields': ('username', 'email', 'password')
        }),
        ('Permissions', {
            'fields': (
                'is_active',
                'is_staff',
                'is_admin',
                'is_superuser',
                'groups',
                'user_permissions',
            )
        }),
        ('Resource Limits', {
            'fields': (
                'storage_quota_gb',
                'storage_used_gb',
                'max_channels',
                'max_playlists',
            )
        }),
        ('Security', {
            'fields': (
                'two_factor_enabled',
            )
        }),
        ('Metadata', {
            'fields': (
                'user_notes',
                'created_by',
                'date_joined',
                'last_login',
            )
        }),
    )
    
    add_fieldsets = (
        ('Create New User', {
            'classes': ('wide',),
            'fields': (
                'username',
                'email',
                'password1',
                'password2',
                'is_admin',
                'is_active',
                'storage_quota_gb',
                'max_channels',
                'max_playlists',
                'user_notes',
            ),
        }),
    )
    
    readonly_fields = ['date_joined', 'last_login', 'storage_used_gb', 'two_factor_enabled']
    
    ordering = ['-date_joined']
    
    def storage_usage(self, obj):
        """Display storage usage with progress bar"""
        percent = obj.storage_percent_used
        if percent > 90:
            color = 'red'
        elif percent > 75:
            color = 'orange'
        else:
            color = 'green'
        
        return format_html(
            '<div style="width:100px; background-color:#f0f0f0; border:1px solid #ccc;">'
            '<div style="width:{}%; background-color:{}; height:20px; text-align:center; color:white;">'
            '{}%'
            '</div></div>',
            min(percent, 100),
            color,
            f'{percent:.1f}'
        )
    storage_usage.short_description = 'Storage'
    
    def channel_count(self, obj):
        """Display channel count with limit"""
        from channel.models import Channel
        count = Channel.objects.filter(owner=obj).count()
        return format_html(
            '<span style="color: {};">{} / {}</span>',
            'red' if count >= obj.max_channels else 'green',
            count,
            obj.max_channels
        )
    channel_count.short_description = 'Channels'
    
    def playlist_count(self, obj):
        """Display playlist count with limit"""
        from playlist.models import Playlist
        count = Playlist.objects.filter(owner=obj).count()
        return format_html(
            '<span style="color: {};">{} / {}</span>',
            'red' if count >= obj.max_playlists else 'green',
            count,
            obj.max_playlists
        )
    playlist_count.short_description = 'Playlists'
    
    def changeform_view(self, request, *args, **kwargs):
        try:
            return super().changeform_view(request, *args, **kwargs)
        except AccountChangeRefused as error:
            self.message_user(request, str(error), messages.ERROR)
            return HttpResponseRedirect(request.path)

    def save_model(self, request, obj, form, change):
        if not change:
            if request.user.is_authenticated:
                obj.created_by = request.user
            return super().save_model(request, obj, form, change)

        # Django handles groups and permissions separately. Don't write an old snapshot
        # of unrelated columns (e.g. a factor reset that committed while the form waited).
        with account_changes([obj.pk]):
            fields = [field.name for field in obj._meta.concrete_fields if field.name in form.changed_data]
            obj.save(update_fields=fields)

    def _delete_accounts(self, request, ids):
        result = delete_accounts(ids, request.user)

        def report_cleanup():
            if result.get('file_errors'):
                self.message_user(request, result['message'], messages.WARNING)

        transaction.on_commit(report_cleanup)

    def delete_model(self, request, obj):
        self._delete_accounts(request, [obj.pk])

    def delete_queryset(self, request, queryset):
        self._delete_accounts(request, queryset.values_list('pk', flat=True))

    def response_action(self, request, queryset):
        # Django's delete_selected writes its audit log before calling delete_queryset.
        # Roll the log back as well if the whole selection cannot be removed.
        try:
            with transaction.atomic():
                return super().response_action(request, queryset)
        except AccountChangeRefused as error:
            self.message_user(request, str(error), messages.ERROR)
            return HttpResponseRedirect(request.get_full_path())

    actions = [
        'recalculate_storage_usage',
        'disable_users',
        'enable_users',
        'reset_2fa',
    ]
    
    def recalculate_storage_usage(self, request, queryset):
        """Bring the displayed storage figure back in line with each account's media."""
        accounts = list(queryset)
        for account in accounts:
            account.calculate_storage_usage()
        self.message_user(request, f'Recalculated storage usage for {len(accounts)} users')
    recalculate_storage_usage.short_description = 'Recalculate storage usage'
    
    @admin.action(permissions=['change'], description='Disable selected users')
    def disable_users(self, request, queryset):
        count = set_active(queryset.values_list('pk', flat=True), False)
        self.message_user(request, f'Disabled {count} users')

    @admin.action(permissions=['change'], description='Enable selected users')
    def enable_users(self, request, queryset):
        count = set_active(queryset.values_list('pk', flat=True), True)
        self.message_user(request, f'Enabled {count} users')

    @admin.action(permissions=['change'], description='Reset 2FA and remove passkeys')
    def reset_2fa(self, request, queryset):
        if request.POST.get('confirm_reset') != 'yes':
            return TemplateResponse(request, 'admin/user/account/reset_factors.html', {
                **self.admin_site.each_context(request),
                'title': 'Reset 2FA and remove passkeys?',
                'accounts': queryset,
            })
        count = reset_factors(queryset.values_list('pk', flat=True))
        self.message_user(request, f'Reset 2FA and removed passkeys for {count} users')


@admin.register(UserYouTubeAccount)
class UserYouTubeAccountAdmin(admin.ModelAdmin):
    """Admin for YouTube accounts"""
    
    list_display = [
        'user',
        'account_name',
        'youtube_channel_name',
        'is_active',
        'auto_download',
        'download_quality',
        'created_date',
    ]
    
    list_filter = [
        'is_active',
        'auto_download',
        'download_quality',
        'created_date',
    ]
    
    search_fields = [
        'user__username',
        'account_name',
        'youtube_channel_name',
        'youtube_channel_id',
    ]
    
    fieldsets = (
        ('Account Info', {
            'fields': (
                'user',
                'account_name',
                'youtube_channel_id',
                'youtube_channel_name',
            )
        }),
        ('Authentication', {
            'fields': (
                'is_active',
                'last_verified',
            )
        }),
        ('Download Settings', {
            'fields': (
                'auto_download',
                'download_quality',
            )
        }),
    )
    
    readonly_fields = ['created_date', 'last_verified']
    
    def get_queryset(self, request):
        """Filter by user if not admin"""
        qs = super().get_queryset(request)
        if request.user.is_superuser or request.user.is_admin:
            return qs
        return qs.filter(user=request.user)


class UserConfigForm(forms.ModelForm):
    """The optional admin edits the same preferences without using the API."""

    def clean(self):
        values = super().clean()
        edits = {key: values[key] for key in self.changed_data if key in values}
        for field, message in player_settings_errors(edits).items():
            self.add_error(field, message)
        return values


@admin.register(UserConfig)
class UserConfigAdmin(admin.ModelAdmin):
    """Admin interface for UserConfig"""

    form = UserConfigForm
    
    list_display = [
        'user',
        'theme',
        'volume',
        'repeat_mode',
        'shuffle_enabled',
        'audio_quality',
        'updated_at',
    ]
    
    list_filter = [
        'theme',
        'repeat_mode',
        'shuffle_enabled',
        'audio_quality',
    ]
    
    search_fields = ['user__username', 'user__email']
    
    fieldsets = (
        ('User', {
            'fields': ('user',)
        }),
        ('UI Preferences', {
            'fields': ('theme',)
        }),
        ('Player Settings', {
            'fields': ('volume', 'repeat_mode', 'shuffle_enabled', 'audio_quality')
        }),
        ('Additional Settings', {
            'fields': ('extra_settings',),
            'classes': ('collapse',)
        }),
        ('Metadata', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )
    
    readonly_fields = ['created_at', 'updated_at']
    
    def get_queryset(self, request):
        """Filter by user if not admin"""
        qs = super().get_queryset(request)
        if request.user.is_superuser or request.user.is_admin:
            return qs
        return qs.filter(user=request.user)


@admin.register(APIKey)
class APIKeyAdmin(admin.ModelAdmin):
    """Admin for API Keys (TubeArchivist-style widget authentication)"""
    
    list_display = [
        'name',
        'user',
        'key_prefix',
        'permission',
        'is_active',
        'scope_summary',
        'created_at',
        'last_used',
    ]
    
    list_filter = [
        'is_active',
        'permission',
        'scope_stats',
        'scope_audio',
        'scope_channels',
        'scope_playlists',
        'scope_downloads',
    ]
    
    search_fields = ['name', 'user__username', 'key_prefix']
    
    readonly_fields = ['key_hash', 'key_prefix', 'created_at', 'last_used']
    
    fieldsets = (
        ('Key Info', {
            'fields': ('user', 'name', 'key_prefix', 'permission', 'is_active')
        }),
        ('Scopes', {
            'fields': (
                'scope_stats',
                'scope_audio',
                'scope_channels',
                'scope_playlists',
                'scope_downloads',
            )
        }),
        ('Metadata', {
            'fields': ('created_at', 'last_used', 'expires_at'),
            'classes': ('collapse',)
        }),
    )
    
    def scope_summary(self, obj):
        """Display active scopes as badges"""
        scopes = []
        if obj.scope_stats:
            scopes.append('stats')
        if obj.scope_audio:
            scopes.append('track artwork')
        if obj.scope_channels:
            scopes.append('channels (reserved)')
        if obj.scope_playlists:
            scopes.append('playlists (reserved)')
        if obj.scope_downloads:
            scopes.append('downloads (reserved)')
        return ', '.join(scopes) if scopes else 'none'
    scope_summary.short_description = 'Scopes'
