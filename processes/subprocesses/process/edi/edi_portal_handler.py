"""This module provides the EDI portal handler for processing EDI-related tasks."""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from helpers import config
from helpers.context_handler import get_context_values
from helpers.credential_constants import get_rpa_constant
from processes.notifications import send_deleted_files_notice
from processes.subprocesses.process.edi import (
    edi_portal_functions as edifuncs,
)

from .edi_portal_functions import _subject_build

logger = logging.getLogger(__name__)


# Context object to hold all inputs and intermediate state
@dataclass
class EdiContext:
    """
    EdiContext is a context object that holds all inputs and intermediate state
    required for processing in the EDI portal handler.

    Attributes:
        extern_clinic_data (list[Dict[str, Any]]): External clinic data as the EDI portal
            should see it (EDI redirect already applied).
        subject_suffix (str | None): Clinic-specific subject suffix from the EDI redirect.
        queue_element (Dict[str, Any]): Queue element containing relevant information.
        journal_note (str): Note to be added to the journal.
        path_to_files_for_upload (str): Path to the files that need to be uploaded.
        subject (str): Subject of the context. Defaults to an empty string.
        receipt_path (Optional[str]): Path to the receipt file. Defaults to None.
        cpr_scan_deletions (list[dict]): Files the portal's CPR scan made the
            robot drop from this message, as reported by the scan handler.
    """

    extern_clinic_data: list[dict[str, Any]]
    queue_element: dict[str, Any]
    path_to_files_for_upload: str
    subject_suffix: str | None = None
    subject: str = ""
    journal_note: str | None = None
    value_data: dict[str, Any] | None = None
    receipt_path: str | None = None
    cpr_scan_deletions: list[dict] = field(default_factory=list)


# A pipeline step is any callable that receives the context and operates on it
Step = Callable[[EdiContext], bool | None]


def _handle_cpr_scan(context: EdiContext) -> None:
    """Deal with the portal's CPR scan dialog, returning nothing.

    The pipeline reads a truthy step return as "this patient is already
    done, skip ahead to the last three steps". The handler returns what
    it deleted, which is useful to its caller and fatal here: deleting
    one flagged file would otherwise skip the send and leave the run
    looking for a receipt for a message it never sent.

    Args:
        context: The pipeline context. The upload paths go in, and any
                 deletions are recorded on it for the notice sent once
                 the message has gone out.
    """
    context.cpr_scan_deletions = edifuncs.edi_portal_handle_cpr_scan_popup(
        path_to_files=context.path_to_files_for_upload
    )


def _notify_cpr_scan_deletions(context: EdiContext) -> None:
    """Tell a human about files the CPR scan made the robot drop.

    Runs after the message has gone out, so the notice can say that the
    rest of the journalforsendelse was sent. Deleting is invisible from
    the outside - the clinic receives a message that simply does not
    hold the file - so this notice is the only thing that puts the
    decision in front of a person.

    A notice that cannot be sent raises, and the names go into the error
    so the error mail still carries them.

    Args:
        context: The pipeline context, read for the recorded deletions.
    """
    if not context.cpr_scan_deletions:
        return

    names = [
        entry["name"]
        for deletion in context.cpr_scan_deletions
        for entry in deletion["files"]
    ]

    try:
        send_deleted_files_notice(
            patient_name=get_context_values("patient_name"),
            cpr=get_context_values("cpr"),
            deletions=context.cpr_scan_deletions,
        )
    except Exception as e:  # pylint: disable=broad-except
        logger.error(
            "Could not report the files the CPR scan removed (%s): %s",
            e,
            ", ".join(names) or "names unknown",
        )

        if config.CPR_SCAN_NOTIFY_REQUIRED:
            raise RuntimeError(
                f"The journalforsendelse was sent without "
                f"{len(context.cpr_scan_deletions)} file(s) the portal's CPR "
                f"scan flagged ({', '.join(names) or 'names unknown'}), and "
                f"the notice about it could not be sent: {e}"
            ) from e


