# Ubuntu Server deployment

The application factory is exposed by `run.py` as the WSGI object `run:app`.
The recommended production server is Gunicorn; Flask's built-in server in
`python run.py` is intended only for local development.

## Install or update the virtual environment

Run as the dedicated website service user:

```bash
cd /srv/website-repo
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

For a development/test environment, install `requirements-dev.txt` instead.

## systemd service

The repository does not contain the host's actual
`website-backend.service` unit file. Inspect it before editing:

```bash
sudo systemctl cat website-backend.service
sudo systemctl show website-backend.service -p User -p Group -p WorkingDirectory -p ExecStart
```

Keep the existing service user, group, environment, restart policy and any
host-specific hardening. Set the working directory to the checkout and use
this production entrypoint (adjust paths only if the checkout is elsewhere):

```ini
WorkingDirectory=/srv/website-repo
ExecStart=/srv/website-repo/.venv/bin/gunicorn --workers 1 --threads 4 --timeout 120 --bind 127.0.0.1:5000 run:app
```

Use one Gunicorn worker for this deployment: upload and operator login
rate-limiting state, as well as the upload cleanup scheduler, currently live
inside the application process. Threads allow concurrent requests without
multiplying those process-local components. Do not expose port 5000 publicly;
the reverse proxy should connect to `127.0.0.1:5000`.

After changing the host-side unit:

```bash
sudo systemctl daemon-reload
sudo systemctl restart website-backend.service
sudo systemctl status website-backend.service --no-pager
sudo journalctl -u website-backend.service -n 100 --no-pager
```

## Configuration and permissions

- Keep `.env`, `config/gameservers.json`, `config/ops_password.hash`,
  upload directories, `logs/`, and `.download_jobs/` in the project root
  or the existing host-specific locations. These files are not committed.
- The service user must be able to read `.env` and the local Gameserver
  configuration, and write to the application's upload, log, temporary and
  ZIP-job directories.
- Keep a persistent `FLASK_SECRET_KEY` of at least 64 characters.
- Set `SESSION_COOKIE_SECURE=true` when the site is served exclusively over
  HTTPS.
- Keep the existing reverse-proxy, firewall, sudoers and journal permissions
  configured according to `docs/server-dashboard-setup.md`.

The GitHub Actions workflow checks Python 3.14 compatibility on a hosted
Ubuntu runner. It does not replace an import/startup and reverse-proxy check
on the actual Ubuntu Server 26.04.1 host.
