#!/bin/bash

# Author: coincashew.eth | coincashew.com
# License: GNU GPL
# Source: https://github.com/coincashew/ethpillar
# Description: EthPillar is a one-liner setup tool and node management TUI
#
# Made for home and solo stakers 🏠🥩

# Resolve BASE_DIR relative to this script's location, fallback to legacy path
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "$SCRIPT_DIR/functions.sh" ]]; then
    BASE_DIR="$SCRIPT_DIR"
else
    BASE_DIR="$HOME/git/ethpillar"
fi

__OTHERTAG=""

# Load functions
# shellcheck disable=SC1091
source "$BASE_DIR"/functions.sh

# Get machine info
_platform=$(get_platform)
_arch=$(get_arch)

function selectCustomTag(){
	case $CLIENT in
	  Lighthouse)
	    _repo="sigp/lighthouse"
	    ;;
	  Lodestar)
	    _repo="ChainSafe/lodestar"
	    ;;
	  Teku)
	    _repo="ConsenSys/teku"
	    ;;
	  Nimbus)
	    _repo="status-im/nimbus-eth2"
	    ;;
	  Prysm)
	    _repo="OffchainLabs/prysm"
	    ;;
	  Grandine)
	    _repo="grandinetech/grandine"
	    ;;
	  *)
	    error "❌ Unsupported or unknown client '$CLIENT'."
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
    if whiptail --title "Update complete" --yesno "Would you like to view logs and confirm everything is running properly?" 8 78; then
		if isCharonEnabled; then
			view_journal_logs -u charon -u validator --no-hostname -f
		elif [[ ${NODE_MODE} =~ "Validator Client Only" ]]; then
			view_journal_logs -fu validator
		else
			view_journal_logs -fu consensus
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
	  Grandine)   CHANGES_URL="https://github.com/grandinetech/grandine/releases" ;;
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
		EXEC_PATH=$(get_systemd_exec_path "/etc/systemd/system/consensus.service" "/usr/local/bin/lighthouse")
		test -f /etc/systemd/system/consensus.service && stopConsensusStackForUpdate
		PYTHONPATH="${BASE_DIR}" python3 -m deploy.common extract_and_install "$FILENAME" "lighthouse" "$EXEC_PATH" "binary" 0
		startConsensusStackAfterUpdate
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
		EXEC_PATH=$(get_systemd_exec_path "/etc/systemd/system/consensus.service" "/usr/local/bin/lodestar")
		test -f /etc/systemd/system/consensus.service && stopConsensusStackForUpdate
		PYTHONPATH="${BASE_DIR}" python3 -m deploy.common extract_and_install "$FILENAME" "lodestar" "$EXEC_PATH" "binary" 0 --binary-name "lodestar"
		startConsensusStackAfterUpdate
		_updated=1
	    ;;
	  Teku)
		# Ensure JDK 25 is available BEFORE touching the running client; abort
		# the update otherwise so we don't replace a working Teku with one that
		# cannot start (UnsupportedClassVersionError).
		# NOTE: keep this version in sync with ensure_java_available(25) in deploy/teku.py.
		updateJRE 25|| error "❌ JDK 25 is required by Teku but could not be installed. Aborting update; Teku was left untouched."
		ensureJemalloc || error "❌ libjemalloc-dev is required by Teku but could not be installed. Aborting update; Teku was left untouched."
		BINARIES_URL=$(echo "$RELEASE_DATA" | jq -r '.download_urls[0]')
		FILENAME=$(echo "$RELEASE_DATA" | jq -r '.filenames[0]')
		info "✅ Downloading URL: $BINARIES_URL"
		cd "$HOME" || true
		download_release_asset 0 "$FILENAME" "$CLIENT"
		EXEC_PATH=$(get_systemd_exec_path "/etc/systemd/system/consensus.service" "/usr/local/bin/teku/bin/teku")
		DEST_DIR=$(dirname "$(dirname "$EXEC_PATH")")
		test -f /etc/systemd/system/consensus.service && stopConsensusStackForUpdate
		PYTHONPATH="${BASE_DIR}" python3 -m deploy.common extract_and_install "$FILENAME" "teku" "$DEST_DIR" "directory" 1
		promoteTekuEpbsFlags
		startConsensusStackAfterUpdate
		_updated=1
	    ;;
	  Nimbus)
		BINARIES_URL=$(echo "$RELEASE_DATA" | jq -r '.download_urls[0]')
		FILENAME=$(echo "$RELEASE_DATA" | jq -r '.filenames[0]')
		info "✅ Downloading URL: $BINARIES_URL"
		cd "$HOME" || true
		download_release_asset 0 "$FILENAME" "$CLIENT"
		BN_EXEC_PATH=$(get_systemd_exec_path "/etc/systemd/system/consensus.service" "/usr/local/bin/nimbus_beacon_node")
		test -f /etc/systemd/system/consensus.service && stopConsensusStackForUpdate
		PYTHONPATH="${BASE_DIR}" python3 -m deploy.common extract_and_install "$FILENAME" "nimbus" "$BN_EXEC_PATH" "binary" 1 --binary-name "nimbus_beacon_node"
		startConsensusStackAfterUpdate
		_updated=1
	    ;;
  	  Prysm)
		cd "$HOME" || true
		download_release_asset 0 "beacon-chain" "Prysm beacon-chain"
		local _prysmctl_url _prysmctl_sha
		_prysmctl_url=$(echo "$RELEASE_DATA" | jq -r '.prysmctl.download_url // empty')
		_prysmctl_sha=$(echo "$RELEASE_DATA" | jq -r '.prysmctl.sha256 // empty')
		download_verified "$_prysmctl_url" "prysmctl" "prysmctl" "$_prysmctl_sha" ""
		
		chmod +x beacon-chain prysmctl
		BN_EXEC_PATH=$(get_systemd_exec_path "/etc/systemd/system/consensus.service" "/usr/local/bin/prysm-beacon-chain")
		PRYSMCTL_EXEC_PATH="$(dirname "$BN_EXEC_PATH")/prysmctl"
		test -f /etc/systemd/system/consensus.service && stopConsensusStackForUpdate
		sudo rm -f "$BN_EXEC_PATH" "$PRYSMCTL_EXEC_PATH"
		sudo mkdir -p "$(dirname "$BN_EXEC_PATH")"
		PYTHONPATH="${BASE_DIR}" python3 -c "from deploy.common import install_system_binary; install_system_binary('$(pwd)/beacon-chain', '${BN_EXEC_PATH}')"
		PYTHONPATH="${BASE_DIR}" python3 -c "from deploy.common import install_system_binary; install_system_binary('$(pwd)/prysmctl', '${PRYSMCTL_EXEC_PATH}')"
		startConsensusStackAfterUpdate
		_updated=1
	    ;;
	  Grandine)
		BINARIES_URL=$(echo "$RELEASE_DATA" | jq -r '.download_urls[0]')
		FILENAME=$(echo "$RELEASE_DATA" | jq -r '.filenames[0]')
		info "✅ Downloading URL: $BINARIES_URL"
		cd "$HOME" || true
		download_release_asset 0 "grandine" "$CLIENT"
		chmod +x grandine
		EXEC_PATH=$(get_systemd_exec_path "/etc/systemd/system/consensus.service" "/usr/local/bin/grandine")
		test -f /etc/systemd/system/consensus.service && stopConsensusStackForUpdate
		sudo rm -f "$EXEC_PATH"
		sudo mkdir -p "$(dirname "$EXEC_PATH")"
		# install_system_binary will move and configure the binary at the full exec path
		PYTHONPATH="${BASE_DIR}" python3 -c "from deploy.common import install_system_binary; install_system_binary('$HOME/grandine', '${EXEC_PATH}')"
		startConsensusStackAfterUpdate
		_updated=1
	    ;;
	esac
	if [[ "$_updated" -eq 1 ]]; then
		# Lighthouse, Lodestar, and Teku use one binary for BN and VC.
		# Pass both roles so Grafana restarts once. Nimbus and Prysm do not.
		if consensusUpdateReplacesValidatorBinary; then
			refreshClientDashboards consensus validator
		else
			refreshClientDashboards consensus
		fi
	fi
	true
}

if [[ "${1:-}" == "--auto" ]]; then
    getClient
    getLatestVersion
    updateClient "LATEST"
else
    getClient
    getClVcCurrentVersion
    getLatestVersion
    promptYesNo
fi