#!/usr/bin/env bats
#
# Dashboard refresh hooked into execution, consensus, and validator updates.
#

setup() {
  cd "$BATS_TEST_DIRNAME/.."
  # shellcheck disable=SC1091
  source "$BATS_TEST_DIRNAME/../functions.sh"
  export ETHPILLAR_PROMETHEUS_YML="$BATS_TEST_TMPDIR/prometheus.yml"
  export ETHPILLAR_GRAFANA_DASHBOARDS="$BATS_TEST_TMPDIR/no-such-dashboards"
  export REFRESH_MARKER="$BATS_TEST_TMPDIR/python-called"
  rm -f "$REFRESH_MARKER"
}

_updated_flags_in_update_client() {
  awk '
    /^function updateClient/ { in_fn=1 }
    in_fn && /^}/ { exit }
    in_fn && $0 ~ /_updated=1/ { n++ }
    END { print n+0 }
  ' "$1"
}

@test "update scripts refresh dashboards once per client they replace" {
  [ "$(_updated_flags_in_update_client update_execution.sh)" -eq 6 ]
  [ "$(_updated_flags_in_update_client update_consensus.sh)" -eq 6 ]
  [ "$(_updated_flags_in_update_client update_validator.sh)" -eq 5 ]
  grep -Fq 'refreshClientDashboards execution' update_execution.sh
  grep -Fq 'refreshClientDashboards consensus validator' update_consensus.sh
  grep -Fq 'refreshClientDashboards consensus' update_consensus.sh
  grep -Fq 'consensusUpdateReplacesValidatorBinary' update_consensus.sh
  grep -Fq 'refreshClientDashboards validator' update_validator.sh
  # Integrated Grandine has no validator.service board; the consensus updater
  # refreshes grandine_dashboard.json.
  grep -Fq 'exec bash "$BASE_DIR/update_consensus.sh"' update_validator.sh
}

@test "refreshClientDashboards is a no-op when monitoring is not installed" {
  cat > "$BATS_TEST_TMPDIR/python3" <<EOF
#!/bin/bash
echo called > "$REFRESH_MARKER"
exit 99
EOF
  chmod +x "$BATS_TEST_TMPDIR/python3"
  export ETHPILLAR_PYTHON="$BATS_TEST_TMPDIR/python3"
  run refreshClientDashboards execution
  [ "$status" -eq 0 ]
  [ ! -f "$REFRESH_MARKER" ]
  [ -z "$output" ]
}

@test "refreshClientDashboards asks for the updated role and still succeeds if python fails" {
  mkdir -p "$BATS_TEST_TMPDIR/dashboards"
  export ETHPILLAR_GRAFANA_DASHBOARDS="$BATS_TEST_TMPDIR/dashboards"
  export EXEC_SERVICE_FILE="$BATS_TEST_TMPDIR/execution.service"
  export CONSENSUS_SERVICE_FILE="$BATS_TEST_TMPDIR/consensus.service"
  export VALIDATOR_SERVICE_FILE="$BATS_TEST_TMPDIR/validator.service"
  echo 'ExecStart=/usr/local/bin/reth' > "$EXEC_SERVICE_FILE"
  cat > "$BATS_TEST_TMPDIR/python3" <<EOF
#!/bin/bash
printf '%s\n' "\$@" > "$REFRESH_MARKER"
echo "Warning: client dashboard reth_dashboard.json failed: offline" >&2
exit 1
EOF
  chmod +x "$BATS_TEST_TMPDIR/python3"
  export ETHPILLAR_PYTHON="$BATS_TEST_TMPDIR/python3"
  run refreshClientDashboards execution
  [ "$status" -eq 0 ]
  grep -Fq -- '-m' "$REFRESH_MARKER"
  grep -Fq 'manage.client_monitoring' "$REFRESH_MARKER"
  grep -Fq 'refresh-dashboards' "$REFRESH_MARKER"
  grep -Fq -- '--role' "$REFRESH_MARKER"
  grep -Fq 'execution' "$REFRESH_MARKER"
  grep -Fq -- '--restart' "$REFRESH_MARKER"
  grep -Fq -- '--grafana-dashboards' "$REFRESH_MARKER"
  grep -Fq "$ETHPILLAR_GRAFANA_DASHBOARDS" "$REFRESH_MARKER"
  grep -Fq "$EXEC_SERVICE_FILE" "$REFRESH_MARKER"
  [[ "$output" == *"reth_dashboard.json failed"* ]]
}