def edi_portal_handler(context: EdiContext) -> str | None:
    """
    Executes the end-to-end EDI portal workflow using a Context object.

    Steps are defined as functions (or lambdas) that take the shared context,
    enabling cleaner signatures and centralized state management.

    Args:
        context (EdiContext):
            Holds all input parameters and manages intermediate state such as
            computed subject lines and receipt paths.

    Returns:
        Optional[str]:
            Path to the renamed PDF receipt, or None on failure.
    """
    constant = get_rpa_constant("udskrivning_22_aar_edi_portal_content")
    if not constant:
        logger.error(
            "Constant 'udskrivning_22_aar_edi_portal_content' not found in the database."
        )
        raise RuntimeError(
            "Constant 'udskrivning_22_aar_edi_portal_content' not found in the database."
        )

    context.value_data = json.loads(constant) if isinstance(constant, str) else constant

    if not context.value_data or "edi_portal_content" not in context.value_data:
        logger.error("Invalid or missing 'edi_portal_content' data in constant.")
        raise RuntimeError("Invalid or missing 'edi_portal_content' data in constant.")

    # The portal truncates the subject in its message lists, and where it
    # cuts varies, so the clinic suffix cannot be relied on when matching
    # a sent message. The unsuffixed subject is what always survives.
    base_subject = context.value_data["edi_portal_content"]["subject"]

    subject = _subject_build(
        subject=base_subject,
        subject_suffix=context.subject_suffix,
    )
    context.subject = subject

    patient_name = get_context_values("patient_name")

    # Define the ordered list of pipeline steps
    pipeline: list[Step] = [
        # Navigation
        lambda _: edifuncs.edi_portal_is_patient_data_sent(subject=base_subject),
        lambda _: edifuncs.edi_portal_go_to_send_journal(),
        # The patient page is reached by a browser navigation and will not
        # reliably take keyboard focus, so this one transition is clicked.
        lambda _: edifuncs.edi_portal_click_next_button(
            sleep_time=2, use_shortcut=False
        ),
        # Contractor lookup and selection
        lambda ctx: edifuncs.edi_portal_lookup_contractor_id(
            extern_clinic_data=ctx.extern_clinic_data
        ),
        lambda ctx: edifuncs.edi_portal_choose_receiver(
            extern_clinic_data=ctx.extern_clinic_data
        ),
        lambda _: edifuncs.edi_portal_click_next_button(sleep_time=2),
        # Add journal content
        lambda ctx: edifuncs.edi_portal_add_content(
            edi_portal_content=ctx.value_data["edi_portal_content"],  # type: ignore
            journal_continuation_text=ctx.journal_note,
            subject_suffix=ctx.subject_suffix,
        ),
        lambda _: edifuncs.edi_portal_click_next_button(sleep_time=2),
        # File upload
        lambda ctx: edifuncs.edi_portal_upload_files(
            path_to_files=ctx.path_to_files_for_upload
        ),
        # TEST MODE: stop here, with the page exactly as the upload left it.
        lambda _: (
            edifuncs.edi_portal_pause_for_inspection()
            if config.TEST_PAUSE_AFTER_UPLOAD
            else None
        ),
        lambda _: edifuncs.edi_portal_click_next_button(sleep_time=2),
        # The CPR scan warning only appears once Naeste has been pressed, and
        # it blocks the wizard until the flagged file is dealt with. Deleting
        # it dismisses the warning and the wizard advances by itself, so there
        # is no second Naeste here. Does nothing when no file was flagged.
        _handle_cpr_scan,
        # TEST MODE: stop here, one Naeste further on than the pause above.
        lambda _: (
            edifuncs.edi_portal_pause_for_inspection()
            if config.TEST_PAUSE_AFTER_CPR_POPUP
            else None
        ),
        # Priority & send
        # lambda ctx: edifuncs.edi_portal_choose_priority(),
        lambda _: edifuncs.edi_portal_click_next_button(sleep_time=10),
        lambda _: time.sleep(5),
        lambda _: edifuncs.edi_portal_send_message(),
        # Deleting a flagged file is invisible to the clinic, so say so
        # now that the rest of the message has gone out.
        _notify_cpr_scan_deletions,
        # Sending leaves the portal on the inbox, so go to the sent list
        # the receipt is read from. Runs in the already-sent case too.
        lambda _: edifuncs.edi_portal_go_to_sent_messages(),
        # # Retrieve the sent receipt
        lambda ctx: setattr(
            ctx,
            "receipt_path",
            edifuncs.edi_portal_get_journal_sent_receip(subject=base_subject),
        ),
        # Rename the receipt on disk
        lambda ctx: setattr(
            ctx,
            "receipt_path",
            edifuncs.rename_file(
                file_path=ctx.receipt_path,  # type: ignore
                new_name=f"EDI Portal - {patient_name}",
                extension=".pdf",
            ),
        ),
    ]

    # Execute each step in sequence
    skip_steps = False
    for step in pipeline[:-3]:  # Exclude the last three steps from conditional skipping
        try:
            if skip_steps:
                logger.info("Skipping step due to earlier condition.")
                continue

            if step(context):
                logger.info(
                    "Step returned True, skipping remaining steps until the last three."
                )
                skip_steps = True
            else:
                logger.info("Step returned False, continuing.")
        except Exception as e:
            logger.error(
                "Error occurred in step %s: %s",
                step.__name__ if hasattr(step, "__name__") else str(step),
                str(e),
            )
            raise RuntimeError(
                f"Step {step.__name__ if hasattr(step, '__name__') else step} failed: {e}"
            ) from e

    # Always run the last three steps
    for step in pipeline[-3:]:
        try:
            time.sleep(3)
            step(context)
        except Exception as e:
            logger.error(
                "Error occurred in step %s: %s",
                step.__name__ if hasattr(step, "__name__") else str(step),
                str(e),
            )
            raise RuntimeError(
                f"Step {step.__name__ if hasattr(step, '__name__') else step} failed: {e}"
            ) from e

    return context.receipt_path
