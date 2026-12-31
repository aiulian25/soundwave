"""App settings serializers"""

from rest_framework import serializers


class AppConfigSerializer(serializers.Serializer):
    """Application configuration"""
    app_name = serializers.CharField()
    version = serializers.CharField()
    sw_host = serializers.URLField()
    audio_quality = serializers.CharField()
    auto_update_ytdlp = serializers.BooleanField()
