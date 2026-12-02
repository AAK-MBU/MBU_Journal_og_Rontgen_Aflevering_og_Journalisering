"""Module for general configurations of the process"""

MAX_RETRY = 10

# ----------------------
# Queue population settings
# ----------------------
MAX_CONCURRENCY = 100  # tune based on backend capacity
MAX_RETRIES = 3  # transient failure retries per item
RETRY_BASE_DELAY = 0.5  # seconds (exponential backoff)

# ----------------------
# Solteq Tand application settings
# ----------------------
APP_PATH = "C:\\Program Files (x86)\\TM Care\\TM Tand\\TMTand.exe"
TMP_FOLDER = "C:\\tmp\\tmt"
ROMEXIS_ROOT_PATH = r"\\SRVAPPROMEX04\romexis_images$"

# ----------------------
# Document
# ----------------------
DOCUMENT_TYPE = "Udskrivning - 22 år!$#"
JOURNAL_CONTINUATION_TEXT = "Besked til privat tandklinik - Udskrivning 22 år: "
JOURNAL_CONTINUATION_REPLACEMENT_TEXT = "Følgende oplysninger skal medsendes til privat tandlæge i forbindelse med udskrivning: "

ADM_NOTE = "Administrativt notat 'Udskrivning 22 år gennemført af robot. Sendt information, journal og billedmateriale til privat tandklinik via EDI-portal. Se dokumentskab'"
ADM_NOTE_LOOKUP = "Udskrivning 22 år gennemført af robot. Sendt information, journal og billedmateriale til privat tandklinik via EDI-portal. Se dokumentskab"
EXTERN_CLINIC_PHONE_NUMBER_NOT_SET_MESSAGE = '{"message": "Der mangler et telefonnummer på den private tandklinik i Solteq", "code": "Tilføj telefonnummer i Solteq for den valgte tandklinik og genstart"}'
PHONE_NUMBER_MISMATCH_MESSAGE = '{"message": "Telefonnummeret på tandklinikken i Solteq og EDI-portalen skal være ens", "code": "Kontakt Tandplejens administration, tandplejen@mbu.aarhus.dk, og bed om at få tandklinikkens telefonnummer rettet i Solteq. Afvent svar. Du kan genstarte processen, når telefonnummeret er ændret i Solteq"}'
DASHBOARD_PROCESS_NAME = "Udskrivning 22 år"
DASHBOARD_STEP_8_NAME = "Journalmateriale sendt og journaliseret"

# ----------------------
# Test mode - BRANCH ONLY, NEVER MERGE TO MAIN
# ----------------------
# Both flags exist to inspect the EDI portal's CPR scan warning by hand.
# With them on, the robot does a normal run up to and including the file
# upload and then stops dead, leaving Edge open on the upload page.
# Nothing is sent.
TEST_SKIP_ROMEXIS = True
TEST_PAUSE_AFTER_UPLOAD = False
# Stops right after the CPR scan warning has been dealt with, which is
# one Naeste later than TEST_PAUSE_AFTER_UPLOAD.
TEST_PAUSE_AFTER_CPR_POPUP = True
# Keeps a local test run out of the production dashboard, and avoids
# needing DASHBOARD_API_URL / API_ADMIN_TOKEN in .env.
TEST_SKIP_DASHBOARD = True
# Leaves any Edge window you already have open alone at the start of a
# run. The close after the EDI contractor check still happens.
TEST_KEEP_EDGE_AT_START = True

# ----------------------
# EDI portal CPR scan
# ----------------------
# What to do when the portal flags an uploaded file for holding a CPR
# number that is not the patient's.
#   "delete"  - remove the file; the clinic does not receive it.
#   "confirm" - tick the box and send it anyway; the clinic receives a
#               document holding someone else's CPR number.
CPR_SCAN_ACTION = "delete"

# Deleting is silent towards the clinic: the message goes out without the
# file and nothing in the portal says one was dropped. The notification
# e-mail is what makes that visible, so a human can decide whether the
# file should be sent by hand after all.
#
# The recipient lives in the RPA constants table rather than here, so the
# address can be changed without a deploy. "Error Email" is a stand-in
# until a dedicated constant exists.
CPR_SCAN_NOTIFY_EMAIL_CONSTANT = "Error Email"
# True: a notification that cannot be sent fails the item, before the
# journalforsendelse goes out. The alternative is a file quietly missing
# from a message nobody is told about, which is the thing this guards.
CPR_SCAN_NOTIFY_REQUIRED = True
