"""Minimal SMTP emailer for invite messages.

Uses the Python stdlib (smtplib) — no extra dependency. Targets the Mailpit
dev mailbox by default (plain SMTP, no auth). Sending is best-effort: failures
are logged but never raised, so a mail outage cannot block account creation
(the invite link is also returned to the admin as a fallback).
"""

import logging
import smtplib
from email.message import EmailMessage

logger = logging.getLogger(__name__)


def _build_invite_message(
    *, to_email: str, display_name: str | None, invite_url: str,
    sender: str, ttl_hours: int,
) -> EmailMessage:
    name = display_name or to_email
    msg = EmailMessage()
    msg["Subject"] = "You've been invited to RadiantShield"
    msg["From"] = sender
    msg["To"] = to_email
    ttl_days = max(1, round(ttl_hours / 24))
    msg.set_content(
        f"Hello {name},\n\n"
        f"You've been invited to access the RadiantShield DICOM Security Platform.\n"
        f"Set your password to activate your account:\n\n"
        f"{invite_url}\n\n"
        f"This invitation expires in {ttl_days} day(s).\n\n"
        f"If you weren't expecting this, you can ignore this email.\n"
    )
    msg.add_alternative(
        f"""\
<div style="font-family:Inter,Arial,sans-serif;max-width:520px;margin:auto;color:#0f172a">
  <div style="background:linear-gradient(135deg,#0d9488,#06b6d4);padding:24px;border-radius:16px 16px 0 0">
    <h1 style="color:#fff;margin:0;font-size:18px">RadiantShield</h1>
    <p style="color:#ccfbf1;margin:4px 0 0;font-size:12px;letter-spacing:.08em;text-transform:uppercase">DICOM Security Platform</p>
  </div>
  <div style="border:1px solid #e2e8f0;border-top:0;border-radius:0 0 16px 16px;padding:28px">
    <p style="font-size:15px;margin:0 0 12px">Hello {name},</p>
    <p style="font-size:14px;color:#475569;line-height:1.6;margin:0 0 20px">
      You've been invited to access the platform. Click below to set your password and activate your account.
    </p>
    <a href="{invite_url}" style="display:inline-block;background:linear-gradient(135deg,#0d9488,#06b6d4);color:#fff;text-decoration:none;font-weight:600;font-size:14px;padding:12px 22px;border-radius:10px">
      Set your password
    </a>
    <p style="font-size:12px;color:#94a3b8;margin:20px 0 0">This invitation expires in {ttl_days} day(s). If you weren't expecting this, ignore this email.</p>
  </div>
</div>
""",
        subtype="html",
    )
    return msg


def send_invite_email(
    *, host: str, port: int, user: str, password: str, sender: str,
    to_email: str, display_name: str | None, invite_url: str, ttl_hours: int,
) -> bool:
    """Send the invite email. Returns True on success, False on any failure.

    Transport is chosen by port:
      - 465  -> implicit TLS (SMTPS), e.g. smtp.gmail.com:465
      - else -> plaintext connect; STARTTLS upgrade when credentials are set
                (e.g. smtp.gmail.com:587). Mailpit (1025, no creds) stays plain.
    """
    try:
        msg = _build_invite_message(
            to_email=to_email, display_name=display_name, invite_url=invite_url,
            sender=sender, ttl_hours=ttl_hours,
        )
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=15) as smtp:
                if user and password:
                    smtp.login(user, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as smtp:
                # Authenticated relays (Gmail, SendGrid, …) require STARTTLS.
                if user and password:
                    smtp.starttls()
                    smtp.login(user, password)
                smtp.send_message(msg)
        logger.info("invite email sent", extra={"to": to_email})
        return True
    except Exception as exc:
        logger.warning("invite email failed (link still available)", exc_info=exc)
        return False
