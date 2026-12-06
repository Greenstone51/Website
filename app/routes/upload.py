from flask import (
    Blueprint, abort, current_app, jsonify, redirect, render_template,
    request, send_file, session, url_for
)
from werkzeug.security import check_password_hash

from app.config import (
    TURNSTILE_SECRET_KEY, TURNSTILE_SITEKEY, UPLOAD_PASSWORD_HASH, VAPID_PUBLIC_KEY
)
from app.services.zip_downloads import ZipJobError, download_zip_manager
from app.services.downloads import send_direct_download

from app.services.security import verify_turnstile
from app.services.push import (
    load_push_subscriptions, save_push_subscriptions, send_web_push_notifications
)
from app.services.uploads import (
    MM_UPLOAD_DIR, cleanup_uploads_folder, get_request_files, get_upload_client_id,
    is_rate_limited, list_visible_files, save_uploaded_files
)

upload_bp = Blueprint('upload', __name__)


# ================= PUBLIC UPLOAD / DOWNLOAD =================

@upload_bp.route('/upload', methods=['GET', 'POST'])
def upload_page():
    client_id = get_upload_client_id()

    if request.method == 'POST':
        if is_rate_limited(client_id):
            abort(429)

        files = get_request_files(request.files)

        if not files:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return jsonify({'success': False, 'message': 'Keine Dateien empfangen.'}), 400
            return render_template('upload.html', message="Keine Datei ausgewählt.", success=False)

        custom_name_raw = request.form.get('custom_name', '').strip()

        count, uploaded_names = save_uploaded_files(
            files, current_app.config['UPLOAD_FOLDER'], custom_name_raw
        )

        cleanup_uploads_folder()

        if count > 0:
            push_title = "Neuer Datei-Upload"
            if count == 1:
                push_body = f"Datei '{uploaded_names[0]}' wurde hochgeladen."
            else:
                push_body = f"{count} neue Dateien wurden hochgeladen."
            send_web_push_notifications(push_title, push_body, "/download")

        msg = f"{count} Datei(en) erfolgreich hochgeladen."
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': True, 'message': msg})

        return render_template('upload.html', message=msg, success=True)

    return render_template('upload.html')


@upload_bp.route('/download')
def download_page():
    return render_template('download.html')


@upload_bp.route('/download/api/files', methods=['GET'])
def api_list_files():
    return jsonify(list_visible_files(current_app.config['DOWNLOAD_FOLDER']))


@upload_bp.route('/download/file/<path:filename>', methods=['GET'])
def download_file(filename):
    return send_direct_download(
        current_app.config['DOWNLOAD_FOLDER'],
        filename,
        inline=request.args.get("inline") == "1",
    )


# ================= ZIP DOWNLOAD HELPERS =================

def _start_zip_job(source_dir, namespace):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'message': 'Ungültige Anfrage.'}), 400
    if namespace in {'public', 'multimedia'} and TURNSTILE_SECRET_KEY:
        token = request.headers.get('X-Turnstile-Token', '') or data.get('cf-turnstile-response', '')
        client_ip = request.headers.get('CF-Connecting-IP', request.remote_addr)
        if not token or not verify_turnstile(token, client_ip):
            return jsonify({'success': False, 'message': 'Sicherheitsüberprüfung fehlgeschlagen.'}), 400
    try:
        job_id = download_zip_manager.create_job(source_dir, data.get('files'), namespace,
            download_name='greenstone51_downloads.zip')
        return jsonify({'success': True, 'job_id': job_id}), 202
    except ZipJobError as error:
        return jsonify({'success': False, 'message': error.message}), error.status_code
    except OSError:
        current_app.logger.exception('Could not create ZIP download job (%s).', namespace)
        return jsonify({'success': False, 'message': 'Das ZIP-Archiv konnte serverseitig nicht vorbereitet werden.'}), 503


def _zip_job_status(job_id, namespace):
    try:
        return jsonify(download_zip_manager.get_status(job_id, namespace))
    except ZipJobError as error:
        return jsonify({'success': False, 'message': error.message}), error.status_code


