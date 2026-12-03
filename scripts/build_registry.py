import argparse
import json
from pathlib import Path
import re

from validate_theme import (
    MAX_ARCHIVE_BYTES,
    MAX_PREVIEW_BYTES,
    decode_json_object,
    require,
    validate_and_convert_archive,
    validate_entry_metadata,
    validate_png_container,
)

PREVIEW_FILE_RE = re.compile(r'^preview(?:-[2-5])?\.png$')


def read_regular_file(path, limit):
    require(path.is_file() and not path.is_symlink(), f'expected regular file: {path}')
    with path.open('rb') as fp:
        data = fp.read(limit + 1)
    require(len(data) <= limit, f'file too large: {path}')
    return data


def build_registry(themes_dir, repo='BANSAFAn/theme-xmcl', branch='main'):
    require(themes_dir.is_dir() and not themes_dir.is_symlink(), 'invalid themes directory')
    raw_base = f'https://raw.githubusercontent.com/{repo}/{branch}'
    entries = []

    for directory in sorted(themes_dir.iterdir()):
        if directory.name == '.gitkeep' and len(read_regular_file(directory, 0)) == 0:
            continue
        try:
            require(directory.is_dir() and not directory.is_symlink(), 'expected an entry directory')
            names = {p.name for p in directory.iterdir()}
            require({'entry.json', 'theme.xtheme', 'preview.png'} <= names,
                    'entry must contain entry.json, theme.xtheme, and preview.png')
            extra_names = names - {'entry.json', 'theme.xtheme', 'preview.png'}
            for extra in extra_names:
                require(PREVIEW_FILE_RE.fullmatch(extra), f'unexpected file in entry: {extra}')

            meta = decode_json_object(read_regular_file(directory / 'entry.json', 8192))
            validate_entry_metadata(meta)
            slug_version = f"{meta['id']}@{meta['version']}"
            require(directory.name == slug_version, 'directory name must match <id>@<version>')

            package_bytes = read_regular_file(directory / 'theme.xtheme', MAX_ARCHIVE_BYTES)
            _, archive_report = validate_and_convert_archive(package_bytes)

            preview_names = sorted(
                [n for n in names if PREVIEW_FILE_RE.fullmatch(n)],
                key=lambda n: (0 if n == 'preview.png' else int(n.split('-')[1].split('.')[0])),
            )
            for preview_name in preview_names:
                preview_bytes = read_regular_file(directory / preview_name, MAX_PREVIEW_BYTES)
                validate_png_container(preview_bytes)

            if meta.pop('withdrawn'):
                continue

            package_path = f'themes/{slug_version}/theme.xtheme'
            preview_paths = [f'themes/{slug_version}/{name}' for name in preview_names]
            entries.append({
                **meta,
                'ui': archive_report['ui'],
                'formatVersion': archive_report['formatVersion'],
                'bytes': archive_report['bytes'],
                'sha256': archive_report['sha256'],
                'mediaTypes': archive_report['mediaTypes'],
                'hasCustomCss': archive_report['hasCustomCss'],
                'assetCount': archive_report['assetCount'],
                'packagePath': package_path,
                'previewPath': preview_paths[0],
                'previewPaths': preview_paths,
                'packageUrl': f'{raw_base}/{package_path}',
                'previewUrl': f'{raw_base}/{preview_paths[0]}',
                'previewUrls': [f'{raw_base}/{p}' for p in preview_paths],
            })
        except Exception as exc:
            raise ValueError(f'{directory.name}: {exc}') from exc

    return {
        'schemaVersion': 1,
        'repository': repo,
        'branch': branch,
        'themes': entries,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--themes-dir', type=Path, default=Path(__file__).resolve().parents[1] / 'themes')
    parser.add_argument('--repo', default='BANSAFAn/theme-xmcl')
    parser.add_argument('--branch', default='main')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()

    registry = build_registry(args.themes_dir, repo=args.repo, branch=args.branch)
    if args.output and not args.check:
        args.output.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"Validated {len(registry['themes'])} published theme(s)")


if __name__ == '__main__':
    main()
