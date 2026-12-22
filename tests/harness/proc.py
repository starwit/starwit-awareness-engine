import logging
import os
import re
import subprocess
import threading
from typing import Mapping, Optional, Sequence

logger = logging.getLogger(__name__)

_ANSI_ESCAPE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')


class CommandError(RuntimeError):
    def __init__(self, cmd: Sequence[str], returncode: int, output: str):
        super().__init__(f'command failed (exit {returncode}): {" ".join(cmd)}\n{output}')
        self.returncode = returncode
        self.output = output


def run(cmd: Sequence[str], env: Optional[Mapping[str, str]] = None, check: bool = True,
        input: Optional[str] = None, timeout: Optional[float] = None, quiet: bool = False, include_stderr: bool = False,
        stream: bool = False) -> str:
    """Runs a command, returns stdout (plus stderr if include_stderr). stderr is folded into the error message on failure.

    Commands are logged at debug level (unless quiet). With stream=True every output line (stdout and stderr,
    merged) is logged at debug level as it arrives; the return value is then the merged output.
    """
    if not quiet:
        logger.debug('$ %s', ' '.join(cmd))
    full_env = {**os.environ, **(env or {})}
    if stream:
        return _run_streaming(cmd, full_env, check, input, timeout)
    result = subprocess.run(cmd, env=full_env, input=input, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        raise CommandError(cmd, result.returncode, (result.stdout + result.stderr).strip())
    return result.stdout + result.stderr if include_stderr else result.stdout


def _run_streaming(cmd: Sequence[str], env: Mapping[str, str], check: bool, input: Optional[str],
                   timeout: Optional[float]) -> str:
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    lines = []

    def pump() -> None:
        for line in proc.stdout:
            lines.append(line)
            text = _ANSI_ESCAPE.sub('', line).rstrip()
            if text:
                logger.debug('  │ %s', text)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    if input is not None:
        proc.stdin.write(input)
        proc.stdin.close()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        reader.join(timeout=5)
        raise subprocess.TimeoutExpired(cmd, timeout, output=''.join(lines))
    reader.join()
    output = ''.join(lines)
    if check and proc.returncode != 0:
        raise CommandError(cmd, proc.returncode, output.strip())
    return output
