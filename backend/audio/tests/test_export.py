"""F13 export core: quality, copy policy, tags, filename sanitization, traversal guard."""
import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from copy import copy
from io import BytesIO
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.oggopus import OggOpus
from rest_framework.test import APIClient

from user.models import Account
from audio.models import Audio
from audio.export import (
    convert_audio,
    export_track_to_file,
    sanitize_export_filename,
    write_playlist_zip,
    ExportSourceUnavailable,
    ExportedTrack,
    WARNING_ARTWORK_UNAVAILABLE,
    WARNING_TAGS_FAILED,
)
from audio.models_lyrics import Lyrics
from audio.tag_writer import write_metadata_to_file
from audio.tests.test_artwork_archive import _image_bytes, COVER_LINK, THUMBNAIL_LINK
from playlist.models import Playlist, PlaylistItem


class ConvertAudioCopyShortcutTests(TestCase):
    def test_copies_verbatim_when_source_already_target_format(self):
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / 'a.mp3'
            source.write_bytes(b'ID3-fake-mp3-bytes')
            output = Path(work) / 'out.mp3'
            result = convert_audio(source, 'mp3', 'original', output)
            self.assertEqual(result, output)
            self.assertEqual(output.read_bytes(), b'ID3-fake-mp3-bytes')  # copied, no ffmpeg


class SanitizeExportFilenameTests(TestCase):
    def test_strips_path_separators_and_unsafe_chars(self):
        self.assertEqual(sanitize_export_filename('../../etc/passwd', 'fb'), 'etcpasswd')
        self.assertEqual(sanitize_export_filename('a/b\\c:d', 'fb'), 'abcd')

    def test_falls_back_when_empty(self):
        self.assertEqual(sanitize_export_filename('   ', 'fallback'), 'fallback')
        self.assertEqual(sanitize_export_filename('', 'fallback'), 'fallback')

    def test_zip_filename_fits_the_filesystem_including_the_extension(self):
        exact = '音' * 83 + 'AB'
        cases = (
            ('a' * 500, 'a' * 100),
            ('音' * 100, '音' * 83),
            (exact, exact),
            (exact + 'C', exact),
            ('𐐀' * 100, '𐐀' * 62),
            ('Cafe\u0301 東京', 'Café 東京'),
            ('/.:🎵', 'playlist'),
        )
        for title, expected in cases:
            with self.subTest(title=title), tempfile.TemporaryDirectory() as work:
                result = write_playlist_zip([], {'format': 'mp3'}, work, title)
                self.assertEqual(result.path, Path(work) / f'{expected}.zip')
                self.assertLessEqual(len(result.path.name.encode('utf-8')), 255)
                with zipfile.ZipFile(result.path) as archive:
                    self.assertEqual(archive.namelist(), [])

    def test_fallback_is_sanitized_and_bounded_too(self):
        self.assertEqual(sanitize_export_filename('🎵', '../audio_ID'), 'audio_ID')
        self.assertLessEqual(len(sanitize_export_filename('', '音' * 100).encode('utf-8')), 255)
        self.assertTrue(sanitize_export_filename('', ''))


class ExportSourceGuardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = Account.objects.create_user('expuser', 'exp@test.local', 'Exppw_2026!')

    def _audio(self, file_path):
        return Audio.objects.create(
            owner=self.user, youtube_id='GUARD000001', title='T',
            channel_id='UC', channel_name='C', duration=1,
            file_path=file_path, file_size=1, published_date=timezone.now(),
        )

    def test_path_traversal_file_path_is_rejected(self):
        audio = self._audio('../../../../etc/passwd')
        with self.assertRaises(ExportSourceUnavailable):
            export_track_to_file(audio, 'mp3', 'high', tempfile.mkdtemp())

    def test_missing_file_path_is_rejected(self):
        audio = self._audio('')
        with self.assertRaises(ExportSourceUnavailable):
            export_track_to_file(audio, 'mp3', 'high', tempfile.mkdtemp())


