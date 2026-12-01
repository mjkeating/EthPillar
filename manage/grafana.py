"""Grafana helpers: ini http_port, provisioning files, and dashboard downloads."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Callable, List, Optional, Union

import requests

from deploy.http_retry import AttemptsExhausted, is_github_host, read_url_bytes

GRAFANA_INI_PATH = Path("/etc/grafana/grafana.ini")
DEFAULT_GRAFANA_HTTP_PORT = 3000
DEFAULT_GRAFANA_DASHBOARDS = Path("/etc/grafana/provisioning/dashboards")
DEFAULT_DATASOURCES_YML = Path("/etc/grafana/provisioning/datasources/datasources.yml")
# deleteDatasources first: Grafana 12+/13 treats a uid mismatch on an existing
# Prometheus row as a fatal "data source not found" and never binds :3000.
_DEFAULT_PROMETHEUS_DATASOURCE = (
    "apiVersion: 1\n"
    "deleteDatasources:\n"
    "  - name: Prometheus\n"
    "    orgId: 1\n"
    "datasources:\n"
    "  - name: Prometheus\n"
    "    type: prometheus\n"
    "    uid: prometheus\n"
    "    url: http://localhost:9090\n"
    "    access: proxy\n"
    "    isDefault: true\n"
    "    editable: true\n"
)


def read_grafana_ini() -> Optional[str]:
    """Read ``/etc/grafana/grafana.ini`` (directly or via sudo when needed).

    Returns:
        File text, or None when Grafana is not installed / unreadable.
    """
    if GRAFANA_INI_PATH.is_file():
        try:
            return GRAFANA_INI_PATH.read_text(encoding="utf-8")
        except OSError:
            pass
    result = subprocess.run(
        ["sudo", "cat", str(GRAFANA_INI_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0 and result.stdout:
        return result.stdout
    return None


def _parse_grafana_http_port_from_ini(content: str) -> Optional[int]:
    """Return active ``http_port`` from ``grafana.ini`` ``[server]`` section.

    Args:
        content: Existing ``grafana.ini`` text.

    Returns:
        Active (uncommented) port, else the commented ``[server]`` default, else None.
    """
    in_server = False
    commented: Optional[int] = None
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_server = stripped.lower() == "[server]"
            continue
        if not in_server:
            continue
        match = re.match(r"^;?\s*http_port\s*=\s*(\d+)", stripped)
        if not match:
            continue
        port = int(match.group(1))
        if stripped.startswith(";"):
            commented = port
        else:
            return port
    return commented


def read_grafana_http_port(default: int = DEFAULT_GRAFANA_HTTP_PORT) -> int:
    """Return Grafana ``http_port`` from ``grafana.ini``, or *default* when unset.

    Args:
        default: Port to use when the ini is missing or has no ``http_port``.

    Returns:
        Configured Grafana HTTP port.
    """
    content = read_grafana_ini()
    if content is None:
        return default
    port = _parse_grafana_http_port_from_ini(content)
    return port if port is not None else default


def apply_grafana_http_port(port: int) -> bool:
    """Set Grafana ``http_port`` in ``grafana.ini`` and restart grafana-server.

    Args:
        port: TCP port for the Grafana HTTP UI.

    Returns:
        True when the ini was written (or already matched). False when the ini
        is missing (Grafana not installed).
    """
    content = read_grafana_ini()
    if content is None:
        return False

    fd, tmp_name = tempfile.mkstemp(prefix="ethpillar-grafana-", suffix=".ini")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(_grafana_ini_with_http_port(content, port))
        subprocess.run(["sudo", "cp", tmp_name, str(GRAFANA_INI_PATH)], check=True)
    finally:
        try:
            os.remove(tmp_name)
        except OSError:
            pass
    subprocess.run(
        ["sudo", "systemctl", "try-restart", "grafana-server"],
        check=False,
    )
    return True


def _grafana_ini_with_http_port(content: str, port: int) -> str:
    """Return ``grafana.ini`` content with ``[server] http_port`` set to *port*.

    Args:
        content: Existing ``grafana.ini`` text.
        port: TCP port for Grafana HTTP UI.

    Returns:
        Updated ini text (inserts or replaces ``http_port`` under ``[server]``).
    """
    new_line = f"http_port = {port}\n"
    out: List[str] = []
    in_server = False
    replaced = False
    for line in content.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_server and not replaced:
                out.append(new_line)
                replaced = True
            in_server = stripped.lower() == "[server]"
            out.append(line)
            continue
        if in_server and re.match(r"^;?\s*http_port", stripped):
            out.append(new_line)
            replaced = True
            continue
        out.append(line)
    if in_server and not replaced:
        out.append(new_line)
    return "".join(out)


def finalize_grafana_provisioned_file(path: Path) -> None:
    """Ensure Grafana (user ``grafana``) can read a file-provisioned file.

    Args:
        path: Provisioned file under ``/etc/grafana`` (no-op for other paths).
    """
    if not str(path).startswith("/etc/grafana"):
        return
    subprocess.run(["sudo", "chown", "root:grafana", str(path)], check=False)
    subprocess.run(["sudo", "chmod", "644", str(path)], check=False)


def read_privileged_text(path: Path) -> Optional[str]:
    """Read text from *path*, falling back to ``sudo cat`` on permission errors.

    Args:
        path: File to read.

    Returns:
        File contents, or None when the file is missing or another OSError
        occurs.

    Raises:
        PermissionError: If the direct read is denied and ``sudo cat`` fails.
    """
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except PermissionError:
        result = subprocess.run(
            ["sudo", "cat", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return result.stdout
        raise PermissionError(
            f"Permission denied reading {path} (sudo cat failed: "
            f"{(result.stderr or result.stdout or '').strip() or f'exit {result.returncode}'})"
        ) from None
    except OSError:
        return None


def write_privileged_file(path: Path, data: Union[str, bytes]) -> None:
    """Write ``data`` to ``path``, using ``sudo cp`` when /etc is not writable.

    Grafana-provisioned paths also get ``root:grafana`` ownership.

    Args:
        path: Destination file.
        data: Text or bytes to write (text is encoded as UTF-8).
    """
    raw = data.encode("utf-8") if isinstance(data, str) else data
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        finalize_grafana_provisioned_file(path)
        return
    except PermissionError:
        pass

    subprocess.run(["sudo", "mkdir", "-p", str(path.parent)], check=True)
    fd, tmp = tempfile.mkstemp(prefix="ethpillar-grafana-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        subprocess.run(["sudo", "cp", tmp, str(path)], check=True)
        finalize_grafana_provisioned_file(path)
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


def remove_privileged_file(path: Path) -> bool:
    """Remove *path* if it exists, using ``sudo rm`` when it is not writable.

    Args:
        path: File to delete. Directories are not removed.

    Returns:
        True when the file was removed. False when it was already absent.

    Raises:
        PermissionError: When sudo removal fails.
        IsADirectoryError: When *path* is a directory.
    """
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except PermissionError:
        result = subprocess.run(
            ["sudo", "rm", "-f", "--", str(path)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        if result.returncode != 0:
            detail = (result.stderr or "").strip() or f"exit {result.returncode}"
            raise PermissionError(f"Permission denied removing {path} (sudo rm failed: {detail})") from None
        return not path.exists()
    return True


def ensure_prometheus_datasource_uid(datasources_yml: Path) -> bool:
    """Ensure Grafana Prometheus datasource uses ``uid: prometheus``.

    Gates on the passed *datasources_yml* path only (parent dir or existing file).
    Does not consult a hardcoded ``/etc/grafana`` override.

    Args:
        datasources_yml: Grafana datasources provisioning file path.

    Returns:
        True if the file was created or modified.
    """
    text = read_privileged_text(datasources_yml)
    if text is None:
        # Create only when the provisioning datasources dir already exists for
        # these paths (monitoring stack present). Avoid host /etc/grafana checks
        # so tests can pass isolated tmp paths.
        if not datasources_yml.parent.is_dir():
            return False
        write_privileged_file(datasources_yml, _DEFAULT_PROMETHEUS_DATASOURCE)
        return True

    changed = False
    updated = text
    if not re.search(r"uid:\s*['\"]?prometheus['\"]?", updated):
        updated, count = re.subn(
            r"(name:\s*Prometheus\r?\n\s*type:\s*prometheus\r?\n)",
            r"\1    uid: prometheus\n",
            updated,
            count=1,
        )
        changed = count > 0
    # Grafana 12+/13: recreate-by-uid needs an explicit delete of the old row.
    if "deleteDatasources:" not in updated and re.search(
        r"name:\s*Prometheus", updated
    ):
        updated = re.sub(
            r"(?m)^apiVersion:\s*1\s*\n",
            (
                "apiVersion: 1\n"
                "deleteDatasources:\n"
                "  - name: Prometheus\n"
                "    orgId: 1\n"
            ),
            updated,
            count=1,
        )
        changed = True
    if changed:
        write_privileged_file(datasources_yml, updated)
        return True
    return False


def fetch_grafana_dashboard(url: str) -> bytes:
    """Download a Grafana dashboard body into memory.

    Dashboards hosted on GitHub (``raw.githubusercontent.com``, gist raw URLs)
    retry timeouts, connection errors, HTTP 429, and HTTP 5xx. Other hosts,
    including grafana.com, stay a single attempt. Nothing is written to disk.

    Args:
        url: HTTP URL of the dashboard JSON.

    Returns:
        Response body.

    Raises:
        RuntimeError: When the download fails or returns an empty body.
    """
    if is_github_host(url):
        try:
            data = read_url_bytes(requests.get, url, headers={"User-Agent": "ethpillar"})
        except AttemptsExhausted as exc:
            raise RuntimeError(
                f"Failed to download Grafana dashboard from {url} after {exc.attempts} attempts: {exc.last}"
            ) from exc
        except requests.RequestException as exc:
            raise RuntimeError(f"Failed to download Grafana dashboard from {url}: {exc}") from exc
    else:
        req = urllib.request.Request(url, headers={"User-Agent": "ethpillar"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read()
    if not data:
        raise RuntimeError(f"Empty response downloading Grafana dashboard from {url}")
    return data


def replace_privileged_file(path: Path, data: Union[str, bytes]) -> None:
    """Replace ``path`` only after ``data`` is fully written to a temp file.

    ``os.replace`` (or ``sudo mv`` in the same directory) is atomic, so a
    failed download cannot truncate an existing board.

    Args:
        path: Destination file.
        data: Text or bytes to write (text is encoded as UTF-8).

    Raises:
        PermissionError: When neither a direct replace nor sudo can update ``path``.
    """
    raw = data.encode("utf-8") if isinstance(data, str) else data
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
            os.replace(tmp_path, path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        finalize_grafana_provisioned_file(path)
        return
    except PermissionError:
        pass

    fd, tmp_name = tempfile.mkstemp(prefix="ethpillar-grafana-")
    staged = Path(tmp_name)
    dest_tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        subprocess.run(["sudo", "mkdir", "-p", str(path.parent)], check=True)
        subprocess.run(["sudo", "cp", str(staged), str(dest_tmp)], check=True)
        subprocess.run(["sudo", "mv", "-f", str(dest_tmp), str(path)], check=True)
        finalize_grafana_provisioned_file(path)
    except Exception:
        subprocess.run(["sudo", "rm", "-f", "--", str(dest_tmp)], check=False)
        raise
    finally:
        staged.unlink(missing_ok=True)


def write_fetched_grafana_dashboard(
    dest: Path,
    url: str,
    transform: Optional[Callable[[dict], dict]] = None,
) -> bool:
    """Fetch dashboard JSON, optionally transform it, and replace ``dest`` if changed.

    The body is parsed in memory. Invalid JSON warns and leaves ``dest``
    untouched. Identical rewritten bytes are not written.

    Args:
        dest: Dashboard file to replace.
        url: HTTP URL of the dashboard JSON.
        transform: Optional in-place edit of a JSON object before writing.

    Returns:
        True when the file bytes changed.

    Raises:
        PermissionError: When ``dest`` cannot be replaced.
    """
    try:
        payload = json.loads(fetch_grafana_dashboard(url))
        if transform is not None:
            if not isinstance(payload, dict):
                raise ValueError("dashboard JSON is not an object")
            payload = transform(payload)
        rendered = json.dumps(payload, indent=2) + "\n"
    except PermissionError:
        raise
    except Exception as exc:  # noqa: BLE001 — bad payload must not clobber dest
        print(f"Warning: Grafana dashboard {dest.name} failed: {exc}", file=sys.stderr)
        return False
    if read_privileged_text(dest) == rendered:
        return False
    replace_privileged_file(dest, rendered)
    return True


def download_grafana_dashboard(dest: Path, url: str) -> None:
    """Download a Grafana dashboard JSON to ``dest``.

    Writes the response body as received. Client provisioning validates and
    rewrites JSON before replacing a board; that path uses
    :func:`fetch_grafana_dashboard` and :func:`replace_privileged_file`.

    Args:
        dest: Local path to write the JSON file.
        url: HTTP URL of the dashboard JSON.

    Raises:
        RuntimeError: When the download fails or returns an empty body.
    """
    write_privileged_file(dest, fetch_grafana_dashboard(url))
