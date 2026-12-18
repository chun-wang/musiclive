'''
Function:
    Fill missing metadata (title / artist / album / cover / lyrics) into audio
    files using mutagen. Only fields that are absent in the file are written;
    existing tags are preserved as-is.

    Supported containers:
        ID3v2 : mp3, wav, aiff, dsf, dff
        FLAC  : flac (Vorbis comment + native PICTURE block)
        Vorbis: ogg, opus, spx, ogv, ogg-flac (Vorbis comment + METADATA_BLOCK_PICTURE)
        MP4   : m4a, mp4, m4b (AAC / ALAC)
        ASF   : wma, asf
        APEv2 : ape, wv, mpc, tta, tak, ofr

    Public entry point:
        fill_missing_tags(path, song, headers=None, cookies=None, timeout=15) -> dict
'''
from __future__ import annotations

import base64
import os
import shutil
import struct
import tempfile

import requests

from mutagen import File as MutagenFile
from mutagen.aiff import AIFF
from mutagen.apev2 import APEv2File
from mutagen.asf import ASF, ASFByteArrayAttribute
from mutagen.dsf import DSF
from mutagen.dsdiff import DSDIFF
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, USLT
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from mutagen.wave import WAVE

FIELDS = ('title', 'artist', 'album', 'cover', 'lyrics')
MAX_COVER_BYTES = 8 * 1024 * 1024

_ID3_CLASSES = (MP3, WAVE, AIFF, DSF, DSDIFF)
_OGG_CLASSES = {'OggVorbis', 'OggOpus', 'OggSpeex', 'OggTheora', 'OggFLAC'}
_APE_CLASSES = {'MonkeysAudio', 'Musepack', 'WavPack', 'TrueAudio',
                'OptimFROG', 'TAK', 'APEv2File'}
_FORMAT_NAMES = {
    'MP3': 'mp3', 'FLAC': 'flac', 'MP4': 'm4a', 'ASF': 'wma', 'WAVE': 'wav',
    'AIFF': 'aiff', 'DSF': 'dsf', 'DSDIFF': 'dff', 'OggVorbis': 'ogg',
    'OggOpus': 'opus', 'OggSpeex': 'spx', 'OggTheora': 'ogv',
    'OggFLAC': 'oggflac', 'MonkeysAudio': 'ape', 'Musepack': 'mpc',
    'WavPack': 'wv', 'TrueAudio': 'tta', 'OptimFROG': 'ofr', 'TAK': 'tak',
    'APEv2File': 'ape',
}


# ---------------------------------------------------------------------------
# value helpers
# ---------------------------------------------------------------------------
def _nonempty_text(value):
    if isinstance(value, (list, tuple)):
        return any(_nonempty_text(item) for item in value)
    if value is None:
        return False
    return bool(str(value).strip())


def _clean_text(value):
    '''Normalise a value coming from the search result, treating placeholders
    ("NULL", "None", ...) as empty.'''
    if value is None:
        return ''
    if isinstance(value, (list, tuple)):
        value = ', '.join(str(v) for v in value if v is not None)
    text = str(value).replace('\x00', '').replace('\r\n', '\n').replace('\r', '\n').strip()
    if text.lower() in {'null', 'none'}:
        return ''
    return text


def _sniff_image(data):
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    return None


def _fetch_cover(url, headers=None, cookies=None, timeout=15):
    '''Download the cover image. Returns (mime, data) or None when the URL does
    not point at a JPEG/PNG image. Raises on network/HTTP errors.'''
    if not isinstance(url, str) or not url.lower().startswith(('http://', 'https://')):
        return None
    request_headers = {'User-Agent': 'Mozilla/5.0'}
    if isinstance(headers, dict) and headers.get('User-Agent'):
        request_headers['User-Agent'] = headers['User-Agent']
    with requests.get(url, headers=request_headers, cookies=cookies,
                      timeout=(5, timeout), verify=False, stream=True) as resp:
        resp.raise_for_status()
        content_length = int(float(resp.headers.get('Content-Length', 0) or 0))
        if content_length > MAX_COVER_BYTES:
            raise ValueError('封面图片过大')
        chunks = []
        size = 0
        for chunk in resp.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            size += len(chunk)
            if size > MAX_COVER_BYTES:
                raise ValueError('封面图片过大')
            chunks.append(chunk)
        data = b''.join(chunks)
    mime = _sniff_image(data)
    if mime is None:
        return None
    return mime, data


