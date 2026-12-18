'''Tests for tagging.fill_missing_tags.

Run from the project root:
    python -m unittest discover -s tests -v
Requires ffmpeg (FFMPEG env var, PATH, or the developer's local path) to
generate small silent audio fixtures.
'''
import base64
import os
import shutil
import struct
import subprocess
import sys
import unittest
import uuid
import zlib
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from mutagen import File as MutagenFile
from mutagen.flac import Picture
from mutagen.id3 import APIC, TIT2
from mutagen.mp4 import MP4Cover

import tagging


def _find_ffmpeg():
    candidates = [
        os.environ.get('FFMPEG'),
        shutil.which('ffmpeg'),
        r'C:\Users\wangchun\Application\ffmpeg\bin\ffmpeg.exe',
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


FFMPEG = _find_ffmpeg()


def _png_bytes():
    def chunk(tag, data):
        return (struct.pack('>I', len(data)) + tag + data
                + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff))

    ihdr = struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b'\x00\xff\x00\x00')
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr)
            + chunk(b'IDAT', idat) + chunk(b'IEND', b''))


def _read_bytes(path):
    with open(path, 'rb') as fp:
        return fp.read()


def _new_temp_dir():
    '''Create a plain directory under the project. tempfile.mkdtemp() applies
    a restrictive mode that the Windows sandbox cannot access from child
    processes (e.g. ffmpeg), so use os.mkdir()'s default permissions instead.'''
    path = os.path.join(PROJECT_ROOT, '.tagtest-' + uuid.uuid4().hex[:12])
    os.mkdir(path)
    return path


PNG = _png_bytes()
GIF = b'GIF89a' + b'\x00' * 16

TITLE = '测试歌名'
ARTIST = '测试歌手'
ALBUM = '测试专辑'
LYRIC = '[00:00.00]测试歌词'


class FakeSong:
    def __init__(self, **overrides):
        self.song_name = TITLE
        self.singers = ARTIST
        self.album = ALBUM
        self.lyric = LYRIC
        self.cover_url = 'https://example.test/cover.png'
        for key, value in overrides.items():
            setattr(self, key, value)


class FakeResponse:
    def __init__(self, data):
        self._data = data
        self.headers = {'Content-Length': str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=1):
        for start in range(0, len(self._data), 13):
            yield self._data[start:start + 13]


class FakeGet:
    def __init__(self, data=PNG, exc=None):
        self.data = data
        self.exc = exc
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.exc is not None:
            raise self.exc
        return FakeResponse(self.data)


