#!/bin/bash

# Author: coincashew.eth | coincashew.com
# License: GNU GPL
# Source: https://github.com/coincashew/ethpillar
# Description: Update validator client binary (separate VC or Grandine integrated)
#
# Made for home and solo stakers 🏠🥩

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "$SCRIPT_DIR/functions.sh" ]]; then
    BASE_DIR="$SCRIPT_DIR"
else
    BASE_DIR="$HOME/git/ethpillar"
fi

__OTHERTAG=""

# shellcheck disable=SC1091
source "$BASE_DIR"/functions.sh

_platform=$(get_platform)
_arch=$(get_arch)

VALIDATOR_SVC="${VALIDATOR_SERVICE_FILE:-/etc/systemd/system/validator.service}"

# Grandine integrated VC runs inside consensus.service — reuse BN updater.
_validator_mode=$(getValidatorMode)
if [[ "$_validator_mode" == "integrated_grandine" ]]; then
    exec bash "$BASE_DIR/update_consensus.sh" "$@"
fi

if [[ "$_validator_mode" == "none" ]]; then
    if command -v whiptail >/dev/null 2>&1 && [[ -t 1 ]]; then
        whiptail --title "No Validator Client" --msgbox "No validator client is installed on this node." 8 78
    fi
    error "❌ No validator client installed."
fi

function selectCustomTag(){
    case $CLIENT in
      Lighthouse) _repo="sigp/lighthouse" ;;
      Lodestar)   _repo="ChainSafe/lodestar" ;;
      Teku)       _repo="ConsenSys/teku" ;;
      Nimbus)     _repo="status-im/nimbus-eth2" ;;
      Prysm)      _repo="OffchainLabs/prysm" ;;
      *)
        error "❌ Unsupported or unknown validator client '$CLIENT'."
        ;;
    esac
    local _listTags _tag
    _listTags=$(github_curl "https://api.github.com/repos/${_repo}/tags" | jq -r '.[].name' | sort -hr)
    if [ -z "$_listTags" ]; then
        error "❌ Could not retrieve tags for ${_repo}. Try again later."
    fi
    info "ℹ️  Select the Version: Type the number to use. For example, 2 (for the 2nd most recent release)"
    select _tag in $_listTags; do
        if [ -n "$_tag" ]; then
            __OTHERTAG=$_tag
            break
        else
            error "❌ Invalid input. Enter the line # corresponding to a tag."
        fi
    done
}

function promptViewLogs(){
    if whiptail --title "Update complete" --yesno "Would you like to view validator logs and confirm everything is running properly?" 8 78; then
        if isCharonEnabled; then
            view_journal_logs -u charon -u validator --no-hostname -f
        else
            view_journal_logs -fu validator
        fi
    fi
}

function getLatestVersion(){
    local _client_lower
    _client_lower=$(echo "$CLIENT" | tr '[:upper:]' '[:lower:]')
    fetch_latest_release "$_client_lower" || error "❌ Couldn't find the latest version tag"
    case "$CLIENT" in
      Lighthouse) CHANGES_URL="https://github.com/sigp/lighthouse/releases" ;;
      Lodestar)   CHANGES_URL="https://github.com/ChainSafe/lodestar/releases" ;;
      Teku)       CHANGES_URL="https://github.com/ConsenSys/teku/releases" ;;
      Nimbus)     CHANGES_URL="https://github.com/status-im/nimbus-eth2/releases" ;;
      Prysm)      CHANGES_URL="https://github.com/OffchainLabs/prysm/releases" ;;
      *)          CHANGES_URL="" ;;
    esac
}

