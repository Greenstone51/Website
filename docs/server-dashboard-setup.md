# Server- und Gameserver-Dashboard (Ubuntu Server 26.04.1 LTS)

Das Dashboard ist ein administrativer Bereich. Die Passwortanmeldung ist aktiv, sobald der Hash angelegt wurde. Die Anwendung setzt **keine Netzwerk-ACL** und sollte nicht ungeschützt aus dem öffentlichen Internet erreichbar sein. Vor der Freigabe sind HTTPS und eine zusätzliche Begrenzung per VPN, Firewall oder vorgeschaltetem Access-Gateway einzurichten.

## 1. Dashboard-Passwort einrichten

Als Benutzer ausführen, unter dem der Flask-Dienst läuft:

```bash
cd /srv/website-repo
source .venv/bin/activate
python3 scripts/set_ops_password.py
```

Das Skript fragt das Passwort verdeckt ab, verlangt mindestens 14 Zeichen und speichert nur einen scrypt-Hash unter config/ops_password.hash. Es speichert kein Klartextpasswort. Das Verzeichnis wird auf 0700, die Hash-Datei auf 0600 gesetzt.

Den Dienstbenutzer vor Ort ermitteln, nicht annehmen:

```bash
sudo systemctl show website-backend.service -p User -p Group
sudo stat -c '%a %U:%G %n' /srv/website-repo/config /srv/website-repo/config/ops_password.hash
sudo -u <service-user> test -r /srv/website-repo/config/ops_password.hash
```

Das Passwort kann mit demselben Skript jederzeit interaktiv ersetzt werden.

## 2. Tatsächliche Gameserver-Units ermitteln

Es werden bewusst keine Unit-Namen angenommen. Zuerst die vorhandenen Services auf diesem Host prüfen:

```bash
systemctl list-unit-files --type=service
systemctl list-units --type=service --all
```

Danach config/gameservers.example.json nach config/gameservers.json kopieren und ausschließlich existierende, dedizierte Gameserver-Units eintragen. Beispielstruktur:

```json
{
  "servers": [
    {
      "id": "minecraft",
      "name": "Minecraft",
      "unit": "HIER_DIE_TATSAECHLICHE_UNIT.service",
      "description": "Minecraft Java-/Bedrock-Server"
    }
  ]
}
```

Der Beispielwert ist ein Platzhalter und muss durch die echte Unit ersetzt werden. Die IDs dürfen nur Kleinbuchstaben, Ziffern, _ und - enthalten. Es sind höchstens 20 Server erlaubt. Die Anwendung akzeptiert ausschließlich syntaktisch gültige .service-Units aus dieser lokalen Konfigurationsdatei. Sie führt keine Shell aus und nimmt keine frei wählbaren Kommandos entgegen.

Die Datei config/gameservers.json ist in Git ignoriert und bleibt host-spezifisch.

## 3. Minimale systemd-Berechtigungen

Wenn der Backend-Dienst nicht als Root läuft, ruft die Anwendung Start/Stop/Restart über sudo -n /usr/bin/systemctl auf. Nur diese drei Aktionen sind implementiert. Für jede konfigurierte Unit müssen die erlaubten Befehle einzeln freigeschaltet werden.

```bash
sudo visudo -f /etc/sudoers.d/greenstone51-gameservers
```

Inhalt – Benutzer und Unit ersetzen; die Platzhalter niemals wörtlich übernehmen:

```sudoers
<service-user> ALL=(root) NOPASSWD: /usr/bin/systemctl start <actual-unit>.service, /usr/bin/systemctl stop <actual-unit>.service, /usr/bin/systemctl restart <actual-unit>.service
```

Keine pauschale Erlaubnis für systemctl, keine Wildcards und keine frei wählbaren Argumente eintragen. Wenn die Flask-Anwendung als Root läuft, werden systemctl-Aktionen direkt ausgeführt; ein dedizierter, unprivilegierter Dienstbenutzer mit engen sudoers-Regeln ist vorzuziehen.

