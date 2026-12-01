"""Tests for manage.ssv_monitoring Prometheus scrape + dashboard helpers."""

from pathlib import Path
from unittest.mock import patch

from manage.ssv_monitoring import (
    SSV_SCRAPE_JOB,
    ensure_ssv_scrape,
    has_ssv_scrape,
    provision_ssv_dashboard,
    provision_ssv_monitoring,
    ssv_scrape_job,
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
"""


def test_has_ssv_scrape_detects_job():
    assert has_ssv_scrape(_BASE_YML) is False
    assert has_ssv_scrape(_BASE_YML + SSV_SCRAPE_JOB) is True
    assert has_ssv_scrape('job_name: "ssv"') is True


def test_ssv_scrape_job_includes_pod_relabel():
    job = ssv_scrape_job(15000)
    assert "job_name: 'ssv'" in job
    assert "127.0.0.1:15000" in job
    assert "target_label: pod" in job
    assert "replacement: ssv-node" in job
    assert "metrics_path: /metrics" in job


def test_ensure_ssv_scrape_appends_once(tmp_path: Path):
    yml = tmp_path / "prometheus.yml"
    yml.write_text(_BASE_YML, encoding="utf-8")

    assert ensure_ssv_scrape(yml, metrics_port=15000) is True
    text = yml.read_text(encoding="utf-8")
    assert "job_name: 'ssv'" in text
    assert "127.0.0.1:15000" in text
    assert "target_label: pod" in text

    assert ensure_ssv_scrape(yml, metrics_port=15000) is False
    assert yml.read_text(encoding="utf-8").count("job_name: 'ssv'") == 1


def test_ensure_ssv_scrape_updates_port(tmp_path: Path):
    yml = tmp_path / "prometheus.yml"
    yml.write_text(_BASE_YML + ssv_scrape_job(15000), encoding="utf-8")
    assert ensure_ssv_scrape(yml, metrics_port=15001) is True
    assert "127.0.0.1:15001" in yml.read_text(encoding="utf-8")


def test_ensure_ssv_scrape_missing_file(tmp_path: Path):
    assert ensure_ssv_scrape(tmp_path / "missing.yml") is False


def test_provision_ssv_monitoring_noop_without_prometheus(tmp_path: Path):
    # Use paths whose parents do not exist so Grafana provisioning is skipped.
    missing = tmp_path / "absent" / "missing.yml"
    results = provision_ssv_monitoring(
        prometheus_yml=missing,
        grafana_dashboards=tmp_path / "absent" / "dash",
        datasources_yml=tmp_path / "absent" / "ds.yml",
    )
    assert results == {"scrape": False, "dashboard": False, "datasource": False}


def test_provision_dashboard_writes_file(tmp_path: Path):
    import json

    dash_dir = tmp_path / "dashboards"
    payload = (
        b'{"uid":"ssv","title":"SSV Operational","templating":{"list":['
        b'{"name":"pod","query":"label_values(otel_scope_info,pod)"}]}}'
    )

    def _fake_fetch(url: str = "") -> bytes:
        return payload

    with patch("manage.grafana.fetch_grafana_dashboard", side_effect=_fake_fetch):
        assert provision_ssv_dashboard(dash_dir) is True
        data = json.loads((dash_dir / "ssv_operational.json").read_text(encoding="utf-8"))
        query = data["templating"]["list"][0]["query"]
        if isinstance(query, dict):
            query = query["query"]
        assert query == 'label_values(up{job="ssv"}, pod)'
        assert "otel_scope_info" not in (dash_dir / "ssv_operational.json").read_text(
            encoding="utf-8"
        )


def test_rewrite_ssv_dashboard_pod_variable_dict_query():
    from manage.ssv_monitoring import rewrite_ssv_dashboard_pod_variable

    dash = {
        "templating": {
            "list": [
                {
                    "name": "pod",
                    "query": {
                        "query": 'label_values(otel_scope_info{otel_scope_name=~"github.com/ssvlabs/.*"},pod)',
                        "refId": "PrometheusVariableQueryEditor-VariableQuery",
                    },
                }
            ]
        }
    }
    out = rewrite_ssv_dashboard_pod_variable(dash)
    assert out["templating"]["list"][0]["query"]["query"] == (
        'label_values(up{job="ssv"}, pod)'
    )


def test_refresh_ssv_selects_anchor_or_ssv_board(tmp_path: Path, monkeypatch):
    from manage.ssv_monitoring import refresh_ssv_dashboards

    dash = tmp_path / "dashboards"
    dash.mkdir()
    seen: list[str] = []

    def fake_fetch(url: str) -> bytes:
        seen.append(url)
        return b'{"title":"board","templating":{"list":[{"name":"pod","query":"label_values(otel_scope_info,pod)"}]}}'

    monkeypatch.setattr("manage.grafana.fetch_grafana_dashboard", fake_fetch)

    def fail_scrape(*_args, **_kwargs):
        raise AssertionError("refresh must not rewrite prometheus scrape jobs")

    monkeypatch.setattr("manage.ssv_monitoring.ensure_ssv_scrape", fail_scrape)

    anchor = refresh_ssv_dashboards(dash, client="anchor")
    assert anchor["client"] == "anchor"
    assert anchor["files"] == ["anchor_dash.json"]
    assert anchor["dashboards"] == 1
    assert "sigp/anchor" in seen[-1]
    assert (dash / "anchor_dash.json").is_file()
    assert not (dash / "ssv_operational.json").exists()
    anchor_text = (dash / "anchor_dash.json").read_text(encoding="utf-8")
    assert "otel_scope_info" in anchor_text

    ssv = refresh_ssv_dashboards(dash, client="ssv")
    assert ssv["client"] == "ssv"
    assert ssv["files"] == ["ssv_operational.json"]
    assert "ssvlabs/ssv-stack" in seen[-1]
    import json

    ssv_query = json.loads((dash / "ssv_operational.json").read_text(encoding="utf-8"))
    assert ssv_query["templating"]["list"][0]["query"] == 'label_values(up{job="ssv"}, pod)'
    assert "otel_scope_info" not in (dash / "ssv_operational.json").read_text(encoding="utf-8")


def test_refresh_ssv_html_keeps_existing_board(tmp_path: Path, monkeypatch, capsys):
    from manage.ssv_monitoring import refresh_ssv_dashboards

    dash = tmp_path / "dashboards"
    dash.mkdir()
    board = dash / "ssv_operational.json"
    original = '{"title":"working"}\n'
    board.write_text(original, encoding="utf-8")

    def html(_url: str) -> bytes:
        return b"<html>captive portal</html>"

    monkeypatch.setattr("manage.grafana.fetch_grafana_dashboard", html)
    result = refresh_ssv_dashboards(dash, client="ssv")
    assert result["dashboards"] == 0
    assert board.read_text(encoding="utf-8") == original
    assert "ssv_operational.json" in capsys.readouterr().err


def test_refresh_ssv_noop_when_monitoring_absent(tmp_path: Path, monkeypatch):
    from manage.ssv_monitoring import refresh_ssv_dashboards

    def fail_fetch(_url: str) -> bytes:
        raise AssertionError("must not download")

    monkeypatch.setattr("manage.grafana.fetch_grafana_dashboard", fail_fetch)
    result = refresh_ssv_dashboards(tmp_path / "missing", client="anchor")
    assert result["skipped"] == "monitoring-absent"
    assert result["dashboards"] == 0
    assert result["files"] == []