@test "consensus update refreshes the validator only when they share a binary" {
  run consensusUpdateReplacesValidatorBinary Lighthouse Lighthouse
  [ "$status" -eq 0 ]
  run consensusUpdateReplacesValidatorBinary Lodestar lodestar
  [ "$status" -eq 0 ]
  run consensusUpdateReplacesValidatorBinary Teku Teku
  [ "$status" -eq 0 ]
  run consensusUpdateReplacesValidatorBinary Lighthouse Lodestar
  [ "$status" -ne 0 ]
  run consensusUpdateReplacesValidatorBinary Nimbus Nimbus
  [ "$status" -ne 0 ]
  run consensusUpdateReplacesValidatorBinary Prysm Prysm
  [ "$status" -ne 0 ]
  run consensusUpdateReplacesValidatorBinary Grandine Grandine
  [ "$status" -ne 0 ]
  run consensusUpdateReplacesValidatorBinary Lighthouse ""
  [ "$status" -ne 0 ]

  export CLIENT=Lighthouse
  export VALIDATOR_SERVICE_FILE="$BATS_TEST_TMPDIR/validator.service"
  printf '%s\n' 'Description=Lighthouse Validator Client' > "$VALIDATOR_SERVICE_FILE"
  run consensusUpdateReplacesValidatorBinary
  [ "$status" -eq 0 ]
  export CLIENT=Nimbus
  printf '%s\n' 'Description=Nimbus Validator Client' > "$VALIDATOR_SERVICE_FILE"
  run consensusUpdateReplacesValidatorBinary
  [ "$status" -ne 0 ]
}

@test "refreshClientDashboards forwards every role before one grafana restart" {
  mkdir -p "$BATS_TEST_TMPDIR/dashboards"
  export ETHPILLAR_GRAFANA_DASHBOARDS="$BATS_TEST_TMPDIR/dashboards"
  cat > "$BATS_TEST_TMPDIR/python3" <<EOF
#!/bin/bash
printf '%s\n' "\$@" > "$REFRESH_MARKER"
exit 0
EOF
  chmod +x "$BATS_TEST_TMPDIR/python3"
  export ETHPILLAR_PYTHON="$BATS_TEST_TMPDIR/python3"
  run refreshClientDashboards consensus validator
  [ "$status" -eq 0 ]
  [ "$(grep -c -- '--restart' "$REFRESH_MARKER")" -eq 1 ]
  [ "$(grep -c -- '--role' "$REFRESH_MARKER")" -eq 2 ]
  roles=$(awk '$0=="--role"{getline; print}' "$REFRESH_MARKER")
  [ "$roles" = $'consensus\nvalidator' ]
}

@test "refreshClientDashboards charon and ssv no-op when monitoring is off" {
  cat > "$BATS_TEST_TMPDIR/python3" <<EOF
#!/bin/bash
echo called > "$REFRESH_MARKER"
exit 99
EOF
  chmod +x "$BATS_TEST_TMPDIR/python3"
  export ETHPILLAR_PYTHON="$BATS_TEST_TMPDIR/python3"
  run refreshClientDashboards charon
  [ "$status" -eq 0 ]
  [ ! -f "$REFRESH_MARKER" ]
  run refreshClientDashboards ssv
  [ "$status" -eq 0 ]
  [ ! -f "$REFRESH_MARKER" ]
}

@test "charon and ssv updates refresh dashboards only after a successful node replace" {
  grep -Fq 'refreshClientDashboards charon' update_charon.sh
  grep -Fq 'return "$_rc"' update_charon.sh
  awk '
    /^function updateClient/ { in_fn=1 }
    in_fn && /^}/ { exit }
    in_fn && /refreshClientDashboards charon/ { refresh=NR }
    in_fn && /return "\$_rc"/ { ret=NR }
    END { exit (refresh && ret && refresh < ret) ? 0 : 1 }
  ' update_charon.sh
  grep -Fq 'if [[ "$_node_updated" -eq 1 ]]; then' update_ssv.sh
  grep -Fq 'refreshClientDashboards ssv' update_ssv.sh
  # Flag is set only in the Anchor download and Go build arms, not the
  # already-latest skip or the ssv-dkg block. Refresh is that one guarded call.
  awk '
    /^function updateClient/ { in_fn=1 }
    in_fn && /^}/ { exit }
    in_fn && /_node_updated=1/ { sets++ }
    in_fn && /refreshClientDashboards ssv/ { calls++ }
    END { exit (sets == 2 && calls == 1) ? 0 : 1 }
  ' update_ssv.sh
}

@test "ethrex update records systemctl start status before cleanup" {
  awk '
    /^function updateClient/ { in_fn=1 }
    in_fn && /^}/ { exit }
    in_fn && $0 ~ /^[[:space:]]*Ethrex\)/ { in_arm=1 }
    in_arm && /sudo systemctl start execution/ { start=NR; next }
    in_arm && start && !rc && $0 ~ /_rc=\$\?/ { rc=NR; next }
    in_arm && $0 ~ /rm -f "\$FILENAME"/ { rm=NR }
    in_arm && /^[[:space:]]*;;/ { exit }
    END { exit (start && rc == start + 1 && rm > rc) ? 0 : 1 }
  ' update_execution.sh
}
