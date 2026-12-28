"""Errors that stop a command and are shown to the person without a traceback."""


class AftercheckError(Exception):
    """Something the person can act on. Never means "the site is fine"."""


class CommandFailed(AftercheckError):
    """A command on the server did not work."""

    def __init__(self, command: str, code: int | None, output: str) -> None:
        self.code = code
        self.output = output
        reason = (
            "took too long and was stopped (on a server it may still run)"
            if code is None
            else f"exit code {code}"
        )
        super().__init__(f"{command}: {reason}\n{output.strip()[-1500:]}".strip())
