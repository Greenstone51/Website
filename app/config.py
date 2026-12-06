"""Central application configuration. Secrets are loaded from the process environment or the project .env file."""
import os
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(dotenv_path=os.path.join(BASE_DIR, ".env"), override=False)

FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "").strip()
if len(FLASK_SECRET_KEY) < 64:
    raise RuntimeError(
        "FLASK_SECRET_KEY is missing or too short. Set a persistent key (at least 64 characters) "
        "in the process environment or in the project .env file. Generate one with: openssl rand -hex 64"
    )

# Configure logging
LOG_FOLDER = os.path.join(BASE_DIR, "logs")
os.makedirs(LOG_FOLDER, exist_ok=True)

LOG_FILE = os.path.join(LOG_FOLDER, "logs.txt")

TEMP_DIR = "/var/tmp/flask-uploads"

ADMIN_PASSWORD_HASH = "scrypt:32768:8:1$x2s5iN4SeE7BBcFa$1cb3f962e8b85692cfae9b2f1b12f9dbbec53e5a8980ac5074e981ff7c4ebbd2784bcddba9b1731f4215de19708cc069c0685d6282685a858aa7e562726fe722"
QUICK_CONNECT_PASSWORD_HASH = "scrypt:32768:8:1$Q8YJGxZrMFVkJmkf$b1e6267187f71ab8117a620ee8ebcf304d9c43f8cde1e53b2c2c398663db4344f64c2de988124fda25e8ae838c702006fdb5515eab40022b0e18cee12e9fff86"
VPN_SERVICE_NAME = "xray"
API_SERVICE_NAME = "website-backend.service"
XRAY_INTERNAL_PORT = 443
TURNSTILE_SITEKEY = os.getenv("TURNSTILE_SITEKEY", "")
TURNSTILE_SECRET_KEY = os.getenv("TURNSTILE_SECRET_KEY", "")
VLESS_LINK = os.getenv("VLESS_LINK", "https://greenstone51.de/404")
QR_CODE_NOTE = os.getenv("QR_CODE_NOTE", "Environment Variablen konnten nicht geladen werden. Kontaktiere den Systemadministrator via Email unter admin@greenstone51.de.")
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "private_key.pem")
VAPID_CLAIM_EMAIL = os.getenv("VAPID_CLAIM_EMAIL", "mailto:admin@greenstone51.de")
UPLOAD_PASSWORD_HASH = "scrypt:32768:8:1$492vAuClA6HIQava$1825b07a42333eaab67359337cdd7612491d8b5c374d0bc50d3e88023716d470e0d9952e6c6868528bd10904036026f22d711ed86365d9fc82ded5ac81885572"
# MMAG currently shares the existing multimedia password; keep one source of truth.
MMAG_PASSWORD_HASH = UPLOAD_PASSWORD_HASH

ZIP_DEFLATED_EXTENSIONS = frozenset({
    ".txt", ".log", ".md", ".cfg", ".conf", ".ini", ".json", ".py", ".sh",
    ".css", ".html", ".htm", ".js", ".mjs", ".cjs", ".csv", ".xml", ".yaml",
    ".yml", ".toml", ".sql", ".tsx", ".jsx", ".java", ".c", ".cpp",
    ".h", ".hpp", ".rs", ".go", ".php", ".rb", ".ps1", ".psm1", ".bat",
    ".cmd", ".properties", ".env", ".svg",
})
ZIP_STORED_EXTENSIONS = frozenset({
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".heic", ".bmp", ".ico",
    ".mp4", ".m4v", ".mkv", ".mov", ".avi", ".webm", ".mpg", ".mpeg", ".ts",
    ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".flac", ".wav",
    ".zip", ".7z", ".rar", ".gz", ".bz2", ".xz", ".zst", ".pdf",
    ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".exe", ".dll",
})
ZIP_DOWNLOAD_COMPRESSION_LEVEL = max(0, min(9, int(os.getenv("ZIP_DOWNLOAD_COMPRESSION_LEVEL", "6"))))
ZIP_DOWNLOAD_JOB_TTL_SECONDS = max(60, int(os.getenv("ZIP_DOWNLOAD_JOB_TTL_SECONDS", "21600")))
ZIP_DOWNLOAD_MAX_FILES = max(1, int(os.getenv("ZIP_DOWNLOAD_MAX_FILES", "500")))
ZIP_DOWNLOAD_PROGRESS_INTERVAL = max(1024 * 1024, int(os.getenv("ZIP_DOWNLOAD_PROGRESS_INTERVAL", str(16 * 1024 * 1024))))
ZIP_DOWNLOAD_TEMP_DIR = os.path.abspath(os.getenv("ZIP_DOWNLOAD_TEMP_DIR", os.path.join(BASE_DIR, ".download_jobs")))

# Database related configuration
SQLALCHEMY_DATABASE_URI = "sqlite:///db.sqlite"