PNG_BYTES = _image_bytes('blue', 'PNG')
BITRATE_TOLERANCE = 0.1
FIXTURE_SECONDS = '3'


def _make_source(path):
    """Synthetic noise: silence would let an encoder use far less than the requested bitrate."""
    subprocess.run(
        ['ffmpeg', '-y', '-f', 'lavfi', '-i', f'anoisesrc=d={FIXTURE_SECONDS}:c=pink:r=44100:a=0.5',
         '-ac', '2', '-b:a', '256k', str(path)],
        check=True, capture_output=True,
    )


def _probe(path):
    output = subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_name,codec_type,bit_rate',
         '-of', 'json', str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return next(stream for stream in json.loads(output)['streams'] if stream['codec_type'] == 'audio')


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'needs ffmpeg')
class RealExportTests(TestCase):
    """Real encoders and tag readers on synthetic audio."""

    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.media = Path(media.name)
        self.output = Path(media.name) / 'out'
        self.output.mkdir()
        _make_source(self.media / 'source.mp3')
        self.owner = Account.objects.create_user('real_u', 'real_u@test.local', 'Realpw_2026!')
        self.audio = Audio.objects.create(
            owner=self.owner, youtube_id='REAL_1', title='Real/Track: One', channel_id='UC', channel_name='Chan',
            duration=3, file_path='source.mp3', file_size=1, published_date=timezone.now(),
        )

    def _export(self, target_format='mp3', quality='low', **options):
        with mock.patch('audio.export._fetch_cover_art', return_value=PNG_BYTES):
            return export_track_to_file(self.audio, target_format, quality, self.output, **options)

    def test_explicit_clears_remove_old_tags_and_omissions_preserve_them(self):
        from mutagen.mp4 import MP4
        for ext, reader, keys in (
            ('mp3', ID3, ('TALB', 'TDRC', 'TRCK', 'TPE1', 'TCON')),
            ('m4a', MP4, ('©alb', '©day', 'trkn', '©ART', '©gen')),
            ('opus', OggOpus, ('album', 'date', 'tracknumber', 'artist', 'genre')),
            ('flac', FLAC, ('album', 'date', 'tracknumber', 'artist', 'genre')),
        ):
            with self.subTest(ext=ext):
                path = self.media / f'tags.{ext}'
                _make_source(path)
                self.assertTrue(write_metadata_to_file(str(path), album='Old', year=2001, track_number=3,
                                                       artist='Keep', genre='Jazz'))
                self.assertTrue(write_metadata_to_file(str(path), title='New title'))
                self.assertTrue(all(key in reader(path) for key in keys))
                self.assertTrue(write_metadata_to_file(str(path), album='', year=None, track_number=None, genre=''))
                self.assertEqual([key for key in keys if key in reader(path)], [keys[3]])

    def _apply(self, **changes):
        client = APIClient()
        client.force_authenticate(self.owner)
        response = client.post('/api/audio/REAL_1/metadata/apply/', changes, format='json')
        self.assertEqual(response.status_code, 200)
        self.audio.refresh_from_db()
        return response.data

    def test_unedited_copy_preserves_an_album_unknown_to_the_catalog(self):
        self.assertTrue(write_metadata_to_file('source.mp3', album='Original album'))
        self.assertEqual(ID3(self._export(quality='original').path)['TALB'].text, ['Original album'])

    def test_failed_stage_preserves_original_and_exports_catalog_clears(self):
        source = self.media / self.audio.file_path
        self.assertTrue(write_metadata_to_file(str(source), artist='Old', album='Old', year=2005))
        before = source.read_bytes()
        with mock.patch('audio.storage_service.shutil.copyfile', side_effect=OSError('full')):
            result = self._apply(artist='', album='', year=None)
        self.assertEqual(result['tag_status'], 'failed')
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(self.audio.file_path, source.name)
        tags = ID3(self._export(quality='original').path)
        for field in ('TPE1', 'TALB', 'TDRC'):
            self.assertNotIn(field, tags)

    def test_stale_writer_cannot_publish_after_newer_catalog_edit(self):
        def race(**kwargs):
            Audio.objects.filter(pk=self.audio.pk).update(album='Later', metadata_updated=timezone.now())
            return write_metadata_to_file(**kwargs)

        with mock.patch('audio.tag_writer.write_metadata_to_file', side_effect=race):
            result = self._apply(album='First')
        self.assertEqual(result['tag_status'], 'failed')
        self.assertEqual(self.audio.album, 'Later')
        self.assertEqual(self.audio.file_path, 'source.mp3')

    def test_failed_writer_does_not_publish_and_retry_records_real_size(self):
        source = self.media / self.audio.file_path
        before = source.read_bytes()

        def fail(file_path, **kwargs):
            Path(file_path).write_bytes(b'partial')
            return False

        with mock.patch('audio.tag_writer.write_metadata_to_file', side_effect=fail):
            result = self._apply(album='Edited')
        self.assertEqual(result['tag_status'], 'failed')
        self.assertEqual(self.audio.album, 'Edited')
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(self._apply(album='Edited')['tag_status'], 'written')
        current = self.media / self.audio.file_path
        self.assertEqual(ID3(current)['TALB'].text, ['Edited'])
        self.assertEqual(self.audio.file_size, current.stat().st_size)

    def test_picture_only_track_and_second_kept_selection(self):
        from audio.models_artwork import Artwork

        client = APIClient()
        client.force_authenticate(self.owner)
        url = '/api/audio/REAL_1/export/'
        (self.media / 'artwork').mkdir()
        rows = []
        for priority, link, colour in [(20, COVER_LINK, 'blue'), (10, THUMBNAIL_LINK, 'red')]:
            path = f'artwork/{priority}.webp'
            data = _image_bytes(colour, 'WEBP')
            (self.media / path).write_bytes(data)
            row = Artwork.objects.create(audio=self.audio, artwork_type='audio_cover', priority=priority,
                                         source='manual', url=link, local_path=path)
            rows.append((row, data))
        options = json.loads(client.get(url).content)
        self.assertTrue(options['has_artwork'])
        sources = options['artwork_sources']
        self.assertEqual([item['id'] for item in sources], [row.pk for row, _ in rows])
        for item, (_, data) in zip(sources, rows):
            self.assertTrue(item['url'].startswith('/api/audio/REAL_1/'))
            self.assertEqual(client.get(item['url']).content, data)
        self.audio.cover_art_url = COVER_LINK
        self.audio.save()
        with mock.patch('common.safe_http.fetch_public_url') as direct, mock.patch('audio.artwork_archive.fetch_public_url') as archive:
            for body, index in [({}, 0), ({'artwork_id': rows[1][0].pk}, 1), ({'artwork_url': THUMBNAIL_LINK}, 1)]:
                response = client.post(url, {**body, 'quality': 'original'}, format='json')
                self.assertEqual(response.status_code, 200)
                picture = ID3(BytesIO(b''.join(response.streaming_content))).getall('APIC')[0]
                self.assertEqual((picture.mime, picture.data), ('image/webp', rows[index][1]))
            direct.assert_not_called()
            archive.assert_not_called()
        other = Account.objects.create_user('other_art', 'other_art@test.local')
        client.force_authenticate(other)
        self.assertEqual(client.get(sources[0]['url']).status_code, 404)
        client.force_authenticate(self.owner)
        rows[1][0].delete()
        self.assertEqual(client.post(url, {'artwork_id': sources[1]['id']}, format='json').status_code, 404)

    def test_webp_is_labeled_in_flac_and_converted_for_m4a(self):
        from mutagen.mp4 import MP4, MP4Cover
        data = _image_bytes('red', 'WEBP')
        for ext in ('flac', 'm4a'):
            path = self.media / f'cover.{ext}'
            _make_source(path)
            self.assertTrue(write_metadata_to_file(str(path), cover_art_data=data))
            if ext == 'flac':
                picture = FLAC(path).pictures[0]
                self.assertEqual((picture.mime, picture.data), ('image/webp', data))
            else:
                picture = MP4(path)['covr'][0]
                self.assertEqual(picture.imageformat, MP4Cover.FORMAT_PNG)
                self.assertTrue(picture.startswith(b'\x89PNG'))

    def test_requested_bitrate_is_what_the_file_has(self):
        for quality, kilobits in (('low', 128), ('medium', 192), ('high', 320)):
            with self.subTest(quality=quality):
                stream = _probe(self._export(quality=quality).path)
                self.assertEqual(stream['codec_name'], 'mp3')
                self.assertAlmostEqual(int(stream['bit_rate']) / 1000 / kilobits, 1, delta=BITRATE_TOLERANCE)

    def test_original_keeps_the_sources_own_audio(self):
        source_bitrate = int(_probe(self.media / 'source.mp3')['bit_rate'])

        stream = _probe(self._export(quality='original').path)

        self.assertEqual(int(stream['bit_rate']), source_bitrate)

    def test_original_for_a_different_format_still_converts(self):
        _make_source(self.media / 'source.flac')
        self.audio.file_path = 'source.flac'

        self.assertEqual(_probe(self._export(quality='original').path)['codec_name'], 'mp3')

    def test_a_library_file_in_opus_takes_tags_and_exports(self):
        """Downloads kept in their original codec are usually Opus (SW-112)."""
        _make_source(self.media / 'source.opus')
        self.audio.file_path = 'source.opus'

        tagged = write_metadata_to_file('source.opus', title='Kept As Is', artist='Someone')
        exported = self._export()

        self.assertTrue(tagged)
        self.assertEqual(OggOpus(self.media / 'source.opus')['title'], ['Kept As Is'])
        self.assertEqual(_probe(self.media / 'source.opus')['codec_name'], 'opus')
        self.assertEqual(_probe(exported.path)['codec_name'], 'mp3')

    def test_flac_codec_and_tags_read_back(self):
        Lyrics.objects.create(audio=self.audio, plain_lyrics='words', synced_lyrics='[00:01.00]words')

        exported = self._export('flac')

        self.assertEqual(_probe(exported.path)['codec_name'], 'flac')
        tags = FLAC(exported.path)
        self.assertEqual(tags['title'], ['Real/Track: One'])
        self.assertEqual(len(tags.pictures), 1)
        self.assertEqual(exported.warnings, ())

    def test_artwork_and_lyric_timing_read_back_from_the_mp3(self):
        Lyrics.objects.create(
            audio=self.audio, plain_lyrics='chorus',
            synced_lyrics='[offset:+500]\n[00:10.00][00:30.5]chorus\n[1:00]last',
        )

        exported = self._export()

        tags = ID3(exported.path)
        self.assertEqual(tags.getall('APIC')[0].data, PNG_BYTES)
        self.assertEqual(tags.getall('SYLT')[0].text, [('chorus', 9500), ('chorus', 30000), ('last', 59500)])
        self.assertEqual(tags.getall('USLT')[0].text, 'chorus')
        self.assertEqual(exported.warnings, ())

    def test_file_name_cannot_carry_a_path(self):
        exported = self._export()

        self.assertEqual(exported.path.parent, self.output)
        self.assertEqual(exported.path.name, 'RealTrack One.mp3')

    def test_single_export_shortens_only_the_filename(self):
        for extension in ('mp3', 'flac'):
            with self.subTest(extension=extension):
                self.audio.title = 'A' + '音' * 83 + 'B' + 'Cafe\u0301' * 15
                result = self._export(extension, quality='original')
                self.assertEqual(len(result.path.name.encode('utf-8')), 255)
                self.assertEqual(result.path.suffix, f'.{extension}')
                title = ID3(result.path)['TIT2'].text if extension == 'mp3' else FLAC(result.path)['title']
                self.assertEqual(title, [self.audio.title])

    def test_collisions_after_truncation_and_normalization_keep_every_track_and_tag(self):
        prefix = '音' * 100
        titles = [prefix] * 9 + [prefix + '別', 'Cafe\u0301', 'Café', '🎵']
        tracks = []
        for title in titles:
            track = copy(self.audio)
            track.title = title
            tracks.append(track)
        options = {'format': 'flac', 'quality': 'original', 'embed_artwork': False, 'embed_lyrics': False}

        result = write_playlist_zip(tracks, options, self.output, 'Mix')

        self.assertEqual(result.exported_count, len(titles))
        with zipfile.ZipFile(result.path) as archive:
            self.assertIsNone(archive.testzip())
            names = archive.namelist()
            self.assertEqual(len(set(names)), len(titles))
            self.assertEqual(names[0], '音' * 83 + '.flac')
            self.assertEqual(names[1], '音' * 82 + ' (2).flac')
            self.assertEqual(names[9], '音' * 81 + ' (10).flac')
            self.assertEqual(names[10:], ['Café.flac', 'Café (2).flac', 'audio_REAL_1.flac'])
            for name, title in zip(names, titles):
                self.assertLessEqual(len(name.encode('utf-8')), 255)
                self.assertEqual(FLAC(BytesIO(archive.read(name)))['title'], [title])

    def test_failed_tag_write_is_reported(self):
        with mock.patch('audio.tag_writer.write_metadata_to_file', return_value=False):
            exported = self._export()

        self.assertEqual(exported.warnings, (WARNING_TAGS_FAILED,))
        self.assertTrue(exported.path.exists())

    def test_artwork_that_could_not_be_fetched_is_reported(self):
        self.audio.thumbnail_url = 'https://i.ytimg.com/vi/x/hq.jpg'
        with mock.patch('audio.export._fetch_cover_art', return_value=None):
            exported = export_track_to_file(self.audio, 'mp3', 'low', self.output)

        self.assertEqual(exported.warnings, (WARNING_ARTWORK_UNAVAILABLE,))

    def test_no_artwork_to_embed_is_not_a_warning(self):
        with mock.patch('audio.export._fetch_cover_art', return_value=None):
            exported = export_track_to_file(self.audio, 'mp3', 'low', self.output)

        self.assertEqual(exported.warnings, ())

    def test_artwork_not_requested_is_not_a_warning(self):
        self.audio.thumbnail_url = 'https://i.ytimg.com/vi/x/hq.jpg'

        exported = self._export(embed_artwork=False)

        self.assertEqual(exported.warnings, ())


class ExportApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        Path(media.name, 'x.mp3').write_bytes(b'audio')
        self.owner = Account.objects.create_user('api_u', 'api_u@test.local', 'Apipw_2026!')
        self.audio = Audio.objects.create(
            owner=self.owner, youtube_id='API_1', title='Api Track', channel_id='UC', channel_name='Chan',
            duration=3, file_path='x.mp3', file_size=1, published_date=timezone.now(),
        )
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.url = f'/api/audio/{self.audio.youtube_id}/export/'

    def _fake_export(self, warnings=()):
        def write(audio, target_format, quality, output_dir, **options):
            written = Path(output_dir) / f'{audio.youtube_id}.{target_format}'
            written.write_bytes(b'exported')
            self.requested = {'quality': quality, **options}
            return ExportedTrack(written, warnings)
        return write

    def test_options_are_readable_json(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['youtube_id'], 'API_1')

    def test_invalid_options_are_refused_with_a_readable_reason(self):
        for body in ({'format': 'wav'}, {'quality': 'ultra'}, {'embed_lyrics': 'perhaps'}):
            with self.subTest(body=body):
                response = self.client.post(self.url, body, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn('error', json.loads(response.content))

    def test_false_as_text_means_false(self):
        with mock.patch('audio.export.export_track_to_file', side_effect=self._fake_export()):
            self.client.post(self.url, {'embed_lyrics': 'false', 'format': 'MP3', 'quality': 'low'}, format='json')

        self.assertFalse(self.requested['embed_lyrics'])
        self.assertEqual(self.requested['quality'], 'low')

    def test_warnings_reach_the_response(self):
        fake = self._fake_export((WARNING_ARTWORK_UNAVAILABLE, WARNING_TAGS_FAILED))
        with mock.patch('audio.export.export_track_to_file', side_effect=fake):
            response = self.client.post(self.url, {'format': 'mp3'}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['X-Export-Warnings'], 'artwork_unavailable,tags_failed')
        self.assertEqual(b''.join(response.streaming_content), b'exported')

    def test_no_warning_header_on_a_clean_export(self):
        with mock.patch('audio.export.export_track_to_file', side_effect=self._fake_export()):
            response = self.client.post(self.url, {'format': 'mp3'}, format='json')

        self.assertNotIn('X-Export-Warnings', response)


class PlaylistExportSummaryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner = Account.objects.create_user('zip_u', 'zip_u@test.local', 'Zippw_2026!')
        self.playlist = Playlist.objects.create(owner=self.owner, playlist_id='PLzip', title='Zip')
        media = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=media))
        for position, name in enumerate(('good', 'warned', 'broken')):
            (media / f'{name}.mp3').write_bytes(b'audio')
            audio = Audio.objects.create(
                owner=self.owner, youtube_id=name, title=name, channel_id='UC', channel_name='Chan',
                duration=3, file_path=f'{name}.mp3', file_size=1, published_date=timezone.now(),
            )
            PlaylistItem.objects.create(playlist=self.playlist, audio=audio, position=position)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def _export(self):
        def fake(audio, target_format, quality, output_dir, *, filename, **options):
            if audio.youtube_id == 'broken':
                raise ExportSourceUnavailable('gone')
            written = Path(output_dir) / filename
            written.write_bytes(b'audio')
            warnings = (WARNING_TAGS_FAILED,) if audio.youtube_id == 'warned' else ()
            return ExportedTrack(written, warnings)

        with mock.patch('audio.export.export_track_to_file', side_effect=fake):
            return self.client.post(f'/api/playlist/{self.playlist.playlist_id}/export/', {}, format='json')

    def test_partial_export_is_distinguishable_from_a_full_one(self):
        response = self._export()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['X-Export-Omitted'], '1')
        self.assertEqual(response['X-Export-Warned'], '1')
        with zipfile.ZipFile(BytesIO(b''.join(response.streaming_content))) as archive:
            self.assertEqual(
                sorted(archive.namelist()), ['export-summary.json', 'good.mp3', 'warned.mp3'],
            )
            summary = json.loads(archive.read('export-summary.json'))
        self.assertEqual(summary['omitted'], [{'title': 'broken', 'reason': 'ExportSourceUnavailable'}])
        self.assertEqual(summary['warnings'], [{'file': 'warned.mp3', 'warnings': ['tags_failed']}])

    def test_full_export_has_no_summary(self):
        PlaylistItem.objects.filter(audio__youtube_id__in=['broken', 'warned']).delete()

        response = self._export()

        self.assertEqual(response['X-Export-Omitted'], '0')
        self.assertEqual(response['X-Export-Warned'], '0')
        with zipfile.ZipFile(BytesIO(b''.join(response.streaming_content))) as archive:
            self.assertEqual(archive.namelist(), ['good.mp3'])

    def test_invalid_options_are_refused(self):
        response = self.client.post(f'/api/playlist/{self.playlist.playlist_id}/export/', {'quality': 'ultra'}, format='json')

        self.assertEqual(response.status_code, 400)
