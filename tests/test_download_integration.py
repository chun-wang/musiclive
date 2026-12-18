'''End-to-end test of the download + tag hook in app.run_download().

Run from the project root:
    python -m unittest discover -s tests -v
Requires ffmpeg to build the tiny source MP3 fixture.
'''
import os
import shutil
import struct
import subprocess
import sys
import types
import unittest
import uuid
import zlib
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from mutagen import File as MutagenFile


def _find_ffmpeg():
    for candidate in (os.environ.get('FFMPEG'), shutil.which('ffmpeg'),
                      r'C:\Users\wangchun\Application\ffmpeg\bin\ffmpeg.exe'):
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


PNG = _png_bytes()


def _new_temp_dir():
    path = os.path.join(PROJECT_ROOT, '.dltest-' + uuid.uuid4().hex[:12])
    os.mkdir(path)
    return path


class FakeSong:
    song_name = '测试歌名'
    singers = '测试歌手'
    album = '测试专辑'
    ext = 'mp3'
    lyric = '[00:00.00]测试歌词'
    cover_url = 'https://example.test/cover.png'
    download_url = 'https://example.test/audio.mp3'
    file_size_bytes = 0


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
        for start in range(0, len(self._data), 17):
            yield self._data[start:start + 17]


class RouterGet:
    def __init__(self, audio_bytes):
        self.audio_bytes = audio_bytes
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url.endswith('.mp3'):
            return FakeResponse(self.audio_bytes)
        if url.endswith('.png'):
            return FakeResponse(PNG)
        raise AssertionError(f'unexpected URL: {url}')


def _import_app_with_stub_musicdl():
    '''app.py only uses musicdl lazily, but importing it would initialize
    musicdl's logger (which writes outside the workspace in some sandboxes).
    A stub module is enough for this test.'''
    fake = types.ModuleType('musicdl')
    fake.musicdl = types.SimpleNamespace(MusicClient=object)
    saved = sys.modules.get('musicdl')
    sys.modules['musicdl'] = fake
    try:
        import app as app_module
    finally:
        if saved is not None:
            sys.modules['musicdl'] = saved
        else:
            sys.modules.pop('musicdl', None)
    return app_module


@unittest.skipUnless(FFMPEG, '需要 ffmpeg 来生成测试音频')
class DownloadIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._fixtures_dir = _new_temp_dir()
        out = os.path.join(cls._fixtures_dir, 'source.mp3')
        subprocess.run(
            [FFMPEG, '-y', '-loglevel', 'error', '-f', 'lavfi',
             '-i', 'anullsrc=r=44100:cl=mono', '-t', '0.5',
             '-c:a', 'libmp3lame', '-q:a', '9', out],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        with open(out, 'rb') as fp:
            cls.audio = fp.read()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._fixtures_dir, ignore_errors=True)

    def test_run_download_embeds_missing_tags(self):
        app_module = _import_app_with_stub_musicdl()
        tmp = _new_temp_dir()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        entry = {'song_info': FakeSong(), 'headers': {'User-Agent': 'UnitTest'},
                 'cookies': {'sid': 'abc'}}
        registry = types.SimpleNamespace(
            get=lambda token: entry if token == 'tok' else None)
        router = RouterGet(self.audio)

        with mock.patch.object(app_module, 'REGISTRY', registry), \
                mock.patch.object(app_module, 'DOWNLOAD_DIR', tmp), \
                mock.patch.object(app_module, 'DOWNLOADS', {}), \
                mock.patch.object(app_module.requests, 'get', new=router):
            app_module.run_download('dl1', 'tok')
            rec = app_module.DOWNLOADS['dl1']

        self.assertEqual(rec['status'], 'done')
        tags = rec['tags']
        self.assertTrue(tags['supported'], tags)
        self.assertTrue(tags['changed'], tags)
        self.assertEqual(tags['format'], 'mp3')
        self.assertEqual(tags['warnings'], [])
        for field in ('title', 'artist', 'album', 'cover', 'lyrics'):
            self.assertEqual(tags[field], 'written', field)
        self.assertTrue(os.path.isfile(rec['path']))
        self.assertFalse(os.path.exists(rec['path'] + '.part'))
        self.assertEqual(os.path.basename(rec['path']), '测试歌名 - 测试歌手.mp3')

        audio = MutagenFile(rec['path'])
        self.assertEqual(list(audio.tags.getall('TIT2')[0].text), ['测试歌名'])
        self.assertEqual(list(audio.tags.getall('TPE1')[0].text), ['测试歌手'])
        self.assertEqual(list(audio.tags.getall('TALB')[0].text), ['测试专辑'])
        self.assertEqual(audio.tags.getall('USLT')[0].text, '[00:00.00]测试歌词')
        self.assertEqual(audio.tags.getall('APIC')[0].data, PNG)

        urls = [call[0] for call in router.calls]
        self.assertIn('https://example.test/audio.mp3', urls)
        self.assertIn('https://example.test/cover.png', urls)
        for url, kwargs in router.calls:
            self.assertEqual(kwargs['cookies'], {'sid': 'abc'}, url)
            self.assertEqual(kwargs['headers']['User-Agent'], 'UnitTest', url)


if __name__ == '__main__':
    unittest.main()
