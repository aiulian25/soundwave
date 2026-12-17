"""App settings API views"""

from django.conf import settings
from django.http import HttpResponse
from rest_framework.response import Response
from appsettings.serializers import AppConfigSerializer
from appsettings import backup as backup_service
from appsettings import backup_format
from common.views import ApiBaseView, AuthenticatedOwnerAccess


class AppConfigView(ApiBaseView):
    """Application configuration endpoint"""

    def get(self, request):
        """Get app configuration"""
        config = {
            'app_name': 'SoundWave',
            'version': '1.0.0',
            'sw_host': settings.SW_HOST,
            'audio_quality': 'best',
            'auto_update_ytdlp': settings.SW_AUTO_UPDATE_YTDLP,
        }
        serializer = AppConfigSerializer(config)
        return Response(serializer.data)


class BackupView(ApiBaseView):
    """Per-user library backup (F14). GET a manifest, POST to build the backup JSON."""
    permission_classes = [AuthenticatedOwnerAccess]

    def get(self, request):
        """Return current-library counts (there is no server-side backup store)."""
        return Response({'library': backup_service.library_counts(request.user)})

    def post(self, request):
        """Build and return the full library backup JSON for the requesting user."""
        try:
            content = backup_format.encode(backup_service.build_backup(request.user))
        except backup_service.BackupValidationError as exc:
            return Response({'error': exc.message}, status=exc.status_code)
        return HttpResponse(content, content_type='application/json', headers={'Cache-Control': 'no-store'})


class RestoreView(ApiBaseView):
    """Restore a library backup for the requesting user (owner-scoped, idempotent)."""
    permission_classes = [AuthenticatedOwnerAccess]

    def post(self, request):
        """Apply the backup, or preview it when ?dry_run=1 (counts only, no writes)."""
        dry_run = request.query_params.get('dry_run') in ('1', 'true', 'True')
        if request.content_type.partition(';')[0].lower() != 'application/json':
            return Response({'error': 'Expected a JSON backup.'}, status=415)
        try:
            # DRF buffers request.data through Django's smaller general body limit.
            # Bound this authenticated endpoint directly, including any whitespace.
            raw = request.read(backup_service.MAX_BACKUP_BYTES + 1)
            backup_service.check_file_size(len(raw))
            summary = backup_service.restore_backup(
                request, backup_format.decode(raw), dry_run=dry_run, raw_size=len(raw),
                recover_legacy=request.query_params.get('recover_legacy') == '1',
            )
        except backup_service.BackupValidationError as exc:
            return Response({'error': exc.message}, status=exc.status_code)
        return Response({'dry_run': dry_run, 'summary': summary})