@unittest.skipUnless(FFMPEG, '需要 ffmpeg 来生成测试音频')
class TaggingTests(unittest.TestCase):
    FORMATS = {
        'mp3': ('mp3', ['-c:a', 'libmp3lame', '-q:a', '9']),
        'flac': ('flac', ['-c:a', 'flac']),
        'ogg': ('ogg', ['-c:a', 'libvorbis', '-q:a', '1']),
        'opus': ('opus', ['-c:a', 'libopus', '-b:a', '32k']),
        'm4a': ('m4a', ['-c:a', 'aac', '-b:a', '64k']),
        'wav': ('wav', ['-c:a', 'pcm_s16le']),
        'aiff': ('aiff', ['-c:a', 'pcm_s16be']),
        'wma': ('wma', ['-c:a', 'wmav2', '-b:a', '64k']),
        'wv': ('wv', ['-c:a', 'wavpack']),
        'aac': ('aac', ['-c:a', 'aac', '-b:a', '64k', '-f', 'adts']),
    }

    @classmethod
    def setUpClass(cls):
        # Keep temp files under the project so Windows sandboxes allow ffmpeg
        # and the Python test process to write/remove them.
        cls._fixtures_dir = _new_temp_dir()
        cls.fixtures = {}
        for name, (ext, args) in cls.FORMATS.items():
            out = os.path.join(cls._fixtures_dir, f'{name}.{ext}')
            cmd = [FFMPEG, '-y', '-loglevel', 'error', '-f', 'lavfi',
                   '-i', 'anullsrc=r=44100:cl=mono', '-t', '0.5'] + args + [out]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE)
            cls.fixtures[name] = out

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._fixtures_dir, ignore_errors=True)

    def setUp(self):
        self._tmp_dir = _new_temp_dir()
        self.addCleanup(shutil.rmtree, self._tmp_dir, ignore_errors=True)

    def make_file(self, fmt, suffix='part'):
        '''Copy a fixture using the real download naming ("<name>.part") so
        detection must work without the real extension.'''
        dest = os.path.join(self._tmp_dir, f'song.{fmt}.{suffix}')
        shutil.copyfile(self.fixtures[fmt], dest)
        return dest

    # -- independent verification (bypasses tagging._read_state) -----------
    def _assert_tags(self, fmt, path):
        audio = MutagenFile(path)
        self.assertIsNotNone(audio)
        self.assertGreater(audio.info.length, 0)
        if fmt in {'mp3', 'wav', 'aiff'}:
            tags = audio.tags
            self.assertEqual(list(tags.getall('TIT2')[0].text), [TITLE])
            self.assertEqual(list(tags.getall('TPE1')[0].text), [ARTIST])
            self.assertEqual(list(tags.getall('TALB')[0].text), [ALBUM])
            self.assertEqual(tags.getall('USLT')[0].text, LYRIC)
            self.assertEqual(tags.getall('APIC')[0].data, PNG)
            self.assertEqual(tags.getall('APIC')[0].mime, 'image/png')
        elif fmt == 'flac':
            self.assertEqual(audio.tags['TITLE'], [TITLE])
            self.assertEqual(audio.tags['ARTIST'], [ARTIST])
            self.assertEqual(audio.tags['ALBUM'], [ALBUM])
            self.assertEqual(audio.tags['LYRICS'], [LYRIC])
            self.assertEqual(audio.pictures[0].data, PNG)
            self.assertEqual(audio.pictures[0].type, 3)
        elif fmt in {'ogg', 'opus'}:
            tags = audio.tags
            self.assertEqual(tags['TITLE'], [TITLE])
            self.assertEqual(tags['ARTIST'], [ARTIST])
            self.assertEqual(tags['ALBUM'], [ALBUM])
            self.assertEqual(tags['LYRICS'], [LYRIC])
            picture = Picture(base64.b64decode(tags['METADATA_BLOCK_PICTURE'][0]))
            self.assertEqual(picture.data, PNG)
        elif fmt == 'm4a':
            tags = audio.tags
            self.assertEqual(tags['\xa9nam'], [TITLE])
            self.assertEqual(tags['\xa9ART'], [ARTIST])
            self.assertEqual(tags['\xa9alb'], [ALBUM])
            self.assertEqual(tags['\xa9lyr'], [LYRIC])
            self.assertEqual(bytes(tags['covr'][0]), PNG)
            self.assertEqual(tags['covr'][0].imageformat, MP4Cover.FORMAT_PNG)
        elif fmt == 'wma':
            tags = audio.tags
            self.assertEqual(str(tags['Title'][0]), TITLE)
            self.assertEqual(str(tags['Author'][0]), ARTIST)
            self.assertEqual(str(tags['WM/AlbumTitle'][0]), ALBUM)
            self.assertEqual(str(tags['WM/Lyrics'][0]), LYRIC)
            self.assertTrue(bytes(tags['WM/Picture'][0].value).endswith(PNG))
        elif fmt == 'wv':
            tags = audio.tags
            self.assertEqual(tags['Title'].value, TITLE)
            self.assertEqual(tags['Artist'].value, ARTIST)
            self.assertEqual(tags['Album'].value, ALBUM)
            self.assertEqual(tags['Lyrics'].value, LYRIC)
            cover = tags['Cover Art (Front)'].value
            self.assertEqual(cover.split(b'\x00', 1)[1], PNG)

    # -- tests -------------------------------------------------------------
    def test_all_formats_fill_missing_with_part_extension(self):
        for fmt in self.FORMATS:
            if fmt == 'aac':
                continue
            with self.subTest(fmt=fmt):
                path = self.make_file(fmt)
                fake = FakeGet()
                with mock.patch.object(tagging.requests, 'get', new=fake):
                    result = tagging.fill_missing_tags(
                        path, FakeSong(), headers={'User-Agent': 'TestUA'},
                        cookies={'sid': 'abc'})
                self.assertTrue(result['supported'], (fmt, result))
                self.assertTrue(result['changed'], (fmt, result))
                self.assertEqual(result['format'], fmt, result)
                self.assertEqual(result['warnings'], [], (fmt, result))
                for field in tagging.FIELDS:
                    self.assertEqual(result[field], 'written', (fmt, field, result))
                self.assertEqual(len(fake.calls), 1, fmt)
                self.assertEqual(fake.calls[0][1]['headers']['User-Agent'], 'TestUA')
                self.assertEqual(fake.calls[0][1]['cookies'], {'sid': 'abc'})
                self._assert_tags(fmt, path)

    def test_existing_tags_preserved_and_second_run_is_noop(self):
        path = self.make_file('mp3')
        audio = MutagenFile(path)
        if audio.tags is None:
            audio.add_tags()
        audio.tags.add(TIT2(encoding=3, text='原歌名'))
        audio.tags.add(APIC(encoding=3, mime='image/png', type=3,
                            desc='Cover', data=PNG + b'old'))
        audio.save()

        fake = FakeGet()
        with mock.patch.object(tagging.requests, 'get', new=fake):
            result = tagging.fill_missing_tags(path, FakeSong())
        self.assertEqual(result['title'], 'existing')
        self.assertEqual(result['cover'], 'existing')
        self.assertEqual(result['artist'], 'written')
        self.assertEqual(result['album'], 'written')
        self.assertEqual(result['lyrics'], 'written')
        self.assertTrue(result['changed'])
        self.assertEqual(len(fake.calls), 0)

        again = MutagenFile(path)
        self.assertEqual(list(again.tags.getall('TIT2')[0].text), ['原歌名'])
        self.assertEqual(again.tags.getall('APIC')[0].data, PNG + b'old')

        fake2 = FakeGet()
        with mock.patch.object(tagging.requests, 'get', new=fake2):
            result2 = tagging.fill_missing_tags(path, FakeSong())
        self.assertFalse(result2['changed'])
        self.assertEqual(result2['warnings'], [])
        self.assertEqual(len(fake2.calls), 0)
        for field in tagging.FIELDS:
            self.assertEqual(result2[field], 'existing', field)

    def test_invalid_cover_type_skipped(self):
        path = self.make_file('flac')
        fake = FakeGet(data=GIF)
        with mock.patch.object(tagging.requests, 'get', new=fake):
            result = tagging.fill_missing_tags(path, FakeSong())
        self.assertTrue(result['supported'])
        self.assertEqual(result['cover'], 'missing')
        self.assertTrue(any('封面' in w for w in result['warnings']), result)
        self.assertEqual(result['title'], 'written')
        self.assertEqual(MutagenFile(path).pictures, [])

    def test_cover_download_error_does_not_abort_other_tags(self):
        path = self.make_file('ogg')
        fake = FakeGet(exc=tagging.requests.ConnectionError('network down'))
        with mock.patch.object(tagging.requests, 'get', new=fake):
            result = tagging.fill_missing_tags(path, FakeSong())
        self.assertTrue(result['supported'])
        self.assertEqual(result['cover'], 'missing')
        self.assertTrue(any('封面' in w for w in result['warnings']), result)
        self.assertEqual(result['title'], 'written')
        self.assertEqual(result['lyrics'], 'written')
        self.assertNotIn('METADATA_BLOCK_PICTURE', MutagenFile(path).tags)

    def test_missing_source_values_are_skipped(self):
        path = self.make_file('m4a')
        fake = FakeGet()
        with mock.patch.object(tagging.requests, 'get', new=fake):
            result = tagging.fill_missing_tags(
                path, FakeSong(album='', lyric='NULL', cover_url=''))
        self.assertEqual(result['title'], 'written')
        self.assertEqual(result['artist'], 'written')
        self.assertEqual(result['album'], 'missing')
        self.assertEqual(result['lyrics'], 'missing')
        self.assertEqual(result['cover'], 'missing')
        self.assertTrue(result['changed'])
        self.assertEqual(len(fake.calls), 0)
        tags = MutagenFile(path).tags
        self.assertEqual(tags['\xa9nam'], [TITLE])
        self.assertNotIn('\xa9alb', tags)
        self.assertNotIn('\xa9lyr', tags)
        self.assertNotIn('covr', tags)

    def test_unsupported_and_corrupt_files_are_untouched(self):
        aac = self.make_file('aac')
        before = _read_bytes(aac)
        fake = FakeGet()
        with mock.patch.object(tagging.requests, 'get', new=fake):
            result = tagging.fill_missing_tags(aac, FakeSong())
        self.assertFalse(result['supported'])
        self.assertFalse(result['changed'])
        self.assertTrue(result['warnings'])
        self.assertEqual(_read_bytes(aac), before)
        self.assertEqual(len(fake.calls), 0)

        corrupt = os.path.join(self._tmp_dir, 'broken.mp3')
        with open(corrupt, 'wb') as fp:
            fp.write(b'\x00\x01garbage' * 50)
        data = _read_bytes(corrupt)
        with mock.patch.object(tagging.requests, 'get', new=fake):
            result = tagging.fill_missing_tags(corrupt, FakeSong())
        self.assertFalse(result['supported'])
        self.assertFalse(result['changed'])
        self.assertTrue(result['warnings'])
        self.assertEqual(_read_bytes(corrupt), data)

    def test_rollback_when_write_fails(self):
        path = self.make_file('mp3')
        original = _read_bytes(path)

        def broken_write(audio, kind, desired):
            if audio.tags is None:
                audio.add_tags()
            audio.tags.add(TIT2(encoding=3, text='partial'))
            audio.save()
            raise RuntimeError('boom')

        fake = FakeGet()
        with mock.patch.object(tagging, '_write_tags', side_effect=broken_write), \
                mock.patch.object(tagging.requests, 'get', new=fake):
            result = tagging.fill_missing_tags(path, FakeSong())
        self.assertTrue(result['supported'])
        self.assertFalse(result['changed'])
        for field in ('title', 'artist', 'album', 'cover', 'lyrics'):
            self.assertEqual(result[field], 'failed', field)
        self.assertTrue(any('boom' in w for w in result['warnings']), result)
        self.assertEqual(_read_bytes(path), original)
        residue = [n for n in os.listdir(self._tmp_dir) if n.startswith('.tagbak-')]
        self.assertEqual(residue, [])


if __name__ == '__main__':
    unittest.main()
