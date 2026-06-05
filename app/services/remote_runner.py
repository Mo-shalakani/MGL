from __future__ import annotations

"""
Remote job submission helper.

Teaching note:
- Keep side-effects behind a small service API so callers (routes) stay clean.
- Uses Paramiko (SSH) to run `sbatch <script> <pool_code>` on a remote host.
- Reads connection + script path from app settings.
"""

from typing import Optional
import shlex

import paramiko

from ..config import get_settings


class RemoteSubmitError(Exception):
    pass


def submit_pool_script(pool_code: str, pipeline_type: Optional[str] = None) -> dict:
    """Submit the configured script on the remote host via sbatch.

    Returns a dict with keys: ok, job_id (optional), stdout, stderr.
    Raises RemoteSubmitError on connection issues when enabled.
    If remote submission is disabled, returns ok=False with reason.
    """
    settings = get_settings()
    if not settings.remote_enabled:
        return {"ok": False, "reason": "remote_disabled"}

    host = settings.remote_host
    user = settings.remote_user
    password = settings.remote_password
    port = settings.remote_port
    script = settings.remote_script_path
    connect_timeout = max(1, int(getattr(settings, "remote_connect_timeout_seconds", 300) or 300))
    command_timeout = max(1, int(getattr(settings, "remote_command_timeout_seconds", 300) or 300))
    if not host or not user or not script:
        return {"ok": False, "reason": "remote_not_configured"}

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        ssh.connect(
            hostname=host,
            port=port,
            username=user,
            password=password,
            timeout=connect_timeout,
        )
    except Exception as e:
        raise RemoteSubmitError(f"SSH connect failed: {e}")

    try:
        # Execute the pipeline wrapper via Python on the remote host; the wrapper may submit with sbatch itself
        py = settings.remote_python_cmd or "python3"
        args = [py, script, pool_code]
        if pipeline_type is not None and str(pipeline_type).strip() != "":
            args.append(str(pipeline_type))
        cmd = " ".join(shlex.quote(a) for a in args)
        stdin, stdout, stderr = ssh.exec_command(cmd, timeout=command_timeout)
        out = stdout.read().decode("utf-8", errors="replace").strip()
        err = stderr.read().decode("utf-8", errors="replace").strip()
        job_id: Optional[str] = None
        # If the wrapper submitted via sbatch, try to capture the job id from its stdout
        if out:
            import re
            m = re.search(r"Submitted batch job (\d+)", out)
            if m:
                job_id = m.group(1)
        return {"ok": True, "job_id": job_id, "stdout": out, "stderr": err}
    finally:
        ssh.close()


def remote_exec(cmd: str) -> dict:
    """Execute a command on the configured remote host via SSH.

    Returns a dict: {ok, code, stdout, stderr} or {ok: False, reason} if disabled/misconfigured.
    Raises RemoteSubmitError on connection failures when enabled.
    """
    settings = get_settings()
    if not settings.remote_enabled:
        return {"ok": False, "reason": "remote_disabled"}
    host = settings.remote_host
    user = settings.remote_user
    password = settings.remote_password
    port = settings.remote_port
    connect_timeout = max(1, int(getattr(settings, "remote_connect_timeout_seconds", 300) or 300))
    command_timeout = max(1, int(getattr(settings, "remote_command_timeout_seconds", 300) or 300))
    if not host or not user:
        return {"ok": False, "reason": "remote_not_configured"}

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        ssh.connect(
            hostname=host,
            port=port,
            username=user,
            password=password,
            timeout=connect_timeout,
        )
    except Exception as e:
        raise RemoteSubmitError(f"SSH connect failed: {e}")
    try:
        stdin, stdout, stderr = ssh.exec_command(cmd, timeout=command_timeout)
        out = stdout.read().decode("utf-8", errors="replace").strip()
        err = stderr.read().decode("utf-8", errors="replace").strip()
        code = stdout.channel.recv_exit_status()
        return {"ok": True, "code": code, "stdout": out, "stderr": err}
    except Exception as e:
        # Teaching note:
        # Paramiko exceptions raised after connection setup can be message-less.
        # Wrap them so callers never have to log an empty "exception: ".
        raise RemoteSubmitError(f"SSH execution failed: {e.__class__.__name__}: {e}")
    finally:
        ssh.close()


def remote_exec_on(host: str, port: int, user: str, password: str, cmd: str) -> dict:
    """Execute a command on a specific host via SSH.

    Returns a dict: {ok, code, stdout, stderr} or {ok: False, reason} on missing params.
    Does not consult global enable flags so callers can decide routing.
    """
    if not host or not user:
        return {"ok": False, "reason": "remote_not_configured"}

    settings = get_settings()
    connect_timeout = max(1, int(getattr(settings, "remote_connect_timeout_seconds", 300) or 300))
    command_timeout = max(1, int(getattr(settings, "remote_command_timeout_seconds", 300) or 300))

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        ssh.connect(
            hostname=host,
            port=port or 22,
            username=user,
            password=password or None,
            timeout=connect_timeout,
        )
    except Exception as e:
        raise RemoteSubmitError(f"SSH connect failed: {e}")
    try:
        stdin, stdout, stderr = ssh.exec_command(cmd, timeout=command_timeout)
        out = stdout.read().decode("utf-8", errors="replace").strip()
        err = stderr.read().decode("utf-8", errors="replace").strip()
        code = stdout.channel.recv_exit_status()
        return {"ok": True, "code": code, "stdout": out, "stderr": err}
    except Exception as e:
        # See remote_exec() above for why we normalize these errors.
        raise RemoteSubmitError(f"SSH execution failed: {e.__class__.__name__}: {e}")
    finally:
        ssh.close()
