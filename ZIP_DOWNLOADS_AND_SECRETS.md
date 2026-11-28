# Deployment notes: Flask secret and ZIP downloads

## Flask secret key migration

The application reads `FLASK_SECRET_KEY` from the process environment first,
then from the project-root `.env` file. The key must be at least 64 characters.
There is no generated or hard-coded fallback: startup stops with a clear error
when the key is missing. Existing browser sessions remain valid only when the
exact previous signing key is retained.

Before deploying this commit on the server:

1. Change to the deployed repository directory (for example, `/srv/website-repo`).
2. Back up `.env` securely. A systemd environment variable takes precedence;
   retain its value if one is already configured.
3. If neither the process environment nor `.env` defines `FLASK_SECRET_KEY`,
   copy the current legacy key without printing it:

   ```sh
   cd /srv/website-repo
   if [ -f .flask_secret_key ] && ! grep -q '^FLASK_SECRET_KEY=' .env 2>/dev/null; then
       (umask 077; touch .env; printf 'FLASK_SECRET_KEY=%s\n' "$(tr -d '\r\n' < .flask_secret_key)" >> .env)
   fi
   chmod 600 .env
   ```

4. Deploy the code and restart: `sudo systemctl restart website-backend.service`.
5. Verify startup: `sudo systemctl status website-backend.service`.
6. Verify the variable without displaying it:
   `grep -q '^FLASK_SECRET_KEY=' .env && echo 'FLASK_SECRET_KEY configured'`.
7. After startup is confirmed, remove the legacy file with
   `rm -f .flask_secret_key`.

If no legacy key or process-level key exists, generate one with
`openssl rand -hex 64` and put it in `.env`. Never commit `.env`.
The old filename remains in `.gitignore` intentionally to prevent an
unmigrated local/server file from being accidentally staged. Keep `.env`
readable only by the service account and administrators.

## ZIP compression policy

Edit the two extension sets in `config.py`:

- `ZIP_DEFLATED_EXTENSIONS`: text/configuration/source formats compressed with DEFLATE.
- `ZIP_STORED_EXTENSIONS`: already-compressed media, archives and binary formats
  copied without recompression.
- Any unlisted extension falls back to `ZIP_STORED`, avoiding CPU work on
  unknown binary formats.

Use lowercase extensions with the leading dot, for example `.toml`. An
extension must not appear in both sets. Compression level is configurable from
0–9 with `ZIP_DOWNLOAD_COMPRESSION_LEVEL` (default 6).

## ZIP jobs and cleanup

ZIP jobs are written to a private directory outside public download folders.
The worker copies source data in bounded 1 MiB chunks and writes a Zip64 archive
to disk; the browser polls status and downloads the completed archive directly.
A daemon cleanup task removes abandoned jobs after
`ZIP_DOWNLOAD_JOB_TTL_SECONDS` (default six hours). A shared download lease
prevents cleanup while an HTTP transfer is active. Closing or abandoning a page
requests cancellation; TTL is the fallback for process crashes, browser
termination or missed disconnect notifications.

Ensure the service account can write to the configured ZIP temporary directory
and that it has adequate disk space. Keep the directory outside static/public
paths.
