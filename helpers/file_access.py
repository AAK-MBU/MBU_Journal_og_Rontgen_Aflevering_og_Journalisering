"""Tell apart the reasons a path cannot be read.

os.path.exists() returns False both for a file that is not there and for
one the account running the robot is not allowed to open, so a failure
reported as "not found" can just as easily be a permissions problem, or a
share that is unreachable. This module opens the file and says which it
was, so an error names its own cause instead of inviting a guess.
"""


def describe_file_access(path: str) -> str:
    """Describe whether a path is readable, and if not, why.

    This opens the file, so call it only on a path that has already
    failed a cheaper check - there is no reason to pay for it when
    everything is working.

    Args:
        path: The path to probe.

    Returns:
        A short phrase for a log line or error message: "readable",
        "not found", "access denied", or the underlying OSError - a
        network share that is down reports itself here as WinError 53
        rather than as a missing file.
    """
    try:
        with open(path, "rb"):
            return "readable"
    except FileNotFoundError:
        return "not found"
    except PermissionError:
        return "access denied"
    except OSError as e:
        return f"{type(e).__name__}: {e}"