def _source_values(song):
    return {
        'title': _clean_text(getattr(song, 'song_name', None)),
        'artist': _clean_text(getattr(song, 'singers', None)),
        'album': _clean_text(getattr(song, 'album', None)),
        'lyrics': _clean_text(getattr(song, 'lyric', None)),
        'cover_url': _clean_text(getattr(song, 'cover_url', None)),
    }


# ---------------------------------------------------------------------------
# format detection / state reading
# ---------------------------------------------------------------------------
def _detect_kind(audio):
    if isinstance(audio, FLAC):
        return 'flac'
    if isinstance(audio, MP4):
        return 'mp4'
    if isinstance(audio, ASF):
        return 'asf'
    if isinstance(audio, _ID3_CLASSES):
        return 'id3'
    name = audio.__class__.__name__
    if name in _OGG_CLASSES:
        return 'vorbis'
    if name in _APE_CLASSES:
        return 'ape'
    return None


def _empty_state():
    return dict.fromkeys(FIELDS, False)


def _vorbis_texts(tags, key):
    try:
        values = tags.get(key) or []
    except Exception:
        return []
    if isinstance(values, str):
        values = [values]
    return [str(v).strip() for v in values if _nonempty_text(v)]


def _read_state(audio, kind):
    state = _empty_state()
    if kind == 'id3':
        tags = getattr(audio, 'tags', None)
        if tags is None:
            return state
        def has_text(frame_id):
            return any(_nonempty_text(getattr(f, 'text', None))
                       for f in tags.getall(frame_id))
        state['title'] = has_text('TIT2')
        state['artist'] = has_text('TPE1')
        state['album'] = has_text('TALB')
        state['lyrics'] = has_text('USLT')
        state['cover'] = any(bool(getattr(f, 'data', b''))
                             for f in tags.getall('APIC'))
        return state

    if kind in {'flac', 'vorbis'}:
        tags = getattr(audio, 'tags', None)
        if tags is None:
            return state
        for field, key in (('title', 'TITLE'), ('artist', 'ARTIST'),
                           ('album', 'ALBUM'), ('lyrics', 'LYRICS')):
            state[field] = bool(_vorbis_texts(tags, key))
        if isinstance(audio, FLAC):
            state['cover'] = any(bool(getattr(p, 'data', b''))
                                 for p in (getattr(audio, 'pictures', None) or []))
        if not state['cover']:
            state['cover'] = any(bool(_vorbis_texts(tags, key))
                                 for key in ('METADATA_BLOCK_PICTURE', 'COVERART'))
        return state

    if kind == 'mp4':
        tags = getattr(audio, 'tags', None)
        if tags is None:
            return state
        for field, key in (('title', '\xa9nam'), ('artist', '\xa9ART'),
                           ('album', '\xa9alb'), ('lyrics', '\xa9lyr')):
            state[field] = bool(_nonempty_text(tags.get(key) or []))
        state['cover'] = any(bool(bytes(data))
                             for data in (tags.get('covr') or []))
        return state

    if kind == 'asf':
        tags = getattr(audio, 'tags', None)
        if tags is None:
            return state
        for field, key in (('title', 'Title'), ('artist', 'Author'),
                           ('album', 'WM/AlbumTitle'), ('lyrics', 'WM/Lyrics')):
            state[field] = any(_nonempty_text(v) for v in (tags.get(key) or []))
        for value in (tags.get('WM/Picture') or []):
            data = getattr(value, 'value', value)
            if isinstance(data, (bytes, bytearray)) and len(data):
                state['cover'] = True
        return state

    if kind == 'ape':
        tags = getattr(audio, 'tags', None)
        if tags is None:
            return state
        for field, key in (('title', 'Title'), ('artist', 'Artist'),
                           ('album', 'Album'), ('lyrics', 'Lyrics')):
            value = tags.get(key)
            if value is None:
                continue
            text = getattr(value, 'value', value)
            if isinstance(text, bytes):
                text = text.decode('utf-8', 'replace')
            state[field] = _nonempty_text(text)
        value = tags.get('Cover Art (Front)')
        if value is not None:
            data = getattr(value, 'value', b'')
            state['cover'] = isinstance(data, (bytes, bytearray)) and len(data) > 0
        return state

    return state


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------
def _save(audio):
    '''Save tag changes. ID3 based containers are written as ID3v2.3 for
    maximum player compatibility.'''
    if isinstance(audio, _ID3_CLASSES):
        audio.save(v2_version=3)
    else:
        audio.save()


