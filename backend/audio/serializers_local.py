"""Serializers for local audio files"""

from django.core.files.images import get_image_dimensions
from django.db import transaction
from django.db.models import Case, When
from rest_framework import serializers

from audio.artwork_images import MAX_ARTWORK_BYTES, MAX_ARTWORK_PIXELS
from common.pagination import PAGE_SIZE
from audio.models_local import LocalAudio, LocalAudioPlaylist, LocalAudioPlaylistItem

BYTES_PER_MB = 1024 * 1024
COVER_TOO_LARGE_MESSAGE = f'Image too large. Maximum size is {MAX_ARTWORK_BYTES // BYTES_PER_MB} MB.'
COVER_DIMENSIONS_TOO_LARGE_MESSAGE = 'Image dimensions are too large.'
COVER_UNREADABLE_MESSAGE = 'Image dimensions could not be read.'


def bounded_cover_image(upload):
    """An uploaded cover held to the byte and pixel limits of artwork kept from elsewhere.

    `None` clears the cover and passes through.
    """
    if upload is None:
        return upload
    if upload.size > MAX_ARTWORK_BYTES:
        raise serializers.ValidationError(COVER_TOO_LARGE_MESSAGE)

    width, height = get_image_dimensions(upload)
    if not width or not height:
        raise serializers.ValidationError(COVER_UNREADABLE_MESSAGE)
    if width * height > MAX_ARTWORK_PIXELS:
        raise serializers.ValidationError(COVER_DIMENSIONS_TOO_LARGE_MESSAGE)
    return upload


class LocalAudioSerializer(serializers.ModelSerializer):
    """Serializer for local audio files"""
    file_size_mb = serializers.FloatField(read_only=True)
    duration_formatted = serializers.CharField(read_only=True)
    file_url = serializers.SerializerMethodField()
    cover_art_url = serializers.SerializerMethodField()
    
    class Meta:
        model = LocalAudio
        fields = [
            'id',
            'title',
            'artist',
            'album',
            'year',
            'genre',
            'track_number',
            'file',
            'file_url',
            'file_size',
            'file_size_mb',
            'duration',
            'duration_formatted',
            'audio_format',
            'bitrate',
            'sample_rate',
            'channels',
            'cover_art',
            'cover_art_url',
            'original_filename',
            'uploaded_date',
            'modified_date',
            'play_count',
            'last_played',
            'tags',
            'notes',
            'is_favorite',
        ]
        # `file` too: uploads go through LocalAudioUploadSerializer's checks, and a metadata
        # update must not be a way to swap the bytes around them.
        read_only_fields = [
            'id',
            'file',
            'file_size',
            'duration',
            'audio_format',
            'bitrate',
            'sample_rate',
            'channels',
            'original_filename',
            'uploaded_date',
            'modified_date',
            'play_count',
            'last_played',
        ]
    
    @transaction.atomic
    def update(self, instance, validated_data):
        # Multipart PUT treats an omitted checkbox as false. A rename alone must
        # leave the favorite unchanged, including one set during validation.
        if 'is_favorite' not in self.initial_data:
            validated_data.pop('is_favorite', None)
        current = LocalAudio.objects.select_for_update().get(pk=instance.pk, owner_id=instance.owner_id)
        if validated_data:
            for field, value in validated_data.items():
                setattr(current, field, value)
            # Keep FileField's upload handling and the metadata modification time.
            current.save(update_fields=[*validated_data, 'modified_date'])
        return current

    def validate_cover_art(self, value):
        return bounded_cover_image(value)

    def get_file_url(self, obj):
        """Get full URL for audio file"""
        request = self.context.get('request')
        if obj.file and request:
            return request.build_absolute_uri(obj.file.url)
        return None
    
    def get_cover_art_url(self, obj):
        """Get full URL for cover art"""
        request = self.context.get('request')
        if obj.cover_art and request:
            return request.build_absolute_uri(obj.cover_art.url)
        return None


