import argparse
import hashlib
import io
import json
from pathlib import Path
import posixpath
import re
import stat
import struct
import zipfile
import zlib

SLUG_RE = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
VERSION_RE = re.compile(r'^(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}$')
ASSET_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._ -]{0,199}$')
LAUNCHER_MEDIA_PREFIX = 'http://launcher/theme-media/'

MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_ENTRY_COUNT = 64
MAX_THEME_JSON_BYTES = 256 * 1024
MAX_THEME_CSS_BYTES = 1024 * 1024
MAX_PREVIEW_BYTES = 10 * 1024 * 1024
MAX_PREVIEW_DIMENSION = 4096

FORBIDDEN_EXTENSIONS = {
    '.exe', '.dll', '.bat', '.cmd', '.sh', '.bash', '.zsh', '.ps1', '.psm1',
    '.vbs', '.vbe', '.js', '.mjs', '.cjs', '.jse', '.wsf', '.wsh', '.msi',
    '.msp', '.jar', '.class', '.com', '.scr', '.pif', '.hta', '.html', '.htm',
    '.xhtml', '.svg', '.svgz', '.php', '.py', '.pyc', '.rb', '.pl', '.lua',
    '.zip', '.rar', '.7z', '.tar', '.gz', '.tgz', '.xz', '.bz2', '.zst',
    '.iso', '.img', '.dmg', '.pkg', '.deb', '.rpm', '.apk', '.app', '.lnk',
    '.reg', '.inf', '.sys', '.drv', '.ocx', '.cpl', '.elf', '.so', '.dylib',
}

ALLOWED_MEDIA_BY_EXT = {
    '.png': 'image',
    '.jpg': 'image',
    '.jpeg': 'image',
    '.gif': 'image',
    '.webp': 'image',
    '.bmp': 'image',
    '.avif': 'image',
    '.mp3': 'audio',
    '.ogg': 'audio',
    '.oga': 'audio',
    '.opus': 'audio',
    '.wav': 'audio',
    '.flac': 'audio',
    '.aac': 'audio',
    '.m4a': 'audio',
    '.mp4': 'video',
    '.m4v': 'video',
    '.webm': 'video',
    '.mkv': 'video',
    '.mov': 'video',
    '.avi': 'video',
    '.woff': 'font',
    '.woff2': 'font',
    '.ttf': 'font',
    '.otf': 'font',
}

ALLOWED_CSS_URL_PREFIXES = (
    'http://launcher/theme-media/',
    'https://fonts.googleapis.com/',
    'https://fonts.gstatic.com/',
)

FORBIDDEN_CSS_PATTERNS = [
    re.compile(r'javascript\s*:', re.IGNORECASE),
    re.compile(r'expression\s*\(', re.IGNORECASE),
    re.compile(r'behavior\s*:', re.IGNORECASE),
    re.compile(r'-moz-binding\s*:', re.IGNORECASE),
]

CSS_IMPORT_RE = re.compile(
    r'@import\s+(?:url\(\s*[\'"]?([^\'"\)\s]+)[\'"]?\s*\)|[\'"]([^\'"]+)[\'"])',
    re.IGNORECASE,
)

CSS_REMOTE_URL_RE = re.compile(
    r'url\s*\(\s*[\'"]?\s*((?:https?:)?//[^\'"\)\s]+)',
    re.IGNORECASE,
)

FORBIDDEN_COLOR_PATTERNS = [
    re.compile(r'url\s*\(', re.IGNORECASE),
    re.compile(r'expression\s*\(', re.IGNORECASE),
    re.compile(r'javascript\s*:', re.IGNORECASE),
]

MP4_AUDIO_BRANDS = {b'M4A ', b'M4B '}
MP4_VIDEO_BRANDS = {
    b'isom', b'iso2', b'iso3', b'iso4', b'iso5', b'iso6',
    b'mp41', b'mp42', b'avc1', b'mp71', b'M4V ', b'MSNV',
    b'qt  ', b'3gp4', b'3gp5', b'3gp6', b'f4v ', b'dash',
}
AVIF_BRANDS = {b'avif', b'avis', b'mif1', b'msf1'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def decode_json_object(data):
    def unique_pairs(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), 'duplicate JSON key')
        return result

    parsed = json.loads(data.decode('utf-8'), object_pairs_hook=unique_pairs)
    require(isinstance(parsed, dict), 'expected JSON object')
    return parsed