def _zip_job_cancel(job_id, namespace):
    try:
        return jsonify(download_zip_manager.cancel_job(job_id, namespace))
    except ZipJobError as error:
        return jsonify({'success': False, 'message': error.message}), error.status_code


def _zip_job_file(job_id, namespace):
    lease_fd = None
    try:
        archive_path, download_name, lease_fd, checksum = download_zip_manager.get_archive(job_id, namespace)
        response = send_file(archive_path, mimetype='application/zip', as_attachment=True,
            download_name=download_name, conditional=False, max_age=0)
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['X-Checksum-SHA256'] = checksum
        response.call_on_close(lambda: download_zip_manager.release_download(job_id, lease_fd))
        return response
    except ZipJobError as error:
        if lease_fd is not None:
            download_zip_manager.release_download(job_id, lease_fd)
        return jsonify({'success': False, 'message': error.message}), error.status_code
    except Exception:
        if lease_fd is not None:
            download_zip_manager.release_download(job_id, lease_fd)
        current_app.logger.exception('Could not stream ZIP download job %s.', job_id)
        return jsonify({'success': False, 'message': 'Das ZIP-Archiv konnte nicht ausgeliefert werden.'}), 500


# ================= PUBLIC ZIP DOWNLOAD ENDPOINTS =================

@upload_bp.route('/download/zip', methods=['POST'])
def download_zip():
    return _start_zip_job(current_app.config['DOWNLOAD_FOLDER'], 'public')


@upload_bp.route('/download/zip/<job_id>/status', methods=['GET'])
def download_zip_status(job_id):
    return _zip_job_status(job_id, 'public')


@upload_bp.route('/download/zip/<job_id>/cancel', methods=['POST'])
def download_zip_cancel(job_id):
    return _zip_job_cancel(job_id, 'public')


@upload_bp.route('/download/zip/<job_id>/file', methods=['GET'])
def download_zip_file(job_id):
    return _zip_job_file(job_id, 'public')


# ================= TEMPORARY MULTIMEDIA ROUTES =================

@upload_bp.route('/multimedia-login', methods=["GET", "POST"])
def multimedia_login():
    if request.method == 'POST':
        password = request.form.get('password', '')
        turnstile_token = request.form.get('cf-turnstile-response', '')
        client_ip = request.headers.get('CF-Connecting-IP', request.remote_addr)

        if TURNSTILE_SECRET_KEY and not verify_turnstile(turnstile_token, client_ip):
            return render_template('multimedia_login.html', logged_in=False, turnstile_sitekey=TURNSTILE_SITEKEY, error="Sicherheitsüberprüfung fehlgeschlagen (Ich bin kein Roboter).")

        valid = check_password_hash(UPLOAD_PASSWORD_HASH, password) if UPLOAD_PASSWORD_HASH else False

        if valid:
            session['mm_logged_in'] = True
            return redirect(url_for('upload.multimedia_login'))
        return render_template('multimedia_login.html', logged_in=False, turnstile_sitekey=TURNSTILE_SITEKEY, error="Zutritt verweigert! Falsches Passwort.")

    if not session.get('mm_logged_in'):
        return render_template('multimedia_login.html', logged_in=False, turnstile_sitekey=TURNSTILE_SITEKEY)
    return render_template('multimedia_login.html', logged_in=True)


@upload_bp.route('/multimedia-upload', methods=['GET', 'POST'])
def multimedia_upload():
    if not session.get('mm_logged_in'):
        return redirect(url_for('upload.multimedia_login'))

    client_id = get_upload_client_id()

    if request.method == 'POST':
        if is_rate_limited(client_id):
            abort(429)

        files = get_request_files(request.files)

        if not files:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return jsonify({'success': False, 'message': 'Keine Dateien empfangen.'}), 400
            return render_template('multimedia_upload.html', message="Keine Datei ausgewählt.", success=False)

        custom_name_raw = request.form.get('custom_name', '').strip()

        count, _uploaded_names = save_uploaded_files(files, MM_UPLOAD_DIR, custom_name_raw)

        msg = f"{count} Datei(en) erfolgreich hochgeladen."
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': True, 'message': msg})

        return render_template('multimedia_upload.html', message=msg, success=True)

    return render_template('multimedia_upload.html')