Für Logs braucht der Dienstbenutzer Leserechte auf das Journal. Prüfe zunächst die lokalen Gruppenrichtlinien. Auf Ubuntu kann systemd-journal erforderlich sein:

```bash
sudo usermod -aG systemd-journal <service-user>
```

Danach den Backend-Dienst neu starten, damit die Gruppenmitgliedschaft wirksam wird.

## 4. HTTPS, Cookies und Netzwerkschutz

- Dashboard ausschließlich über HTTPS benutzen.
- SESSION_COOKIE_SECURE=true in der Dienstumgebung setzen, sobald der gesamte Zugriff über HTTPS erfolgt.
- Zugriff zusätzlich per VPN, Firewall oder vorgeschaltetem Access-Gateway einschränken.
- Den Flask-Backend-Port nicht direkt öffentlich exponieren. Den Reverse Proxy nur an 127.0.0.1 oder einen privaten Socket anbinden.
- Die bestehende FLASK_SECRET_KEY muss stabil und geheim bleiben.
- Die Login-Drosselung ist pro Anwendungprozess im Arbeitsspeicher umgesetzt. Bei mehreren Gunicorn-Workern oder mehreren Hosts ist sie keine globale Rate-Limit-Lösung; der zusätzliche Netzwerkzugriffsschutz bleibt deshalb wichtig.

### Turnstile und Login-Drosselung

- /vpn51/admin prüft Turnstile, besitzt aber kein eigenes anwendungsseitiges Rate Limiting.
- /ops/login verwendet dieselben TURNSTILE_SITEKEY- und TURNSTILE_SECRET_KEY-Werte wie /vpn51/admin und denselben serverseitigen verify_turnstile()-Helper.
- Sind beide Turnstile-Werte gesetzt, werden fehlende, ungültige und abgelaufene Tokens abgelehnt. Ein Fehler bei der Verifikation führt ebenfalls zur Ablehnung (fail closed). Ist nur einer der beiden Werte gesetzt, liefert /ops/login HTTP 503 statt auf eine Passwort-only-Anmeldung zurückzufallen.
- Sind beide Werte nicht gesetzt, ist Turnstile deaktiviert. Für einen geschützten produktiven Login müssen beide Werte in der Dienstumgebung oder in der Projekt-.env gesetzt sein.
- Bei /ops/login zählen fehlgeschlagene Turnstile-Prüfungen und falsche Passwörter als Login-Fehlversuche. Fünf Fehlversuche innerhalb von 15 Minuten führen beim nächsten Versuch zu HTTP 429. CSRF-Fehler zählen nicht als Passwort-Fehlversuch.
- Der Rate-Limit-Schlüssel ist bewusst request.remote_addr. X-Forwarded-For wird nicht ungeprüft vertraut. Bei Gunicorn hinter einem lokalen Reverse Proxy kann Flask deshalb nur die Proxy-Adresse sehen; in diesem Fall teilen sich Anfragen hinter demselben Proxy denselben Rate-Limit-Schlüssel. Eine per Besucher-IP arbeitende Drosselung erfordert eine vor Ort geprüfte, vertrauenswürdige Proxy-Konfiguration. Proxy-Header dürfen nicht einfach ohne passende Reverse-Proxy-Absicherung aktiviert werden.

## 5. Metriken und Sensoren

Die Systemseite liest Linux-Kernel-Informationen aus /proc und /sys, Dateisystemwerte über statvfs sowie Load Average und Uptime. Die Temperaturanzeige nutzt verfügbare Thermal-Zones und hwmon-Dateien. Wenn keine Sensoren verfügbar oder lesbar sind, erscheint ein entsprechender Hinweis statt eines Fehlers. Für die Basis-Metriken ist kein lm-sensors-Paket erforderlich.

CPU-Auslastung wird über einen kurzen Messabstand ermittelt. Storage-I/O wird als Rate zwischen zwei Messungen aus /proc/diskstats berechnet; beim ersten Abruf ist deshalb noch kein Durchsatz verfügbar. Metriken werden nicht als Verlauf gespeichert. Die Systemseite aktualisiert sie periodisch, solange sie geöffnet ist.