def has_forbidden_magic(data):
    head = data[:64]
    if head.startswith((
        b'MZ',
        b'\x7fELF',
        b'\xfe\xed\xfa\xce',
        b'\xfe\xed\xfa\xcf',
        b'\xce\xfa\xed\xfe',
        b'\xcf\xfa\xed\xfe',
        b'\xca\xfe\xba\xbe',
        b'#!',
        b'PK\x03\x04',
        b'PK\x05\x06',
        b'Rar!\x1a\x07',
        b"7z\xbc\xaf'\x1c",
        b'\x1f\x8b\x08',
        b'BZh',
        b'\xfd7zXZ\x00',
    )):
        return True
    stripped = data[:512].lstrip().lower()
    if stripped.startswith((b'<!doctype html', b'<html', b'<script', b'<svg', b'<?xml')):
        return True
    return False


def detect_media_kind(data, ext):
    if len(data) < 4 or has_forbidden_magic(data):
        return None
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image'
    if data.startswith((b'GIF87a', b'GIF89a')):
        return 'image'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image'
    if len(data) >= 26 and data[:2] == b'BM':
        return 'image'
    if len(data) >= 12 and data[4:8] == b'ftyp':
        brand = data[8:12]
        if brand in AVIF_BRANDS:
            return 'image'
        if brand in MP4_AUDIO_BRANDS:
            return 'audio'
        if brand in MP4_VIDEO_BRANDS:
            return 'audio' if ext == '.m4a' else 'video'
    if data.startswith(b'ID3'):
        return 'audio'
    if len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
        if ext == '.aac':
            return 'audio'
        if ext in ('.mp3', ''):
            return 'audio'
    if data.startswith(b'OggS'):
        return 'audio'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WAVE':
        return 'audio'
    if data.startswith(b'fLaC'):
        return 'audio'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'AVI ':
        return 'video'
    if data.startswith(b'\x1a\x45\xdf\xa3'):
        return 'video'
    if data.startswith((b'wOFF', b'wOF2', b'OTTO', b'\x00\x01\x00\x00', b'true')):
        return 'font'
    return None


def normalize_archive_entries(entries):
    filtered = []
    for info in entries:
        raw_name = info.orig_filename.replace('\\', '/')
        if info.is_dir():
            continue
        parts = [p for p in raw_name.split('/') if p]
        if not parts:
            continue
        if parts[0] == '__MACOSX' or parts[-1] in ('.DS_Store', 'Thumbs.db', 'desktop.ini'):
            continue
        require(not raw_name.startswith('/') and '..' not in parts and ':' not in parts[0],
                f'unsafe archive path: {raw_name}')
        filtered.append((info, '/'.join(parts)))

    require(len(filtered) > 0, 'archive is empty')

    names = [name for _, name in filtered]
    if 'theme.json' not in names:
        top_dirs = {name.split('/', 1)[0] for name in names if '/' in name}
        if len(top_dirs) == 1:
            prefix = next(iter(top_dirs)) + '/'
            if all(name.startswith(prefix) for name in names):
                unwrapped = [(info, name[len(prefix):]) for info, name in filtered]
                if any(name == 'theme.json' for _, name in unwrapped):
                    filtered = unwrapped

    return filtered


def validate_theme_json(theme, asset_files):
    require({'ui', 'version', 'assets', 'colors'} <= theme.keys(), 'theme.json missing required fields')
    require(isinstance(theme['ui'], str) and 0 < len(theme['ui']) <= 64, 'invalid ui field')
    require(type(theme['version']) is int and theme['version'] >= 1, 'invalid version field')

    colors = theme['colors']
    require(isinstance(colors, dict), 'colors must be an object')
    for key, value in colors.items():
        require(isinstance(key, str) and 0 < len(key) <= 128, f'invalid color key: {key}')
        require(isinstance(value, str) and 0 < len(value) <= 128, f'invalid color value for {key}')
        for pattern in FORBIDDEN_COLOR_PATTERNS:
            require(not pattern.search(value), f'forbidden color value for {key}')

    if 'settings' in theme:
        require(isinstance(theme['settings'], dict), 'settings must be an object')

    assets = theme['assets']
    require(isinstance(assets, dict), 'assets must be an object')

    def check_media_item(item, key):
        require(isinstance(item, dict), f'invalid asset item in {key}')
        url = item.get('url')
        if url is None:
            return
        require(isinstance(url, str), f'invalid asset url in {key}')
        require(url.startswith(LAUNCHER_MEDIA_PREFIX),
                f'external asset url not allowed in {key}: {url}')
        filename = url[len(LAUNCHER_MEDIA_PREFIX):]
        require('/' not in filename and '\\' not in filename and filename in asset_files,
                f'referenced asset missing from archive: {filename}')

    for key, value in assets.items():
        require(isinstance(key, str) and 0 < len(key) <= 128, f'invalid asset key: {key}')
        if isinstance(value, list):
            for item in value:
                check_media_item(item, key)
        elif value is not None:
            check_media_item(value, key)