@upload_bp.route('/multimedia-download')
def multimedia_download():
    if not session.get('mm_logged_in'):
        return redirect(url_for('upload.multimedia_login'))
    return render_template('multimedia_download.html')


@upload_bp.route('/multimedia-download/api/files', methods=['GET'])
def mm_api_list_files():
    if not session.get('mm_logged_in'):
        return redirect(url_for('upload.multimedia_login'))
    return jsonify(list_visible_files(MM_UPLOAD_DIR))


@upload_bp.route('/multimedia-download/file/<path:filename>', methods=['GET'])
def mm_download_file(filename):
    if not session.get('mm_logged_in'):
        return redirect(url_for('upload.multimedia_login'))
    return send_direct_download(
        MM_UPLOAD_DIR,
        filename,
        inline=request.args.get("inline") == "1",
    )


@upload_bp.route('/multimedia-download/zip', methods=['POST'])
def mm_download_zip():
    if not session.get('mm_logged_in'):
        return jsonify({'success': False, 'message': 'Nicht autorisiert.'}), 401
    return _start_zip_job(MM_UPLOAD_DIR, 'multimedia')


@upload_bp.route('/multimedia-download/zip/<job_id>/status', methods=['GET'])
def mm_download_zip_status(job_id):
    if not session.get('mm_logged_in'):
        return jsonify({'success': False, 'message': 'Nicht autorisiert.'}), 401
    return _zip_job_status(job_id, 'multimedia')


@upload_bp.route('/multimedia-download/zip/<job_id>/cancel', methods=['POST'])
def mm_download_zip_cancel(job_id):
    if not session.get('mm_logged_in'):
        return jsonify({'success': False, 'message': 'Nicht autorisiert.'}), 401
    return _zip_job_cancel(job_id, 'multimedia')


@upload_bp.route('/multimedia-download/zip/<job_id>/file', methods=['GET'])
def mm_download_zip_file(job_id):
    if not session.get('mm_logged_in'):
        return jsonify({'success': False, 'message': 'Nicht autorisiert.'}), 401
    return _zip_job_file(job_id, 'multimedia')


@upload_bp.route('/multimedia-logout')
def multimedia_logout():
    session.pop('mm_logged_in', None)
    return redirect(url_for('upload.multimedia_login'))


# ================= PUSH SUBSCRIPTION API =================

@upload_bp.route('/api/push/public-key', methods=['GET'])
def get_push_public_key():
    return jsonify({'publicKey': VAPID_PUBLIC_KEY})


@upload_bp.route('/api/push/subscribe', methods=['POST'])
def push_subscribe():
    sub_data = request.get_json()
    if not sub_data or 'endpoint' not in sub_data:
        return jsonify({'success': False, 'message': 'Ungueltige Subscription-Daten.'}), 400

    subscriptions = load_push_subscriptions()
    if not any(s.get('endpoint') == sub_data.get('endpoint') for s in subscriptions):
        subscriptions.append(sub_data)
        save_push_subscriptions(subscriptions)

    return jsonify({'success': True})


@upload_bp.route('/api/push/unsubscribe', methods=['POST'])
def push_unsubscribe():
    sub_data = request.get_json()
    if not sub_data or 'endpoint' not in sub_data:
        return jsonify({'success': False, 'message': 'Ungueltige Subscription-Daten.'}), 400

    subscriptions = load_push_subscriptions()
    new_subs = [s for s in subscriptions if s.get('endpoint') != sub_data.get('endpoint')]
    save_push_subscriptions(new_subs)

    return jsonify({'success': True})
