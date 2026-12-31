"""Admin views for user management"""
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from django.db.models import Count, Sum, Q
from django.contrib.auth import get_user_model
from rest_framework.authentication import SessionAuthentication

from common.authentication import CsrfExemptTokenAuthentication
from common.permissions import CanManageUsers
from user.models import UserYouTubeAccount
from user.account_lifecycle import AccountChangeRefused, account_changes, delete_accounts, reset_factors
from user.serializers_admin import (
    UserDetailSerializer,
    UserCreateSerializer,
    UserUpdateSerializer,
    UserStatsSerializer,
)
from channel.models import Channel
from playlist.models import Playlist
from audio.models import Audio

User = get_user_model()


class UserManagementViewSet(viewsets.ModelViewSet):
    """Admin viewset for managing users"""
    queryset = User.objects.all()
    authentication_classes = [CsrfExemptTokenAuthentication, SessionAuthentication]
    permission_classes = [CanManageUsers]
    
    def handle_exception(self, exc):
        if isinstance(exc, AccountChangeRefused):
            exc = ValidationError({'detail': str(exc)})
        return super().handle_exception(exc)

    def get_serializer_class(self):
        if self.action == 'create':
            return UserCreateSerializer
        elif self.action in ['update', 'partial_update']:
            return UserUpdateSerializer
        return UserDetailSerializer
    
    def get_queryset(self):
        """Filter users based on permissions"""
        queryset = User.objects.all()
        
        # Admin sees all, regular users see only themselves
        if not (self.request.user.is_admin or self.request.user.is_superuser):
            queryset = queryset.filter(id=self.request.user.id)
        
        # Add annotations
        queryset = queryset.annotate(
            channels_count=Count('channels', distinct=True),
            playlists_count=Count('playlists', distinct=True),
            audio_count=Count('audio_files', distinct=True),
        )
        
        # Accounts created together share a join time; the id keeps each one on exactly one page.
        return queryset.order_by('-date_joined', '-pk')
    
    @action(detail=True, methods=['get'])
    def stats(self, request, pk=None):
        """Get detailed statistics for a user"""
        user = self.get_object()
        
        stats = {
            'total_channels': Channel.objects.filter(owner=user).count(),
            'active_channels': Channel.objects.filter(owner=user, subscribed=True).count(),
            'total_playlists': Playlist.objects.filter(owner=user).count(),
            'subscribed_playlists': Playlist.objects.filter(owner=user, subscribed=True).count(),
            'total_audio_files': Audio.objects.filter(owner=user).count(),
            'storage_used_gb': user.storage_used_gb,
            'storage_quota_gb': user.storage_quota_gb,
            'storage_percent': user.storage_percent_used,
            'youtube_accounts': UserYouTubeAccount.objects.filter(user=user).count(),
        }
        
        serializer = UserStatsSerializer(stats)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def reset_storage(self, request, pk=None):
        """Recalculate the displayed storage figure from the account's media.

        The route keeps its old name. Zeroing the figure, as it once did, freed nothing and
        left reports wrong until the account was next read.
        """
        user = self.get_object()
        storage_used_gb = user.calculate_storage_usage()
        return Response({'message': 'Storage usage recalculated', 'storage_used_gb': storage_used_gb})
    
    @action(detail=True, methods=['post'])
    def reset_2fa(self, request, pk=None):
        """Disable the authenticator, invalidate backup codes and remove passkeys."""
        reset_factors([self.get_object().pk])
        return Response({'message': '2FA reset successfully'})
    
    @action(detail=True, methods=['post'])
    def toggle_active(self, request, pk=None):
        """Suspend or reactivate a user.

        Suspension is a pause enforced when each credential is checked: sessions, tokens,
        tickets, passkeys and API keys are refused but not revoked, and work again on
        reactivation. Revoking here would also miss the edit form, which sets is_active too.
        """
        target_id = self.get_object().pk
        with account_changes([target_id]) as accounts:
            user = accounts[target_id]
            user.is_active = not user.is_active
            user.save(update_fields=['is_active'])
        return Response({
            'message': f'User {"activated" if user.is_active else "deactivated"}',
            'is_active': user.is_active
        })

    def perform_update(self, serializer):
        """Apply an edit unless it would leave nobody able to manage the instance."""
        target_id = serializer.instance.pk
        with account_changes([target_id]) as accounts:
            serializer.instance = accounts[target_id]
            serializer.save()

    def destroy(self, request, *args, **kwargs):
        """Route the default DELETE through delete_user so on-disk file cleanup
        always runs — never allow a plain cascade that orphans audio files."""
        return self.delete_user(request, *args, **kwargs)

    @action(detail=True, methods=['delete'], url_path='delete_user')
    def delete_user(self, request, pk=None):
        """Remove this account and clean up its unshared files after commit."""
        result = delete_accounts([self.get_object().pk], request.user)
        return Response(result, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'])
    def channels(self, request, pk=None):
        """Get user's channels"""
        user = self.get_object()
        channels = Channel.objects.filter(owner=user).values(
            'id', 'channel_name', 'channel_id', 'subscribed', 'video_count'
        )
        return Response(channels)
    
    @action(detail=True, methods=['get'])
    def playlists(self, request, pk=None):
        """Get user's playlists"""
        user = self.get_object()
        playlists = Playlist.objects.filter(owner=user).values(
            'id', 'title', 'playlist_id', 'subscribed', 'playlist_type'
        )
        return Response(playlists)
    
    @action(detail=False, methods=['get'])
    def system_stats(self, request):
        """Get system-wide statistics"""
        total_users = User.objects.count()
        active_users = User.objects.filter(is_active=True).count()
        admin_users = User.objects.filter(Q(is_admin=True) | Q(is_superuser=True)).count()
        
        total_channels = Channel.objects.count()
        total_playlists = Playlist.objects.count()
        total_audio = Audio.objects.count()
        
        total_storage = User.objects.aggregate(
            used=Sum('storage_used_gb'),
            quota=Sum('storage_quota_gb')
        )
        
        return Response({
            'users': {
                'total': total_users,
                'active': active_users,
                'admin': admin_users,
            },
            'content': {
                'channels': total_channels,
                'playlists': total_playlists,
                'audio_files': total_audio,
            },
            'storage': {
                'used_gb': total_storage['used'] or 0,
                'quota_gb': total_storage['quota'] or 0,
            }
        })