function updateClient(){
    local _target_tag
    if [[ "$1" == "LATEST" ]]; then
        _target_tag="LATEST"
    else
        _target_tag="$1"
    fi

    local _client_lower
    _client_lower=$(echo "$CLIENT" | tr '[:upper:]' '[:lower:]')

    # Pass network when known so Sepolia can remap Lighthouse LATEST to a Gloas-capable tag.
    local _network_args=()
    if [[ -n "${NETWORK:-}" ]]; then
        _network_args=(--network "${NETWORK}")
    fi
    RELEASE_DATA=$(PYTHONPATH="${BASE_DIR}" python3 -m deploy.common release_info "$_client_lower" "$_target_tag" "${_network_args[@]}")
    TAG=$(echo "$RELEASE_DATA" | jq -r .version)

    local _updated=0
    case "$CLIENT" in
      Lighthouse)
        BINARIES_URL=$(echo "$RELEASE_DATA" | jq -r '.download_urls[0]')
        FILENAME=$(echo "$RELEASE_DATA" | jq -r '.filenames[0]')
        info "✅ Downloading URL: $BINARIES_URL"
        cd "$HOME" || true
        download_release_asset 0 "$FILENAME" "$CLIENT"
        EXEC_PATH=$(get_systemd_exec_path "$VALIDATOR_SVC" "/usr/local/bin/lighthouse")
        test -f "$VALIDATOR_SVC" && stopValidatorStackForUpdate
        PYTHONPATH="${BASE_DIR}" python3 -m deploy.common extract_and_install "$FILENAME" "lighthouse" "$EXEC_PATH" "binary" 0
        startValidatorStackAfterUpdate
        _updated=1
        ;;
      Lodestar)
        # Bundled Node.js 26 needs libatomic.so.1. Install before replacing a working binary.
        # NOTE: keep in sync with ensure_libatomic() in deploy/common.py (deploy/lodestar.py).
        ensureLibatomic || error "❌ libatomic1 is required by Lodestar but could not be installed. Aborting update; Lodestar was left untouched."
        BINARIES_URL=$(echo "$RELEASE_DATA" | jq -r '.download_urls[0]')
        FILENAME=$(echo "$RELEASE_DATA" | jq -r '.filenames[0]')
        info "✅ Downloading URL: $BINARIES_URL"
        cd "$HOME" || true
        download_release_asset 0 "$FILENAME" "$CLIENT"
        EXEC_PATH=$(get_systemd_exec_path "$VALIDATOR_SVC" "/usr/local/bin/lodestar")
        test -f "$VALIDATOR_SVC" && stopValidatorStackForUpdate
        PYTHONPATH="${BASE_DIR}" python3 -m deploy.common extract_and_install "$FILENAME" "lodestar" "$EXEC_PATH" "binary" 0 --binary-name "lodestar"
        startValidatorStackAfterUpdate
        _updated=1
        ;;
      Teku)
        updateJRE 25 || error "❌ JDK 25 is required by Teku but could not be installed. Aborting update; Teku was left untouched."
        ensureJemalloc || error "❌ libjemalloc-dev is required by Teku but could not be installed. Aborting update; Teku was left untouched."
        BINARIES_URL=$(echo "$RELEASE_DATA" | jq -r '.download_urls[0]')
        FILENAME=$(echo "$RELEASE_DATA" | jq -r '.filenames[0]')
        info "✅ Downloading URL: $BINARIES_URL"
        cd "$HOME" || true
        download_release_asset 0 "$FILENAME" "$CLIENT"
        EXEC_PATH=$(get_systemd_exec_path "$VALIDATOR_SVC" "/usr/local/bin/teku/bin/teku")
        DEST_DIR=$(dirname "$(dirname "$EXEC_PATH")")
        test -f "$VALIDATOR_SVC" && stopValidatorStackForUpdate
        PYTHONPATH="${BASE_DIR}" python3 -m deploy.common extract_and_install "$FILENAME" "teku" "$DEST_DIR" "directory" 1
        promoteTekuEpbsFlags
        startValidatorStackAfterUpdate
        _updated=1
        ;;
      Nimbus)
        BINARIES_URL=$(echo "$RELEASE_DATA" | jq -r '.download_urls[0]')
        FILENAME=$(echo "$RELEASE_DATA" | jq -r '.filenames[0]')
        info "✅ Downloading URL: $BINARIES_URL"
        cd "$HOME" || true
        download_release_asset 0 "$FILENAME" "$CLIENT"
        VC_EXEC_PATH=$(get_systemd_exec_path "$VALIDATOR_SVC" "/usr/local/bin/nimbus_validator_client")
        test -f "$VALIDATOR_SVC" && stopValidatorStackForUpdate
        PYTHONPATH="${BASE_DIR}" python3 -m deploy.common extract_and_install "$FILENAME" "nimbus" "$VC_EXEC_PATH" "binary" 1 --binary-name "nimbus_validator_client"
        startValidatorStackAfterUpdate
        _updated=1
        ;;
      Prysm)
        cd "$HOME" || true
        download_release_asset 1 "validator" "Prysm validator"
        chmod +x validator
        VC_EXEC_PATH=$(get_systemd_exec_path "$VALIDATOR_SVC" "/usr/local/bin/prysm-validator")
        test -f "$VALIDATOR_SVC" && stopValidatorStackForUpdate
        sudo rm -f "$VC_EXEC_PATH"
        sudo mkdir -p "$(dirname "$VC_EXEC_PATH")"
        PYTHONPATH="${BASE_DIR}" python3 -c "from deploy.common import install_system_binary; install_system_binary('$(pwd)/validator', '${VC_EXEC_PATH}')"
        startValidatorStackAfterUpdate
        _updated=1
        ;;
      *)
        error "❌ Unsupported validator client '$CLIENT'."
        ;;
    esac
    if [[ "$_updated" -eq 1 ]]; then
        refreshClientDashboards validator
    fi
    true
}

getValidatorClient
CLIENT="$VALIDATOR_CLIENT"
if [[ -z "$CLIENT" ]]; then
    error "❌ Could not determine validator client."
fi

if [[ "${1:-}" == "--auto" ]]; then
    getClVcCurrentVersion "$CLIENT" vc
    getLatestVersion
    updateClient "LATEST"
else
    getClVcCurrentVersion "$CLIENT" vc
    getLatestVersion
    promptYesNo
fi