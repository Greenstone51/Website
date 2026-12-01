from flask import (
    Blueprint, current_app, jsonify, render_template, request, send_from_directory
)

from app.services.youtube import get_latest_youtube_video

main_bp = Blueprint('main', __name__)


@main_bp.route('/')
def root_page():
    return render_template('index.html', latest_video=get_latest_youtube_video())


@main_bp.route('/bio')
@main_bp.route('/biografie')
def bio_page():
    return render_template('bio.html', latest_video=get_latest_youtube_video())


@main_bp.route('/sw.js')
def service_worker():
    response = send_from_directory(current_app.static_folder, 'sw.js')
    response.headers['Service-Worker-Allowed'] = '/'
    return response


@main_bp.route('/robots.txt')
@main_bp.route('/sitemap.xml')
def static_from_root():
    return send_from_directory(current_app.static_folder, request.path[1:])


@main_bp.route('/impressum')
def impressum_page():
    return render_template('impressum.html')


@main_bp.route('/datenschutz')
def datenschutz_page():
    return render_template('datenschutz.html')


@main_bp.route('/tos')
def tos_page():
    return render_template('tos.html')


@main_bp.route('/fcs')
def fcs_page():
    return render_template('Kilju-Rechner.html')


# ================= ERROR HANDLERS =================

@main_bp.app_errorhandler(404)
def page_not_found(e):
    return render_template('404.html'), 404


@main_bp.app_errorhandler(413)
def request_entity_too_large(e):
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'success': False, 'message': 'Datei(en) zu groß! Maximal 100 MB.'}), 413
    return render_template('upload.html', message="Datei ist zu groß! Maximal 100 MB.", success=False), 413


@main_bp.app_errorhandler(429)
def ratelimit_handler(e):
    msg = "Zu viele Upload-Versuche! Bitte warte einen Moment."
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'success': False, 'message': msg}), 429
    return render_template('upload.html', message=msg, success=False), 429
