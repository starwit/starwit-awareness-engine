import logging
import os
import subprocess
from typing import Mapping, Optional, Sequence

logger = logging.getLogger(__name__)


class CommandError(RuntimeError):
    def __init__(self, cmd: Sequence[str], returncode: int, output: str):
        super().__init__(f'command failed (exit {returncode}): {" ".join(cmd)}\n{output}')
        self.returncode = returncode
        self.output = output


def run(cmd: Sequence[str], env: Optional[Mapping[str, str]] = None, check: bool = True,
        input: Optional[str] = None, timeout: Optional[float] = None, quiet: bool = False, include_stderr: bool = False) -> str:
    """Runs a command, returns stdout (plus stderr if include_stderr). stderr is folded into the error message on failure."""
    if not quiet:
        logger.info('$ %s', ' '.join(cmd))
    full_env = {**os.environ, **(env or {})}
    result = subprocess.run(cmd, env=full_env, input=input, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        raise CommandError(cmd, result.returncode, (result.stdout + result.stderr).strip())
    return result.stdout + result.stderr if include_stderr else result.stdout
