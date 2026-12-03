# XMCL Community Themes

Official community theme repository integrated with [xmcl-page](https://xmcl.app/themes).

## How to Submit a Theme

1. Open a new [Theme Submission Issue](https://github.com/BANSAFAn/theme-xmcl/issues/new?template=theme-submission.yml).
2. Fill in the theme metadata (`id`, `version`, `name`, `author`, `description`, `license`, `tags`).
3. Upload your theme archive as a `.zip` file containing:
   - `theme.json` (required)
   - `theme.css` (optional, max 1 MiB, no external URLs or `@import`)
   - `assets/` (optional, media files referenced by `theme.json`: images, GIFs, audio, video, fonts)
4. Upload 1 to 5 preview screenshots (PNG, JPEG, or WebP).
5. Confirm the submission checklist and submit the issue.

## Automated CI/CD Pipeline

1. **Issue to PR (`issue-to-pr.yml`)**: Downloads the `.zip` archive and screenshots, scans all files with ClamAV inside GitHub Actions, validates `theme.json`, `theme.css`, and magic bytes of every file in `assets/`, converts `.zip` to `.xtheme`, strips EXIF metadata from screenshots, and opens a Pull Request.
2. **PR Validation (`validate-pr.yml`)**: Runs unit tests, ClamAV malware scan, and full registry validation on every Pull Request.
3. **Registry Publishing (`publish-registry.yml`)**: When a Pull Request is merged into the default branch, `themes.json` is automatically rebuilt and published for `xmcl-page`.
