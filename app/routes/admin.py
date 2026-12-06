import subprocess

from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

from app.config import (
    TURNSTILE_SECRET_KEY, TURNSTILE_SITEKEY, ADMIN_PASSWORD_HASH,
    VPN_SERVICE_NAME, API_SERVICE_NAME
)
from app.services.security import verify_turnstile

admin_bp = Blueprint('admin', __name__)


@admin_bp.route('/vpn51/admin', methods=['GET', 'POST'])
def admin_page():
    if request.method == 'POST':
        password = request.form.get('password', '')
        turnstile_token = request.form.get('cf-turnstile-response', '')
        client_ip = request.headers.get('CF-Connecting-IP', request.remote_addr)

        if TURNSTILE_SECRET_KEY and not verify_turnstile(turnstile_token, client_ip):
            return render_template('admin.html', login_mode=True, turnstile_sitekey=TURNSTILE_SITEKEY, error="Sicherheitsüberprüfung fehlgeschlagen (Ich bin kein Roboter).")

        valid = check_password_hash(ADMIN_PASSWORD_HASH, password) if ADMIN_PASSWORD_HASH else False

        if valid:
            session['logged_in'] = True
            return redirect(url_for('admin.admin_page'))
        return render_template('admin.html', login_mode=True, turnstile_sitekey=TURNSTILE_SITEKEY, error="Zutritt verweigert! Falsches Passwort.")

    if not session.get('logged_in'):
        return render_template('admin.html', login_mode=True, turnstile_sitekey=TURNSTILE_SITEKEY)
    return render_template('admin.html', login_mode=False)


@admin_bp.route('/vpn51/logout')
def logout():
    session.pop('logged_in', None)
    session.pop('qr_access', None)
    return redirect(url_for('admin.admin_page'))


# ================= PROTECTED ADMIN API ENDPOINTS =================

@admin_bp.route('/vpn51/api/admin/sysinfo')
def admin_sysinfo():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized"}), 401

    try:
        res_uptime = subprocess.run("uptime -p", shell=True, capture_output=True, text=True)
        uptime = res_uptime.stdout.strip().replace("up ", "")
        if not uptime: uptime = "Unbekannt"
    except:
        uptime = "Unbekannt"

    try:
        res_disk = subprocess.run("df -h / | awk 'NR==2 {print $5}'", shell=True, capture_output=True, text=True)
        disk = res_disk.stdout.strip()
        if not disk: disk = "0%"
    except:
        disk = "0%"

    try:
        res_xray = subprocess.run(f"systemctl is-active {VPN_SERVICE_NAME}", shell=True, capture_output=True, text=True)
        xray_state = res_xray.stdout.strip()
        if not xray_state: xray_state = "unknown"
    except:
        xray_state = "error"

    try:
        res_api = subprocess.run(f"systemctl is-active {API_SERVICE_NAME}", shell=True, capture_output=True, text=True)
        api_state = res_api.stdout.strip()
        if not api_state: api_state = "unknown"
    except:
        api_state = "error"

    return jsonify({
        "uptime": uptime,
        "disk_usage": disk,
        "xray_status": xray_state,
        "api_status": api_state
    })


@admin_bp.route('/vpn51/api/admin/execute', methods=['POST'])
def admin_execute():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json()
    action = data.get("action")

    try:
        if action == "start_xray":
            subprocess.Popen(f"sudo systemctl start {VPN_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Xray-Core wird gestartet..."})
        elif action == "stop_xray":
            subprocess.Popen(f"sudo systemctl stop {VPN_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Xray-Core wurde gestoppt."})
        elif action == "restart_xray":
            subprocess.Popen(f"sudo systemctl restart {VPN_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Xray-Core wird neugestartet..."})

        elif action == "start_api":
            subprocess.Popen(f"sudo systemctl start {API_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Web-API wird gestartet..."})
        elif action == "stop_api":
            subprocess.Popen(f"sleep 1 && sudo systemctl stop {API_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Web-API wird heruntergefahren! Das Dashboard ist danach offline."})
        elif action == "restart_api":
            subprocess.Popen(f"sleep 1 && sudo systemctl restart {API_SERVICE_NAME}", shell=True)
            return jsonify({"success": True, "msg": "Web-API wird neugestartet..."})

        elif action == "reboot_server":
            subprocess.Popen("sleep 1 && sudo reboot", shell=True)
            return jsonify({"success": True, "msg": "Ubuntu-Server wird rebootet! Verbindung bricht gleich ab."})
        elif action == "shutdown_server":
            subprocess.Popen("sleep 1 && sudo poweroff", shell=True)
            return jsonify({"success": True, "msg": "Server wird heruntergefahren und ausgeschaltet."})

        return jsonify({"success": False, "msg": "Unbekannte Aktion"}), 400
    except Exception as e:
        return jsonify({"success": False, "msg": str(e)}), 500
