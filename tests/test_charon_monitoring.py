"""Tests for manage.charon_monitoring Prometheus scrape + dashboard helpers."""

from pathlib import Path
from unittest.mock import patch

import pytest

from manage.charon_monitoring import (
    CDVN_GRAFANA_DASHBOARDS,
    CHARON_SCRAPE_JOB,
    charon_scrape_job,
    ensure_charon_scrape,
    has_charon_scrape,
    provision_cdvn_grafana_dashboards,
    provision_charon_monitoring,
    provision_charon_overview_dashboard,
)


_BASE_YML = """\
rule_files:
  - alert.rules.yml

global:
  scrape_interval:     15s

scrape_configs:
   - job_name: 'ethereum-metrics-exporter'
     static_configs:
       - targets: ['localhost:9099']
   - job_name: 'node_exporter'
     static_configs:
       - targets: ['localhost:9100']
"""


def test_has_charon_scrape_detects_job():
    assert has_charon_scrape(_BASE_YML) is False
    assert has_charon_scrape(_BASE_YML + CHARON_SCRAPE_JOB) is True
    assert has_charon_scrape('job_name: "charon"') is True


def test_ensure_charon_scrape_appends_once(tmp_path: Path):
    yml = tmp_path / "prometheus.yml"
    yml.write_text(_BASE_YML, encoding="utf-8")

    assert ensure_charon_scrape(yml, metrics_port=3620) is True
    text = yml.read_text(encoding="utf-8")
    assert "job_name: 'charon'" in text
    assert "localhost:3620" in text

    assert ensure_charon_scrape(yml, metrics_port=3620) is False
    assert yml.read_text(encoding="utf-8").count("job_name: 'charon'") == 1


def test_ensure_charon_scrape_custom_port(tmp_path: Path):
    yml = tmp_path / "prometheus.yml"
    yml.write_text(_BASE_YML, encoding="utf-8")
    assert ensure_charon_scrape(yml, metrics_port=3700) is True
    text = yml.read_text(encoding="utf-8")
    assert "localhost:3700" in text
    assert charon_scrape_job(3700) in text
    assert ensure_charon_scrape(yml, metrics_port=3800) is True
    assert "localhost:3800" in yml.read_text(encoding="utf-8")


def test_ensure_charon_scrape_missing_file(tmp_path: Path):
    assert ensure_charon_scrape(tmp_path / "missing.yml") is False


def test_provision_dashboard_writes_file(tmp_path: Path):
    dash_dir = tmp_path / "dashboards"
    payload = b'{"uid":"charon_overview","title":"Charon Overview"}'

    def _fake_download(dest: Path, url: str = "") -> bool:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)
        return True

    with patch(
        "manage.charon_monitoring.download_charon_overview_dashboard",
        side_effect=_fake_download,
    ):
        assert provision_charon_overview_dashboard(dash_dir) is True
        assert (dash_dir / "charon_overview_dashboard.json").read_bytes() == payload


def test_provision_cdvn_dashboard_bundle(tmp_path: Path):
    dash_dir = tmp_path / "dashboards"
    seen: list[str] = []

    def _fake_download(dest: Path, url: str) -> bool:
        dest.parent.mkdir(parents=True, exist_ok=True)
        seen.append(dest.name)
        dest.write_bytes(b'{"uid":"x"}')
        return True

    with patch("manage.charon_monitoring.download_charon_dashboard", side_effect=_fake_download):
        count = provision_cdvn_grafana_dashboards(dash_dir)
    assert count == 4
    assert seen == list(CDVN_GRAFANA_DASHBOARDS)


def test_provision_charon_monitoring_noop_without_stack(tmp_path: Path):
    results = provision_charon_monitoring(
        prometheus_yml=tmp_path / "nope.yml",
        grafana_dashboards=tmp_path / "nope" / "dashboards",
        datasources_yml=tmp_path / "nope" / "datasources.yml",
        restart=False,
    )
    assert results == {"scrape": False, "dashboard": False, "datasource": False}


def test_provision_charon_monitoring_scrape_only(tmp_path: Path):
    yml = tmp_path / "prometheus.yml"
    yml.write_text(_BASE_YML, encoding="utf-8")
    results = provision_charon_monitoring(
        prometheus_yml=yml,
        grafana_dashboards=tmp_path / "missing" / "dashboards",
        datasources_yml=tmp_path / "missing" / "datasources.yml",
        restart=False,
    )
    assert results["scrape"] is True
    assert results["dashboard"] is False
    assert results["datasource"] is False
    assert has_charon_scrape(yml.read_text(encoding="utf-8"))


