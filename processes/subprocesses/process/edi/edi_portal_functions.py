"""
This module contains functions to interact with the EDI portal.
These functions should be moved to mbu_solteqtand_shared_components/application/edi_portal.py
"""

import ctypes
import logging
import re
import shutil
import subprocess
import time
import zoneinfo
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pyodbc
import uiautomation as auto

from helpers import config

logger = logging.getLogger(__name__)

# Letters the EDI portal binds as Alt shortcuts for "Næste" and "Send".
NEXT_PAGE_SHORTCUT_LETTER = "n"
SEND_MESSAGE_SHORTCUT_LETTER = "s"


def _kill_adobe() -> None:
    """Force-kills any running Adobe Acrobat/Reader processes."""
    subprocess.call(["taskkill", "/F", "/IM", "Acrobat.exe"], stderr=subprocess.DEVNULL)
    subprocess.call(
        ["taskkill", "/F", "/IM", "AcroRd32.exe"], stderr=subprocess.DEVNULL
    )


def wait_for_control(
    control_type, search_params, search_depth=1, timeout=30, retry_interval=0.5
):
    """
    Waits for a given control type to become available with the specified search parameters.

    Args:
        control_type: The type of control, e.g., auto.WindowControl, auto.ButtonControl, etc.
        search_params (dict): Search parameters used to identify the control.
                            The keys must match the properties used in the control type, e.g., 'AutomationId', 'Name'.
        search_depth (int): How deep to search in the user interface.
        timeout (int): Maximum time to wait for the control, in seconds.
        retry_interval (float): Time to wait between retries, in seconds.

    Returns:
        Control: The control object if found, otherwise raises TimeoutError.

    Raises:
        TimeoutError: If the control is not found within the timeout period.
    """
    end_time = time.time() + timeout
    while time.time() < end_time:
        try:
            control = control_type(searchDepth=search_depth, **search_params)
            if control.Exists(0, 0):
                return control
        except Exception as e:  # pylint: disable=broad-except
            logger.error("Error while searching for control: %s", e)

        time.sleep(retry_interval)

    logger.warning("Timeout reached while searching for control: %s", search_params)
    raise TimeoutError(
        f"Control with parameters {search_params} was not found within the {timeout} second timeout."
    )


# Windows and Edge name their own controls in the language they run in,
# so anything outside the EDI portal's own page has to be looked up under
# more than one name. The robot machines run Danish and developer
# machines are often English. Page content stays Danish either way.
ADDRESS_BAR_NAMES = ("Adresse- og søgelinje", "Address and search bar")
UPLOAD_DIALOG_NAMES = ("Åbn", "Open")


