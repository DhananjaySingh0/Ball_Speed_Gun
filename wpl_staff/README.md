# wpl_staff

Files here are copied to the live WPL staff site (`public_html/staff/`) by a timer on the server, about a minute after a push to `main`.

- Only `*.php` files directly in this folder are copied (no sub-folders, nothing outside `staff/`).
- Each file gets `php -l` first; if any file has a syntax error, nothing is copied and the live files stay as they are.
- The previous live files are kept (last 30 syncs) in `/var/lib/wpl-staff-sync/backup/`.
- This folder is not used by the Ball_Speed analyser itself.