def validate_theme_css(data):
    require(len(data) <= MAX_THEME_CSS_BYTES, 'theme.css exceeds 1 MiB')
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError('theme.css must be valid UTF-8') from exc
    for pattern in FORBIDDEN_CSS_PATTERNS:
        require(not pattern.search(text), 'theme.css contains forbidden directive')
    for match in CSS_IMPORT_RE.finditer(text):
        target = (match.group(1) or match.group(2) or '').strip()
        require(target.startswith(ALLOWED_CSS_URL_PREFIXES),
                f'theme.css @import only allows Google Fonts: {target}')
    for match in CSS_REMOTE_URL_RE.finditer(text):
        target = match.group(1).strip()
        require(target.startswith(ALLOWED_CSS_URL_PREFIXES),
                f'theme.css remote URL not allowed: {target}')
    return text.encode('utf-8')


def validate_and_convert_archive(data):
    require(len(data) <= MAX_ARCHIVE_BYTES, 'archive exceeds 50 MiB limit')
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError('invalid ZIP archive') from exc

    with archive:
        normalized = normalize_archive_entries(archive.infolist())
        require(len(normalized) <= MAX_ENTRY_COUNT, f'archive exceeds {MAX_ENTRY_COUNT} files limit')

        total_uncompressed = 0
        raw_files = {}
        seen_lower = {}
        for info, rel_path in normalized:
            mode = stat.S_IFMT(info.external_attr >> 16)
            require(mode in (0, stat.S_IFREG) and not (info.external_attr & 0x10),
                    f'non-regular file not allowed: {rel_path}')
            require((info.flag_bits & 1) == 0, f'encrypted file not allowed: {rel_path}')
            require(info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                    f'unsupported compression method: {rel_path}')
            total_uncompressed += info.file_size
            require(total_uncompressed <= MAX_UNCOMPRESSED_BYTES, 'uncompressed size exceeds 100 MiB')
            if info.file_size > 10 * 1024 * 1024 and info.compress_size > 0:
                require(info.file_size / info.compress_size <= 50, f'suspicious compression ratio: {rel_path}')
            with archive.open(info) as fp:
                content = fp.read(MAX_UNCOMPRESSED_BYTES + 1)
            require(len(content) == info.file_size, f'corrupted entry size: {rel_path}')
            lower = rel_path.lower()
            if lower in seen_lower:
                existing_path = seen_lower[lower]
                require(raw_files[existing_path] == content, f'conflicting duplicate archive path: {rel_path}')
                continue
            seen_lower[lower] = rel_path
            raw_files[rel_path] = content

    require('theme.json' in raw_files, 'archive must contain theme.json')
    require(len(raw_files['theme.json']) <= MAX_THEME_JSON_BYTES, 'theme.json exceeds 256 KiB')
    theme = decode_json_object(raw_files['theme.json'])

    asset_files = {}
    media_types = set()
    css_bytes = None

    for rel_path, content in sorted(raw_files.items()):
        if rel_path == 'theme.json':
            continue
        if rel_path == 'theme.css':
            css_bytes = validate_theme_css(content)
            continue
        require(rel_path.startswith('assets/'), f'unexpected file in archive: {rel_path}')
        sub_path = rel_path[len('assets/'):]
        require('/' not in sub_path and ASSET_NAME_RE.fullmatch(sub_path),
                f'invalid asset filename: {rel_path}')
        ext = Path(sub_path).suffix.lower()
        require(ext not in FORBIDDEN_EXTENSIONS, f'forbidden file extension: {rel_path}')
        detected_kind = detect_media_kind(content, ext)
        require(detected_kind is not None, f'unsupported or unsafe media content: {rel_path}')
        if ext and ext in ALLOWED_MEDIA_BY_EXT:
            expected_kind = ALLOWED_MEDIA_BY_EXT[ext]
            if not (expected_kind == 'audio' and detected_kind == 'video' and ext in ('.webm', '.m4a')):
                require(detected_kind == expected_kind,
                        f'file extension {ext} does not match detected content ({detected_kind}): {rel_path}')
        elif ext:
            raise ValueError(f'unsupported asset extension: {rel_path}')
        media_types.add(detected_kind)
        asset_files[sub_path] = content

    validate_theme_json(theme, asset_files)

    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as out_zip:
        info = zipfile.ZipInfo('theme.json')
        info.compress_type = zipfile.ZIP_DEFLATED
        out_zip.writestr(info, json.dumps(theme, ensure_ascii=False, indent=2).encode('utf-8'))
        if css_bytes is not None:
            css_info = zipfile.ZipInfo('theme.css')
            css_info.compress_type = zipfile.ZIP_DEFLATED
            out_zip.writestr(css_info, css_bytes)
        for name, content in sorted(asset_files.items()):
            asset_info = zipfile.ZipInfo(f'assets/{name}')
            asset_info.compress_type = zipfile.ZIP_STORED
            out_zip.writestr(asset_info, content)

    xtheme_bytes = output.getvalue()
    report = {
        'ui': theme['ui'],
        'formatVersion': theme['version'],
        'bytes': len(xtheme_bytes),
        'sha256': hashlib.sha256(xtheme_bytes).hexdigest(),
        'mediaTypes': sorted(media_types),
        'hasCustomCss': css_bytes is not None,
        'assetCount': len(asset_files),
        'files': sorted(['theme.json'] + (['theme.css'] if css_bytes is not None else []) + [f'assets/{k}' for k in asset_files]),
    }
    return xtheme_bytes, report