def wait_for_control_by_any_name(control_type, names, what, search_depth=1, timeout=30):
    """Wait for a control that may go by one of several names.

    Args:
        control_type: The control type, e.g. auto.EditControl.
        names: Candidate values for the control's Name property.
        what: What is being looked for, for the log and the error.
        search_depth: How deep in the tree to search.
        timeout: Seconds to spend in total, split across the candidates.

    Returns:
        The first control that matched.

    Raises:
        TimeoutError: If none of the names matched in time.
    """
    per_name = max(1, timeout // len(names))

    for name in names:
        try:
            return wait_for_control(
                control_type,
                {"Name": name},
                search_depth=search_depth,
                timeout=per_name,
            )
        except TimeoutError:
            logger.info("No %s named %r, trying the next name.", what, name)

    raise TimeoutError(
        f"Could not find {what} under any of: " + ", ".join(repr(n) for n in names)
    )


def find_address_bar(search_depth: int = 25, timeout: int = 30):
    """Return Edge's address bar, whatever language the browser is in."""
    return wait_for_control_by_any_name(
        auto.EditControl,
        ADDRESS_BAR_NAMES,
        "address bar",
        search_depth=search_depth,
        timeout=timeout,
    )


def find_upload_dialog(search_depth: int = 5, timeout: int = 30):
    """Return the Windows file picker, whatever language Windows is in."""
    return wait_for_control_by_any_name(
        auto.WindowControl,
        UPLOAD_DIALOG_NAMES,
        "file upload dialog",
        search_depth=search_depth,
        timeout=timeout,
    )


def wait_for_control_to_disappear(
    control_type, search_params, search_depth=1, timeout=30
):
    """
    Waits for a given control type to disappear with the specified search parameters.

    Args:
        control_type: The type of control, e.g., auto.WindowControl, auto.ButtonControl, etc.
        search_params (dict): Search parameters used to identify the control.
                            The keys must match the properties used in the control type, e.g., 'AutomationId', 'Name'.
        search_depth (int): How deep to search in the user interface.
        timeout (int): How long to wait, in seconds.

    Returns:
        bool: True if the control disappeared within the timeout period, otherwise False.
    """
    end_time = time.time() + timeout
    while time.time() < end_time:
        try:
            control = control_type(searchDepth=search_depth, **search_params)
            if not control.Exists(0, 0):
                return True
        except Exception as e:  # pylint: disable=broad-except
            logger.error("Error while searching for control: %s", e)

        time.sleep(0.5)

    raise TimeoutError(
        f"Control with parameters {search_params} did not disappear within the timeout period."
    )


def edi_portal_check_contractor_id(
    extern_clinic_data: dict, sleep_time: int = 5
) -> dict:
    """
    Checks if the contractor ID is valid in the EDI portal.

    Args:
        extern_clinic_data (dict): A dictionary containing the contractor ID and phone number.
        sleep_time (int): Time to wait after clicking the next button.

    Returns:
        dict: A dictionary containing the row count and whether the phone number matches.
    """
    try:
        # EDI redirects are applied by the caller (context "edi_clinic_data")
        contractor_id = extern_clinic_data[0]["contractorId"] or None
        clinic_phone_number = extern_clinic_data[0]["phoneNumber"] or None

        edi_portal_click_next_button(sleep_time=2, use_shortcut=False)

        class_options = [
            "form-control filter_search",
            "form-control filter_search valid",
        ]

        search_box = None
        for class_name in class_options:
            try:
                search_box = wait_for_control(
                    auto.EditControl,
                    {"ClassName": class_name},
                    search_depth=50,
                    timeout=5,
                )
            except TimeoutError:
                continue
            if search_box:
                break

        if not search_box:
            raise RuntimeError(
                "Recipient search box not found in EDI Portal - the wizard is "
                "probably still on the patient information page."
            )

        search_box.SetFocus()
        search_box_value_pattern = search_box.GetPattern(auto.PatternId.ValuePattern)
        search_box_value_pattern.SetValue(
            contractor_id if contractor_id else clinic_phone_number
        )
        search_box.SendKeys("{ENTER}")

        time.sleep(sleep_time)

        table_dentists = wait_for_control(
            auto.TableControl,
            {"AutomationId": "dtRecipients"},
            search_depth=50,
        )
        grid_pattern = table_dentists.GetPattern(auto.PatternId.GridPattern)
        row_count = grid_pattern.RowCount

        is_phone_number_match = False

        if grid_pattern.GetItem(1, 0).Name == "Ingen data i tabellen":
            return {"rowCount": 0, "isPhoneNumberMatch": False}

        if row_count > 0:
            for row in range(row_count):
                phone_number = grid_pattern.GetItem(row, 5).Name
                if phone_number == clinic_phone_number:
                    is_phone_number_match = True
                    break
        return {"rowCount": row_count, "isPhoneNumberMatch": is_phone_number_match}
    except Exception as e:
        logger.error("Error while checking contractor ID in EDI Portal: %s", e)
        raise


def _send_alt_shortcut(letter: str) -> None:
    """
    Presses Alt+<letter> using the left Alt key.

    uiautomation's SendKeys flags every key it injects as an extended
    key. For the Alt key that means the *right* Alt, which on a Danish
    keyboard layout is AltGr - and browsers ignore accesskeys pressed
    with AltGr, since it is a character-composition modifier. Pressing
    Alt+N by hand works for exactly that reason, so the key events are
    injected here without the extended flag.

    Args:
        letter (str): The shortcut's letter, e.g. "n" for Alt+N.
    """
    vk_alt = auto.Keys.VK_MENU
    vk_letter = ord(letter.upper())

    events = (
        (vk_alt, auto.KeyboardEventFlag.KeyDown),
        (vk_letter, auto.KeyboardEventFlag.KeyDown),
        (vk_letter, auto.KeyboardEventFlag.KeyUp),
        (vk_alt, auto.KeyboardEventFlag.KeyUp),
    )

    for vk, flag in events:
        scan_code = ctypes.windll.user32.MapVirtualKeyW(vk, 0)
        auto.keybd_event(vk, scan_code, flag, 0)
        time.sleep(0.05)


def _try_send_shortcut(letter: str, wait_before: float = 2.0) -> bool:
    """
    Sends one of the EDI portal's Alt shortcuts to the page.

    The shortcuts are HTML accesskeys handled by the page, so the
    keyboard focus has to be inside the document. Nothing is done to
    move it: every step that precedes a shortcut clicks inside the page
    (the clinic checkbox, a form field), which leaves the focus exactly
    where the shortcut needs it - the same state as a person clicking
    the clinic and then hitting Alt+N.

    Args:
        letter (str): The shortcut's letter, e.g. "n" for Alt+N.
        wait_before (float): Seconds to let the page settle before
                             sending the shortcut.

    Returns:
        bool: True if the shortcut was sent, False if it could not be,
              in which case the caller falls back to clicking the button.
    """
    try:
        time.sleep(wait_before)

        logger.info("Sending Alt+%s to the EDI portal.", letter)
        _send_alt_shortcut(letter)

        return True
    except Exception as e:  # pylint: disable=broad-except
        logger.warning(
            "Could not send Alt+%s (%s), falling back to clicking the button.",
            letter,
            e,
        )

        return False


def _find_recipient_search_box(root_web_area, timeout: int = 2):
    """
    Finds the recipient search box on the EDI portal's recipient page.

    Doubles as the "are we on the recipient page yet" check, since the
    box only exists there. Scoped to the portal document so a stale or
    unrelated window cannot satisfy the search.

    Args:
        root_web_area: The portal's document control.
        timeout (int): How long to wait for each of the class variants.

    Returns:
        The search box control, or None if the page has no search box.
    """
    class_options = [
        "form-control filter_search",
        "form-control filter_search valid",
    ]

    for class_name in class_options:
        try:
            return wait_for_control(
                root_web_area.EditControl,
                {"ClassName": class_name},
                search_depth=22,
                timeout=timeout,
            )
        except TimeoutError:
            continue

    return None


def _focus_edge_window():
    """
    Finds the Edge window hosting the EDI portal and activates it.

    `SetActive` is used rather than `SetFocus`: it brings the window to
    the foreground and waits for the change to settle, whereas
    `SetFocus` is a bare UIA call that does not wait and returns False
    silently when it fails. The button is clicked with a real mouse
    move, so the window has to actually be in the foreground.

    Returns:
        The activated Edge window control.

    Raises:
        TimeoutError: If the Edge window is not found.
    """
    edge_window = wait_for_control(
        auto.WindowControl, {"ClassName": "Chrome_WidgetWin_1"}, search_depth=3
    )

    if not edge_window.SetActive():
        logger.warning("SetActive failed on the Edge window, trying SetFocus.")
        edge_window.SetFocus()

    return edge_window


def _click_next_button_control() -> None:
    """
    Locates the "Næste" button in the EDI portal and clicks it.

    Used for the patient information page, which is reached by a browser
    navigation and will not reliably take keyboard focus, and as the
    fallback for when Alt+N cannot be sent.

    Raises:
        RuntimeError: If the button is not found on the current page.
    """
    edge_window = _focus_edge_window()

    try:
        next_button = wait_for_control(
            edge_window.ButtonControl,
            {"Name": "Næste"},
            search_depth=50,
            timeout=5,
        )
    except TimeoutError:
        next_button = None

    if not next_button:
        try:
            next_button = wait_for_control(
                edge_window.ButtonControl,
                {"AutomationId": "patientInformationNextButton"},
                search_depth=50,
                timeout=5,
            )
        except TimeoutError:
            next_button = None

    if not next_button:
        logger.error("Next button not found in EDI Portal")
        raise RuntimeError("Next button not found in EDI Portal")

    next_button.Click(simulateMove=False, waitTime=0)


def edi_portal_click_next_button(
    sleep_time: int, use_shortcut: bool = True, wait_before: float = 2.0
) -> None:
    """
    Advances the EDI portal to the next page.

    The portal exposes Alt+N as a keyboard shortcut for the "Næste"
    button, so the shortcut is sent to the page instead of locating and
    clicking the button in the UI tree. If the shortcut cannot be sent,
    the button is located and clicked instead.

    Args:
        sleep_time (int): Time to wait after advancing to the next page.
        use_shortcut (bool): Send Alt+N instead of clicking the button.
        wait_before (float): Seconds to let the current page settle
                             before sending Alt+N.
    """
    try:
        if not (
            use_shortcut and _try_send_shortcut(NEXT_PAGE_SHORTCUT_LETTER, wait_before)
        ):
            _click_next_button_control()

        time.sleep(sleep_time)
    except Exception as e:
        logger.error("Error while clicking next button in EDI Portal: %s", e)
        raise


def edi_portal_lookup_contractor_id(extern_clinic_data: dict) -> None:
    """
    Looks up the contractor ID in the EDI portal.

    Args:
        extern_clinic_data (dict): A dictionary containing the contractor ID and phone number.
    """
    try:
        # EDI redirects are applied by the caller (context "edi_clinic_data")
        contractor_id = extern_clinic_data[0]["contractorId"] or None
        clinic_phone_number = extern_clinic_data[0]["phoneNumber"] or None

        root_web_area = wait_for_control(
            auto.DocumentControl, {"AutomationId": "RootWebArea"}, search_depth=30
        )

        search_box = _find_recipient_search_box(root_web_area)

        if not search_box:
            raise RuntimeError(
                "Recipient search box not found in EDI Portal - the wizard is "
                "probably still on the patient information page."
            )

        search_box.SetFocus()
        search_box_value_pattern = search_box.GetPattern(auto.PatternId.ValuePattern)
        search_box_value_pattern.SetValue(
            contractor_id if contractor_id else clinic_phone_number
        )
        search_box.SendKeys("{ENTER}")
        time.sleep(5)
    except Exception as e:
        logger.error("Error while looking up contractor ID in EDI Portal: %s", e)
        raise


def edi_portal_choose_receiver(extern_clinic_data: dict) -> None:
    """
    Chooses the receiver in the EDI portal based on a matching phone number.

    Args:
        extern_clinic_data (dict): A dictionary containing the contractor ID and phone number.
    """
    try:
        # EDI redirects are applied by the caller (context "edi_clinic_data")
        clinic_phone_number = extern_clinic_data[0]["phoneNumber"]

        table_dentists = wait_for_control(
            auto.TableControl,
            {"AutomationId": "dtRecipients"},
            search_depth=50,
        )
        grid_pattern = table_dentists.GetPattern(auto.PatternId.GridPattern)
        row_count = grid_pattern.RowCount

        if row_count > 0:
            for row in range(row_count):
                phone_number = grid_pattern.GetItem(row, 5).Name
                if phone_number == clinic_phone_number:
                    grid_pattern.GetItem(row, 0).Click(simulateMove=False, waitTime=0)
                    break
    except Exception as e:
        logger.error("Error while choosing receiver in EDI Portal: %s", e)
        raise


def _subject_build(subject: str, subject_suffix: str | None = None) -> str:
    """Build the EDI portal subject line.

    Appends the optional clinic-specific suffix (from the EDI redirect) and
    verifies the result fits the EDI portal's character limit.

    Args:
        subject: The base subject text.
        subject_suffix: Optional clinic suffix, e.g. "på Tandklinikken Hasle Torv".

    Returns:
        The final subject line.

    Raises:
        ValueError: If the subject is missing, or if the final subject
            exceeds 66 characters.
    """

    if not subject:
        logger.error("Subject is missing.")
        raise ValueError("Subject is missing.")

    if subject_suffix:
        subject = f"{subject} {subject_suffix}"

    MAX_SUBJECT_LENGTH = 66

    if len(subject) > MAX_SUBJECT_LENGTH:
        logger.error("Subject exceeds 66 characters: %d", len(subject))
        raise ValueError(f"Subject exceeds 66 characters: {len(subject)}")

    return subject


def edi_portal_add_content(
    edi_portal_content: dict[str, Any],
    journal_continuation_text: str | None = None,
    subject_suffix: str | None = None,
) -> None:
    """
    Adds content to the EDI portal based on the provided queue element and content template.

    Args:
        edi_portal_content:
            Content template containing the keys "subject" and "body".
        journal_continuation_text:
            Optional text used to replace the @dentalPlan placeholder.
        subject_suffix:
            Optional clinic-specific subject suffix from the EDI redirect.

    Raises:
        ValueError:
            If required content is missing.
    """

    subject_template = edi_portal_content["subject"]
    if not subject_template:
        logger.error("Subject is required.")
        raise ValueError("Subject is required.")

    body = edi_portal_content["body"]
    if not body:
        logger.error("Body is required.")
        raise ValueError("Body is required.")

    subject = _subject_build(
        subject=subject_template,
        subject_suffix=subject_suffix,
    )

    if journal_continuation_text:
        prefix = config.JOURNAL_CONTINUATION_TEXT

        if prefix:
            journal_continuation_text = journal_continuation_text.removeprefix(prefix)

        journal_continuation_text = journal_continuation_text.strip()

        body = body.replace(
            "@dentalPlan",
            journal_continuation_text,
        )
    else:
        body = re.sub(
            r"^[ \t]*@dentalPlan[ \t]*(?:\r?\n)?",
            "",
            body,
            flags=re.MULTILINE,
        )

    logger.info(
        "EDI portal content prepared. Journal continuation provided: %s",
        bool(journal_continuation_text),
    )
    logger.info("body: %s", body)
    logger.info("BREAKPOINT")

    try:
        root_web_area = wait_for_control(
            auto.DocumentControl, {"AutomationId": "RootWebArea"}, search_depth=30
        )

        group = wait_for_control(
            root_web_area.GroupControl,
            {"AutomationId": "formId"},
            search_depth=50,
        )

        subject_field = wait_for_control(
            group.EditControl,
            {"AutomationId": "ContentTitleInput"},
            search_depth=50,
        )
        subject_field_value_pattern = subject_field.GetPattern(
            auto.PatternId.ValuePattern
        )
        subject_field_value_pattern.SetValue(subject)

        body_field = wait_for_control(
            group.EditControl, {"AutomationId": "ContentInput"}, search_depth=50
        )
        body_field_value_pattern = body_field.GetPattern(auto.PatternId.ValuePattern)
        body_field_value_pattern.SetValue(body)

    except Exception as e:
        logger.error("Error while adding content in EDI Portal: %s", e)
        raise


# Seconds to let the portal take in the uploaded files before moving on.
# There is nothing meaningful to poll for: the per-file marks report the
# portal's CPR scan, not upload progress, and the "files are being
# processed" banner does not reliably show for as long as the work takes.
UPLOAD_SETTLE_SECONDS = 15


def edi_portal_upload_files(path_to_files: str) -> None:
    """
    Uploads files to the EDI portal.
    """
    upload_field = wait_for_control(
        auto.GroupControl, {"AutomationId": "createNewUpload"}, search_depth=50
    )
    upload_field.Click(simulateMove=False, waitTime=0)

    upload_dialog = find_upload_dialog()

    upload_dialog_path_field = wait_for_control(
        upload_dialog.EditControl, {"ClassName": "Edit"}, search_depth=5
    )
    upload_dialog_value_pattern = upload_dialog_path_field.GetPattern(
        auto.PatternId.ValuePattern
    )
    upload_dialog_value_pattern.SetValue(path_to_files)
    upload_dialog.SendKeys("{ENTER}")

    logger.info(
        "Letting the portal take in the uploaded files for %ds.",
        UPLOAD_SETTLE_SECONDS,
    )
    time.sleep(UPLOAD_SETTLE_SECONDS)


# The portal scans uploaded files for CPR numbers that are not the
# patient's. When it finds one it blocks the wizard with a dialog inside
# the page offering two ways out: delete the file, or tick a box saying
# the files were checked and confirm. Either dismisses the dialog and
# the wizard moves on by itself, so no further Naeste is needed.
CPR_SCAN_DELETE_BUTTON_NAME = "Slet fil"
CPR_SCAN_CONFIRM_CHECKBOX_NAME = (
    "Jeg har kontrolleret filerne og bekræfter, at de skal sendes med denne meddelelse."
)
CPR_SCAN_CONFIRM_CHECKBOX_HINT = "kontrolleret filerne"
CPR_SCAN_CONFIRM_BUTTON_NAME = "Bekræft og fortsæt"
CPR_SCAN_SEARCH_DEPTH = 50
CPR_SCAN_WALK_DEPTH = 16
# How far up from the delete button the dialog box itself can sit.
CPR_SCAN_DIALOG_ANCESTORS = 4
# How many labelled children an ancestor needs before it counts as the
# dialog rather than the wrapper the delete button sits in.
CPR_SCAN_DIALOG_MIN_LABELS = 2
# The dialog does not have to name the deleted file in a field of its
# own, so its text is searched for anything shaped like a filename.
FLAGGED_FILENAME_PATTERN = re.compile(
    r"[^\s\"'<>|]+\.(?:pdf|docx?|zip|jpe?g|png|tiff?|rtf|xlsx?)",
    re.IGNORECASE,
)
# The dialog lists, per flagged file, the filename, then "Indeholder CPR",
# the offending number with its last four digits masked by the portal,
# and the page it sits on. All three are worth passing on to whoever has
# to decide whether the file should have gone out after all.
CPR_SCAN_MASKED_CPR_PATTERN = re.compile(r"^\d{6}\s*-?\s*[\dxX]{4}$")
CPR_SCAN_PAGE_PATTERN = re.compile(r"^\(\s*side\s+[^)]+\)$", re.IGNORECASE)


def _page_document(timeout: float = 2.0):
    """Return the portal's page document, or None if it is not there."""
    try:
        return wait_for_control(
            auto.DocumentControl,
            {"AutomationId": "RootWebArea"},
            search_depth=30,
            timeout=timeout,
        )
    except TimeoutError:
        return None


def _walk_page_controls(root, control_type, max_depth: int = CPR_SCAN_WALK_DEPTH):
    """Yield every control of a type under root, depth first.

    Args:
        root: Control to walk below.
        control_type: An auto.ControlType value to match, or None for
                      every control regardless of type.
        max_depth: How deep to go.

    Returns:
        list: The matching controls, in the order they were met.
    """
    found = []

    def _walk(control, depth: int) -> None:
        if depth > max_depth:
            return

        try:
            children = control.GetChildren()
        except Exception:  # pylint: disable=broad-except
            return

        for child in children:
            try:
                if control_type is None or child.ControlType == control_type:
                    found.append(child)
            except Exception:  # pylint: disable=broad-except
                continue

            _walk(child, depth + 1)

    _walk(root, 1)

    return found


def _find_page_control(control_attr, control_type, exact_name, hint, what):
    """Find a control by name, exactly first and then by a fragment.

    The exact lookup is what UIA does quickly. The fragment walk is the
    safety net for a label that differs in wording, case or spacing from
    the one hardcoded here - without it a renamed control would read as
    "no dialog", which is exactly the failure this is meant to avoid.

    Args:
        control_attr: Attribute on the document, e.g. "ButtonControl".
        control_type: The matching auto.ControlType value.
        exact_name: The expected Name.
        hint: Lower-case fragment to accept when the exact name misses.
        what: What is being looked for, for the log.

    Returns:
        The control, or None if nothing matched.
    """
    document = _page_document()
    if document is None:
        return None

    try:
        control = getattr(document, control_attr)(
            searchDepth=CPR_SCAN_SEARCH_DEPTH, Name=exact_name
        )
        if control.Exists(0, 0):
            return control
    except Exception as e:  # pylint: disable=broad-except
        logger.warning("Could not look for %s (%s).", what, e)

        return None

    candidates = _walk_page_controls(document, control_type)
    for candidate in candidates:
        try:
            name = (candidate.Name or "").strip().lower()
        except Exception:  # pylint: disable=broad-except
            continue

        if hint in name:
            logger.warning(
                "Found %s under the name %r, not the expected %r.",
                what,
                candidate.Name,
                exact_name,
            )

            return candidate

    if candidates:
        logger.info(
            "No %s on the page. Candidates were: %s",
            what,
            ", ".join(repr((c.Name or "")[:60]) for c in candidates[:15]),
        )

    return None


def _wait_for_cpr_scan_dialog(timeout: float = 5.0):
    """Wait for the CPR scan dialog's delete button to appear.

    Args:
        timeout: How long to wait before concluding no file was flagged.

    Returns:
        The delete button, or None when no dialog showed up. None is the
        normal case - most messages have nothing flagged.
    """
    deadline = time.monotonic() + timeout

    while True:
        button = _find_page_control(
            "ButtonControl",
            auto.ControlType.ButtonControl,
            CPR_SCAN_DELETE_BUTTON_NAME,
            "slet fil",
            "the CPR scan dialog's delete button",
        )
        if button is not None:
            return button

        if time.monotonic() >= deadline:
            return None

        time.sleep(0.5)


def _cpr_scan_dialog_container(button):
    """Find the dialog box the delete button sits in.

    Walks up from the button until an ancestor has labels of its own,
    which is the dialog rather than the wrapper the button sits in.

    Args:
        button: The dialog's delete button.

    Returns:
        The dialog control, or the last ancestor reached.
    """
    container = button

    for _ in range(CPR_SCAN_DIALOG_ANCESTORS):
        parent = container.GetParentControl()
        if parent is None:
            return container

        container = parent

        labelled = 0
        for child in container.GetChildren():
            name = (child.Name or "").strip()
            if name and name != CPR_SCAN_DELETE_BUTTON_NAME:
                labelled += 1

        if labelled >= CPR_SCAN_DIALOG_MIN_LABELS:
            return container

    return container


def _read_cpr_scan_dialog_texts(button, max_items: int = 40) -> list[str]:
    """Return everything the CPR scan dialog says, outermost label first.

    Best effort, and never raises: a file is about to be dropped from the
    message, so whatever the portal said about it has to reach the log
    and the notification e-mail even if the walk goes wrong.

    Args:
        button: A control inside the dialog, used to find its container.
        max_items: How many distinct labels to collect at most.

    Returns:
        list[str]: The labels found, deduplicated, in document order.
    """
    texts: list[str] = []
    seen: set[str] = set()

    try:
        container = _cpr_scan_dialog_container(button)
        if container is None:
            return texts

        for control in _walk_page_controls(container, None):
            try:
                name = (control.Name or "").strip()
            except Exception:  # pylint: disable=broad-except
                continue

            if not name or name in seen:
                continue

            seen.add(name)
            texts.append(name)

            if len(texts) >= max_items:
                break
    except Exception as e:  # pylint: disable=broad-except
        logger.info("Could not read the CPR scan dialog's text (%s).", e)

    return texts


def uploaded_filenames(path_to_files: str) -> list[str]:
    """Pull the bare filenames out of the upload step's path string.

    The upload field is fed one string of quoted, space-separated paths,
    which is also the only record of what went up.

    Args:
        path_to_files: The string handed to edi_portal_upload_files.

    Returns:
        list[str]: The filenames, without their directories.
    """
    paths = re.findall(r'"([^"]+)"', path_to_files or "")
    if not paths:
        paths = (path_to_files or "").split()

    return [path.replace("/", "\\").rsplit("\\", 1)[-1] for path in paths if path]


def _identify_flagged_files(texts: list[str], known_filenames: list[str]) -> list[dict]:
    """Work out which file the dialog is complaining about, and why.

    The dialog puts each flagged file on a label of its own, followed by
    the CPR number it found and the page that number is on, so the list
    is read in order and a filename opens a new record. Matching against
    the files the robot itself uploaded is exact and needs no guessing at
    the portal's wording; the filename pattern catches a file the portal
    named some other way, e.g. after renaming it.

    Args:
        texts: What the dialog says, from _read_cpr_scan_dialog_texts.
        known_filenames: The files this message uploaded.

    Returns:
        list[dict]: One entry per flagged file, each holding "name",
                    "identified" (whether the name came from the upload
                    list rather than a guess), "foreign_cpr" and "page",
                    the last two None when the dialog did not say.
                    Empty when the dialog named no file at all.
    """
    known = {name.lower(): name for name in known_filenames if name}
    files: list[dict] = []
    current: dict | None = None

    for text in texts:
        stripped = text.strip()
        match = known.get(stripped.lower())

        if match or FLAGGED_FILENAME_PATTERN.fullmatch(stripped):
            current = {
                "name": match or stripped,
                "identified": bool(match),
                "foreign_cpr": None,
                "page": None,
            }
            files.append(current)
            continue

        # Anything before the first filename belongs to the dialog's own
        # header, which names the patient and so their CPR number too.
        if current is None:
            continue

        if current["foreign_cpr"] is None and CPR_SCAN_MASKED_CPR_PATTERN.match(
            stripped
        ):
            current["foreign_cpr"] = stripped
        elif CPR_SCAN_PAGE_PATTERN.match(stripped):
            current["page"] = stripped.strip("()").strip()

    if files:
        return files

    # Nothing stood on a label of its own: fall back to searching the
    # dialog's text as one blob, which gives a name but no detail.
    blob = " | ".join(texts).lower()

    for name in known_filenames:
        if name and name.lower() in blob:
            files.append(
                {"name": name, "identified": True, "foreign_cpr": None, "page": None}
            )

    if files:
        return files

    for match in FLAGGED_FILENAME_PATTERN.finditer(blob):
        name = match.group(0)
        if any(entry["name"] == name for entry in files):
            continue

        files.append(
            {"name": name, "identified": False, "foreign_cpr": None, "page": None}
        )

    return files


def _confirm_cpr_scan_files() -> bool:
    """Tick the "files were checked" box and confirm, sending them anyway.

    Returns:
        bool: True if the dialog was confirmed.
    """
    checkbox = _find_page_control(
        "CheckBoxControl",
        auto.ControlType.CheckBoxControl,
        CPR_SCAN_CONFIRM_CHECKBOX_NAME,
        CPR_SCAN_CONFIRM_CHECKBOX_HINT,
        "the CPR scan dialog's confirmation checkbox",
    )
    if checkbox is None:
        logger.error("CPR scan dialog has no confirmation checkbox to tick.")

        return False

    try:
        toggle = checkbox.GetPattern(auto.PatternId.TogglePattern)
        if toggle.ToggleState != auto.ToggleState.On:
            toggle.Toggle()
    except Exception as e:  # pylint: disable=broad-except
        logger.info("Could not toggle the checkbox (%s); clicking it instead.", e)
        checkbox.Click(simulateMove=False, waitTime=0)

    time.sleep(1)

    confirm = _find_page_control(
        "ButtonControl",
        auto.ControlType.ButtonControl,
        CPR_SCAN_CONFIRM_BUTTON_NAME,
        "bekræft",
        "the CPR scan dialog's confirm button",
    )
    if confirm is None:
        logger.error("CPR scan dialog has no confirm button to press.")

        return False

    confirm.Click(simulateMove=False, waitTime=0)

    return True


def edi_portal_handle_cpr_scan_popup(
    path_to_files: str = "",
    timeout: float = 5.0,
    max_dialogs: int = 5,
) -> list[dict]:
    """Deal with the portal's CPR scan dialog, if it showed up.

    Called after the Naeste that follows the upload, because the dialog
    only appears once that Naeste is pressed. With nothing flagged this
    does nothing and the wizard is already a page further on.

    What it does with a flagged file is config.CPR_SCAN_ACTION:

    "delete"  - remove the file, which the clinic will then not receive.
    "confirm" - tick the box and send it anyway, which means a document
                holding someone else's CPR number leaves the building.

    Deleting is invisible from the outside: the message goes out without
    the file and the portal says nothing about it. Which files went is
    therefore returned, so the caller can tell a human.

    Args:
        path_to_files: The upload step's path string, used to name the
                       deleted file. Without it the dialog's own text is
                       all there is to go on.
        timeout: How long to wait for a dialog after Naeste.
        max_dialogs: How many dialogs to handle, in case the portal
                     flags several files one after another.

    Returns:
        list[dict]: One entry per dialog dealt with, each holding
                    "files" (what _identify_flagged_files found, empty
                    when the dialog named none) and "dialog_text" (what
                    the dialog said). Empty when nothing was flagged,
                    and when the action was "confirm", since nothing was
                    then dropped.
    """
    known_filenames = uploaded_filenames(path_to_files)
    deletions: list[dict] = []
    handled = 0

    while handled < max_dialogs:
        button = _wait_for_cpr_scan_dialog(timeout=timeout if not handled else 2.0)
        if button is None:
            break

        texts = _read_cpr_scan_dialog_texts(button)
        if texts:
            logger.warning("CPR scan dialog says: %s", " | ".join(texts))

        if config.CPR_SCAN_ACTION == "confirm":
            logger.warning(
                "CPR scan flagged a file; confirming it is sent anyway. The "
                "clinic will receive a document holding another CPR number."
            )
            if not _confirm_cpr_scan_files():
                raise RuntimeError(
                    "The EDI portal's CPR scan dialog could not be confirmed."
                )
        else:
            files = _identify_flagged_files(texts, known_filenames)
            logger.warning(
                "CPR scan flagged %s; deleting it so the wizard can continue. "
                "This file will NOT reach the clinic.",
                ", ".join(entry["name"] for entry in files)
                if files
                else "a file the dialog did not name",
            )
            deletions.append({"files": files, "dialog_text": " | ".join(texts)})
            button.Click(simulateMove=False, waitTime=0)

        handled += 1
        time.sleep(2)

    if not handled:
        logger.info("No CPR scan dialog appeared after Naeste.")
    else:
        logger.warning(
            "Dealt with %d CPR scan dialog(s) using action %r.",
            handled,
            config.CPR_SCAN_ACTION,
        )

    return deletions


def edi_portal_pause_for_inspection() -> None:
    """Block indefinitely so the portal can be inspected by hand.

    Test aid, used after the file upload. The wizard is left exactly
    where the upload left it - nothing further is clicked and no message
    is sent. Because this never returns, the finally block in
    process_item that hard-closes msedge.exe never runs either, so the
    page stays on screen.

    Kill the process when you are done looking.
    """
    banner = "=" * 70
    logger.warning(banner)
    logger.warning("TEST PAUSE: the files are uploaded and the robot stops here.")
    logger.warning("Nothing more will be clicked and no message will be sent.")
    logger.warning("Edge is left open - kill the process when you are done.")
    logger.warning(banner)

    while True:
        time.sleep(60)
        logger.info("Still paused after the upload. Kill the process to stop.")


def edi_portal_choose_priority(priority: str = "Rutine") -> None:
    """
    Chooses the priority in the EDI portal.

    Args:
        priority (str): The priority to be set.
    """
    try:
        priority_field = wait_for_control(
            auto.RadioButtonControl,
            {"Name": f"{priority}"},
            search_depth=21,
        )
        priority_field.Click(simulateMove=False, waitTime=0)
    except Exception as e:
        logger.error("Error while choosing priority in EDI Portal: %s", e)
        raise


# How deep under the portal's document to look for the Send button. The
# rest of this module searches at 50; this lookup used to use 4, which
# only holds while the button sits near the top of the page.
SEND_BUTTON_SEARCH_DEPTH = 50


def _log_page_buttons(max_depth: int = 12, limit: int = 20) -> None:
    """
    Logs the buttons on the page the portal is currently showing.

    Used when the Send button cannot be found, so the run says what is
    actually on the page instead of only that something is missing.

    Args:
        max_depth (int): How deep under the document to walk.
        limit (int): How many buttons to report at most.
    """
    found: list[tuple[str, str]] = []

    def _walk(control, depth: int) -> None:
        if depth > max_depth or len(found) >= limit:
            return

        for child in control.GetChildren():
            if len(found) >= limit:
                return

            try:
                if child.ControlType == auto.ControlType.ButtonControl:
                    found.append((child.Name, child.AutomationId))
            except Exception:  # pylint: disable=broad-except
                continue

            _walk(child, depth + 1)

    try:
        root_web_area = wait_for_control(
            auto.DocumentControl,
            {"AutomationId": "RootWebArea"},
            search_depth=30,
            timeout=2,
        )
        _walk(root_web_area, 1)
    except Exception as e:  # pylint: disable=broad-except
        logger.warning("Could not list the page's buttons (%s).", e)

        return

    logger.error("Buttons on the page now: %s", found or "none found")


def _click_send_message_button_control() -> None:
    """
    Locates the "Send" button in the EDI portal and clicks it.

    Fallback for when the Alt+S shortcut cannot be sent.

    Raises:
        TimeoutError: If the button is not found.
    """
    root_web_area = wait_for_control(
        auto.DocumentControl, {"AutomationId": "RootWebArea"}, search_depth=30
    )

    send_message_button = wait_for_control(
        root_web_area.ButtonControl,
        {"AutomationId": "submitButton"},
        search_depth=SEND_BUTTON_SEARCH_DEPTH,
    )
    send_message_button.Click(simulateMove=False, waitTime=0)


def _send_button_exists() -> bool | None:
    """
    Looks once for the summary page's Send button.

    Returns:
        bool | None: True if the button is there, False if the page
                     does not have one, and None if the check itself
                     could not be made - which is not the same as the
                     button being gone.
    """
    try:
        root_web_area = wait_for_control(
            auto.DocumentControl,
            {"AutomationId": "RootWebArea"},
            search_depth=30,
            timeout=2,
        )
    except TimeoutError:
        return None

    try:
        return root_web_area.ButtonControl(
            searchDepth=SEND_BUTTON_SEARCH_DEPTH, AutomationId="submitButton"
        ).Exists(0, 0)
    except Exception as e:  # pylint: disable=broad-except
        logger.warning("Could not check the Send button (%s).", e)

        return None


def _wait_for_send_button(timeout: float = 15.0, interval: float = 1.0) -> bool:
    """
    Waits for the summary page's Send button to show up.

    Confirms the wizard actually reached the summary page. Without it,
    a Naeste that the portal swallowed earlier leaves the run a page
    short, where the Send button has never existed - and "the button is
    gone" would then read as a successful send.

    Args:
        timeout (float): How long to wait for the button.
        interval (float): Seconds between checks.

    Returns:
        bool: True once the button is there, False if it never showed.
    """
    deadline = time.monotonic() + timeout

    while True:
        if _send_button_exists() is True:
            return True

        if time.monotonic() >= deadline:
            return False

        time.sleep(interval)


def _wait_for_send_button_to_go(timeout: float = 20.0, interval: float = 1.0) -> bool:
    """
    Waits for the summary page's Send button to disappear.

    An accesskey the page ignores leaves no trace, so the only sign
    that the message was really submitted is the summary page giving
    way to the next one. A check that cannot be made is retried rather
    than taken for the button being gone.

    Args:
        timeout (float): How long to wait for the button to go.
        interval (float): Seconds between checks.

    Returns:
        bool: True once the button is gone, False if it is still there
              when the time runs out.
    """
    deadline = time.monotonic() + timeout

    while True:
        if _send_button_exists() is False:
            return True

        if time.monotonic() >= deadline:
            return False

        time.sleep(interval)


def edi_portal_send_message(
    use_shortcut: bool = True,
    wait_before: float = 2.0,
    summary_timeout: float = 15.0,
    verify_timeout: float = 20.0,
) -> None:
    """
    Sends a message in the EDI portal.

    The portal exposes Alt+S as a keyboard shortcut for the "Send"
    button, so the shortcut is sent to the page instead of locating and
    clicking the button in the UI tree. If the shortcut cannot be sent,
    the button is located and clicked instead.

    The summary page is confirmed before sending and the send is
    verified afterwards. Both matter: a Naeste the portal swallowed
    earlier leaves the run on the page before the summary, where
    nothing is submitted and no error is raised, and the problem then
    surfaces as "Message not sent." when the receipt is looked up.

    Args:
        use_shortcut (bool): Send Alt+S instead of clicking the button.
        wait_before (float): Seconds to let the page settle before
                             sending Alt+S.
        summary_timeout (float): Seconds to wait for the summary page.
        verify_timeout (float): Seconds to wait for the summary page to
                                give way before calling the send failed.

    Raises:
        RuntimeError: If the wizard never reached the summary page, or
                      if that page is still showing its Send button
                      afterwards, i.e. nothing was submitted.
    """
    try:
        if not _wait_for_send_button(summary_timeout):
            logger.error(
                "No Send button (AutomationId=submitButton, depth %d) after %.0fs.",
                SEND_BUTTON_SEARCH_DEPTH,
                summary_timeout,
            )
            _log_page_buttons()
            raise RuntimeError(
                "The EDI portal is not on the summary page: an earlier Naeste "
                "did not advance the wizard, so there is nothing to send."
            )

        if use_shortcut and _try_send_shortcut(
            SEND_MESSAGE_SHORTCUT_LETTER, wait_before
        ):
            mechanism = "Alt+S"
        else:
            _click_send_message_button_control()
            mechanism = "clicking the Send button"

        if not _wait_for_send_button_to_go(verify_timeout):
            logger.error(
                "The EDI portal still shows the Send button %.0fs after %s - "
                "the message was not submitted.",
                verify_timeout,
                mechanism,
            )
            raise RuntimeError(
                f"The EDI portal did not submit the message after {mechanism}: "
                "the Send button is still on the summary page."
            )

        logger.info("Message sent in EDI Portal with %s.", mechanism)
    except Exception as e:
        logger.error("Error while sending message in EDI Portal: %s", e)
        raise


def _find_latest_matching_message(
    grid_pattern, row_count: int, subject: str
) -> int | None:
    """
    Finds the latest matching message row based on the subject.

    Args:
        grid_pattern: The grid pattern of the table.
        row_count (int): The number of rows in the table.
        subject (str): The subject to match.

    Returns:
        int | None: The row index of the latest matching message, or None if not found.
    """

    def _parse_date(date_str: str) -> datetime | None:
        """Parse a portal date like '11-09-2025 13:28' or '22-10-2026 09.25'.

        The portal renders the time with either a colon or a dot
        depending on the machine's regional settings.
        """
        if not date_str:
            return None
        try:
            return datetime.strptime(
                date_str.replace(".", ":"), "%d-%m-%Y %H:%M"
            ).replace(tzinfo=zoneinfo.ZoneInfo("Europe/Copenhagen"))
        except ValueError:
            return None

    latest_matching_row = None
    latest_date = None

    if row_count <= 0:
        return None

    for row in range(1, row_count):
        message = grid_pattern.GetItem(row, 6).Name or ""
        date_str = grid_pattern.GetItem(row, 2).Name or ""

        if subject not in message:
            continue

        parsed_date = _parse_date(date_str)

        if parsed_date is None:
            continue

        if latest_date is None or parsed_date > latest_date:
            latest_matching_row = row
            latest_date = parsed_date

    return latest_matching_row


def _get_menu_popup(root_web_area) -> auto.ListControl:
    """
    Helper function to get the menu popup control.

    Args:
        root_web_area: The root web area control.

    Returns:
        auto.ListControl: The menu popup control.

    Raises:
        TimeoutError: If the menu popup is not found.
    """
    class_names = ["dropdown-menu show", "dropdown-menu"]

    for class_name in class_names:
        try:
            menu_popup = wait_for_control(
                root_web_area.ListControl,
                {"ClassName": class_name},
                search_depth=50,
                timeout=15,
            )
            if menu_popup:
                return menu_popup
        except TimeoutError:
            continue

    raise TimeoutError("Could not find dropdown menu with any method")


def edi_portal_get_journal_sent_receip(subject: str) -> str:
    """
    Checks if the message was sent successfully in the EDI portal,
    and downloads the receipt.

    Args:
        subject (str): The subject of the message to check.

    Returns:
        str: The path to the downloaded receipt PDF.

    Raises:
        RuntimeError: If the message was not sent successfully.
        TimeoutError: If the receipt download does not complete within 60 seconds.
        FileNotFoundError: If no receipt PDF is found after the download.
    """
    try:
        table_post_messages = wait_for_control(
            auto.TableControl,
            {"AutomationId": "dtSent"},
            search_depth=50,
        )
        grid_pattern = table_post_messages.GetPattern(auto.PatternId.GridPattern)
        row_count = grid_pattern.RowCount

        latest_matching_row = _find_latest_matching_message(
            grid_pattern, row_count, subject
        )

        if latest_matching_row is None:
            logger.error(
                "No sent message matching subject %r found in %d rows.",
                subject,
                row_count,
            )
            raise RuntimeError(
                f"Message not sent. No row matching subject: {subject!r}"
            )

        latest_row_cell = grid_pattern.GetItem(latest_matching_row, 0)
        latest_row_parent = latest_row_cell.GetParentControl()

        url_field = find_address_bar()
        url_field_value_pattern = url_field.GetPattern(auto.PatternId.ValuePattern)
        url_field_value_pattern.SetValue(
            "https://ediportalen.dk/Messages/"
            "DownloadMessageDetailPdf"
            f"?id={latest_row_parent.AutomationId}&isInbox=False"
        )
        url_field.SendKeys("{ENTER}")

        time.sleep(5)

        download_path = Path.home() / "Downloads"
        timeout = 60
        deadline = time.time() + timeout

        while next(download_path.glob("Meddelelse*.crdownload"), None):
            if time.time() > deadline:
                logger.error("Download did not complete within 60 seconds.")
                raise TimeoutError("Download did not complete within 60 seconds.")

            time.sleep(1)

        receipts = list(download_path.glob("Meddelelse*.pdf"))
        if not receipts:
            logger.error("No matching receipt PDF found after download.")
            raise FileNotFoundError("No matching receipt PDF found after download.")

        receipt = max(receipts, key=lambda path: path.stat().st_mtime)

        _kill_adobe()
        time.sleep(2)

        return str(receipt)

    except Exception as e:
        logger.error("Error while downloading the receipt from EDI Portal: %s", e)
        raise


def rename_file(
    file_path: str,
    new_name: str,
    extension: str,
    retries: int = 10,
    retry_interval: float = 3.0,
) -> str:
    """
    Renames a file and returns its new path.

    Waits briefly before attempting the rename to allow any application
    (e.g. Adobe Acrobat) to release its file handle, then uses shutil.move
    to avoid triggering Windows shell notifications that can cause the file
    to be opened automatically.

    Args:
        file_path      (str):   Full path to the file to rename.
        new_name       (str):   New filename without extension.
        extension      (str):   New extension (e.g. '.pdf').
        retries        (int):   Number of times to retry if the file is locked.
        retry_interval (float): Seconds to wait between retries.

    Returns:
        str: Absolute path to the renamed file.

    Raises:
        FileNotFoundError: If the source file does not exist.
        OSError:           If the rename operation fails after all retries.
    """
    path = Path(file_path)

    if not path.exists():
        logger.error("File not found: %s", file_path)
        raise FileNotFoundError(f"File not found: {file_path}")

    new_file_path = path.parent / f"{new_name}{extension}"

    _kill_adobe()
    time.sleep(3)

    last_error: Exception = OSError("Unknown error during rename.")
    for attempt in range(retries):
        try:
            shutil.move(str(path), str(new_file_path))
            time.sleep(5)
            _kill_adobe()
            return str(new_file_path)
        except PermissionError as e:
            last_error = e
            if attempt < retries - 1:
                logger.warning(
                    "File is locked, retrying in %ss... (attempt %s/%s)",
                    retry_interval,
                    attempt + 1,
                    retries,
                )
                _kill_adobe()
                time.sleep(retry_interval)

    raise OSError(
        f"Could not rename '{file_path}' after {retries} attempts: {last_error}"
    ) from last_error


def get_constants(conn_string: str, name: str) -> list:
    """Retrieve the constants from the database."""
    try:
        query = """
            SELECT
                *
            FROM
                [RPA].[rpa].[Constants]
            WHERE
                [name] = ?
        """
        params = (name,)

        with pyodbc.connect(conn_string) as conn, conn.cursor() as cursor:
            cursor.execute(query, params)
            columns = [column[0] for column in cursor.description]
            constant_value = [
                dict(zip(columns, row, strict=True)) for row in cursor.fetchall()
            ]

        return constant_value

    except pyodbc.Error as e:
        logger.error("Database error: %s", e)
        raise
    except Exception as e:
        logger.error("Error retrieving constants: %s", e)
        raise


def edi_portal_is_patient_data_sent(subject: str) -> bool:
    """
    Checks if the patient data has been sent in the EDI portal.

    Returns:
        bool: True if the patient data has been sent, False otherwise.
    """

    def _parse_date(date_str: str) -> datetime | None:
        """Parse a portal date like '11-09-2025 13:28' or '22-10-2026 09.25'.

        The portal renders the time with either a colon or a dot
        depending on the machine's regional settings.
        """
        if not date_str:
            return None
        try:
            return datetime.strptime(
                date_str.replace(".", ":"), "%d-%m-%Y %H:%M"
            ).replace(tzinfo=zoneinfo.ZoneInfo("Europe/Copenhagen"))
        except ValueError:
            logger.error("Error parsing date: %s", date_str)
            return None

    try:
        url_field = find_address_bar()
        url_field_value_pattern = url_field.GetPattern(auto.PatternId.ValuePattern)
        url_field_value_pattern.SetValue("https://ediportalen.dk/Messages/Sent")
        url_field.SendKeys("{ENTER}")

        time.sleep(5)

        test = wait_for_control(
            auto.WindowControl, {"ClassName": "Chrome_WidgetWin_1"}, search_depth=3
        )

        test.SetFocus()
        next_test = wait_for_control(
            test.PaneControl, {"ClassName": "BrowserRootView"}, search_depth=4
        )

        table_post_messages = wait_for_control(
            next_test.TableControl,
            {"AutomationId": "dtSent"},
            search_depth=50,  # changed from table_id1
        )
        grid_pattern = table_post_messages.GetPattern(auto.PatternId.GridPattern)
        row_count = grid_pattern.RowCount
        success_message = False

        # Define one month ago here
        local_tz = zoneinfo.ZoneInfo("Europe/Copenhagen")
        now = datetime.now(tz=local_tz)
        one_month_ago = now - timedelta(days=30)

        if row_count > 0:
            for row in range(1, row_count):
                message = grid_pattern.GetItem(row, 6).Name or ""
                date_str = grid_pattern.GetItem(row, 2).Name or ""

                # Check if message contains the target text
                if subject not in message:
                    continue

                # Parse and check if date is older than 1 month
                parsed_date = _parse_date(date_str)
                if parsed_date is None:
                    continue

                # Both conditions must be true: message contains subject AND date is older than 1 month
                if parsed_date >= one_month_ago:
                    success_message = True
                    break

        return bool(success_message)

    except TimeoutError:
        return False
    except Exception as e:
        logger.error(
            "Error while checking if patient data is sent in EDI Portal: %s", e
        )
        raise


def edi_portal_go_to_sent_messages(
    wait_before: float = 3.0, sleep_time: int = 5
) -> None:
    """
    Navigates to the EDI portal's list of sent messages.

    Sending a message leaves the portal on the inbox, but the receipt is
    read from the sent list, so we navigate there explicitly instead of
    relying on where the portal happens to land after a send.

    Args:
        wait_before (float): Seconds to wait after the send before
                             navigating, so the send completes first.
        sleep_time (int): Seconds to wait for the sent list to load.
    """
    try:
        time.sleep(wait_before)

        url_field = find_address_bar()
        url_field_value_pattern = url_field.GetPattern(auto.PatternId.ValuePattern)
        url_field_value_pattern.SetValue("https://ediportalen.dk/Messages/Sent")
        url_field.SendKeys("{ENTER}")

        logger.info("Navigated to the sent messages in EDI Portal.")
        time.sleep(sleep_time)
    except Exception as e:
        logger.error("Error while navigating to the sent messages in EDI Portal: %s", e)
        raise


def edi_portal_go_to_send_journal() -> None:
    """
    Navigates to the 'Opret ny journalforsendelse' section in the EDI portal.
    """
    try:
        url_field = find_address_bar()
        url_field_value_pattern = url_field.GetPattern(auto.PatternId.ValuePattern)
        url_field_value_pattern.SetValue("https://ediportalen.dk/Journal/Create")
        url_field.SendKeys("{ENTER}")
        # The wizard's first page is driven straight after this, so wait for
        # the navigation to land - otherwise the still-visible previous page
        # is the one that gets clicked.
        time.sleep(5)
    except Exception as e:
        logger.error("Error while navigating to 'Send journal' in EDI Portal: %s", e)
        raise
