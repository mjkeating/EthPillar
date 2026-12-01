"""Tests for manage.client_monitoring scrape jobs and dashboard rewrites."""

import json
from pathlib import Path

import pytest

from manage.client_monitoring import (
    DashboardSpec,
    TemplatePin,
    _refresh_message,
    detect_clients,
    ensure_client_scrapes,
    main,
    metrics_port_from_unit,
    provision_client_dashboards,
    provision_client_monitoring,
    refresh_client_dashboards,
    remove_obsolete_dashboards,
    rewrite_dashboard,
    scrape_job_yaml,
    upsert_client_scrapes,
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

_GETH_UNIT = """\
[Service]
ExecStart=/usr/local/bin/geth --mainnet --metrics --http --pprof
"""

_LIGHTHOUSE_BN = """\
[Service]
ExecStart=/usr/local/bin/lighthouse bn --metrics --metrics-address=127.0.0.1 --metrics-port=8008
"""

_LIGHTHOUSE_VC = """\
[Service]
ExecStart=/usr/local/bin/lighthouse vc --metrics --metrics-port=8009
"""

_RETH_UNIT = """\
[Service]
ExecStart=/usr/local/bin/reth node --metrics 127.0.0.1:6060
"""

_ERIGON_UNIT = """\
[Service]
ExecStart=/usr/local/bin/erigon --metrics --private.api.addr=127.0.0.1:9091
"""

_NETHERMIND_UNIT = """\
[Service]
ExecStart=/usr/local/bin/nethermind/nethermind --Metrics.Enabled true --Metrics.ExposePort 6060
"""


def test_detect_geth_lighthouse_ports():
    found = detect_clients(_GETH_UNIT, _LIGHTHOUSE_BN, _LIGHTHOUSE_VC)
    jobs = [(client.job_name, port, client.metrics_path, client.instance) for client, port in found]
    assert jobs == [
        ("geth", 6060, "/debug/metrics/prometheus", "execution"),
        ("lighthouse", 8008, "/metrics", "consensus"),
        ("lighthouse_validator", 8009, "/metrics", "validator"),
    ]


def test_reth_and_nethermind_ports_do_not_cross_match():
    reth = detect_clients(_RETH_UNIT, None, None)
    assert reth[0][0].job_name == "reth"
    assert reth[0][1] == 6060
    nethermind = detect_clients(_NETHERMIND_UNIT, None, None)
    assert nethermind[0][0].job_name == "nethermind"
    assert nethermind[0][0].metrics_path == "/metrics"
    assert metrics_port_from_unit(_ERIGON_UNIT, 6060) == 6060


def test_upsert_appends_once_and_replaces_managed_block():
    clients = detect_clients(_GETH_UNIT, _LIGHTHOUSE_BN, None)
    updated, changed = upsert_client_scrapes(_BASE_YML, clients)
    assert changed is True
    assert "job_name: 'geth'" in updated
    assert "metrics_path: /debug/metrics/prometheus" in updated
    assert "instance: execution" in updated
    assert "job_name: 'lighthouse'" in updated
    assert "instance: consensus" in updated
    assert updated.count("job_name: 'geth'") == 1

    again, changed_again = upsert_client_scrapes(updated, clients)
    assert changed_again is False
    assert again.count("BEGIN ethpillar client scrape jobs") == 1

    geth_only = detect_clients(_GETH_UNIT, None, None)
    replaced, changed_replaced = upsert_client_scrapes(updated, geth_only)
    assert changed_replaced is True
    assert "job_name: 'lighthouse'" not in replaced
    assert "job_name: 'ethereum-metrics-exporter'" in replaced


def test_upsert_keeps_hand_edited_job_outside_block():
    custom = _BASE_YML + "   - job_name: 'geth'\n     static_configs:\n       - targets: ['localhost:6061']\n"
    clients = detect_clients(_GETH_UNIT, None, None)
    updated, _changed = upsert_client_scrapes(custom, clients)
    assert updated.count("job_name: 'geth'") == 1
    assert "localhost:6061" in updated
    assert "BEGIN ethpillar client scrape jobs" in updated


def test_ensure_client_scrapes_writes_file(tmp_path: Path):
    yml = tmp_path / "prometheus.yml"
    yml.write_text(_BASE_YML, encoding="utf-8")
    clients = detect_clients(_GETH_UNIT, None, None)
    assert ensure_client_scrapes(yml, clients) is True
    assert ensure_client_scrapes(yml, clients) is False
    assert "localhost:6060" in yml.read_text(encoding="utf-8")


def test_rewrite_dashboard_datasource_and_lodestar():
    spec = DashboardSpec(
        filename="lodestar_summary.json",
        title="Lodestar Dashboard",
        lodestar_instances=True,
        instance_label="execution",
    )
    payload = {
        "title": "old",
        "templating": {"list": [{}, {}, {}, {"query": "job"}, {"query": "job"}]},
        "panels": [{"datasource": "${DS_PROMETHEUS}", "expr": "${VAR_INSTANCE_LABEL}"}],
    }
    rewritten = rewrite_dashboard(payload, spec)
    assert rewritten["title"] == "Lodestar Dashboard"
    assert rewritten["panels"][0]["datasource"] == "Prometheus"
    assert rewritten["panels"][0]["expr"] == "execution"
    assert rewritten["templating"]["list"][3]["query"] == "consensus"
    assert rewritten["templating"]["list"][4]["query"] == "validator"


def test_rewrite_pins_ethrex_job_and_grandine_instance():
    ethrex = rewrite_dashboard(
        {
            "templating": {
                "list": [
                    {
                        "name": "job",
                        "current": {"text": "ethrex L1", "value": "ethrex L1"},
                        "query": {"query": "label_values(up, job)"},
                    },
                    {
                        "multi": True,
                        "name": "instance",
                        "regex": "/^(?<text>[^:]+)/",
                        "definition": "label_values(eth_con_spec_config_name,instance)",
                        "query": {"query": "label_values(eth_con_spec_config_name,instance)"},
                    },
                ]
            }
        },
        DashboardSpec(
            filename="ethrex_l1_perf.json",
            template_pins=(
                TemplatePin(name="job", current="ethrex"),
                TemplatePin(
                    name="instance",
                    current="execution",
                    query='label_values(up{job="ethrex"},instance)',
                    clear_regex=True,
                ),
            ),
        ),
    )
    job, instance = ethrex["templating"]["list"]
    assert job["current"]["value"] == "ethrex"
    assert instance["current"]["value"] == ["execution"]
    assert instance["query"]["query"] == 'label_values(up{job="ethrex"},instance)'
    assert instance["regex"] == ""

    grandine = rewrite_dashboard(
        {
            "templating": {
                "list": [
                    {
                        "multi": True,
                        "name": "Instance",
                        "current": {"text": ["0.0.0.0:5061"], "value": ["0.0.0.0:5061"]},
                    }
                ]
            }
        },
        DashboardSpec(
            filename="grandine_dashboard.json",
            template_pins=(TemplatePin(name="Instance", current="consensus"),),
        ),
    )
    assert grandine["templating"]["list"][0]["current"]["value"] == ["consensus"]


def test_prysm_jobs_match_upstream_dashboards():
    beacon = detect_clients(None, "ExecStart=/usr/local/bin/prysm-beacon-chain --monitoring-port=8080\n", None)
    validator = detect_clients(None, None, "ExecStart=/usr/local/bin/prysm-validator --monitoring-port=8081\n")
    assert beacon[0][0].job_name == "beacon"
    assert beacon[0][1] == 8080
    board = beacon[0][0].dashboards[0]
    assert board.filename == "prysm_beacon_node.json"
    assert board.title == "Prysm Beacon Node"
    assert "OffchainLabs/prysm-documentation/c0d5c52d9a917f77d46c12ed8d98c2bee9fda078/" in board.url
    assert board.url.endswith("static/assets/grafana-dashboards/beacon_node.json")
    assert validator[0][0].job_name == "validator"
    assert validator[0][1] == 8081
    assert validator[0][0].dashboards == ()

    old = _BASE_YML + (
        "# BEGIN ethpillar client scrape jobs\n"
        "   - job_name: 'beacon node'\n"
        "     metrics_path: /metrics\n"
        "     static_configs:\n"
        "       - targets: ['localhost:8080']\n"
        "         labels:\n"
        "           instance: consensus\n"
        "# END ethpillar client scrape jobs\n"
    )
    updated, changed = upsert_client_scrapes(old, beacon)
    assert changed is True
    assert "job_name: 'beacon node'" not in updated
    assert "job_name: 'beacon'" in updated
    assert "localhost:8080" in updated


def test_nimbus_scrape_adds_container_label():
    found = detect_clients(None, "ExecStart=/usr/local/bin/nimbus_beacon_node --metrics-port=8008\n", None)
    yaml = scrape_job_yaml(found[0][0], found[0][1])
    assert "job_name: 'nimbus'" in yaml
    assert "container: nimbus" in yaml
    assert "instance: consensus" in yaml


def test_rewrite_strips_nethermind_cluster_matchers():
    rewritten = rewrite_dashboard(
        {
            "expr": 'nethermind_sync{Instance=~"$enode",Network=~"$network"}',
            "spec": {
                "variables": [
                    {
                        "pluginId": "prometheus",
                        "current": {"text": "Prometheus", "value": "prometheus_ds"},
                    }
                ]
            },
        },
        DashboardSpec(
            filename="nethermind_dashboard.json",
            strip_label_matchers=("Instance", "Network"),
            prometheus_datasource_uid="prometheus",
        ),
    )
    assert rewritten["expr"] == "nethermind_sync{}"
    assert rewritten["spec"]["variables"][0]["current"]["value"] == "prometheus"


def test_rewrite_dashboard_v2_sets_spec_title():
    rewritten = rewrite_dashboard(
        {
            "apiVersion": "dashboard.grafana.app/v2",
            "kind": "Dashboard",
            "metadata": {"name": "prysm-beacon-node"},
            "spec": {"title": "Beacon node"},
        },
        DashboardSpec(filename="prysm_beacon_node.json", title="Prysm Beacon Node"),
    )
    assert rewritten["spec"]["title"] == "Prysm Beacon Node"
    assert "title" not in rewritten


def test_rewrite_dashboard_classic_title_leaves_spec_alone():
    rewritten = rewrite_dashboard(
        {"title": "old", "spec": {"title": "inner"}},
        DashboardSpec(filename="geth_dashboard.json", title="Geth Dashboard"),
    )
    assert rewritten["title"] == "Geth Dashboard"
    assert rewritten["spec"]["title"] == "inner"


def test_remove_obsolete_prysm_dashboards(tmp_path: Path):
    (tmp_path / "prysm_small.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "prysm_big.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "geth_dashboard.json").write_text("{}\n", encoding="utf-8")
    assert remove_obsolete_dashboards(tmp_path, keep=("prysm_small.json",)) == ("prysm_big.json",)
    assert (tmp_path / "prysm_small.json").is_file()
    assert not (tmp_path / "prysm_big.json").exists()
    assert remove_obsolete_dashboards(tmp_path) == ("prysm_small.json",)
    assert not (tmp_path / "prysm_small.json").exists()
    assert (tmp_path / "geth_dashboard.json").is_file()
    assert remove_obsolete_dashboards(tmp_path) == ()


def test_provision_prysm_dashboard_replaces_obsolete_files(tmp_path: Path, monkeypatch):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    (dash / "prysm_small.json").write_text("{}\n", encoding="utf-8")
    (dash / "prysm_big.json").write_text("{}\n", encoding="utf-8")
    (dash / "geth_dashboard.json").write_text("{}\n", encoding="utf-8")
    seen = {}

    def fake_fetch(url: str) -> bytes:
        seen["url"] = url
        return json.dumps(
            {
                "apiVersion": "dashboard.grafana.app/v2",
                "kind": "Dashboard",
                "metadata": {"name": "prysm-beacon-node"},
                "spec": {"title": "Beacon node"},
            }
        ).encode("utf-8")

    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", fake_fetch)
    clients = detect_clients(None, "ExecStart=/usr/local/bin/prysm-beacon-chain --monitoring-port=8080\n", None)
    written, removed = provision_client_dashboards(dash, clients)
    assert written == 1
    assert removed == ("prysm_small.json", "prysm_big.json")
    assert seen["url"].endswith("static/assets/grafana-dashboards/beacon_node.json")
    payload = json.loads((dash / "prysm_beacon_node.json").read_text(encoding="utf-8"))
    assert payload["spec"]["title"] == "Prysm Beacon Node"
    assert "title" not in payload
    assert not (dash / "prysm_small.json").exists()
    assert not (dash / "prysm_big.json").exists()
    assert (dash / "geth_dashboard.json").is_file()


def test_provision_prysm_validator_only_removes_obsolete_dashboards(tmp_path: Path, monkeypatch):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    (dash / "prysm_small.json").write_text("{}\n", encoding="utf-8")
    (dash / "prysm_big.json").write_text("{}\n", encoding="utf-8")

    def fail_download(url: str) -> None:
        raise AssertionError(f"validator client should not download a dashboard ({url})")

    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", fail_download)
    clients = detect_clients(None, None, "ExecStart=/usr/local/bin/prysm-validator --monitoring-port=8081\n")
    written, removed = provision_client_dashboards(dash, clients)
    assert written == 0
    assert removed == ("prysm_small.json", "prysm_big.json")
    assert list(dash.iterdir()) == []


# Clients the three update scripts actually replace. Empty filenames mean the
# catalog client is detected but ships no Grafana board (refresh is a no-op).
_UPDATED_CLIENTS = [
    ("execution", "ExecStart=/usr/local/bin/nethermind/nethermind\n", "nethermind", ("nethermind_dashboard.json",)),
    ("execution", "ExecStart=/usr/local/bin/besu/bin/besu\n", "besu", ("besu_dashboard.json",)),
    ("execution", "ExecStart=/usr/local/bin/erigon\n", "erigon", ("erigon_dashboard.json",)),
    ("execution", "ExecStart=/usr/local/bin/geth\n", "geth", ("geth_dashboard.json",)),
    ("execution", "ExecStart=/usr/local/bin/reth node\n", "reth", ("reth_dashboard.json",)),
    ("execution", "ExecStart=/usr/local/bin/ethrex\n", "ethrex", ("ethrex_l1_perf.json",)),
    (
        "consensus",
        "ExecStart=/usr/local/bin/lighthouse bn\n",
        "lighthouse-bn",
        ("lighthouse_summary.json", "lighthouse_validator_monitor.json"),
    ),
    ("consensus", "ExecStart=/usr/local/bin/lodestar beacon\n", "lodestar-bn", ("lodestar_summary.json",)),
    ("consensus", "ExecStart=/usr/local/bin/teku/bin/teku\n", "teku-bn", ("teku_overview.json",)),
    ("consensus", "ExecStart=/usr/local/bin/nimbus_beacon_node\n", "nimbus-bn", ("nimbus_dashboard.json",)),
    ("consensus", "ExecStart=/usr/local/bin/prysm-beacon-chain\n", "prysm-bn", ("prysm_beacon_node.json",)),
    ("consensus", "ExecStart=/usr/local/bin/grandine\n", "grandine", ("grandine_dashboard.json",)),
    ("validator", "ExecStart=/usr/local/bin/lighthouse vc\n", "lighthouse-vc", ("lighthouse_validator_client.json",)),
    ("validator", "ExecStart=/usr/local/bin/lodestar validator\n", "lodestar-vc", ("lodestar_summary.json",)),
    ("validator", "ExecStart=/usr/local/bin/teku/bin/teku vc\n", "teku-vc", ()),
    ("validator", "ExecStart=/usr/local/bin/nimbus_validator_client\n", "nimbus-vc", ()),
    ("validator", "ExecStart=/usr/local/bin/prysm-validator\n", "prysm-vc", ()),
]


def _patch_dashboard_download(monkeypatch, seen):
    """Record dashboard downloads and skip the network."""

    def fake_rev(dashboard_id: int) -> str:
        return f"https://grafana.example/{int(dashboard_id)}"

    def fake_fetch(url: str) -> bytes:
        seen.append(url)
        return json.dumps(
            {
                "title": "upstream",
                "panels": [{"datasource": "${DS_PROMETHEUS}", "expr": "up"}],
            }
        ).encode("utf-8")

    monkeypatch.setattr("manage.client_monitoring.grafana_download_url", fake_rev)
    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", fake_fetch)


def _role_units(tmp_path: Path, role: str, text: str):
    """Write *text* into the unit for *role* and return the three unit paths."""
    paths = {}
    for name in ("execution", "consensus", "validator"):
        path = tmp_path / f"{name}.service"
        if name == role:
            path.write_text(text, encoding="utf-8")
        paths[name] = path
    return paths


@pytest.mark.parametrize(
    ("role", "unit_text", "client_key", "filenames"),
    _UPDATED_CLIENTS,
    ids=[row[2] for row in _UPDATED_CLIENTS],
)
def test_refresh_writes_only_the_updated_clients_dashboards(
    tmp_path: Path, monkeypatch, role, unit_text, client_key, filenames
):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    keep = dash / "keep_me.json"
    keep.write_text('{"title":"keep"}\n', encoding="utf-8")
    obsolete = dash / "prysm_small.json"
    obsolete.write_text("{}\n", encoding="utf-8")
    seen = []
    _patch_dashboard_download(monkeypatch, seen)
    units = _role_units(tmp_path, role, unit_text)
    detected = detect_clients(
        unit_text if role == "execution" else None,
        unit_text if role == "consensus" else None,
        unit_text if role == "validator" else None,
    )
    assert detected[0][0].key == client_key
    assert tuple(spec.filename for spec in detected[0][0].dashboards) == filenames

    result = refresh_client_dashboards(
        role,
        grafana_dashboards=dash,
        execution_unit=units["execution"],
        consensus_unit=units["consensus"],
        validator_unit=units["validator"],
    )
    assert result["client"] == client_key
    assert tuple(result["files"]) == filenames
    assert result["removed"] == []
    assert keep.read_text(encoding="utf-8") == '{"title":"keep"}\n'
    assert obsolete.read_text(encoding="utf-8") == "{}\n"
    if not filenames:
        assert result["skipped"] == "no-dashboards"
        assert result["dashboards"] == 0
        assert seen == []
        return
    assert result["skipped"] == ""
    assert result["dashboards"] == len(filenames)
    expected_urls = [
        spec.url or f"https://grafana.example/{spec.grafana_id}"
        for spec in detected[0][0].dashboards
    ]
    assert seen == expected_urls
    for spec in detected[0][0].dashboards:
        payload = json.loads((dash / spec.filename).read_text(encoding="utf-8"))
        assert payload["panels"][0]["datasource"] == "Prometheus"
        if spec.title:
            assert payload["title"] == spec.title


def test_refresh_noop_when_monitoring_is_absent(tmp_path: Path, monkeypatch):
    unit = tmp_path / "execution.service"
    unit.write_text("ExecStart=/usr/local/bin/reth node\n", encoding="utf-8")

    def fail_download(url: str) -> None:
        raise AssertionError(f"must not download when monitoring is absent ({url})")

    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", fail_download)
    result = refresh_client_dashboards(
        "execution",
        grafana_dashboards=tmp_path / "missing-dashboards",
        execution_unit=unit,
    )
    assert result["skipped"] == "monitoring-absent"
    assert result["dashboards"] == 0
    assert result["client"] == ""


def test_refresh_noop_when_role_unit_has_no_client(tmp_path: Path, monkeypatch):
    dash = tmp_path / "dashboards"
    dash.mkdir()

    def fail_download(url: str) -> None:
        raise AssertionError(url)

    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", fail_download)
    unit = tmp_path / "consensus.service"
    result = refresh_client_dashboards("consensus", grafana_dashboards=dash, consensus_unit=unit)
    assert result["skipped"] == "no-client"
    assert result["dashboards"] == 0


def test_refresh_download_failure_warns_and_does_not_raise(tmp_path: Path, monkeypatch, capsys):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    keep = dash / "lighthouse_summary.json"
    keep.write_text('{"title":"installed"}\n', encoding="utf-8")
    unit = tmp_path / "consensus.service"
    unit.write_text("ExecStart=/usr/local/bin/lodestar beacon\n", encoding="utf-8")

    def fail_download(url: str) -> None:
        raise RuntimeError("network down")

    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", fail_download)
    calls = []
    monkeypatch.setattr(
        "manage.client_monitoring.subprocess.run",
        lambda cmd, **kwargs: calls.append(list(cmd)),
    )
    result = refresh_client_dashboards(
        "consensus",
        grafana_dashboards=dash,
        consensus_unit=unit,
        restart=True,
    )
    assert result["client"] == "lodestar-bn"
    assert result["dashboards"] == 0
    assert result["skipped"] == ""
    assert calls == []
    assert keep.read_text(encoding="utf-8") == '{"title":"installed"}\n'
    err = capsys.readouterr().err
    assert "Warning: client dashboard lodestar_summary.json failed: network down" in err


def test_refresh_permission_error_warns_and_does_not_raise(tmp_path: Path, monkeypatch, capsys):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    unit = tmp_path / "execution.service"
    unit.write_text("ExecStart=/usr/local/bin/nethermind/nethermind\n", encoding="utf-8")

    def fail_download(url: str) -> None:
        raise PermissionError("read-only provisioning dir")

    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", fail_download)
    result = refresh_client_dashboards("execution", grafana_dashboards=dash, execution_unit=unit)
    assert result["client"] == "nethermind"
    assert result["dashboards"] == 0
    assert "read-only provisioning dir" in capsys.readouterr().err


def test_refresh_does_not_rewrite_scrape_jobs(tmp_path: Path, monkeypatch):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    prom = tmp_path / "prometheus.yml"
    prom.write_text(_BASE_YML, encoding="utf-8")
    unit = tmp_path / "execution.service"
    unit.write_text("ExecStart=/usr/local/bin/ethrex\n", encoding="utf-8")

    def boom(*_args, **_kwargs):
        raise AssertionError("dashboard refresh must not rewrite prometheus scrape jobs")

    monkeypatch.setattr("manage.client_monitoring.ensure_client_scrapes", boom)
    _patch_dashboard_download(monkeypatch, [])
    result = refresh_client_dashboards("execution", grafana_dashboards=dash, execution_unit=unit)
    assert result["client"] == "ethrex"
    assert result["dashboards"] == 1
    assert prom.read_text(encoding="utf-8") == _BASE_YML


def test_refresh_restarts_grafana_only_after_a_dashboard_write(tmp_path: Path, monkeypatch):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    unit = tmp_path / "validator.service"
    unit.write_text("ExecStart=/usr/local/bin/lodestar validator\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        "manage.client_monitoring.subprocess.run",
        lambda cmd, **kwargs: calls.append(list(cmd)),
    )
    _patch_dashboard_download(monkeypatch, [])
    result = refresh_client_dashboards(
        "validator",
        grafana_dashboards=dash,
        validator_unit=unit,
        restart=True,
    )
    assert result["client"] == "lodestar-vc"
    assert result["files"] == ["lodestar_summary.json"]
    assert calls == [["sudo", "systemctl", "try-restart", "grafana-server"]]


def test_refresh_partial_download_keeps_written_boards(tmp_path: Path, monkeypatch, capsys):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    unit = tmp_path / "consensus.service"
    unit.write_text("ExecStart=/usr/local/bin/lighthouse bn\n", encoding="utf-8")

    def flaky(url: str) -> bytes:
        if url.endswith("ValidatorMonitor.json"):
            raise RuntimeError("second board failed")
        return json.dumps(
            {"title": "upstream", "panels": [{"datasource": "${DS_PROMETHEUS}"}]}
        ).encode("utf-8")

    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", flaky)
    result = refresh_client_dashboards("consensus", grafana_dashboards=dash, consensus_unit=unit)
    assert result["dashboards"] == 1
    assert result["files"] == ["lighthouse_summary.json", "lighthouse_validator_monitor.json"]
    assert (dash / "lighthouse_summary.json").is_file()
    assert not (dash / "lighthouse_validator_monitor.json").exists()
    assert "lighthouse_validator_monitor.json failed" in capsys.readouterr().err


def test_refresh_message_uses_operator_names():
    def line(role: str, client: str, filename: str) -> str:
        return _refresh_message(
            {
                "role": role,
                "client": client,
                "dashboards": 1,
                "files": [filename],
                "skipped": "",
            }
        )

    assert line("execution", "reth", "reth_dashboard.json") == (
        "Grafana: refreshed execution client Reth dashboard(s): reth_dashboard.json"
    )
    assert line("consensus", "lodestar-bn", "lodestar_summary.json") == (
        "Grafana: refreshed consensus client Lodestar dashboard(s): lodestar_summary.json"
    )
    assert line("validator", "lighthouse-vc", "lighthouse_validator_client.json") == (
        "Grafana: refreshed validator client Lighthouse dashboard(s): lighthouse_validator_client.json"
    )
    assert line("charon", "charon", "charon_overview_dashboard.json") == (
        "Grafana: refreshed Charon dashboard(s): charon_overview_dashboard.json"
    )
    assert line("ssv", "ssv", "ssv_operational.json") == (
        "Grafana: refreshed SSV dashboard(s): ssv_operational.json"
    )
    assert line("ssv", "anchor", "anchor_dash.json") == (
        "Grafana: refreshed Anchor dashboard(s): anchor_dash.json"
    )


def test_refresh_cli_prints_success_and_survives_failure(tmp_path: Path, monkeypatch, capsys):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    unit = tmp_path / "execution.service"
    unit.write_text("ExecStart=/usr/local/bin/reth node\n", encoding="utf-8")
    _patch_dashboard_download(monkeypatch, [])
    rc = main(
        [
            "refresh-dashboards",
            "--role",
            "execution",
            "--grafana-dashboards",
            str(dash),
            "--execution-unit",
            str(unit),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "Grafana: refreshed execution client Reth dashboard(s): reth_dashboard.json" in out

    def fail_download(url: str) -> None:
        raise RuntimeError("offline")

    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", fail_download)
    rc = main(
        [
            "refresh-dashboards",
            "--role",
            "execution",
            "--grafana-dashboards",
            str(dash),
            "--execution-unit",
            str(unit),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "reth_dashboard.json failed" in captured.err
    assert "Grafana: refreshed" not in captured.out


def test_refresh_cli_silent_when_monitoring_absent(tmp_path: Path, capsys):
    rc = main(
        [
            "refresh-dashboards",
            "--role",
            "validator",
            "--grafana-dashboards",
            str(tmp_path / "no-grafana"),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_refresh_unknown_role_raises(tmp_path: Path):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    with pytest.raises(ValueError, match="Unknown client role"):
        refresh_client_dashboards("mevboost", grafana_dashboards=dash)


def test_provision_client_monitoring_still_writes_every_detected_client(tmp_path: Path, monkeypatch):
    """Install-time provision still covers EL, CL, and VC together."""
    prom = tmp_path / "prometheus.yml"
    prom.write_text(_BASE_YML, encoding="utf-8")
    dash = tmp_path / "dashboards"
    dash.mkdir()
    (dash / "prysm_small.json").write_text("{}\n", encoding="utf-8")
    (dash / "prysm_big.json").write_text("{}\n", encoding="utf-8")
    units = {
        "execution": tmp_path / "execution.service",
        "consensus": tmp_path / "consensus.service",
        "validator": tmp_path / "validator.service",
    }
    units["execution"].write_text("ExecStart=/usr/local/bin/reth node\n", encoding="utf-8")
    units["consensus"].write_text("ExecStart=/usr/local/bin/lighthouse bn\n", encoding="utf-8")
    units["validator"].write_text("ExecStart=/usr/local/bin/lodestar validator\n", encoding="utf-8")
    seen = []
    _patch_dashboard_download(monkeypatch, seen)
    result = provision_client_monitoring(
        prometheus_yml=prom,
        grafana_dashboards=dash,
        execution_unit=units["execution"],
        consensus_unit=units["consensus"],
        validator_unit=units["validator"],
        restart=False,
    )
    assert result["scrape"] is True
    assert result["clients"] == ["reth", "lighthouse", "lodestar_validator"]
    assert result["dashboards"] == 4
    assert result["removed"] == ["prysm_small.json", "prysm_big.json"]
    found = detect_clients(
        units["execution"].read_text(encoding="utf-8"),
        units["consensus"].read_text(encoding="utf-8"),
        units["validator"].read_text(encoding="utf-8"),
    )
    assert seen == [spec.url for client, _port in found for spec in client.dashboards]
    assert [spec.filename for client, _port in found for spec in client.dashboards] == [
        "reth_dashboard.json",
        "lighthouse_summary.json",
        "lighthouse_validator_monitor.json",
        "lodestar_summary.json",
    ]
    text = prom.read_text(encoding="utf-8")
    assert "job_name: 'ethereum-metrics-exporter'" in text
    assert "job_name: 'reth'" in text
    assert "job_name: 'lighthouse'" in text
    assert "job_name: 'lodestar_validator'" in text
    assert not (dash / "prysm_small.json").exists()
    assert (dash / "lodestar_summary.json").is_file()


def test_html_dashboard_body_leaves_existing_board(tmp_path: Path, monkeypatch, capsys):
    """A captive-portal HTML 200 must not replace a working dashboard file."""
    dash = tmp_path / "dashboards"
    dash.mkdir()
    board = dash / "reth_dashboard.json"
    original = '{"title":"working-board"}\n'
    board.write_text(original, encoding="utf-8")

    def html(_url: str) -> bytes:
        return b"<html><title>login</title>captive portal</html>"

    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", html)
    clients = detect_clients("ExecStart=/usr/local/bin/reth node\n", None, None)
    written, removed = provision_client_dashboards(dash, clients, cleanup_obsolete=False)
    assert written == 0
    assert removed == ()
    assert board.read_text(encoding="utf-8") == original
    err = capsys.readouterr().err
    assert "Warning: client dashboard reth_dashboard.json failed:" in err
    assert not (dash / "reth_dashboard.json.tmp").exists()


def test_refresh_skips_restart_when_dashboard_bytes_match(tmp_path: Path, monkeypatch):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    unit = tmp_path / "execution.service"
    unit.write_text("ExecStart=/usr/local/bin/reth node\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        "manage.client_monitoring.subprocess.run",
        lambda cmd, **kwargs: calls.append(list(cmd)),
    )
    _patch_dashboard_download(monkeypatch, [])
    first = refresh_client_dashboards(
        "execution",
        grafana_dashboards=dash,
        execution_unit=unit,
        restart=True,
    )
    assert first["dashboards"] == 1
    assert calls == [["sudo", "systemctl", "try-restart", "grafana-server"]]
    written = (dash / "reth_dashboard.json").read_text(encoding="utf-8")
    calls.clear()
    second = refresh_client_dashboards(
        "execution",
        grafana_dashboards=dash,
        execution_unit=unit,
        restart=True,
    )
    assert second["dashboards"] == 0
    assert calls == []
    assert (dash / "reth_dashboard.json").read_text(encoding="utf-8") == written


def test_shared_lighthouse_refresh_restarts_grafana_once(tmp_path: Path, monkeypatch, capsys):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    consensus = tmp_path / "consensus.service"
    validator = tmp_path / "validator.service"
    consensus.write_text("ExecStart=/usr/local/bin/lighthouse bn\n", encoding="utf-8")
    validator.write_text("ExecStart=/usr/local/bin/lighthouse vc\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        "manage.client_monitoring.subprocess.run",
        lambda cmd, **kwargs: calls.append(list(cmd)),
    )
    _patch_dashboard_download(monkeypatch, [])
    rc = main(
        [
            "refresh-dashboards",
            "--role",
            "consensus",
            "--role",
            "validator",
            "--grafana-dashboards",
            str(dash),
            "--consensus-unit",
            str(consensus),
            "--validator-unit",
            str(validator),
            "--restart",
        ]
    )
    assert rc == 0
    assert (dash / "lighthouse_summary.json").is_file()
    assert (dash / "lighthouse_validator_monitor.json").is_file()
    assert (dash / "lighthouse_validator_client.json").is_file()
    assert calls == [["sudo", "systemctl", "try-restart", "grafana-server"]]
    out = capsys.readouterr().out
    assert "Grafana: refreshed consensus client Lighthouse dashboard(s):" in out
    assert "Grafana: refreshed validator client Lighthouse dashboard(s): lighthouse_validator_client.json" in out


def test_shared_lodestar_refresh_writes_one_board_and_restarts_once(tmp_path: Path, monkeypatch):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    consensus = tmp_path / "consensus.service"
    validator = tmp_path / "validator.service"
    consensus.write_text("ExecStart=/usr/local/bin/lodestar beacon\n", encoding="utf-8")
    validator.write_text("ExecStart=/usr/local/bin/lodestar validator\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        "manage.client_monitoring.subprocess.run",
        lambda cmd, **kwargs: calls.append(list(cmd)),
    )
    _patch_dashboard_download(monkeypatch, [])
    args = [
        "refresh-dashboards",
        "--role",
        "consensus",
        "--role",
        "validator",
        "--grafana-dashboards",
        str(dash),
        "--consensus-unit",
        str(consensus),
        "--validator-unit",
        str(validator),
        "--restart",
    ]
    assert main(args) == 0
    assert calls == [["sudo", "systemctl", "try-restart", "grafana-server"]]
    assert (dash / "lodestar_summary.json").is_file()
    assert not (dash / "lighthouse_validator_client.json").exists()
    calls.clear()
    assert main(args) == 0
    assert calls == []


def test_lodestar_bn_and_vc_warn_once_for_a_shared_dashboard(tmp_path: Path, monkeypatch, capsys):
    dash = tmp_path / "dashboards"
    dash.mkdir()
    consensus = tmp_path / "consensus.service"
    validator = tmp_path / "validator.service"
    consensus.write_text("ExecStart=/usr/local/bin/lodestar beacon\n", encoding="utf-8")
    validator.write_text("ExecStart=/usr/local/bin/lodestar validator\n", encoding="utf-8")
    seen = []

    def blocked(url: str) -> bytes:
        seen.append(url)
        raise RuntimeError("blocked")

    monkeypatch.setattr("manage.client_monitoring.fetch_grafana_dashboard", blocked)
    rc = main(
        [
            "refresh-dashboards",
            "--role",
            "consensus",
            "--role",
            "validator",
            "--grafana-dashboards",
            str(dash),
            "--consensus-unit",
            str(consensus),
            "--validator-unit",
            str(validator),
        ]
    )
    assert rc == 0
    assert len(seen) == 1
    assert seen[0].endswith("lodestar_summary.json")
    assert capsys.readouterr().err.count("lodestar_summary.json") == 1