def validate_png_container(data):
    require(data.startswith(b'\x89PNG\r\n\x1a\n') and len(data) >= 45, 'expected a PNG image')
    offset = 8
    saw_idat = False
    while offset + 12 <= len(data):
        size, kind = struct.unpack_from('>I4s', data, offset)
        end = offset + 12 + size
        require(end <= len(data), 'truncated PNG chunk')
        payload = data[offset + 8:end - 4]
        require(zlib.crc32(kind + payload) == struct.unpack_from('>I', data, end - 4)[0], 'bad PNG CRC')
        if offset == 8:
            require(kind == b'IHDR' and size == 13, 'invalid PNG header')
            width, height = struct.unpack_from('>II', payload)
            require(0 < width <= MAX_PREVIEW_DIMENSION and 0 < height <= MAX_PREVIEW_DIMENSION,
                    f'PNG exceeds {MAX_PREVIEW_DIMENSION}x{MAX_PREVIEW_DIMENSION}')
        require(kind not in (b'acTL', b'fcTL', b'fdAT'), 'animated PNG not accepted for preview')
        saw_idat |= kind == b'IDAT' and size > 0
        if kind == b'IEND':
            require(size == 0 and saw_idat and end == len(data), 'invalid PNG ending')
            return
        offset = end
    raise ValueError('missing PNG ending')


def validate_and_normalize_preview(data):
    require(len(data) <= MAX_PREVIEW_BYTES, 'preview image exceeds 10 MiB')
    require(not has_forbidden_magic(data), 'preview image has forbidden content')
    is_png = data.startswith(b'\x89PNG\r\n\x1a\n')
    is_jpeg = data.startswith(b'\xff\xd8\xff')
    is_webp = len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP'
    require(is_png or is_jpeg or is_webp, 'preview must be PNG, JPEG, or WebP')

    try:
        from PIL import Image
    except ImportError:
        require(is_png, 'Pillow is required to convert non-PNG preview images')
        validate_png_container(data)
        return data

    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            require(0 < width <= MAX_PREVIEW_DIMENSION and 0 < height <= MAX_PREVIEW_DIMENSION,
                    f'preview exceeds {MAX_PREVIEW_DIMENSION}x{MAX_PREVIEW_DIMENSION}')
            mode = 'RGBA' if img.mode in ('RGBA', 'LA', 'P') else 'RGB'
            clean = Image.new(mode, img.size)
            clean.paste(img.convert(mode))
            out = io.BytesIO()
            clean.save(out, format='PNG', optimize=True)
            result = out.getvalue()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError('invalid or corrupted preview image') from exc

    validate_png_container(result)
    return result


def validate_entry_metadata(meta):
    required_keys = {'id', 'version', 'name', 'author', 'description', 'tags', 'withdrawn'}
    allowed_keys = required_keys | {'license'}
    require(required_keys <= meta.keys() and meta.keys() <= allowed_keys, 'unexpected entry metadata fields')
    limits = {'id': 64, 'version': 32, 'name': 80, 'author': 80, 'description': 500}
    if 'license' in meta:
        limits['license'] = 80
    for key, limit in limits.items():
        value = meta[key]
        require(isinstance(value, str) and 0 < len(value) <= limit and value == value.strip() and value.isprintable(),
                f'invalid {key}')
    require(SLUG_RE.fullmatch(meta['id']), 'invalid theme id slug')
    require(VERSION_RE.fullmatch(meta['version']), 'invalid semantic version')
    tags = meta['tags']
    require(isinstance(tags, list) and 1 <= len(tags) <= 8
            and all(isinstance(t, str) and 0 < len(t) <= 32 and SLUG_RE.fullmatch(t) for t in tags)
            and len(set(tags)) == len(tags), 'invalid tags')
    require(type(meta['withdrawn']) is bool, 'withdrawn must be a boolean')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('input_zip', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    data = args.input_zip.read_bytes()
    xtheme_bytes, report = validate_and_convert_archive(data)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(xtheme_bytes)
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