def test_provision_charon_monitoring_permission_error_propagates(tmp_path: Path):
    yml = tmp_path / "prometheus.yml"
    yml.write_text(_BASE_YML, encoding="utf-8")
    dash = tmp_path / "dashboards"
    dash.mkdir()
    ds_parent = tmp_path / "datasources"
    ds_parent.mkdir()
    ds = ds_parent / "datasources.yml"
    ds.write_text("apiVersion: 1\ndatasources: []\n", encoding="utf-8")

    with patch(
        "manage.charon_monitoring.ensure_prometheus_datasource_uid",
        side_effect=PermissionError("Permission denied: datasources.yml"),
    ):
        with pytest.raises(PermissionError, match="Permission denied"):
            provision_charon_monitoring(
                prometheus_yml=yml,
                grafana_dashboards=dash,
                datasources_yml=ds,
                restart=False,
            )


def test_refresh_charon_only_existing_cdvn_files(tmp_path: Path, monkeypatch):
    from manage.charon_monitoring import refresh_charon_dashboards

    dash = tmp_path / "dashboards"
    dash.mkdir()
    (dash / "charon_overview_dashboard.json").write_text('{"title":"old"}\n', encoding="utf-8")
    (dash / "cluster_dashboard.json").write_text('{"title":"old-cluster"}\n', encoding="utf-8")
    seen: list[str] = []

    def fake_fetch(url: str) -> bytes:
        seen.append(url)
        return b'{"title":"new"}'

    monkeypatch.setattr("manage.grafana.fetch_grafana_dashboard", fake_fetch)
    result = refresh_charon_dashboards(dash, restart=False)
    assert result["skipped"] == ""
    assert result["dashboards"] == 2
    assert result["files"] == ["charon_overview_dashboard.json", "cluster_dashboard.json"]
    assert [Path(url).name for url in seen] == result["files"]
    assert not (dash / "node_overview_dashboard.json").exists()
    assert not (dash / "logs_dashboard.json").exists()
    assert '"title": "new"' in (dash / "charon_overview_dashboard.json").read_text(encoding="utf-8")


def test_refresh_charon_html_keeps_existing_board(tmp_path: Path, monkeypatch, capsys):
    from manage.charon_monitoring import refresh_charon_dashboards

    dash = tmp_path / "dashboards"
    dash.mkdir()
    board = dash / "charon_overview_dashboard.json"
    original = '{"title":"working"}\n'
    board.write_text(original, encoding="utf-8")

    def html(_url: str) -> bytes:
        return b"<html>captive portal</html>"

    monkeypatch.setattr("manage.grafana.fetch_grafana_dashboard", html)
    result = refresh_charon_dashboards(dash)
    assert result["dashboards"] == 0
    assert board.read_text(encoding="utf-8") == original
    assert "charon_overview_dashboard.json" in capsys.readouterr().err


def test_refresh_charon_noop_without_monitoring_or_boards(tmp_path: Path, monkeypatch):
    from manage.charon_monitoring import refresh_charon_dashboards

    def fail_fetch(_url: str) -> bytes:
        raise AssertionError("must not download")

    monkeypatch.setattr("manage.grafana.fetch_grafana_dashboard", fail_fetch)
    absent = refresh_charon_dashboards(tmp_path / "missing")
    assert absent["skipped"] == "monitoring-absent"
    assert absent["dashboards"] == 0

    empty = tmp_path / "dashboards"
    empty.mkdir()
    none = refresh_charon_dashboards(empty)
    assert none["skipped"] == "no-dashboards"
    assert none["files"] == []


def test_refresh_charon_does_not_touch_scrape_and_skips_identical(tmp_path: Path, monkeypatch):
    from manage.charon_monitoring import ensure_charon_scrape, refresh_charon_dashboards

    dash = tmp_path / "dashboards"
    dash.mkdir()
    (dash / "charon_overview_dashboard.json").write_text("{}\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fail_scrape(*_args, **_kwargs):
        raise AssertionError("refresh must not rewrite prometheus scrape jobs")

    monkeypatch.setattr("manage.charon_monitoring.ensure_charon_scrape", fail_scrape)
    monkeypatch.setattr(
        "manage.charon_monitoring.subprocess.run",
        lambda cmd, **kwargs: calls.append(list(cmd)),
    )
    monkeypatch.setattr(
        "manage.grafana.fetch_grafana_dashboard",
        lambda _url: b'{"title":"Charon"}',
    )
    first = refresh_charon_dashboards(dash, restart=True)
    assert first["dashboards"] == 1
    assert calls == [["sudo", "systemctl", "try-restart", "grafana-server"]]
    calls.clear()
    second = refresh_charon_dashboards(dash, restart=True)
    assert second["dashboards"] == 0
    assert calls == []
    assert ensure_charon_scrape is not None
