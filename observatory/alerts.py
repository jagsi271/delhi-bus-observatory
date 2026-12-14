"""Send an alert to whatever channels are set up.

Channels (each is optional; set them in your settings file, see docs):
  phone notification  automatic on Termux if the Termux:API app and the
                      termux-api package are installed
  ntfy.sh             DBO_NTFY_TOPIC=<a long random name you choose>
  email               DBO_SMTP_HOST, DBO_SMTP_PORT (default 587),
                      DBO_SMTP_USER, DBO_SMTP_PASSWORD, DBO_ALERT_EMAIL_TO

Every alert is also written to the collector's log and to the alerts table.
Run `python -m observatory.alerts "test message"` to try your channels.
"""

import os
import shutil
import smtplib
import subprocess
import sys
import urllib.request
from email.message import EmailMessage

TITLE = "Delhi Bus Observatory"


def _termux(kind, message):
    if not shutil.which("termux-notification"):
        return False
    subprocess.run(["termux-notification", "--id", "dbo-" + kind,
                    "--title", TITLE, "--content", message,
                    "--priority", "high"],
                   timeout=20, check=True, capture_output=True)
    return True


def _ntfy(kind, message):
    topic = os.environ.get("DBO_NTFY_TOPIC", "").strip()
    if not topic:
        return False
    server = os.environ.get("DBO_NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    req = urllib.request.Request(
        "%s/%s" % (server, topic), data=message.encode("utf-8"),
        headers={"Title": TITLE, "Tags": kind,
                 "Priority": "high" if kind in ("feed_down", "collector_stopped",
                                                "low_storage") else "default"})
    urllib.request.urlopen(req, timeout=20).read()
    return True


def _email(kind, message):
    host = os.environ.get("DBO_SMTP_HOST", "").strip()
    to = os.environ.get("DBO_ALERT_EMAIL_TO", "").strip()
    if not host or not to:
        return False
    user = os.environ.get("DBO_SMTP_USER", "")
    msg = EmailMessage()
    msg["Subject"] = "%s: %s" % (TITLE, kind.replace("_", " "))
    msg["From"] = user or to
    msg["To"] = to
    msg.set_content(message)
    port = int(os.environ.get("DBO_SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=30) as s:
        s.starttls()
        if user:
            s.login(user, os.environ.get("DBO_SMTP_PASSWORD", ""))
        s.send_message(msg)
    return True


def send(cfg, kind, message, log=print):
    """Try every channel; never raise. Returns the channels that worked."""
    sent = []
    for name, fn in (("phone", _termux), ("ntfy", _ntfy), ("email", _email)):
        try:
            if fn(kind, message):
                sent.append(name)
        except Exception as e:  # an alert must never stop the collector
            log("alert via %s failed: %s" % (name, type(e).__name__))
    log("ALERT [%s] %s (sent: %s)" % (kind, message,
                                       ", ".join(sent) or "log only"))
    return sent


if __name__ == "__main__":
    msg = " ".join(sys.argv[1:]) or "Test alert from the Delhi Bus Observatory."
    sent = send({}, "test", msg)
    sys.exit(0 if sent else 1)
