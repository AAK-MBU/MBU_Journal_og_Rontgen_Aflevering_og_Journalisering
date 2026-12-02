"""E-mails the robot sends when a run needs a human to decide something.

Separate from error_handling: nothing here is an error. These notices go
out on runs that worked, but where the robot made a choice a person has
to review.
"""

import datetime
import html
import logging
import smtplib
import zoneinfo
from email.message import EmailMessage

from helpers import config
from helpers.credential_constants import get_rpa_constant

logger = logging.getLogger(__name__)

UNKNOWN_FILENAME = "(ukendt filnavn)"


def _now_text() -> str:
    """Return the local time, for the e-mail body."""
    local_tz = zoneinfo.ZoneInfo("Europe/Copenhagen")

    return datetime.datetime.now(tz=local_tz).strftime("%d-%m-%Y %H:%M")


def _file_line(entry: dict) -> str:
    """Render one flagged file: its name, the CPR found, and the page.

    Args:
        entry: One file from the CPR scan handler.

    Returns:
        str: HTML for a single list item.
    """
    line = f"<b>{html.escape(entry.get('name') or UNKNOWN_FILENAME)}</b>"

    detail = []
    if entry.get("foreign_cpr"):
        detail.append(f"indeholder CPR-nummer {html.escape(entry['foreign_cpr'])}")
    if entry.get("page"):
        detail.append(html.escape(entry["page"]))

    if detail:
        line += " - " + ", ".join(detail)

    return line


def _deletion_items(deletions: list[dict]) -> str:
    """Render one list item per deleted file.

    A dialog that named no file, or named one the robot did not
    recognise, gets the dialog's own text underneath so the reader has
    something to go on.

    Args:
        deletions: Entries from the CPR scan handler.

    Returns:
        str: HTML list items.
    """
    items = []

    for deletion in deletions:
        files = deletion.get("files") or []
        dialog_text = html.escape(deletion.get("dialog_text") or "")

        if not files:
            items.append(
                f"<li>{UNKNOWN_FILENAME}<br>"
                f"<i>Robotten kunne ikke l&aelig;se filnavnet. "
                f"EDI-portalen skrev: {dialog_text}</i></li>"
            )
            continue

        for entry in files:
            line = _file_line(entry)

            if not entry.get("identified"):
                line += (
                    f"<br><i>Robotten kunne ikke genkende filnavnet med "
                    f"sikkerhed. EDI-portalen skrev: {dialog_text}</i>"
                )

            items.append(f"<li>{line}</li>")

    return "\n".join(items)


def _body(patient_name: str, cpr: str, deletions: list[dict]) -> str:
    """Build the HTML body of the notice.

    Args:
        patient_name: The patient the journalforsendelse was for.
        cpr: The patient's CPR number.
        deletions: Entries from the CPR scan handler.

    Returns:
        str: An HTML document.
    """
    return f"""
        <html>
            <body>
                <p>
                    EDI-portalen har scannet de vedh&aelig;ftede filer i en
                    journalforsendelse og fundet et CPR-nummer, der ikke er
                    patientens. Robotten har slettet de p&aring;g&aelig;ldende
                    filer, s&aring; resten af forsendelsen kunne sendes.
                </p>
                <p>
                    <b>Patient:</b> {html.escape(patient_name or "")}<br>
                    <b>CPR:</b> {html.escape(cpr or "")}<br>
                    <b>Tidspunkt:</b> {_now_text()}
                </p>
                <p><b>Filer der IKKE er sendt til tandklinikken:</b></p>
                <ul>
                {_deletion_items(deletions)}
                </ul>
                <p>
                    Resten af journalforsendelsen er sendt som normalt.
                    Vurder venligst manuelt, om ovenst&aring;ende filer
                    alligevel skal sendes til den private tandklinik, og send
                    dem i s&aring; fald manuelt via EDI-portalen.
                </p>
            </body>
        </html>
    """


def send_deleted_files_notice(
    patient_name: str,
    cpr: str,
    deletions: list[dict],
) -> None:
    """Tell a human which files the portal's CPR scan made the robot drop.

    Args:
        patient_name: The patient the journalforsendelse was for.
        cpr: The patient's CPR number.
        deletions: Entries from the CPR scan handler, each holding the
                   file names, whether they were recognised, and what
                   the dialog said.

    Raises:
        RuntimeError: If no recipient is configured.
        Exception: Whatever smtplib raises, if the mail cannot be sent.
    """
    recipient = get_rpa_constant(config.CPR_SCAN_NOTIFY_EMAIL_CONSTANT)
    sender = get_rpa_constant("Email Friend")
    smtp_server = get_rpa_constant("smtp_server")
    smtp_port = get_rpa_constant("smtp_port")

    if not recipient:
        raise RuntimeError(
            f"No recipient in the RPA constant "
            f"{config.CPR_SCAN_NOTIFY_EMAIL_CONSTANT!r}; cannot report the "
            f"files the CPR scan removed."
        )

    msg = EmailMessage()
    msg["to"] = recipient
    msg["from"] = sender
    msg["subject"] = f"Fil fjernet fra journalforsendelse - {patient_name}"
    msg.set_content("Please enable HTML to view this message.")
    msg.add_alternative(_body(patient_name, cpr, deletions), subtype="html")

    with smtplib.SMTP(smtp_server, smtp_port) as smtp:
        smtp.starttls()
        smtp.send_message(msg)

    names = [
        entry.get("name") or UNKNOWN_FILENAME
        for deletion in deletions
        for entry in deletion.get("files") or []
    ]
    logger.warning(
        "Told %s that %d file(s) were removed from %s's journalforsendelse: %s",
        recipient,
        len(deletions),
        patient_name,
        ", ".join(names) or UNKNOWN_FILENAME,
    )