def _write_tags(audio, kind, desired):
    if kind == 'id3':
        tags = getattr(audio, 'tags', None)
        if tags is None:
            audio.add_tags()
            tags = audio.tags
        if 'title' in desired:
            tags.add(TIT2(encoding=3, text=desired['title']))
        if 'artist' in desired:
            tags.add(TPE1(encoding=3, text=desired['artist']))
        if 'album' in desired:
            tags.add(TALB(encoding=3, text=desired['album']))
        if 'lyrics' in desired:
            tags.add(USLT(encoding=3, lang='eng', desc='Lyrics', text=desired['lyrics']))
        if 'cover' in desired:
            mime, data = desired['cover']
            tags.add(APIC(encoding=3, mime=mime, type=3, desc='Cover', data=data))
        _save(audio)
        return

    if kind in {'flac', 'vorbis'}:
        tags = getattr(audio, 'tags', None)
        if tags is None:
            audio.add_tags()
            tags = audio.tags
        for field, key in (('title', 'TITLE'), ('artist', 'ARTIST'),
                           ('album', 'ALBUM'), ('lyrics', 'LYRICS')):
            if field in desired:
                tags[key] = [desired[field]]
        if 'cover' in desired:
            mime, data = desired['cover']
            picture = Picture()
            picture.type = 3
            picture.mime = mime
            picture.desc = 'Cover'
            picture.data = data
            if isinstance(audio, FLAC):
                audio.add_picture(picture)
            else:
                tags['METADATA_BLOCK_PICTURE'] = [
                    base64.b64encode(picture.write()).decode('ascii')]
        _save(audio)
        return

    if kind == 'mp4':
        tags = getattr(audio, 'tags', None)
        if tags is None:
            audio.add_tags()
            tags = audio.tags
        for field, key in (('title', '\xa9nam'), ('artist', '\xa9ART'),
                           ('album', '\xa9alb'), ('lyrics', '\xa9lyr')):
            if field in desired:
                tags[key] = [desired[field]]
        if 'cover' in desired:
            mime, data = desired['cover']
            fmt = MP4Cover.FORMAT_PNG if mime == 'image/png' else MP4Cover.FORMAT_JPEG
            tags['covr'] = [MP4Cover(data, imageformat=fmt)]
        _save(audio)
        return

    if kind == 'asf':
        tags = getattr(audio, 'tags', None)
        if tags is None:
            raise ValueError('ASF 文件缺少可写的标签容器')
        for field, key in (('title', 'Title'), ('artist', 'Author'),
                           ('album', 'WM/AlbumTitle'), ('lyrics', 'WM/Lyrics')):
            if field in desired:
                tags[key] = [desired[field]]
        if 'cover' in desired:
            mime, data = desired['cover']
            pic_bytes = (struct.pack('<BI', 3, len(data))
                         + mime.encode('utf-16le') + b'\x00\x00'
                         + 'Cover'.encode('utf-16le') + b'\x00\x00'
                         + data)
            tags['WM/Picture'] = [ASFByteArrayAttribute(pic_bytes)]
        _save(audio)
        return

    if kind == 'ape':
        tags = getattr(audio, 'tags', None)
        if tags is None:
            audio.add_tags()
            tags = audio.tags
        for field, key in (('title', 'Title'), ('artist', 'Artist'),
                           ('album', 'Album'), ('lyrics', 'Lyrics')):
            if field in desired:
                tags[key] = desired[field]
        if 'cover' in desired:
            mime, data = desired['cover']
            ext = 'png' if mime == 'image/png' else 'jpg'
            # APEv2 "Cover Art (Front)" convention: filename NUL image bytes
            tags['Cover Art (Front)'] = ('cover.' + ext).encode('ascii') + b'\x00' + data
        _save(audio)
        return