class LocalAudioUploadSerializer(serializers.ModelSerializer):
    """Serializer for uploading local audio files"""
    # Make title optional - will be extracted from ID3 tags if not provided
    title = serializers.CharField(required=False, allow_blank=True, max_length=500)
    
    # Allowed audio file extensions and MIME types
    ALLOWED_EXTENSIONS = {'mp3', 'flac', 'm4a', 'ogg', 'opus', 'wav', 'wma', 'aac', 'webm'}
    ALLOWED_MIME_TYPES = {
        'audio/mpeg', 'audio/mp3', 'audio/flac', 'audio/x-flac',
        'audio/mp4', 'audio/m4a', 'audio/x-m4a', 'audio/ogg',
        'audio/opus', 'audio/wav', 'audio/x-wav', 'audio/x-ms-wma',
        'audio/aac', 'audio/webm'
    }
    
    class Meta:
        model = LocalAudio
        fields = [
            'file',
            'title',
            'artist',
            'album',
            'year',
            'genre',
            'track_number',
            'cover_art',
            'tags',
            'notes',
        ]
    
    def validate_cover_art(self, value):
        return bounded_cover_image(value)

    def validate_file(self, value):
        """Validate uploaded audio file type and size"""
        # Check file extension
        if '.' not in value.name:
            raise serializers.ValidationError("File must have an extension")
        
        file_extension = value.name.rsplit('.', 1)[-1].lower()
        if file_extension not in self.ALLOWED_EXTENSIONS:
            raise serializers.ValidationError(
                f"Invalid file type. Allowed: {', '.join(sorted(self.ALLOWED_EXTENSIONS))}"
            )
        
        # Check content type if available
        if hasattr(value, 'content_type') and value.content_type:
            # Allow application/octet-stream since browsers may not detect audio types
            if value.content_type != 'application/octet-stream' and value.content_type not in self.ALLOWED_MIME_TYPES:
                raise serializers.ValidationError(
                    f"Invalid content type: {value.content_type}"
                )
        
        # Check file size (max 500MB)
        max_size = 500 * 1024 * 1024
        if value.size > max_size:
            raise serializers.ValidationError(
                f"File too large. Maximum size is 500MB."
            )
        
        return value
    
    def create(self, validated_data):
        """Extract metadata and create local audio"""
        file = validated_data['file']
        
        # Set original filename
        validated_data['original_filename'] = file.name
        validated_data['file_size'] = file.size
        
        # Extract audio format from filename
        file_extension = file.name.split('.')[-1].lower()
        validated_data['audio_format'] = file_extension
        
        # Try to extract metadata using mutagen
        try:
            from mutagen import File as MutagenFile
            audio_file = MutagenFile(file)
            
            if audio_file:
                # Get duration
                if hasattr(audio_file.info, 'length'):
                    validated_data['duration'] = int(audio_file.info.length)
                
                # Get bitrate
                if hasattr(audio_file.info, 'bitrate'):
                    validated_data['bitrate'] = int(audio_file.info.bitrate / 1000)  # Convert to kbps
                
                # Get sample rate
                if hasattr(audio_file.info, 'sample_rate'):
                    validated_data['sample_rate'] = audio_file.info.sample_rate
                
                # Get channels
                if hasattr(audio_file.info, 'channels'):
                    validated_data['channels'] = audio_file.info.channels
                
                # Extract ID3 tags if not provided
                if not validated_data.get('title'):
                    validated_data['title'] = audio_file.get('TIT2', [file.name])[0] if hasattr(audio_file, 'get') else file.name
                
                if not validated_data.get('artist'):
                    validated_data['artist'] = audio_file.get('TPE1', [''])[0] if hasattr(audio_file, 'get') else ''
                
                if not validated_data.get('album'):
                    validated_data['album'] = audio_file.get('TALB', [''])[0] if hasattr(audio_file, 'get') else ''
        except Exception as e:
            # If metadata extraction fails, use filename as title
            if not validated_data.get('title'):
                validated_data['title'] = file.name
        
        return super().create(validated_data)


class LocalAudioPlaylistItemSerializer(serializers.ModelSerializer):
    """Serializer for playlist items"""
    audio_data = LocalAudioSerializer(source='audio', read_only=True)
    
    class Meta:
        model = LocalAudioPlaylistItem
        fields = ['id', 'audio', 'audio_data', 'position', 'added_date']
        read_only_fields = ['id', 'added_date']


def owned_upload_ids(owner_id):
    # Project only keys so the database can build the membership set before pagination.
    return LocalAudio.objects.filter(owner_id=owner_id).order_by().values('pk')


def owned_items(owner_id):
    # Keep IN as a boolean expression. A plain semi-join can probe the index
    # once per item when PostgreSQL has no statistics for newly loaded tracks.
    return Case(When(audio_id__in=owned_upload_ids(owner_id), then=True), default=False)


def items_in_order(playlist):
    """The playlist's items with their tracks, in a total order so pages never overlap."""
    return playlist.items.filter(owned_items(playlist.owner_id)).select_related('audio').order_by('position', 'id')


class LocalAudioPlaylistSerializer(serializers.ModelSerializer):
    """A local playlist with its first page of items; `items_count` says how many there are in all.

    The rest are read a page at a time from the playlist's `items/` endpoint.
    """
    items = serializers.SerializerMethodField()
    items_count = serializers.SerializerMethodField()
    cover_image_url = serializers.SerializerMethodField()
    
    class Meta:
        model = LocalAudioPlaylist
        fields = [
            'id',
            'title',
            'description',
            'cover_image',
            'cover_image_url',
            'created_date',
            'modified_date',
            'items',
            'items_count',
        ]
        read_only_fields = ['id', 'created_date', 'modified_date']
    
    @transaction.atomic
    def update(self, instance, validated_data):
        current = LocalAudioPlaylist.objects.select_for_update().get(pk=instance.pk, owner_id=instance.owner_id)
        if validated_data:
            for field, value in validated_data.items():
                setattr(current, field, value)
            current.save(update_fields=[*validated_data, 'modified_date'])
        return current

    def validate_cover_image(self, value):
        return bounded_cover_image(value)

    def get_items(self, obj):
        # The list and detail views load `first_items` for every playlist at once; a playlist
        # that was just created or saved has none loaded and reads its own.
        first_items = getattr(obj, 'first_items', None)
        if first_items is None:
            first_items = items_in_order(obj)[:PAGE_SIZE]
        return LocalAudioPlaylistItemSerializer(first_items, many=True, context=self.context).data

    def get_items_count(self, obj):
        """Get number of items in playlist"""
        items_total = getattr(obj, 'items_total', None)
        return items_in_order(obj).count() if items_total is None else items_total
    
    def get_cover_image_url(self, obj):
        """Get full URL for cover image"""
        request = self.context.get('request')
        if obj.cover_image and request:
            return request.build_absolute_uri(obj.cover_image.url)
        return None
