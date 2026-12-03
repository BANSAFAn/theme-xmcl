import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_registry import build_registry
from parse_issue import parse_submission
from validate_theme import validate_and_convert_archive, validate_and_normalize_preview

BASE_THEME = {
    'ui': 'keystone',
    'version': 1,
    'colors': {'darkBackground': '#121212A5', 'darkPrimaryColor': '#FF4081'},
    'assets': {},
    'settings': {'dark': True, 'customCssEnabled': False},
}


def make_png(width=2, height=2):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw = b''.join(b'\x00' + b'\x10\x20\x30' * width for _ in range(height))
    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            if isinstance(content, str):
                content = content.encode('utf-8')
            zf.writestr(name, content)
    return buf.getvalue()


class ThemeValidationTests(unittest.TestCase):
    def test_valid_media_theme_and_wrapper_unwrap(self):
        png_bytes = make_png()
        gif_bytes = b'GIF89a\x01\x00\x01\x00\x00\x00\x00;'
        mp3_bytes = b'ID3\x03\x00\x00\x00\x00\x00\x00' + b'\x00' * 32
        mp4_bytes = b'\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isommp41'
        theme = {
            **BASE_THEME,
            'assets': {
                'backgroundImage': {'url': 'http://launcher/theme-media/bg.png', 'type': 'image', 'mimeType': 'image/png'},
                'backgroundGif': {'url': 'http://launcher/theme-media/anim.gif', 'type': 'image', 'mimeType': 'image/gif'},
                'backgroundMusic': [{'url': 'http://launcher/theme-media/song.mp3', 'type': 'audio', 'mimeType': 'audio/mpeg'}],
                'backgroundVideo': {'url': 'http://launcher/theme-media/loop.mp4', 'type': 'video', 'mimeType': 'video/mp4'},
            },
        }
        raw_zip = make_zip({
            'my-theme/theme.json': json.dumps(theme),
            'my-theme/theme.css': "@import url('https://fonts.googleapis.com/css2?family=Montserrat:wght@700&display=swap');\nbody { color: #fff; }",
            'my-theme/assets/bg.png': png_bytes,
            'my-theme/assets/anim.gif': gif_bytes,
            'my-theme/assets/song.mp3': mp3_bytes,
            'my-theme/assets/loop.mp4': mp4_bytes,
            '__MACOSX/._theme.json': b'junk',
        })
        xtheme, report = validate_and_convert_archive(raw_zip)
        self.assertEqual(report['ui'], 'keystone')
        self.assertEqual(report['mediaTypes'], ['audio', 'image', 'video'])
        self.assertTrue(report['hasCustomCss'])
        self.assertEqual(report['assetCount'], 4)
        with zipfile.ZipFile(io.BytesIO(xtheme)) as zf:
            self.assertIn('theme.json', zf.namelist())
            self.assertIn('theme.css', zf.namelist())
            self.assertIn('assets/bg.png', zf.namelist())

    def test_rejects_executables_and_spoofed_media(self):
        cases = [
            {'theme.json': json.dumps(BASE_THEME), 'assets/bad.exe': b'MZ\x90\x00' + b'\x00' * 32},
            {'theme.json': json.dumps(BASE_THEME), 'assets/fake.png': b'MZ\x90\x00' + b'\x00' * 32},
            {'theme.json': json.dumps(BASE_THEME), 'assets/elf.mp3': b'\x7fELF' + b'\x00' * 32},
            {'theme.json': json.dumps(BASE_THEME), 'assets/script.svg': b'<svg><script>alert(1)</script></svg>'},
            {'theme.json': json.dumps(BASE_THEME), 'assets/nested.zip': make_zip({'a.txt': 'x'})},
            {'theme.json': json.dumps(BASE_THEME), '../escape.png': make_png()},
            {'theme.json': json.dumps(BASE_THEME), 'theme.css': '@import url("https://evil.test/x.css");'},
            {'theme.json': json.dumps({**BASE_THEME, 'assets': {'bg': {'url': 'https://evil.test/bg.png'}}})},
            {'theme.json': json.dumps({**BASE_THEME, 'assets': {'bg': {'url': 'http://launcher/theme-media/missing.png'}}})},
        ]
        for files in cases:
            with self.assertRaises(ValueError):
                validate_and_convert_archive(make_zip(files))

    def test_deduplicates_identical_xmcl_assets(self):
        gif_bytes = b'GIF89a\x01\x00\x01\x00\x00\x00\x00;'
        theme = {
            **BASE_THEME,
            'assets': {
                'backgroundImage': {'url': 'http://launcher/theme-media/anim.gif', 'type': 'image', 'mimeType': 'image/gif'},
                'backgroundImageLight': {'url': 'http://launcher/theme-media/anim.gif', 'type': 'image', 'mimeType': 'image/gif'},
            },
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('theme.json', json.dumps(theme))
            zf.writestr('assets/anim.gif', gif_bytes)
            zf.writestr('assets/anim.gif', gif_bytes)
        xtheme, report = validate_and_convert_archive(buf.getvalue())
        self.assertEqual(report['assetCount'], 1)
        with zipfile.ZipFile(io.BytesIO(xtheme)) as zf:
            self.assertEqual(zf.namelist().count('assets/anim.gif'), 1)

    def test_issue_parser(self):
        body = """### Theme ID (slug)

vice-city

### Theme Name

Vice City

### Author

BANSAFAn

### Description

Retro neon theme with music.

### Tags

dark, neon, music

### Theme Archive (.zip)

[vice-city.zip](https://github.com/user-attachments/files/12345/vice-city.zip)

### Preview Screenshots

<img width="1872" height="1080" src="https://github.com/user-attachments/assets/abc-123" />

### Submission Checklist

- [x] I own or have the legal right
- [x] My screenshots do not contain
- [x] I understand that the archive
"""
        meta, archive_url, preview_urls = parse_submission(body)
        self.assertEqual(meta['id'], 'vice-city')
        self.assertEqual(meta['version'], '1.0.0')
        self.assertNotIn('license', meta)
        self.assertEqual(meta['tags'], ['dark', 'neon', 'music'])
        self.assertEqual(archive_url, 'https://github.com/user-attachments/files/12345/vice-city.zip')
        self.assertEqual(preview_urls, ['https://github.com/user-attachments/assets/abc-123'])

    def test_build_registry_and_withdrawn(self):
        png_bytes = validate_and_normalize_preview(make_png())
        xtheme, _ = validate_and_convert_archive(make_zip({'theme.json': json.dumps(BASE_THEME)}))
        with tempfile.TemporaryDirectory() as tmp:
            themes_dir = Path(tmp) / 'themes'
            entry_dir = themes_dir / 'vice-city@1.0.0'
            entry_dir.mkdir(parents=True)
            meta = {
                'id': 'vice-city',
                'version': '1.0.0',
                'name': 'Vice City',
                'author': 'BANSAFAn',
                'description': 'Retro neon theme.',
                'license': 'MIT',
                'tags': ['dark', 'neon'],
                'withdrawn': False,
            }
            (entry_dir / 'entry.json').write_text(json.dumps(meta), encoding='utf-8')
            (entry_dir / 'theme.xtheme').write_bytes(xtheme)
            (entry_dir / 'preview.png').write_bytes(png_bytes)

            reg = build_registry(themes_dir, repo='BANSAFAn/theme-xmcl', branch='main')
            self.assertEqual(len(reg['themes']), 1)
            self.assertEqual(
                reg['themes'][0]['packageUrl'],
                'https://raw.githubusercontent.com/BANSAFAn/theme-xmcl/main/themes/vice-city@1.0.0/theme.xtheme',
            )

            meta['withdrawn'] = True
            (entry_dir / 'entry.json').write_text(json.dumps(meta), encoding='utf-8')
            reg2 = build_registry(themes_dir, repo='BANSAFAn/theme-xmcl', branch='main')
            self.assertEqual(reg2['themes'], [])


if __name__ == '__main__':
    unittest.main()
