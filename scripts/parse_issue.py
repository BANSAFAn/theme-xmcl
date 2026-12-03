import argparse
import json
import os
from pathlib import Path
import re
import urllib.parse
import urllib.request

from validate_theme import (
    MAX_ARCHIVE_BYTES,
    MAX_PREVIEW_BYTES,
    SLUG_RE,
    VERSION_RE,
    require,
    validate_and_convert_archive,
    validate_and_normalize_preview,
    validate_entry_metadata,
)

ALLOWED_HOSTS = {
    'github.com',
    'objects.githubusercontent.com',
    'user-images.githubusercontent.com',
    'raw.githubusercontent.com',
    'private-user-images.githubusercontent.com',
    'release-assets.githubusercontent.com',
}

URL_RE = re.compile(r'https://[^\s\)\]">\']+')


def parse_issue_sections(body):
    sections = {}
    current_key = None
    buffer = []
    for line in body.replace('\r\n', '\n').split('\n'):
        if line.startswith('### '):
            if current_key is not None:
                sections[current_key] = '\n'.join(buffer).strip()
            current_key = line[4:].strip().lower()
            buffer = []
        else:
            buffer.append(line)
    if current_key is not None:
        sections[current_key] = '\n'.join(buffer).strip()
    return sections


def clean_field(value):
    text = (value or '').strip()
    if text == '_No response_':
        return ''
    return text


def extract_urls(text):
    urls = []
    for match in URL_RE.findall(text or ''):
        url = match.rstrip('.,;:')
        if url not in urls:
            urls.append(url)
    return urls


def is_allowed_url(url):
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme == 'https' and (parsed.hostname or '').lower() in ALLOWED_HOSTS


def download_url(url, limit, token=None):
    require(is_allowed_url(url), f'URL host not allowed (upload files directly to GitHub Issue): {url}')
    headers = {'User-Agent': 'theme-xmcl-bot/1.0'}
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data = response.read(limit + 1)
    except Exception:
        if not token:
            raise
        headers['Authorization'] = f'Bearer {token}'
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=60) as response:
            data = response.read(limit + 1)
    require(len(data) <= limit, f'downloaded file exceeds size limit: {url}')
    require(len(data) > 0, f'downloaded file is empty: {url}')
    return data


def next_version(themes_dir, theme_id):
    if themes_dir is None or not themes_dir.is_dir():
        return '1.0.0'
    prefix = f'{theme_id}@'
    patch = 0
    found = False
    for entry in themes_dir.iterdir():
        if entry.is_dir() and entry.name.startswith(prefix):
            ver = entry.name[len(prefix):]
            if VERSION_RE.fullmatch(ver):
                parts = [int(p) for p in ver.split('.')]
                if parts[0] == 1 and parts[1] == 0:
                    patch = max(patch, parts[2])
                    found = True
    return f'1.0.{patch + 1}' if found else '1.0.0'


def parse_submission(body, themes_dir=None):
    sections = parse_issue_sections(body)
    theme_id = clean_field(sections.get('theme id (slug)'))
    version = clean_field(sections.get('version')) or next_version(themes_dir, theme_id)
    name = clean_field(sections.get('theme name'))
    author = clean_field(sections.get('author'))
    description = ' '.join(clean_field(sections.get('description')).split())
    license_name = clean_field(sections.get('license'))
    raw_tags = clean_field(sections.get('tags'))
    tags = [t.strip().lower() for t in raw_tags.split(',') if t.strip()]

    meta = {
        'id': theme_id,
        'version': version,
        'name': name,
        'author': author,
        'description': description,
        'tags': tags,
        'withdrawn': False,
    }
    if license_name:
        meta['license'] = license_name
    require(SLUG_RE.fullmatch(theme_id), 'Theme ID must use lowercase letters, numbers, and hyphens')
    require(VERSION_RE.fullmatch(version), 'Version must follow major.minor.patch format')
    validate_entry_metadata(meta)

    archive_urls = extract_urls(sections.get('theme archive (.zip)', ''))
    require(len(archive_urls) == 1, 'Please attach exactly one .zip archive in the Theme Archive field')

    preview_urls = extract_urls(sections.get('preview screenshots', ''))
    require(1 <= len(preview_urls) <= 5, 'Please attach between 1 and 5 preview screenshots')

    checklist = sections.get('submission checklist', '')
    checked_count = len(re.findall(r'-\s*\[[xX]\]', checklist))
    require(checked_count >= 3, 'All submission checklist checkboxes must be checked')

    return meta, archive_urls[0], preview_urls


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--issue-body-file', type=Path, required=True)
    parser.add_argument('--themes-dir', type=Path, required=True)
    parser.add_argument('--staging-dir', type=Path, required=True)
    parser.add_argument('--report-file', type=Path, required=True)
    args = parser.parse_args()

    body = args.issue_body_file.read_text(encoding='utf-8')
    token = os.environ.get('GITHUB_TOKEN')

    meta, archive_url, preview_urls = parse_submission(body, themes_dir=args.themes_dir)
    slug_version = f"{meta['id']}@{meta['version']}"
    target_dir = args.themes_dir / slug_version
    require(not target_dir.exists(), f'theme release already exists: {slug_version}')

    args.staging_dir.mkdir(parents=True, exist_ok=True)
    raw_zip = download_url(archive_url, MAX_ARCHIVE_BYTES, token=token)
    (args.staging_dir / 'raw_upload.zip').write_bytes(raw_zip)

    xtheme_bytes, archive_report = validate_and_convert_archive(raw_zip)

    normalized_previews = []
    for index, url in enumerate(preview_urls, start=1):
        raw_img = download_url(url, MAX_PREVIEW_BYTES, token=token)
        (args.staging_dir / f'raw_preview_{index}.bin').write_bytes(raw_img)
        png_bytes = validate_and_normalize_preview(raw_img)
        filename = 'preview.png' if index == 1 else f'preview-{index}.png'
        normalized_previews.append((filename, png_bytes))

    target_dir.mkdir(parents=True, exist_ok=False)
    (target_dir / 'entry.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (target_dir / 'theme.xtheme').write_bytes(xtheme_bytes)
    for filename, png_bytes in normalized_previews:
        (target_dir / filename).write_bytes(png_bytes)

    summary = {
        'slugVersion': slug_version,
        'entryDir': f'themes/{slug_version}',
        'meta': meta,
        'archive': archive_report,
        'previews': [name for name, _ in normalized_previews],
    }
    args.report_file.parent.mkdir(parents=True, exist_ok=True)
    args.report_file.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