def _verify_after_write(path, before):
    try:
        audio = MutagenFile(path)
    except Exception as err:
        raise ValueError(f'回读音频文件失败: {err}') from err
    if audio is None or getattr(audio, 'info', None) is None:
        raise ValueError('回读音频文件失败')
    kind = _detect_kind(audio)
    if kind is None:
        raise ValueError('回读音频格式不受支持')
    after = _read_state(audio, kind)
    for field in FIELDS:
        if before.get(field) and not after.get(field):
            raise ValueError(f'写入后原有标签丢失: {field}')
    return after


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------
def fill_missing_tags(path, song, headers=None, cookies=None, timeout=15):
    '''Inspect `path` and write only the metadata fields that are missing.

    Returns a dict:
        supported: bool
        format:    str (m4a / mp3 / flac / ...)
        changed:   bool (the file was actually modified)
        title/artist/album/cover/lyrics:
            'existing' | 'written' | 'missing' | 'failed' | 'skipped'
        warnings:  list[str]
    '''
    result = {
        'supported': False,
        'format': '',
        'changed': False,
        'warnings': [],
        **{field: 'skipped' for field in FIELDS},
    }
    backup_path = None
    try:
        try:
            audio = MutagenFile(path)
        except Exception as err:
            result['warnings'].append(f'无法识别音频文件: {err}')
            return result
        if audio is None or getattr(audio, 'info', None) is None:
            result['warnings'].append('不支持的音频格式或文件损坏')
            return result
        kind = _detect_kind(audio)
        if kind is None:
            result['warnings'].append(f'不支持的音频格式: {audio.__class__.__name__}')
            return result

        result['supported'] = True
        result['format'] = _FORMAT_NAMES.get(audio.__class__.__name__, '')
        state = _read_state(audio, kind)
        source = _source_values(song)

        desired = {}
        for field in ('title', 'artist', 'album', 'lyrics'):
            if state[field]:
                result[field] = 'existing'
            elif source[field]:
                desired[field] = source[field]
            else:
                result[field] = 'missing'

        if state['cover']:
            result['cover'] = 'existing'
        elif not source['cover_url']:
            result['cover'] = 'missing'
        else:
            try:
                cover = _fetch_cover(source['cover_url'], headers, cookies, timeout)
            except Exception as err:
                result['cover'] = 'missing'
                result['warnings'].append(f'封面下载失败: {err}')
            else:
                if cover is None:
                    result['cover'] = 'missing'
                    result['warnings'].append('封面不是支持的 JPEG/PNG 图片')
                else:
                    desired['cover'] = cover

        if not desired:
            return result

        # Keep a pristine copy so a failed save can be rolled back.
        directory = os.path.dirname(os.path.abspath(path))
        fd, backup_path = tempfile.mkstemp(prefix='.tagbak-', suffix='.bak', dir=directory)
        os.close(fd)
        shutil.copy2(path, backup_path)

        try:
            before = dict(state)
            _write_tags(audio, kind, desired)
            after = _verify_after_write(path, before)
            for field in desired:
                if not after.get(field):
                    raise ValueError(f'写入后未读到标签: {field}')
        except Exception as err:
            for field in desired:
                result[field] = 'failed'
            result['warnings'].append(f'写入标签失败: {err}')
            try:
                os.replace(backup_path, path)
                backup_path = None
            except Exception as restore_err:
                result['warnings'].append(f'恢复原文件失败: {restore_err}')
            return result

        result['changed'] = True
        for field in desired:
            result[field] = 'written'
        return result
    except Exception as err:  # never break the download because of tagging
        result['warnings'].append(f'标签处理异常: {err}')
        return result
    finally:
        if backup_path:
            try:
                os.remove(backup_path)
            except OSError:
                pass
