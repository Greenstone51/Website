import base64
import io
import subprocess

import psutil
import requests
from flask import Blueprint, jsonify, render_template, request, session
from werkzeug.security import check_password_hash

from app.config import (
    TURNSTILE_SECRET_KEY, TURNSTILE_SITEKEY, VPN_SERVICE_NAME, XRAY_INTERNAL_PORT,
    QUICK_CONNECT_PASSWORD_HASH, VLESS_LINK, QR_CODE_NOTE
)
from app.services.security import verify_turnstile

vpn51_bp = Blueprint('vpn51', __name__)

SERVER_IP4 = ""
SERVER_IP6 = ""
try:
    SERVER_IP4 = requests.get("https://api.ipify.org?format=json", timeout=3).json()["ip"]
except: pass
try:
    SERVER_IP6 = requests.get("https://api64.ipify.org?format=json", timeout=3).json()["ip"]
except: pass


@vpn51_bp.route('/vpn51')
def vpn51_page():
    return render_template('vpn51.html', turnstile_sitekey=TURNSTILE_SITEKEY)


# ================= PUBLIC API ENDPOINTS =================

@vpn51_bp.route('/vpn51/api/stats')
def api_stats():
    client_ip = request.headers.get('X-Forwarded-For', request.headers.get('CF-Connecting-IP', request.remote_addr))
    if client_ip and ',' in client_ip:
        client_ip = client_ip.split(',')[0].strip()

    is_protected = False
    if client_ip and client_ip not in ["127.0.0.1", "::1"]:
        if client_ip == SERVER_IP4 or client_ip == SERVER_IP6:
            is_protected = True

    ip_type = "IPv6" if client_ip and ":" in client_ip else "IPv4"

    try:
        res = subprocess.run(f"systemctl is-active {VPN_SERVICE_NAME}", shell=True, capture_output=True, text=True)
        vpn_status = res.stdout.strip()
        vpn_online = (vpn_status == "active")
    except:
        vpn_online = False

    try:
        cmd = f"ss -tn 'sport = :{XRAY_INTERNAL_PORT}' | grep -c ESTAB"
        active_users = int(subprocess.check_output(cmd, shell=True).decode().strip())
    except:
        active_users = 0

    cpu = psutil.cpu_percent(interval=0.1)
    ram = psutil.virtual_memory().percent

    return jsonify({
        "protected": is_protected, "client_ip": client_ip, "ip_type": ip_type,
        "vpn_online": vpn_online, "active_users": active_users, "cpu": cpu, "ram": ram
    })


@vpn51_bp.route('/vpn51/api/login', methods=['POST'])
def api_quick_login():
    data = request.get_json() or {}
    password = data.get('password', '')
    turnstile_token = data.get('turnstile_token', '')

    client_ip = request.headers.get('CF-Connecting-IP', request.remote_addr)

    if TURNSTILE_SECRET_KEY:
        if not turnstile_token or not verify_turnstile(turnstile_token, client_ip):
            return jsonify({"error": "Sicherheitsüberprüfung fehlgeschlagen (Ich bin kein Roboter)."}), 400

    if QUICK_CONNECT_PASSWORD_HASH and check_password_hash(QUICK_CONNECT_PASSWORD_HASH, password):
        session['qr_access'] = True
        return jsonify({
            "success": True,
            "vless": VLESS_LINK,
            "note": QR_CODE_NOTE
        }), 200

    return jsonify({"error": "Falsches Passwort!"}), 401


@vpn51_bp.route('/vpn51/api/qrcode')
def api_qrcode():
    if not session.get('qr_access') and not session.get('logged_in'):
        return "Unauthorized", 401

    try:
        import qrcode
        qr = qrcode.QRCode(version=1, box_size=10, border=5)
        qr.add_data(VLESS_LINK)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        return base64.b64encode(buf.getvalue()).decode('utf-8')
    except: return ""
