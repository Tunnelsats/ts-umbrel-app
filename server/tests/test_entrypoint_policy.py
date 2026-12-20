import os
import subprocess
import tempfile

import pytest


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ENTRYPOINT_PATH = os.path.join(REPO_ROOT, "scripts", "entrypoint.sh")


def run_bash(script, armed=True):
    with tempfile.TemporaryDirectory() as temp_dir:
        wg_data_dir = os.path.join(temp_dir, "data")
        migration_source_dir = os.path.join(temp_dir, "migration_source")
        lightning_dir = os.path.join(temp_dir, "lightning-data")
        os.makedirs(wg_data_dir, exist_ok=True)
        os.makedirs(migration_source_dir, exist_ok=True)
        os.makedirs(os.path.join(lightning_dir, "lnd"), exist_ok=True)
        os.makedirs(os.path.join(lightning_dir, "cln"), exist_ok=True)

        env = os.environ.copy()
        env["POLICY_TEST_STATE_FILE"] = os.path.join(temp_dir, "state")
        env["STATE_FILE"] = os.path.join(temp_dir, "tunnelsats_state.json")
        env["WG_DATA_DIR"] = wg_data_dir
        env["MIGRATION_SOURCE_DIR"] = migration_source_dir
        env["LND_CONFIG_PATH"] = os.path.join(lightning_dir, "lnd", "lnd.conf")
        env["CLN_DATA_DIR"] = os.path.join(lightning_dir, "cln")
        env["DOCKER_POLICY_STATE_FILE"] = os.path.join(
            temp_dir, "docker-policy-sources.json"
        )
        env["DOCKER_TARGET_STATE_FILE"] = os.path.join(
            temp_dir, "docker-target.json"
        )
        env["IPV6_POLICY_STATE_FILE"] = os.path.join(
            temp_dir, "ipv6-policy-sources.json"
        )
        env["K3S_POLICY_STATE_FILE"] = os.path.join(
            temp_dir, "k3s-policy-state.json"
        )
        env["DECOMMISSION_STATE_FILE"] = os.path.join(
            temp_dir, "decommissioned.json"
        )
        armed_state_file = os.path.join(temp_dir, "tunnelsats-armed.json")
        env["KILL_SWITCH_ARMED_STATE_FILE"] = armed_state_file
        if armed:
            with open(armed_state_file, "w", encoding="utf-8") as fh:
                fh.write('{"version": 1, "armed": true}\n')
        env["K3S_DNS_PROXY_PID_FILE"] = os.path.join(
            temp_dir, "k3s-dns-proxy.pid"
        )
        env["K3S_RULE_PROTOCOL"] = "200"
        return subprocess.run(
            ["bash", "-c", script, "policy-test", ENTRYPOINT_PATH],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )


@pytest.mark.parametrize(
    ("k3s_mode", "expected_host", "expected_port"),
    [
        ("false", "127.0.0.1", "9740"),
        ("true", "0.0.0.0", "9739"),
    ],
)
def test_dashboard_listener_defaults_are_safe_for_umbrel_and_compatible_with_k3s(
    k3s_mode, expected_host, expected_port
):
    result = run_bash(
        f'''
K3S_MODE="{k3s_mode}"
unset DASHBOARD_BIND_HOST DASHBOARD_BIND_PORT
source "$1"
[[ "${{DASHBOARD_BIND_HOST}}" == "{expected_host}" ]]
[[ "${{DASHBOARD_BIND_PORT}}" == "{expected_port}" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_web_role_dispatches_before_any_privileged_dataplane_startup():
    source = open(ENTRYPOINT_PATH, encoding="utf-8").read()

    web_dispatch = source.index('if [[ "${TUNNELSATS_ROLE}" == "web" ]]')
    kill_switch_start = source.index("if ! ensure_reconcile_kill_switch;", web_dispatch)
    assert web_dispatch < kill_switch_start
    assert 'exec python3 /app/server/app.py' in source[web_dispatch:kill_switch_start]


@pytest.mark.parametrize(("open_port", "probes", "ip_override"), [
    ("9736", "9736", ""),
    ("9735", "9736\n9735", ""),
    ("", "9736\n9735", ""),
    ("9735", "9736\n9735", "10.21.21.97"),
])
def test_secure_cln_listener_drives_dnat_and_forward_rules(open_port, probes, ip_override):
    expected_ip = ip_override or "10.21.21.96"
    result = run_bash(
        f'''
UMBREL_CLN_IP="{ip_override}"
source "$1"
expected_ip="{expected_ip}"
[[ "$(bash -c 'printf "%s" "$UMBREL_CLN_IP"')" == "$expected_ip" ]]
SECURE_MODE=true
K3S_MODE=false
TUNNELSATS_META_PATH="${{POLICY_TEST_STATE_FILE}}.meta"
FORWARDING_PORT=23217
probe_log="${{POLICY_TEST_STATE_FILE}}.probes"
rule_log="${{POLICY_TEST_STATE_FILE}}.rules"
open_port="{open_port}"

timeout() {{
    [[ "${{6:-}}" == "$expected_ip" ]] || return 1
    printf '%s\\n' "$7" >> "$probe_log"
    [[ "$7" == "$open_port" ]]
}}
discover_secure_ipv6_target() {{ :; }}
iptables() {{
    printf '%s\\n' "$*" >> "$rule_log"
    if [[ "$*" == "-S FORWARD" ]]; then
        awk '/^-I FORWARD [0-9]+ .*tunnelsats-rpc-reply-only/ {{ sub(/^-I FORWARD [0-9]+ /, "-A FORWARD "); print }}' "$rule_log"
    fi
    if [[ "$1" == "-C" && "$2" == "FORWARD" ]]; then
        grep -Fqx -- "-I FORWARD 1 ${{*:3}}" "$rule_log"
    else
        [[ " $* " != *" -C "* ]]
    fi
}}

if detect_lightning_container; then
    [[ -n "$open_port" ]]
    [[ "${{TARGET_IMPL}}" == "cln" ]]
    [[ "${{DOCKER_TARGET_IP}}" == "$expected_ip" ]]
    [[ "${{LN_TARGET_PORT}}" == "$open_port" ]]
    ensure_nat_forward_rules || {{ echo "$LAST_ERROR" >&2; exit 1; }}
    grep -F -- '-t nat -I PREROUTING ' "$rule_log" | grep -F -- "--to-destination $expected_ip:$open_port"
    grep -F -- '-I FORWARD ' "$rule_log" | grep -F -- "-d $expected_ip -p tcp --dport $open_port " \
        | grep -F -- 'tunnelsats-forward-in'
    RPC_BYPASS_PORTS="$open_port"
    if normalize_rpc_bypass_ports; then exit 1; fi
else
    [[ -z "$open_port" ]]
    [[ ! -e "$rule_log" ]]
fi
[[ "$(cat "$probe_log")" == "{probes}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_target_discovery_honors_persisted_node_type():
    result = run_bash(
        r'''
TUNNELSATS_META_PATH="${POLICY_TEST_STATE_FILE}.meta"
printf '%s\n' '{"nodeType":"cln"}' > "${TUNNELSATS_META_PATH}"
source "$1"

LND_K8S_SERVICE="lnd"
CLN_K8S_SERVICE="cln"
LND_K8S_NAMESPACE="default"
CLN_K8S_NAMESPACE="default"
LND_K8S_POD_SELECTOR="app=lnd"
CLN_K8S_POD_SELECTOR="app=cln"

resolve_svc_ip() { printf '%s\n' "10.43.0.10"; }
resolve_k3s_target_pod() { DOCKER_TARGET_IP="10.42.0.10"; return 0; }

detect_k3s_target
[[ "${TARGET_IMPL}" == "cln" ]]
[[ "${TARGET_CONTAINER_NAME}" == "cln" ]]

printf '%s\n' '{"nodeType":"lnd"}' > "${TUNNELSATS_META_PATH}"
detect_k3s_target
[[ "${TARGET_IMPL}" == "lnd" ]]
[[ "${TARGET_CONTAINER_NAME}" == "lnd" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_daemon_role_owns_private_socket_directory_and_api_lifecycle():
    source = open(ENTRYPOINT_PATH, encoding="utf-8").read()

    assert 'install -d -m 0770 -o 0 -g "${TUNNELSATS_WEB_GID:-1000}" /run/tunnelsats' in source
    assert 'Starting private daemon API' in source
    assert 'chown -R "${TUNNELSATS_WEB_UID:-1000}:${TUNNELSATS_WEB_GID:-1000}" /data' in source


def test_fallback_blackhole_rule_removes_conflicts_and_is_idempotent():
    result = run_bash(
        r'''
source "$1"

RULES=$'32765:\tfrom 10.9.9.0/25 lookup main\n32765:\tfrom 10.9.9.0/25 blackhole'
DELETE_COUNT=0
ADD_COUNT=0

ip() {
    if [[ "$1 $2 $3 $4" == "rule show pref 32765" ]]; then
        printf '%s\n' "${RULES}"
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        DELETE_COUNT=$((DELETE_COUNT + 1))
        RULES=""
        return 0
    fi
    if [[ "$1 $2" == "rule add" ]]; then
        ADD_COUNT=$((ADD_COUNT + 1))
        RULES=$'32765:\tfrom 10.9.9.0/25 blackhole'
        return 0
    fi
    return 1
}

ensure_fallback_blackhole_rule "10.9.9.0/25" "test failure"
[[ "${BLACKHOLE_CHANGED}" == "1" ]]
[[ "${DELETE_COUNT}" == "2" ]]
[[ "${ADD_COUNT}" == "1" ]]
[[ "${RULES}" == $'32765:\tfrom 10.9.9.0/25 blackhole' ]]

ensure_fallback_blackhole_rule "10.9.9.0/25" "test failure"
[[ "${BLACKHOLE_CHANGED}" == "0" ]]
[[ "${DELETE_COUNT}" == "2" ]]
[[ "${ADD_COUNT}" == "1" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_startup_kill_switch_covers_docker_subnet_and_secure_candidates():
    result = run_bash(
        r'''
source "$1"

GUARDS=""
ensure_source_blackhole_rule() { GUARDS+="$1:$2"$'\n'; }

K3S_MODE="false"
SECURE_MODE="false"
ensure_reconcile_kill_switch
[[ "${GUARDS}" == $'10.9.9.0/25:32762\n' ]]

GUARDS=""
SECURE_MODE="true"
ensure_reconcile_kill_switch
[[ "${GUARDS}" == $'10.21.21.9:32762\n10.21.21.96:32762\n' ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_docker_endpoint_refresh_discovers_ipv6_address_gateway_and_mac():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TARGET_CONTAINER_ID="target-id"
TARGET_CONTAINER_NAME="lnd"
DOCKER_POLICY_STATE_LOADED="true"
persist_managed_docker_policy_state() { :; }
docker_api() {
    printf '%s\n' '{"NetworkSettings":{"Networks":{"umbrel":{"EndpointID":"4aeeabca9295c86ebf25223e70a2f0380f15fa9ec92f85fa26447134a35059c1","IPAddress":"10.21.0.9","IPPrefixLen":16,"Gateway":"10.21.0.1","GwPriority":0,"GlobalIPv6Address":"2001:db8:21::9","GlobalIPv6PrefixLen":64,"IPv6Gateway":"2001:db8:21::1","MacAddress":"02:42:ac:11:00:09"},"docker-tunnelsats":{"EndpointID":"13a69fbb945541b8cb833fc8e0a5eb48d894955168177229946436c5ac63fc8f","IPAddress":"10.9.9.9","IPPrefixLen":25,"Gateway":"10.9.9.1","GwPriority":100,"GlobalIPv6Address":"","IPv6Gateway":"","MacAddress":"02:42:0a:09:09:09"}}}}'
}

refresh_docker_target_endpoints
[[ "${#TARGET_IPV4_ENDPOINTS[@]}" == "2" ]]
[[ "${#TARGET_IPV6_ADDRESSES[@]}" == "1" ]]
[[ "${TARGET_IPV6_ADDRESSES[0]}" == "2001:db8:21::9" ]]
[[ "${TARGET_IPV6_MACS[0]}" == "02:42:ac:11:00:09" ]]
[[ "${TARGET_HAS_IPV6_DEFAULT_ROUTE}" == "true" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_ipv6_containment_is_idempotent_and_fails_verification_on_route_drift():
    result = run_bash(
        r'''
source "$1"

TARGET_IPV6_ADDRESSES=("2001:db8:42::7")
TARGET_IPV6_MACS=()
TARGET_HAS_IPV6_DEFAULT_ROUTE="true"
IPV6_POLICY_STATE_LOADED="true"
MANAGED_TARGET_IPV6_ADDRESSES=()
RULE_64=""
RULE_65=""
ROUTES=""
FILTER_INSTALLED="false"
ADD_COUNT=0
persist_managed_ipv6_policy_state() { :; }

ip() {
    case "$*" in
        "-6 rule show pref 32764") printf '%s\n' "${RULE_64}" ;;
        "-6 rule show pref 32765") printf '%s\n' "${RULE_65}" ;;
        "-6 rule add from 2001:db8:42::7 blackhole pref 32765")
            RULE_65=$'32765:\tfrom 2001:db8:42::7 blackhole'
            ADD_COUNT=$((ADD_COUNT + 1))
            ;;
        "-6 rule add from 2001:db8:42::7 table 51821 pref 32764")
            RULE_64=$'32764:\tfrom 2001:db8:42::7 lookup 51821'
            ADD_COUNT=$((ADD_COUNT + 1))
            ;;
        "-6 route show table 51821") printf '%s\n' "${ROUTES}" ;;
        "-6 route replace blackhole default metric 42760 table 51821")
            ROUTES="blackhole default metric 42760"
            ADD_COUNT=$((ADD_COUNT + 1))
            ;;
        *) return 1 ;;
    esac
}
ip6tables() {
    if [[ "$*" == "-S FORWARD" ]]; then
        if [ "${FILTER_INSTALLED}" = "true" ]; then
            printf '%s\n' '-A FORWARD -s 2001:db8:42::7/128 ! -d fe80::/10 -m comment --comment tunnelsats-ipv6-deny -j DROP'
        fi
        return 0
    fi
    if [[ "$1" == "-C" ]]; then
        [ "${FILTER_INSTALLED}" = "true" ]
        return
    fi
    if [[ "$1" == "-I" ]]; then
        FILTER_INSTALLED="true"
        ADD_COUNT=$((ADD_COUNT + 1))
        return 0
    fi
    return 1
}

ensure_ipv6_containment
ipv6_containment_is_synced
[[ "${ADD_COUNT}" == "4" ]]
ensure_ipv6_containment
ipv6_containment_is_synced
[[ "${ADD_COUNT}" == "4" ]]

ROUTES=""
if ipv6_containment_is_synced; then exit 1; fi
'''
    )

    assert result.returncode == 0, result.stderr


def test_ipv6_containment_refuses_to_claim_matching_unowned_policy_rule():
    result = run_bash(
        r'''
source "$1"

TARGET_IPV6_ADDRESSES=("2001:db8:42::7")
TARGET_IPV6_MACS=()
TARGET_HAS_IPV6_DEFAULT_ROUTE="true"
IPV6_POLICY_STATE_LOADED="true"
IPV6_POLICY_TABLE_MANAGED="false"
MANAGED_TARGET_IPV6_ADDRESSES=()
DELETE_COUNT=0
persist_managed_ipv6_policy_state() { :; }
ip6tables() {
    case "$1" in
        -C) return 0 ;;
        -S) return 0 ;;
        *) return 1 ;;
    esac
}
ip() {
    case "$*" in
        "-6 rule show pref 32765")
            printf '%s\n' $'32765:\tfrom 2001:db8:42::7 blackhole'
            ;;
        "-6 rule show pref 32764") return 0 ;;
        "-6 rule del"*) DELETE_COUNT=$((DELETE_COUNT + 1)); return 1 ;;
        "-6 route show table 51821") return 0 ;;
        "-6 route replace blackhole default metric 42760 table 51821") return 1 ;;
        *) return 1 ;;
    esac
}

if ensure_ipv6_containment; then exit 1; fi
[[ "${DELETE_COUNT}" == "0" ]]
[[ "${MANAGED_TARGET_IPV6_ADDRESSES[*]}" == "" ]]
[[ "${LAST_ERROR}" == *"unowned rule"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_rules_synced_reports_ipv4_and_ipv6_independently():
    result = run_bash(
        r'''
source "$1"
ipv4_rules_are_synced() { return 1; }
ipv6_containment_is_synced() { return 0; }
if rules_are_synced; then exit 1; fi
[[ "${IPV4_RULES_SYNCED}" == "false" ]]
[[ "${IPV6_RULES_SYNCED}" == "true" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_write_state_reports_ipv6_policy_and_independent_family_status():
    result = run_bash(
        r'''
source "$1"
STATE_FILE="${POLICY_TEST_STATE_FILE}.json"
TARGET_IPV6_ADDRESSES=("2001:db8:42::7" "fd00:42::7")
TARGET_HAS_IPV6_DEFAULT_ROUTE="true"
RULES_SYNCED="false"
IPV4_RULES_SYNCED="false"
IPV6_RULES_SYNCED="true"

write_state
[[ "$(jq -r '.ipv6_policy' "${STATE_FILE}")" == "deny" ]]
[[ "$(jq -r '.ipv4_rules_synced' "${STATE_FILE}")" == "false" ]]
[[ "$(jq -r '.ipv6_rules_synced' "${STATE_FILE}")" == "true" ]]
[[ "$(jq -r '.target_ipv6_default_route' "${STATE_FILE}")" == "true" ]]
[[ "$(jq -r '.target_ipv6_addresses | join(",")' "${STATE_FILE}")" == "2001:db8:42::7,fd00:42::7" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_docker_attach_sets_priority_above_competing_endpoint():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TARGET_CONTAINER_ID="target-id"
TARGET_CONTAINER_NAME="lnd"
DOCKER_GW_PRIORITY_SUPPORTED="unknown"

docker_api() {
    local method="$1"
    local path="$2"
    local data="${3:-}"
    case "${method}:${path}" in
        "GET:/version")
            printf '%s\n' '{"ApiVersion":"1.48"}'
            ;;
        "GET:/containers/target-id/json")
            if [ -f "${POLICY_TEST_STATE_FILE}.connected" ]; then
                printf '%s\n' '{"NetworkSettings":{"Networks":{"umbrel":{"EndpointID":"4aeeabca9295c86ebf25223e70a2f0380f15fa9ec92f85fa26447134a35059c1","IPAddress":"10.21.0.9","IPPrefixLen":16,"Gateway":"10.21.0.1","GwPriority":250},"docker-tunnelsats":{"EndpointID":"b6316b274fb724dd4ded4e27d950138fcdf9cda4ef01e07018fe3dab67fff2b0","IPAddress":"10.9.9.9","IPPrefixLen":25,"Gateway":"10.9.9.1","GwPriority":251}}}}'
            else
                printf '%s\n' '{"NetworkSettings":{"Networks":{"umbrel":{"EndpointID":"4aeeabca9295c86ebf25223e70a2f0380f15fa9ec92f85fa26447134a35059c1","IPAddress":"10.21.0.9","IPPrefixLen":16,"Gateway":"10.21.0.1","GwPriority":250},"docker-tunnelsats":{"EndpointID":"13a69fbb945541b8cb833fc8e0a5eb48d894955168177229946436c5ac63fc8f","IPAddress":"10.9.9.9","IPPrefixLen":25,"Gateway":"10.9.9.1","GwPriority":0}}}}'
            fi
            ;;
        *) return 1 ;;
    esac
}

docker_api_with_code() {
    local method="$1"
    local path="$2"
    local data="${3:-}"
    case "${method}:${path}" in
        "GET:/networks/docker-tunnelsats")
            printf '%s' '{"Name":"docker-tunnelsats","Containers":{}}HTTPSTATUS:200'
            ;;
        "GET:/containers/json?all=1")
            printf '%s' '[]HTTPSTATUS:200'
            ;;
        "POST:/networks/docker-tunnelsats/disconnect")
            printf '%s\n' "disconnect" >> "${POLICY_TEST_STATE_FILE}.events"
            printf '%s' 'HTTPSTATUS:200'
            ;;
        "POST:/networks/docker-tunnelsats/connect")
            printf '%s' "${data}" > "${POLICY_TEST_STATE_FILE}.payload"
            printf '%s\n' "connect" >> "${POLICY_TEST_STATE_FILE}.events"
            touch "${POLICY_TEST_STATE_FILE}.connected"
            printf '%s' 'HTTPSTATUS:200'
            ;;
        *) printf '%s' '{"message":"unexpected request"}HTTPSTATUS:500' ;;
    esac
}

ensure_container_attached
[[ "$(jq -r '.EndpointConfig.GwPriority' "${POLICY_TEST_STATE_FILE}.payload")" == "251" ]]
[[ "$(jq -r '.EndpointConfig.IPAMConfig.IPv4Address' "${POLICY_TEST_STATE_FILE}.payload")" == "10.9.9.9" ]]
[[ "$(cat "${POLICY_TEST_STATE_FILE}.events")" == $'disconnect\nconnect' ]]
[[ "${#TARGET_IPV4_ENDPOINTS[@]}" == "2" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_docker_attach_uses_legacy_payload_on_pre_148_engine():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TARGET_CONTAINER_ID="target-id"
TARGET_CONTAINER_NAME="lnd"
DOCKER_GW_PRIORITY_SUPPORTED="unknown"

docker_api() {
    local method="$1"
    local path="$2"
    local data="${3:-}"
    case "${method}:${path}" in
        "GET:/version") printf '%s\n' '{"ApiVersion":"1.47"}' ;;
        "GET:/containers/target-id/json")
            if [ -f "${POLICY_TEST_STATE_FILE}.connected" ]; then
                printf '%s\n' '{"NetworkSettings":{"Networks":{"umbrel":{"EndpointID":"4aeeabca9295c86ebf25223e70a2f0380f15fa9ec92f85fa26447134a35059c1","IPAddress":"10.21.0.9","IPPrefixLen":16,"Gateway":"10.21.0.1"},"docker-tunnelsats":{"EndpointID":"b6316b274fb724dd4ded4e27d950138fcdf9cda4ef01e07018fe3dab67fff2b0","IPAddress":"10.9.9.9","IPPrefixLen":25,"Gateway":"10.9.9.1"}}}}'
            else
                printf '%s\n' '{"NetworkSettings":{"Networks":{"umbrel":{"EndpointID":"4aeeabca9295c86ebf25223e70a2f0380f15fa9ec92f85fa26447134a35059c1","IPAddress":"10.21.0.9","IPPrefixLen":16,"Gateway":"10.21.0.1"}}}}'
            fi
            ;;
        *) return 1 ;;
    esac
}

docker_api_with_code() {
    local method="$1"
    local path="$2"
    local data="${3:-}"
    case "${method}:${path}" in
        "GET:/networks/docker-tunnelsats")
            printf '%s' '{"Name":"docker-tunnelsats","Containers":{}}HTTPSTATUS:200'
            ;;
        "GET:/containers/json?all=1")
            printf '%s' '[]HTTPSTATUS:200'
            ;;
        "POST:/networks/docker-tunnelsats/connect")
            printf '%s' "${data}" > "${POLICY_TEST_STATE_FILE}.payload"
            touch "${POLICY_TEST_STATE_FILE}.connected"
            printf '%s' 'HTTPSTATUS:200'
            ;;
        *) printf '%s' '{"message":"unexpected request"}HTTPSTATUS:500' ;;
    esac
}

ensure_container_attached
[[ "$(jq 'has("GwPriority") or (.EndpointConfig | has("GwPriority"))' "${POLICY_TEST_STATE_FILE}.payload")" == "false" ]]
[[ "${DOCKER_GW_PRIORITY_SUPPORTED}" == "false" ]]
'''
    )

    assert result.returncode == 0, result.stderr


# Fake Docker Engine for ensure_container_attached (issue #173). The target's
# docker-tunnelsats entry comes from TARGET_BEFORE until a connect succeeds and
# from TARGET_AFTER afterwards. NETWORK_CONTAINERS is the network's endpoint
# list. Every request that changes something is logged to EVENTS.
DOCKER_ATTACH_HARNESS = r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TARGET_CONTAINER_ID="target-id"
TARGET_CONTAINER_NAME="lightning_lnd_1"
DOCKER_GW_PRIORITY_SUPPORTED="unknown"
EVENTS="${POLICY_TEST_STATE_FILE}.events"
: > "${EVENTS}"

UMBREL_ENDPOINT='"umbrel_main_network":{"EndpointID":"4aeeabca9295c86ebf25223e70a2f0380f15fa9ec92f85fa26447134a35059c1","IPAddress":"10.21.21.9","IPPrefixLen":16,"Gateway":"10.21.0.1","GwPriority":0}'
PROTECTED_ENDPOINT='"docker-tunnelsats":{"EndpointID":"13a69fbb945541b8cb833fc8e0a5eb48d894955168177229946436c5ac63fc8f","IPAddress":"10.9.9.9","IPPrefixLen":25,"Gateway":"10.9.9.1","GwPriority":100}'
LOW_PRIORITY_ENDPOINT='"docker-tunnelsats":{"EndpointID":"13a69fbb945541b8cb833fc8e0a5eb48d894955168177229946436c5ac63fc8f","IPAddress":"10.9.9.9","IPPrefixLen":25,"Gateway":"10.9.9.1","GwPriority":0}'
# Docker keeps this entry when a connect fails before the endpoint exists.
STALE_ENDPOINT='"docker-tunnelsats":{"IPAMConfig":{"IPv4Address":"10.9.9.9"},"DNSNames":["lightning_lnd_1","target-id"],"NetworkID":"","EndpointID":"","Gateway":"","IPAddress":"","IPPrefixLen":0,"GwPriority":100,"MacAddress":""}'
NO_ENDPOINT_ID_ENDPOINT='"docker-tunnelsats":{"EndpointID":"","IPAddress":"10.9.9.9","IPPrefixLen":25,"Gateway":"10.9.9.1","GwPriority":100}'
TARGET_BEFORE="${UMBREL_ENDPOINT}"
TARGET_AFTER="${UMBREL_ENDPOINT},${PROTECTED_ENDPOINT}"
NETWORK_CONTAINERS=""
NETWORK_CODE="200"
CONTAINERS_ALL="[]"
CONTAINERS_CODE="200"
DISCONNECT_CODE="200"
DISCONNECT_MESSAGE=""
CONNECT_CODE="200"
CONNECT_MESSAGE=""

docker_api() {
    case "$1:$2" in
        "GET:/version") printf '%s\n' '{"ApiVersion":"1.48"}' ;;
        "GET:/containers/target-id/json")
            if [ -f "${POLICY_TEST_STATE_FILE}.connected" ]; then
                printf '{"Id":"target-id","NetworkSettings":{"Networks":{%s}}}\n' "${TARGET_AFTER}"
            else
                printf '{"Id":"target-id","NetworkSettings":{"Networks":{%s}}}\n' "${TARGET_BEFORE}"
            fi
            ;;
        *) return 1 ;;
    esac
}

docker_response() {
    local code="$1"
    local message="$2"
    if [ -n "${message}" ]; then
        jq -cn --arg message "${message}" '{message:$message}' | tr -d '\n'
    fi
    printf 'HTTPSTATUS:%s' "${code}"
}

docker_api_with_code() {
    local method="$1"
    local path="$2"
    local data="${3:-}"
    local container
    case "${method}:${path}" in
        "GET:/networks/docker-tunnelsats")
            if [ "${NETWORK_CODE}" != "200" ]; then
                docker_response "${NETWORK_CODE}" "network inspect failed"
                return 0
            fi
            printf '{"Name":"docker-tunnelsats","Containers":{%s}}HTTPSTATUS:200' "${NETWORK_CONTAINERS}"
            ;;
        "GET:/containers/json?all=1")
            if [ "${CONTAINERS_CODE}" != "200" ]; then
                docker_response "${CONTAINERS_CODE}" "container list failed"
                return 0
            fi
            printf '%sHTTPSTATUS:200' "${CONTAINERS_ALL}"
            ;;
        "POST:/networks/docker-tunnelsats/disconnect")
            container=$(printf '%s' "${data}" | jq -r 'if .Force == true then .Container else "unforced:" + .Container end')
            printf 'disconnect:%s\n' "${container}" >> "${EVENTS}"
            if [ "${container}" = "dead-id" ]; then
                docker_response "500" "Container dead-id is marked for removal and cannot be connected or disconnected to the network"
                return 0
            fi
            docker_response "${DISCONNECT_CODE}" "${DISCONNECT_MESSAGE}"
            ;;
        "POST:/networks/docker-tunnelsats/connect")
            printf '%s' "${data}" > "${POLICY_TEST_STATE_FILE}.payload"
            printf 'connect\n' >> "${EVENTS}"
            if [ "${CONNECT_CODE}" = "200" ]; then
                touch "${POLICY_TEST_STATE_FILE}.connected"
            fi
            docker_response "${CONNECT_CODE}" "${CONNECT_MESSAGE}"
            ;;
        *) docker_response "500" "unexpected ${method} ${path}" ;;
    esac
}
'''


def test_docker_attach_keeps_a_verified_endpoint_and_detaches_every_other_container():
    result = run_bash(
        DOCKER_ATTACH_HARNESS
        + r'''
TARGET_BEFORE="${UMBREL_ENDPOINT},${PROTECTED_ENDPOINT}"
NETWORK_CONTAINERS='"target-id":{"Name":"lightning_lnd_1","EndpointID":"13a69fbb945541b8cb833fc8e0a5eb48d894955168177229946436c5ac63fc8f","IPv4Address":"10.9.9.9/25"},"cln-id":{"Name":"core-lightning_lightningd_1","EndpointID":"4efd2fa106abd32e9e44a8f549ee2391db1810f0c2fdb175260a4cc9f2b9ea13","IPv4Address":"10.9.9.2/25"}'
# A stopped container that still has the network configured would claim its
# address again on start. A running container whose entry has no endpoint
# holds no address, a dead container never starts again (and Docker refuses
# to disconnect it), and the target is never detached.
CONTAINERS_ALL='[
  {"Id":"target-id","Names":["/lightning_lnd_1"],"State":"running","NetworkSettings":{"Networks":{"docker-tunnelsats":{"EndpointID":"13a69fbb945541b8cb833fc8e0a5eb48d894955168177229946436c5ac63fc8f","IPAddress":"10.9.9.9"}}}},
  {"Id":"cln-id","Names":["/core-lightning_lightningd_1"],"State":"running","NetworkSettings":{"Networks":{"docker-tunnelsats":{"EndpointID":"4efd2fa106abd32e9e44a8f549ee2391db1810f0c2fdb175260a4cc9f2b9ea13","IPAddress":"10.9.9.2"}}}},
  {"Id":"stopped-id","Names":["/old-lightning_lnd_1"],"State":"exited","NetworkSettings":{"Networks":{"docker-tunnelsats":{"IPAMConfig":{"IPv4Address":"10.9.9.9"},"EndpointID":"","IPAddress":""}}}},
  {"Id":"dead-id","Names":["/1a2b3c4d5e6f_lightning_lnd_1"],"State":"dead","NetworkSettings":{"Networks":{"docker-tunnelsats":{"IPAMConfig":{"IPv4Address":"10.9.9.9"},"EndpointID":"","IPAddress":""}}}},
  {"Id":"stale-id","Names":["/other_app_1"],"State":"running","NetworkSettings":{"Networks":{"docker-tunnelsats":{"IPAMConfig":{"IPv4Address":"10.9.9.3"},"EndpointID":"","IPAddress":""}}}},
  {"Id":"unrelated-id","Names":["/bitcoin_bitcoind_1"],"State":"exited","NetworkSettings":{"Networks":{"umbrel_main_network":{"EndpointID":"","IPAddress":""}}}}
]'

ensure_container_attached
[[ "$(cat "${EVENTS}")" == $'disconnect:core-lightning_lightningd_1\ndisconnect:stopped-id' ]]
[[ ! -f "${POLICY_TEST_STATE_FILE}.payload" ]]
[[ "${#TARGET_IPV4_ENDPOINTS[@]}" == "2" ]]
'''
    )

    assert result.returncode == 0, result.stderr
    assert "Detaching old-lightning_lnd_1 from docker-tunnelsats (IP=10.9.9.9)" in result.stderr


def test_docker_attach_treats_entry_without_endpoint_as_detached():
    result = run_bash(
        DOCKER_ATTACH_HARNESS
        + r'''
TARGET_BEFORE="${UMBREL_ENDPOINT},${STALE_ENDPOINT}"

# The B3 state: the entry exists, but it is no attachment.
[[ "$(docker_api GET /containers/target-id/json | jq -r '.NetworkSettings.Networks["docker-tunnelsats"].EndpointID')" == "" ]]

ensure_container_attached
[[ "$(cat "${EVENTS}")" == "connect" ]]
[[ "$(jq -r '.EndpointConfig.IPAMConfig.IPv4Address' "${POLICY_TEST_STATE_FILE}.payload")" == "10.9.9.9" ]]
[[ "$(jq -r '.EndpointConfig.GwPriority' "${POLICY_TEST_STATE_FILE}.payload")" == "100" ]]
[[ "${#TARGET_IPV4_ENDPOINTS[@]}" == "2" ]]
'''
    )

    assert result.returncode == 0, result.stderr
    assert "docker-tunnelsats entry without an endpoint; reconnecting" in result.stderr


@pytest.mark.parametrize(
    ("code", "message", "tolerated"),
    [
        ("500", "container target-id is not connected to network docker-tunnelsats", True),
        ("404", "container target-id is not connected to the network docker-tunnelsats", True),
        ("500", "failed to remove endpoint: device or resource busy", False),
        ("404", "network docker-tunnelsats not found", False),
    ],
)
def test_docker_attach_tolerates_only_not_connected_disconnect_errors(code, message, tolerated):
    result = run_bash(
        DOCKER_ATTACH_HARNESS
        + f'DISCONNECT_CODE="{code}"\nDISCONNECT_MESSAGE="{message}"\nEXPECT_TOLERATED="{tolerated}"\n'
        + r'''
TARGET_BEFORE="${UMBREL_ENDPOINT},${LOW_PRIORITY_ENDPOINT}"
# Docker may still list the target itself; it is never detached as another endpoint.
NETWORK_CONTAINERS='"target-id":{"Name":"lightning_lnd_1","EndpointID":"13a69fbb945541b8cb833fc8e0a5eb48d894955168177229946436c5ac63fc8f","IPv4Address":"10.9.9.9/25"}'

if [ "${EXPECT_TOLERATED}" = "True" ]; then
    ensure_container_attached
    [[ "$(cat "${EVENTS}")" == $'disconnect:target-id\nconnect' ]]
else
    if ensure_container_attached; then exit 1; fi
    [[ "$(cat "${EVENTS}")" == "disconnect:target-id" ]]
    [[ "${LAST_ERROR}" == "Failed to disconnect stale docker-tunnelsats endpoint from lightning_lnd_1: ${DISCONNECT_MESSAGE}" ]]
fi
'''
    )

    assert result.returncode == 0, result.stderr


def test_docker_attach_detaches_every_other_endpoint_before_connecting():
    result = run_bash(
        DOCKER_ATTACH_HARNESS
        + r'''
# Core Lightning holds the protected IP and an endpoint outlived its container.
NETWORK_CONTAINERS='"cln-id":{"Name":"core-lightning_lightningd_1","EndpointID":"4efd2fa106abd32e9e44a8f549ee2391db1810f0c2fdb175260a4cc9f2b9ea13","IPv4Address":"10.9.9.9/25"},"ep-1541c6aef9bb26cda145b9b2f91c613492ef15460da91cac79b31cce40881e65":{"Name":"old-lightning","EndpointID":"1541c6aef9bb26cda145b9b2f91c613492ef15460da91cac79b31cce40881e65","IPv4Address":"10.9.9.2/25"}'

ensure_container_attached
[[ "$(cat "${EVENTS}")" == $'disconnect:core-lightning_lightningd_1\ndisconnect:old-lightning\nconnect' ]]
'''
    )

    assert result.returncode == 0, result.stderr
    assert "Detaching core-lightning_lightningd_1 from docker-tunnelsats (IP=10.9.9.9)" in result.stderr
    assert "Detaching old-lightning from docker-tunnelsats (IP=10.9.9.2)" in result.stderr


@pytest.mark.parametrize(
    ("holder_ip", "network_code", "containers_code", "expected_error"),
    [
        (
            "10.9.9.9/25",
            "200",
            "200",
            "10.9.9.9 on docker-tunnelsats is held by core-lightning_lightningd_1, which could not be detached: endpoint is busy",
        ),
        (
            "10.9.9.2/25",
            "200",
            "200",
            "Failed to detach core-lightning_lightningd_1 from docker-tunnelsats: endpoint is busy",
        ),
        (
            "10.9.9.9/25",
            "500",
            "200",
            "Unable to inspect docker-tunnelsats endpoints: network inspect failed",
        ),
        (
            "10.9.9.9/25",
            "200",
            "500",
            "Unable to list containers configured for docker-tunnelsats: container list failed",
        ),
    ],
)
def test_docker_attach_fails_closed_when_another_endpoint_cannot_be_detached(
    holder_ip, network_code, containers_code, expected_error
):
    result = run_bash(
        DOCKER_ATTACH_HARNESS
        + f'HOLDER_IP="{holder_ip}"\nNETWORK_CODE="{network_code}"\n'
        + f'CONTAINERS_CODE="{containers_code}"\nEXPECTED_ERROR="{expected_error}"\n'
        + r'''
NETWORK_CONTAINERS='"cln-id":{"Name":"core-lightning_lightningd_1","EndpointID":"4efd2fa106abd32e9e44a8f549ee2391db1810f0c2fdb175260a4cc9f2b9ea13","IPv4Address":"'"${HOLDER_IP}"'"}'
DISCONNECT_CODE="500"
DISCONNECT_MESSAGE="endpoint is busy"

if ensure_container_attached; then exit 1; fi
[[ "${LAST_ERROR}" == "${EXPECTED_ERROR}" ]]
if grep -qx "connect" "${EVENTS}"; then exit 1; fi
[[ ! -f "${POLICY_TEST_STATE_FILE}.payload" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_docker_attach_reports_docker_connect_error_and_requires_endpoint_id():
    result = run_bash(
        DOCKER_ATTACH_HARNESS
        + r'''
CONNECT_CODE="403"
CONNECT_MESSAGE="Address already in use"
if ensure_container_attached; then exit 1; fi
[[ "${LAST_ERROR}" == "Failed to connect lightning_lnd_1 to docker-tunnelsats: Address already in use" ]]

# A connect that reports success but leaves no endpoint is not an attachment.
: > "${EVENTS}"
CONNECT_CODE="200"
CONNECT_MESSAGE=""
TARGET_AFTER="${UMBREL_ENDPOINT},${NO_ENDPOINT_ID_ENDPOINT}"
if ensure_container_attached; then exit 1; fi
[[ "$(cat "${EVENTS}")" == "connect" ]]
[[ "${LAST_ERROR}" == "Docker did not create a docker-tunnelsats endpoint for lightning_lnd_1" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_docker_route_verification_requires_priority_source_and_gateway():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TARGET_CONTAINER_ID="target-id"
TARGET_CONTAINER_NAME="lnd"
DOCKER_GW_PRIORITY_SUPPORTED="true"
ROUTE_MODE="safe"

refresh_docker_target_endpoints() {
    TARGET_IPV4_ENDPOINTS=(
        "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
        "10.21.0.9|10.21.0.0/16|10.21.0.1|0|100"
    )
}
docker_exec_route_get() {
    printf '%s\n' "$1" >> "${POLICY_TEST_STATE_FILE}.probes"
    if [ "${ROUTE_MODE}" = "safe" ]; then
        printf '%s via 10.9.9.1 dev eth1 src 10.9.9.9\n' "$1"
    elif [ "${ROUTE_MODE}" = "wrong-source" ]; then
        printf '%s via 10.21.0.1 dev eth0 src 10.21.0.9\n' "$1"
    else
        printf '%s via 10.9.9.1 dev eth1 src 10.9.9.9\n' "$1"
    fi
}

verify_docker_target_routes
[[ "$(cat "${POLICY_TEST_STATE_FILE}.probes")" == $'1.1.1.1\n8.8.8.8' ]]

ROUTE_MODE="wrong-source"
if verify_docker_target_routes; then exit 1; fi
[[ "${LAST_ERROR}" == *"Unsafe route to 1.1.1.1"* ]]

TARGET_IPV4_ENDPOINTS=()
refresh_docker_target_endpoints() {
    TARGET_IPV4_ENDPOINTS=(
        "10.9.9.9|10.9.9.0/25|10.9.9.1|1|100"
        "10.21.0.9|10.21.0.0/16|10.21.0.1|0|100"
    )
}
if verify_docker_target_routes; then exit 1; fi
[[ "${LAST_ERROR}" == *"does not outrank"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_docker_source_policy_protects_every_assigned_ipv4():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TARGET_CONTAINER_NAME="lnd"
RULES=""
ADD_COUNT=0

refresh_docker_target_endpoints() {
    TARGET_IPV4_ENDPOINTS=(
        "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
        "10.21.0.9|10.21.0.0/16|10.21.0.1|0|100"
    )
}
ip() {
    if [[ "$*" == "rule show pref "* ]]; then
        local pref="${4}"
        printf '%s' "${RULES}" | grep "^${pref}:" || true
        return 0
    fi
    if [[ "$1 $2" == "rule add" ]]; then
        ADD_COUNT=$((ADD_COUNT + 1))
        case "$*" in
            "rule add from "*" blackhole pref 32765")
                RULES+="32765:"$'\t'"from $4 blackhole"$'\n'
                ;;
            "rule add from "*" to "*" table main pref 32500")
                RULES+="32500:"$'\t'"from $4 to $6 lookup main"$'\n'
                ;;
            "rule add from "*" table 51820 pref 32764")
                RULES+="32764:"$'\t'"from $4 lookup 51820"$'\n'
                ;;
            *) return 1 ;;
        esac
        return 0
    fi
    return 1
}

ensure_docker_source_policy_rules
[[ "${RULES}" == *$'from 10.9.9.9 to 10.9.9.0/25 lookup main'* ]]
[[ "${RULES}" == *$'from 10.21.0.9 to 10.21.0.0/16 lookup main'* ]]
[[ "${RULES}" == *$'from 10.9.9.9 lookup 51820'* ]]
[[ "${RULES}" == *$'from 10.21.0.9 lookup 51820'* ]]
[[ "${RULES}" == *$'from 10.9.9.9 blackhole'* ]]
[[ "${RULES}" == *$'from 10.21.0.9 blackhole'* ]]
docker_source_policy_rules_are_synced

FIRST_ADD_COUNT="${ADD_COUNT}"
ensure_docker_source_policy_rules
[[ "${ADD_COUNT}" == "${FIRST_ADD_COUNT}" ]]

RULES="${RULES//$'32764:\tfrom 10.21.0.9 lookup 51820\n'/}"
if docker_source_policy_rules_are_synced; then exit 1; fi
'''
    )

    assert result.returncode == 0, result.stderr


def test_stale_docker_source_policy_is_retired_after_network_reconnect():
    result = run_bash(
        r'''
source "$1"

TARGET_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
    "10.21.0.10|10.21.0.0/16|10.21.0.1|0|100"
)
MANAGED_DOCKER_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
    "10.21.0.9|10.21.0.0/16|10.21.0.1|0|100"
)
DELETED=""
ip() {
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED+="$*"$'\n'
        return 0
    fi
    return 1
}

remove_stale_docker_source_policy_rules
[[ "${DOCKER_STALE_POLICY_CHANGED}" == "1" ]]
[[ "${DELETED}" == *"from 10.21.0.9 to 10.21.0.0/16 table main pref 32500"* ]]
[[ "${DELETED}" == *"from 10.21.0.9 table 51820 pref 32764"* ]]
[[ "${DELETED}" == *"from 10.21.0.9 blackhole pref 32762"* ]]
[[ "${DELETED}" == *"from 10.21.0.9 blackhole pref 32765"* ]]
[[ "${MANAGED_DOCKER_IPV4_ENDPOINTS[*]}" != *"10.21.0.9"* ]]
[[ "${MANAGED_DOCKER_IPV4_ENDPOINTS[*]}" == *"10.21.0.10"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_docker_policy_state_recovers_stale_sources_across_entrypoint_restart():
    result = run_bash(
        r'''
source "$1"

DOCKER_POLICY_STATE_LOADED="true"
MANAGED_DOCKER_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
    "10.21.0.9|10.21.0.0/16|10.21.0.1|0|100"
)
persist_managed_docker_policy_state
[[ "$(stat -c '%a' "${DOCKER_POLICY_STATE_FILE}")" == "600" ]]

# Simulate a fresh entrypoint process after Docker reassigned the ordinary IP.
DOCKER_POLICY_STATE_LOADED="false"
MANAGED_DOCKER_IPV4_ENDPOINTS=()
load_managed_docker_policy_state
[[ "${MANAGED_DOCKER_IPV4_ENDPOINTS[*]}" == *"10.21.0.9"* ]]

TARGET_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|501"
    "10.21.0.10|10.21.0.0/16|10.21.0.1|0|500"
)
DELETED=""
ip() {
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED+="$*"$'\n'
        return 0
    fi
    return 1
}
remove_stale_docker_source_policy_rules
[[ "${DELETED}" == *"from 10.21.0.9 table 51820 pref 32764"* ]]

# A second restart sees only the current ownership set.
DOCKER_POLICY_STATE_LOADED="false"
MANAGED_DOCKER_IPV4_ENDPOINTS=()
load_managed_docker_policy_state
[[ "${MANAGED_DOCKER_IPV4_ENDPOINTS[*]}" != *"10.21.0.9"* ]]
[[ "${MANAGED_DOCKER_IPV4_ENDPOINTS[*]}" == *"10.21.0.10"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_detection_failure_is_guarded_before_discovery_and_stays_fail_closed():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
EVENTS=""

ensure_source_blackhole_rule() { EVENTS+="guard:$1"$'\n'; }
detect_lightning_container() { EVENTS+="detect"$'\n'; return 1; }
cleanup_dataplane() { EVENTS+="cleanup:$1"$'\n'; }
write_state() { EVENTS+="state:${RULES_SYNCED}"$'\n'; }

if reconcile_once "test"; then exit 1; fi

[[ "${EVENTS}" == $'guard:10.21.21.9\nguard:10.21.21.96\ndetect\nguard:10.21.21.9\nguard:10.21.21.96\ncleanup:--keep-tunnel\nguard:10.21.21.9\nguard:10.21.21.96\nstate:false\n' ]]
'''
    )

    assert result.returncode == 0, result.stderr


# Issue #173: Standard Mode target selection. RUNNING is the /containers/json
# listing of running containers.
DOCKER_DETECTION_HARNESS = r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TUNNELSATS_META_PATH="${POLICY_TEST_STATE_FILE}.meta"
LND_RUNNING='{"Id":"lnd-id","Names":["/lightning_lnd_1"],"State":"running"}'
CLN_RUNNING='{"Id":"cln-id","Names":["/core-lightning_lightningd_1"],"State":"running"}'
CLN_UI_RUNNING='{"Id":"cln-app-id","Names":["/core-lightning_app_1"],"State":"running"}'
RUNNING="[]"
ALL_CONTAINERS=""
ALL_CONTAINERS_FAIL="false"

docker_api() {
    if [ "$1:$2" = "GET:/containers/json?all=0" ]; then
        printf '%s\n' "${RUNNING}"
        return 0
    fi
    if [ "$1:$2" = "GET:/containers/json?all=1" ]; then
        if [ "${ALL_CONTAINERS_FAIL}" = "true" ]; then
            return 1
        fi
        printf '%s\n' "${ALL_CONTAINERS:-${RUNNING}}"
        return 0
    fi
    return 1
}

restart_daemon_state() {
    PROTECTED_TARGET_IMPL=""
    PROTECTED_TARGET_CONTAINER=""
    PROTECTED_TARGET_STATE_LOADED="false"
    PROTECTED_TARGET_PERSISTED="false"
    DOCKER_EXPECTED_IMPL=""
    DOCKER_EXPECTED_CONTAINER=""
}
'''


def test_selected_node_type_is_never_switched_while_it_restarts():
    result = run_bash(
        DOCKER_DETECTION_HARNESS
        + r'''
# Core Lightning runs while umbrelOS recreates the selected LND container.
printf '%s\n' '{"nodeType":"lnd"}' > "${TUNNELSATS_META_PATH}"
RUNNING="[${CLN_RUNNING},${CLN_UI_RUNNING}]"
if detect_lightning_container; then exit 1; fi
[[ "${LAST_ERROR}" == "Waiting for the protected node to start: LND" ]]
[[ "${TARGET_IMPL}" == "lnd" ]]
[[ -z "${TARGET_CONTAINER_ID}" ]]
[[ -z "${TARGET_CONTAINER_NAME}" ]]

RUNNING="[${CLN_RUNNING},${LND_RUNNING}]"
detect_lightning_container
[[ "${TARGET_CONTAINER_ID}" == "lnd-id" ]]
[[ "${TARGET_IMPL}" == "lnd" ]]
[[ "${LN_TARGET_PORT}" == "9735" ]]

# The same holds for Core Lightning: no fallback to a running LND.
printf '%s\n' '{"nodeType":"CLN"}' > "${TUNNELSATS_META_PATH}"
RUNNING="[${LND_RUNNING}]"
if detect_lightning_container; then exit 1; fi
[[ "${LAST_ERROR}" == "Waiting for the protected node to start: Core Lightning" ]]
[[ "${TARGET_IMPL}" == "cln" ]]
[[ -z "${TARGET_CONTAINER_ID}" ]]

# Detection alone never records a protected node.
[[ ! -e "${DOCKER_TARGET_STATE_FILE}" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_last_protected_node_is_kept_without_node_type_across_daemon_restarts():
    result = run_bash(
        DOCKER_DETECTION_HARNESS
        + r'''
# A verified reconcile protected LND.
TARGET_IMPL="lnd"
TARGET_CONTAINER_NAME="lightning_lnd_1"
record_protected_target
[[ "$(jq -r '.version' "${DOCKER_TARGET_STATE_FILE}")" == "1" ]]
[[ "$(jq -r '.target_impl' "${DOCKER_TARGET_STATE_FILE}")" == "lnd" ]]
[[ "$(jq -r '.target_container' "${DOCKER_TARGET_STATE_FILE}")" == "lightning_lnd_1" ]]
[[ "$(stat -c '%a' "${DOCKER_TARGET_STATE_FILE}")" == "600" ]]

# The daemon restarts while umbrelOS recreates LND and Core Lightning runs.
restart_daemon_state
RUNNING="[${CLN_RUNNING}]"
if detect_lightning_container; then exit 1; fi
[[ "${LAST_ERROR}" == "Waiting for the protected node to start: LND (lightning_lnd_1)" ]]
[[ "${TARGET_IMPL}" == "lnd" ]]
[[ -z "${TARGET_CONTAINER_ID}" ]]

RUNNING="[${CLN_RUNNING},${LND_RUNNING}]"
detect_lightning_container
[[ "${TARGET_CONTAINER_ID}" == "lnd-id" ]]
[[ "${TARGET_IMPL}" == "lnd" ]]

# A record that cannot be written stays in memory for this daemon.
restart_daemon_state
rm -f "${DOCKER_TARGET_STATE_FILE}"
DOCKER_TARGET_STATE_FILE="${POLICY_TEST_STATE_FILE}.blocked/docker-target.json"
: > "${POLICY_TEST_STATE_FILE}.blocked"
LAST_ERROR=""
TARGET_IMPL="cln"
TARGET_CONTAINER_NAME="core-lightning_lightningd_1"
record_protected_target
[[ -z "${LAST_ERROR}" ]]
[[ "${PROTECTED_TARGET_IMPL}" == "cln" ]]
[[ "${PROTECTED_TARGET_PERSISTED}" == "false" ]]
RUNNING="[${LND_RUNNING}]"
if detect_lightning_container; then exit 1; fi
[[ "${LAST_ERROR}" == "Waiting for the protected node to start: Core Lightning (core-lightning_lightningd_1)" ]]
'''
    )

    assert result.returncode == 0, result.stderr
    assert "keeping Core Lightning as the protected node in memory" in result.stderr


def test_first_start_without_node_type_or_record_keeps_lnd_first_discovery():
    result = run_bash(
        DOCKER_DETECTION_HARNESS
        + r'''
# Only Core Lightning is installed.
RUNNING="[${CLN_UI_RUNNING},${CLN_RUNNING}]"
detect_lightning_container
[[ "${TARGET_CONTAINER_ID}" == "cln-id" ]]
[[ "${TARGET_CONTAINER_NAME}" == "core-lightning_lightningd_1" ]]
[[ "${TARGET_IMPL}" == "cln" ]]
[[ "${DOCKER_EXPECTED_IMPL}" == "cln" ]]
[[ "${LN_TARGET_PORT}" == "9736" ]]

# Both run and nothing is recorded yet: LND first, as before.
RUNNING="[${CLN_RUNNING},${LND_RUNNING}]"
detect_lightning_container
[[ "${TARGET_CONTAINER_ID}" == "lnd-id" ]]
[[ "${TARGET_IMPL}" == "lnd" ]]
[[ "${DOCKER_EXPECTED_IMPL}" == "lnd" ]]

RUNNING="[${CLN_UI_RUNNING}]"
if detect_lightning_container; then exit 1; fi
[[ -z "${LAST_ERROR}" ]]
[[ -z "${TARGET_IMPL}" ]]
'''
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "lnd_state",
    ["created", "restarting", "exited", "paused", "removing"],
)
def test_first_start_waits_for_lnd_when_lnd_container_exists_alongside_cln(lnd_state):
    result = run_bash(
        DOCKER_DETECTION_HARNESS
        + f'LND_STATE="{lnd_state}"\n'
        + r'''
LND_NON_RUNNING='{"Id":"lnd-id","Names":["/lightning_lnd_1"],"State":"'"${LND_STATE}"'"}'
RUNNING="[${CLN_UI_RUNNING},${CLN_RUNNING}]"
ALL_CONTAINERS="[${CLN_UI_RUNNING},${CLN_RUNNING},${LND_NON_RUNNING}]"

if detect_lightning_container; then exit 1; fi
[[ "${LAST_ERROR}" == "Waiting for the protected node to start: LND (lightning_lnd_1)" ]]
[[ "${TARGET_IMPL}" == "lnd" ]]
[[ "${DOCKER_EXPECTED_IMPL}" == "lnd" ]]
[[ "${DOCKER_EXPECTED_CONTAINER}" == "lightning_lnd_1" ]]
[[ -z "${TARGET_CONTAINER_ID}" ]]
[[ -z "${TARGET_CONTAINER_NAME}" ]]
[[ ! -e "${DOCKER_TARGET_STATE_FILE}" ]]

# If the all=1 container check fails, discovery fails closed instead of
# falling back to Core Lightning.
ALL_CONTAINERS_FAIL="true"
if detect_lightning_container; then exit 1; fi
[[ "${LAST_ERROR}" == "Unable to list Docker containers" ]]
[[ -z "${TARGET_CONTAINER_ID}" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_unreadable_protected_node_record_falls_back_to_discovery():
    result = run_bash(
        DOCKER_DETECTION_HARNESS
        + r'''
# A record that cannot be used counts as no record: discovery protects the
# running node, as on a first start, and the record is read once per start.
printf '%s\n' '{"version":1,"target_impl":"eclair","target_container":"eclair_1"}' > "${DOCKER_TARGET_STATE_FILE}"
RUNNING="[${CLN_RUNNING},${LND_RUNNING}]"
detect_lightning_container
[[ "${TARGET_CONTAINER_ID}" == "lnd-id" ]]
[[ -z "${PROTECTED_TARGET_IMPL}" ]]
RUNNING="[${CLN_RUNNING}]"
detect_lightning_container
[[ "${TARGET_CONTAINER_ID}" == "cln-id" ]]

# The next verified reconcile rewrites the record.
record_protected_target
[[ "$(jq -r '.target_impl' "${DOCKER_TARGET_STATE_FILE}")" == "cln" ]]
[[ "$(jq -r '.target_container' "${DOCKER_TARGET_STATE_FILE}")" == "core-lightning_lightningd_1" ]]

# An unsafe container name and an empty file are ignored the same way.
restart_daemon_state
printf '%s\n' '{"version":1,"target_impl":"cln","target_container":"cln; rm -rf /"}' > "${DOCKER_TARGET_STATE_FILE}"
RUNNING="[${CLN_RUNNING},${LND_RUNNING}]"
detect_lightning_container
[[ "${TARGET_CONTAINER_ID}" == "lnd-id" ]]
[[ -z "${PROTECTED_TARGET_CONTAINER}" ]]
restart_daemon_state
: > "${DOCKER_TARGET_STATE_FILE}"
RUNNING="[${CLN_RUNNING}]"
detect_lightning_container
[[ "${TARGET_CONTAINER_ID}" == "cln-id" ]]

# A selected node type takes precedence and never reads the record.
restart_daemon_state
printf '%s\n' '{"nodeType":"lnd"}' > "${TUNNELSATS_META_PATH}"
if detect_lightning_container; then exit 1; fi
[[ "${LAST_ERROR}" == "Waiting for the protected node to start: LND" ]]
[[ "${PROTECTED_TARGET_STATE_LOADED}" == "false" ]]
'''
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr.count("because it is malformed; using node discovery") == 3


def test_protected_node_is_recorded_only_after_a_verified_reconcile():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
STATE_FILE="${POLICY_TEST_STATE_FILE}.json"
DOCKER_SOCK="${POLICY_TEST_STATE_FILE}.sock"
python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' "${DOCKER_SOCK}"

ensure_reconcile_kill_switch() { return 0; }
detect_lightning_container() {
    TARGET_CONTAINER_ID="cln-id"
    TARGET_CONTAINER_NAME="core-lightning_lightningd_1"
    TARGET_IMPL="cln"
    DOCKER_TARGET_IP="10.9.9.9"
}
ensure_ipv6_containment() { return 0; }
ipv6_containment_is_synced() { return 0; }
ensure_docker_network() { return 0; }
ensure_container_attached() { LAST_ERROR="attach failed"; return 1; }
resolve_bridge_name() { return 0; }
ensure_wg_up() { return 0; }
wireguard_handshake_is_fresh() { return 0; }
ensure_policy_routing() { POLICY_CHANGED=0; return 0; }
ensure_nat_forward_rules() { NAT_CHANGED=0; return 0; }
rules_are_synced() { return 0; }
remove_reconcile_kill_switch() { return 0; }
cleanup_dataplane() { :; }

if reconcile_once "periodic"; then exit 1; fi
[[ ! -e "${DOCKER_TARGET_STATE_FILE}" ]]

ensure_container_attached() { return 0; }
reconcile_once "periodic"
[[ "${RULES_SYNCED}" == "true" ]]
[[ -z "${LAST_ERROR}" ]]
[[ "$(jq -r '.target_impl' "${DOCKER_TARGET_STATE_FILE}")" == "cln" ]]
[[ "$(jq -r '.target_container' "${DOCKER_TARGET_STATE_FILE}")" == "core-lightning_lightningd_1" ]]
[[ "$(jq -r '.last_error' "${STATE_FILE}")" == "null" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_waiting_for_the_protected_node_keeps_its_fallback_blackholes():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TUNNELSATS_META_PATH="${POLICY_TEST_STATE_FILE}.meta"
printf '%s\n' '{"nodeType":"lnd"}' > "${TUNNELSATS_META_PATH}"
STATE_FILE="${POLICY_TEST_STATE_FILE}.json"
DOCKER_SOCK="${POLICY_TEST_STATE_FILE}.sock"
python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' "${DOCKER_SOCK}"
DOCKER_LOG="${POLICY_TEST_STATE_FILE}.docker"
: > "${DOCKER_LOG}"

# The previous reconcile protected LND. umbrelOS is recreating it and only
# Core Lightning runs right now.
DOCKER_POLICY_STATE_LOADED="true"
MANAGED_DOCKER_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|100"
    "10.21.21.9|10.21.0.0/16|10.21.0.1|0|0"
)
RULES=$'32500:\tfrom 10.9.9.9 to 10.9.9.0/25 lookup main\n32500:\tfrom 10.21.21.9 to 10.21.0.0/16 lookup main\n32764:\tfrom 10.9.9.9 lookup 51820\n32764:\tfrom 10.21.21.9 lookup 51820\n32765:\tfrom 10.9.9.9 blackhole\n32765:\tfrom 10.21.21.9 blackhole\n'

docker_api() {
    printf '%s %s\n' "$1" "$2" >> "${DOCKER_LOG}"
    if [ "$1:$2" = "GET:/containers/json?all=0" ]; then
        printf '%s\n' '[{"Id":"cln-id","Names":["/core-lightning_lightningd_1"]},{"Id":"cln-app-id","Names":["/core-lightning_app_1"]}]'
        return 0
    fi
    return 1
}
docker_api_with_code() {
    printf '%s %s\n' "$1" "$2" >> "${DOCKER_LOG}"
    printf '%s' '{"message":"unexpected request"}HTTPSTATUS:500'
}
remove_tagged_iptables_rules() { :; }
get_target_subnet() { printf '%s\n' "10.21.0.0/16"; }
ip() {
    local spec
    local pref
    local line
    case "$1 $2" in
        "rule show")
            if [ "${3:-}" = "pref" ]; then
                printf '%s' "${RULES}" | grep "^${4}:" || true
            else
                printf '%s' "${RULES}"
            fi
            return 0
            ;;
        "rule add"|"rule del")
            spec="${*:3}"
            pref="${spec##* pref }"
            spec="${spec% pref *}"
            spec="${spec/ table / lookup }"
            line="${pref}:"$'\t'"${spec}"
            if [ "$2" = "add" ]; then
                RULES+="${line}"$'\n'
                return 0
            fi
            if ! printf '%s' "${RULES}" | grep -qxF -- "${line}"; then
                return 2
            fi
            RULES="$(printf '%s' "${RULES}" | grep -vxF -- "${line}" || true)"$'\n'
            return 0
            ;;
    esac
    return 1
}

if reconcile_once "periodic"; then exit 1; fi

[[ "${LAST_ERROR}" == "Waiting for the protected node to start: LND" ]]
[[ "$(jq -r '.target_impl' "${STATE_FILE}")" == "lnd" ]]
[[ "$(jq -r '.rules_synced' "${STATE_FILE}")" == "false" ]]
[[ "$(jq -r '.last_error' "${STATE_FILE}")" == "Waiting for the protected node to start: LND" ]]

# Core Lightning was neither attached nor routed.
[[ "$(cat "${DOCKER_LOG}")" == "GET /containers/json?all=0" ]]
[[ "${RULES}" != *"10.21.21.96"* ]]

# LND keeps its fallback blackholes while its tunnel routes are withdrawn, so
# the recreated container is blocked from its first packet.
printf '%s' "${RULES}" | grep -qxF $'32765:\tfrom 10.21.21.9 blackhole'
printf '%s' "${RULES}" | grep -qxF $'32765:\tfrom 10.9.9.9 blackhole'
printf '%s' "${RULES}" | grep -qxF $'32762:\tfrom 10.9.9.0/25 blackhole'
if printf '%s' "${RULES}" | grep -qF $'32764:\tfrom 10.21.21.9 lookup 51820'; then exit 1; fi
if printf '%s' "${RULES}" | grep -qF $'32500:\tfrom 10.21.21.9 to'; then exit 1; fi
'''
    )

    assert result.returncode == 0, result.stderr


def test_expected_docker_node_static_ip_fallback_blackhole_is_installed_before_discovery():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TUNNELSATS_META_PATH="${POLICY_TEST_STATE_FILE}.meta"
STATE_FILE="${POLICY_TEST_STATE_FILE}.json"
DOCKER_SOCK="${POLICY_TEST_STATE_FILE}.sock"
python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' "${DOCKER_SOCK}"
RULES=""
PRE_DISCOVERY_RULES_FILE="${POLICY_TEST_STATE_FILE}.pre_rules"
: > "${PRE_DISCOVERY_RULES_FILE}"
ALL_CONTAINERS='[{"Id":"cln-id","Names":["/core-lightning_lightningd_1"],"State":"running"},{"Id":"lnd-id","Names":["/lightning_lnd_1"],"State":"exited"}]'

remove_tagged_iptables_rules() { :; }
get_target_subnet() { printf '%s\n' "10.21.0.0/16"; }
ip() {
    local spec
    local pref
    local line
    case "$1 $2" in
        "rule show")
            if [ "${3:-}" = "pref" ]; then
                printf '%s' "${RULES}" | grep "^${4}:" || true
            else
                printf '%s' "${RULES}"
            fi
            return 0
            ;;
        "rule add"|"rule del")
            spec="${*:3}"
            pref="${spec##* pref }"
            spec="${spec% pref *}"
            spec="${spec/ table / lookup }"
            line="${pref}:"$'\t'"${spec}"
            if [ "$2" = "add" ]; then
                RULES+="${line}"$'\n'
                return 0
            fi
            if ! printf '%s' "${RULES}" | grep -qxF -- "${line}"; then
                return 2
            fi
            RULES="$(printf '%s' "${RULES}" | grep -vxF -- "${line}" || true)"$'\n'
            return 0
            ;;
    esac
    return 1
}
docker_api() {
    printf '%s' "${RULES}" > "${PRE_DISCOVERY_RULES_FILE}"
    if [ "$1:$2" = "GET:/containers/json?all=0" ]; then
        printf '%s\n' '[{"Id":"cln-id","Names":["/core-lightning_lightningd_1"],"State":"running"}]'
        return 0
    fi
    if [ "$1:$2" = "GET:/containers/json?all=1" ]; then
        printf '%s\n' "${ALL_CONTAINERS}"
        return 0
    fi
    return 1
}

# 1. Host reboot with nodeType=lnd: daemon startup and pre-discovery install
# the 10.21.21.9 fallback blackhole before container discovery runs.
printf '%s\n' '{"nodeType":"lnd"}' > "${TUNNELSATS_META_PATH}"
ensure_reconcile_kill_switch
printf '%s' "${RULES}" | grep -qxF $'32765:\tfrom 10.21.21.9 blackhole'
printf '%s' "${RULES}" | grep -qxF $'32762:\tfrom 10.9.9.0/25 blackhole'

RULES=""
: > "${PRE_DISCOVERY_RULES_FILE}"
if reconcile_once "startup"; then exit 1; fi
grep -qxF $'32765:\tfrom 10.21.21.9 blackhole' "${PRE_DISCOVERY_RULES_FILE}"
printf '%s' "${RULES}" | grep -qxF $'32765:\tfrom 10.21.21.9 blackhole'
[[ "${RULES}" != *"10.21.21.96"* ]]

# 2. nodeType=core-lightning (and cln) installs 10.21.21.96 at startup and
# retires the previous 10.21.21.9 pre-discovery blackhole.
printf '%s\n' '{"nodeType":"core-lightning"}' > "${TUNNELSATS_META_PATH}"
ensure_reconcile_kill_switch
printf '%s' "${RULES}" | grep -qxF $'32765:\tfrom 10.21.21.96 blackhole'
[[ "${RULES}" != *"from 10.21.21.9 "* ]]

# 3. Without nodeType, /data/tunnelsats-docker-target.json installs the
# recorded implementation's static IP blackhole before container discovery
# and caches PROTECTED_TARGET_STATE_LOADED in the current shell.
rm -f "${TUNNELSATS_META_PATH}"
RULES=""
PROTECTED_TARGET_IMPL=""
PROTECTED_TARGET_CONTAINER=""
PROTECTED_TARGET_STATE_LOADED="false"
PROTECTED_TARGET_PERSISTED="false"
DOCKER_EXPECTED_IMPL=""
DOCKER_EXPECTED_CONTAINER=""
printf '%s\n' '{"version":1,"target_impl":"cln","target_container":"core-lightning_lightningd_1"}' > "${DOCKER_TARGET_STATE_FILE}"
ensure_reconcile_kill_switch
printf '%s' "${RULES}" | grep -qxF $'32765:\tfrom 10.21.21.96 blackhole'
[[ "${PROTECTED_TARGET_STATE_LOADED}" == "true" ]]
[[ "${PROTECTED_TARGET_IMPL}" == "cln" ]]

# 4. First start without nodeType or record, when LND exists stopped alongside
# a running CLN container: waiting path installs the 10.21.21.9 blackhole.
rm -f "${DOCKER_TARGET_STATE_FILE}"
RULES=""
PROTECTED_TARGET_IMPL=""
PROTECTED_TARGET_CONTAINER=""
PROTECTED_TARGET_STATE_LOADED="false"
PROTECTED_TARGET_PERSISTED="false"
DOCKER_EXPECTED_IMPL=""
DOCKER_EXPECTED_CONTAINER=""
TARGET_IMPL=""
if reconcile_once "startup"; then exit 1; fi
[[ "${LAST_ERROR}" == "Waiting for the protected node to start: LND (lightning_lnd_1)" ]]
printf '%s' "${RULES}" | grep -qxF $'32765:\tfrom 10.21.21.9 blackhole'
[[ "${RULES}" != *"10.21.21.96"* ]]

# 5. If /containers/json?all=0 fails or returns non-array JSON while nodeType
# is configured, TARGET_IMPL stays set and the Docker API/parse error is kept.
printf '%s\n' '{"nodeType":"lnd"}' > "${TUNNELSATS_META_PATH}"
docker_api() { return 1; }
if detect_lightning_container; then exit 1; fi
[[ "${TARGET_IMPL}" == "lnd" ]]
[[ "${DOCKER_EXPECTED_IMPL}" == "lnd" ]]
[[ "${LAST_ERROR}" == "Unable to list running Docker containers" ]]

docker_api() { printf '%s\n' '{"message":"bad response"}'; return 0; }
if detect_lightning_container; then exit 1; fi
[[ "${TARGET_IMPL}" == "lnd" ]]
[[ "${DOCKER_EXPECTED_IMPL}" == "lnd" ]]
[[ "${LAST_ERROR}" == "Unable to parse Docker containers" ]]

rm -f "${TUNNELSATS_META_PATH}"
if detect_lightning_container; then exit 1; fi
[[ "${LAST_ERROR}" == "Unable to parse Docker containers" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_remove_stale_docker_source_policy_rules_preserves_expected_static_umbrel_ip_blackhole():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TUNNELSATS_META_PATH="${POLICY_TEST_STATE_FILE}.meta"
printf '%s\n' '{"nodeType":"lnd"}' > "${TUNNELSATS_META_PATH}"

TARGET_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
    "10.21.0.10|10.21.0.0/16|10.21.0.1|0|100"
)
MANAGED_DOCKER_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
    "10.21.21.9|10.21.0.0/16|10.21.0.1|0|100"
    "10.21.0.9|10.21.0.0/16|10.21.0.1|0|100"
)
DELETED=""
ip() {
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED+="$*"$'\n'
        return 0
    fi
    return 1
}

remove_stale_docker_source_policy_rules
[[ "${DOCKER_STALE_POLICY_CHANGED}" == "1" ]]
[[ "${DELETED}" == *"from 10.21.21.9 to 10.21.0.0/16 table main pref 32500"* ]]
[[ "${DELETED}" == *"from 10.21.21.9 table 51820 pref 32764"* ]]
[[ "${DELETED}" == *"from 10.21.21.9 blackhole pref 32762"* ]]
[[ "${DELETED}" != *"from 10.21.21.9 blackhole pref 32765"* ]]
[[ "${DELETED}" == *"from 10.21.0.9 blackhole pref 32765"* ]]

# Switching expected node to CLN retires LND's 10.21.21.9 blackhole while
# preserving CLN's 10.21.21.96 blackhole.
printf '%s\n' '{"nodeType":"cln"}' > "${TUNNELSATS_META_PATH}"
MANAGED_DOCKER_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
    "10.21.21.9|10.21.0.0/16|10.21.0.1|0|100"
    "10.21.21.96|10.21.0.0/16|10.21.0.1|0|100"
)
DELETED=""
remove_stale_docker_source_policy_rules
[[ "${DELETED}" == *"from 10.21.21.9 blackhole pref 32765"* ]]
[[ "${DELETED}" != *"from 10.21.21.96 blackhole pref 32765"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "failed_stage",
    ["docker_network", "container_attach", "bridge", "wireguard", "policy", "nat"],
)
def test_each_reconciliation_failure_restores_the_kill_switch(failed_stage):
    result = run_bash(
        rf'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
FAILED_STAGE="{failed_stage}"
GUARD_COUNT=0
CLEANUP_COUNT=0

ensure_source_blackhole_rule() {{ GUARD_COUNT=$((GUARD_COUNT + 1)); }}
detect_lightning_container() {{ DOCKER_TARGET_IP="10.21.21.9"; TARGET_CONTAINER_NAME="lnd"; return 0; }}
stage() {{ [[ "${{FAILED_STAGE}}" != "$1" ]]; }}
ensure_docker_network() {{ stage docker_network; }}
ensure_container_attached() {{ stage container_attach; }}
resolve_bridge_name() {{ stage bridge; }}
ensure_wg_up() {{ stage wireguard; }}
wireguard_handshake_is_fresh() {{ return 0; }}
ensure_policy_routing() {{ POLICY_CHANGED=0; stage policy; }}
ensure_nat_forward_rules() {{ NAT_CHANGED=0; stage nat; }}
rules_are_synced() {{ return 0; }}
cleanup_dataplane() {{ [[ "$1" == "--keep-tunnel" ]]; CLEANUP_COUNT=$((CLEANUP_COUNT + 1)); }}
write_state() {{ :; }}

if reconcile_once "test"; then exit 1; fi
[[ "${{CLEANUP_COUNT}}" == "1" ]]
[[ "${{GUARD_COUNT}}" == "6" ]]
[[ "${{RULES_SYNCED}}" == "false" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_failed_precleanup_guard_still_cleans_partial_dataplane_and_retries_guard():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
GUARD_COUNT=0
CLEANUP_COUNT=0
STATE_ERROR=""

ensure_reconcile_kill_switch() {
    GUARD_COUNT=$((GUARD_COUNT + 1))
    if [ "${GUARD_COUNT}" = "1" ]; then
        LAST_ERROR="pre-cleanup guard failed"
        return 1
    fi
    return 0
}
cleanup_dataplane() {
    [[ "$1" == "--keep-tunnel" ]]
    CLEANUP_COUNT=$((CLEANUP_COUNT + 1))
}
write_state() { STATE_ERROR="${LAST_ERROR}"; }

LAST_ERROR="NAT staging failed"
if fail_reconcile_closed; then exit 1; fi

[[ "${CLEANUP_COUNT}" == "1" ]]
[[ "${GUARD_COUNT}" == "2" ]]
[[ "${STATE_ERROR}" == *"NAT staging failed"* ]]
[[ "${STATE_ERROR}" == *"pre-cleanup kill switch warning: pre-cleanup guard failed"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_stale_wireguard_handshake_never_activates_policy_routing():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
POLICY_COUNT=0
CLEANUP_COUNT=0

ensure_source_blackhole_rule() { :; }
detect_lightning_container() { DOCKER_TARGET_IP="10.21.21.9"; return 0; }
ensure_docker_network() { return 0; }
ensure_container_attached() { return 0; }
resolve_bridge_name() { return 0; }
ensure_wg_up() { return 0; }
wireguard_handshake_is_fresh() { LAST_ERROR="WireGuard handshake is stale"; return 1; }
ensure_policy_routing() { POLICY_COUNT=$((POLICY_COUNT + 1)); return 0; }
cleanup_dataplane() { CLEANUP_COUNT=$((CLEANUP_COUNT + 1)); }
write_state() { :; }

if reconcile_once "test"; then exit 1; fi
[[ "${POLICY_COUNT}" == "0" ]]
[[ "${CLEANUP_COUNT}" == "1" ]]
[[ "${LAST_ERROR}" == *"handshake is stale"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_unsynced_dataplane_is_requarantined_and_reported_as_failure():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
CLEANUP_COUNT=0
RELEASE_COUNT=0

ensure_source_blackhole_rule() { :; }
detect_lightning_container() { DOCKER_TARGET_IP="10.21.21.9"; return 0; }
ensure_docker_network() { return 0; }
ensure_container_attached() { return 0; }
resolve_bridge_name() { return 0; }
ensure_wg_up() { return 0; }
wireguard_handshake_is_fresh() { return 0; }
ensure_policy_routing() { POLICY_CHANGED=0; return 0; }
ensure_nat_forward_rules() { NAT_CHANGED=0; return 0; }
rules_are_synced() { return 1; }
remove_reconcile_kill_switch() { RELEASE_COUNT=$((RELEASE_COUNT + 1)); }
cleanup_dataplane() { CLEANUP_COUNT=$((CLEANUP_COUNT + 1)); }
write_state() { :; }

if reconcile_once "test"; then exit 1; fi
[[ "${RELEASE_COUNT}" == "0" ]]
[[ "${CLEANUP_COUNT}" == "1" ]]
[[ "${RULES_SYNCED}" == "false" ]]
[[ "${LAST_ERROR}" == "Dataplane rules are not fully synced" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_guard_is_released_only_after_staged_and_active_verification():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
VERIFY_COUNT=0
RELEASE_COUNT=0
CLEANUP_COUNT=0

ensure_source_blackhole_rule() { :; }
detect_lightning_container() { DOCKER_TARGET_IP="10.21.21.9"; TARGET_CONTAINER_NAME="lnd"; return 0; }
ensure_docker_network() { return 0; }
ensure_container_attached() { return 0; }
resolve_bridge_name() { return 0; }
ensure_wg_up() { return 0; }
wireguard_handshake_is_fresh() { return 0; }
ensure_policy_routing() { POLICY_CHANGED=1; return 0; }
ensure_nat_forward_rules() { NAT_CHANGED=1; return 0; }
rules_are_synced() { VERIFY_COUNT=$((VERIFY_COUNT + 1)); return 0; }
remove_reconcile_kill_switch() { RELEASE_COUNT=$((RELEASE_COUNT + 1)); return 0; }
cleanup_dataplane() { CLEANUP_COUNT=$((CLEANUP_COUNT + 1)); }
write_state() { :; }

reconcile_once "test"
[[ "${VERIFY_COUNT}" == "2" ]]
[[ "${RELEASE_COUNT}" == "1" ]]
[[ "${CLEANUP_COUNT}" == "0" ]]
[[ "${RULES_SYNCED}" == "true" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_wireguard_handshake_freshness_rejects_missing_and_stale_values():
    result = run_bash(
        r'''
source "$1"

HANDSHAKE=0
wg() { printf 'peer-key\t%s\n' "${HANDSHAKE}"; }
date() { printf '%s\n' 1000; }

if wireguard_handshake_is_fresh; then exit 1; fi
[[ "${LAST_ERROR}" == *"no completed handshake"* ]]
HANDSHAKE=819
if wireguard_handshake_is_fresh; then exit 1; fi
[[ "${LAST_ERROR}" == *"handshake is stale"* ]]
HANDSHAKE=820
wireguard_handshake_is_fresh
'''
    )

    assert result.returncode == 0, result.stderr


def test_runtime_wireguard_config_adds_keepalive_for_legacy_peer_idempotently():
    result = run_bash(
        r'''
source "$1"

CONFIG_FILE="${POLICY_TEST_STATE_FILE}.conf"
cat > "${CONFIG_FILE}" <<'EOF_CONFIG'
[Interface]
PrivateKey = client-key

[Peer]
PublicKey = server-key
AllowedIPs = 0.0.0.0/0
Endpoint = vpn.example.test:51820
EOF_CONFIG

ensure_runtime_wireguard_keepalive "${CONFIG_FILE}"
[[ "$(grep -c '^PersistentKeepalive = 25$' "${CONFIG_FILE}")" == "1" ]]

ensure_runtime_wireguard_keepalive "${CONFIG_FILE}"
[[ "$(grep -c '^PersistentKeepalive = 25$' "${CONFIG_FILE}")" == "1" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_fail_closed_policy_prerequisites_require_both_blackholes_and_wg_default():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
DOCKER_TARGET_IP="10.21.21.9"
RULES=$'32765:\tfrom 10.21.21.9 blackhole\n'
ROUTES=$'default dev tunnelsatsv2 metric 2\nblackhole default metric 3\n'

ip() {
    if [[ "$*" == "rule show pref 32765" ]]; then printf '%s' "${RULES}"; return 0; fi
    if [[ "$*" == "route show table 51820" ]]; then printf '%s' "${ROUTES}"; return 0; fi
    return 1
}

fail_closed_policy_prerequisites_are_synced
RULES=""
if fail_closed_policy_prerequisites_are_synced; then exit 1; fi
RULES=$'32765:\tfrom 10.21.21.9 blackhole\n'
ROUTES=$'default dev tunnelsatsv2 metric 2\n'
if fail_closed_policy_prerequisites_are_synced; then exit 1; fi
ROUTES=$'blackhole default metric 3\n'
if fail_closed_policy_prerequisites_are_synced; then exit 1; fi
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_lnd_target_must_be_colocated():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
TUNNELSATS_K8S_NODE_NAME="worker-a"
LND_K8S_SERVICE="lnd"
LND_K8S_NAMESPACE="lightning"
LND_K8S_POD_SELECTOR="app=lnd"
CLN_K8S_SERVICE=""

ensure_k3s_egress_guard_additive() { return 0; }
ensure_fallback_blackhole_rule() { return 0; }
ensure_ipv6_source_blackhole_rule() { return 0; }
resolve_svc_ip() {
    printf '%s\n' "10.43.0.10"
}
k8s_api() {
    printf '%s\n' '{"items":[{"metadata":{"name":"lnd-remote","labels":{"app":"lnd"}},"spec":{"nodeName":"worker-b"},"status":{"phase":"Running","podIP":"10.42.2.9","conditions":[{"type":"Ready","status":"True"}]}},{"metadata":{"name":"lnd-unready","labels":{"app":"lnd"}},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.5","conditions":[{"type":"Ready","status":"False"}]}},{"metadata":{"name":"lnd-terminating","labels":{"app":"lnd"},"deletionTimestamp":"2026-07-31T08:00:00Z"},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.6","conditions":[{"type":"Ready","status":"True"}]}},{"metadata":{"name":"lnd-local","labels":{"app":"lnd"}},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.7","podIPs":[{"ip":"10.42.1.7"},{"ip":"2001:db8:42::7"}],"conditions":[{"type":"Ready","status":"True"}]}}]}'
}

detect_k3s_target
[[ "${TARGET_IMPL}" == "lnd" ]]
[[ "${TARGET_CONTAINER_NAME}" == "lnd" ]]
[[ "${DOCKER_TARGET_IP}" == "10.42.1.7" ]]
[[ "${TARGET_IPV6_ADDRESSES[0]}" == "2001:db8:42::7" ]]
[[ "${TARGET_HAS_IPV6_DEFAULT_ROUTE}" == "true" ]]
[[ "${LN_TARGET_PORT}" == "9735" ]]
[[ -z "${LAST_ERROR}" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_cln_target_must_be_colocated():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
TUNNELSATS_K8S_NODE_NAME="worker-b"
LND_K8S_SERVICE=""
CLN_K8S_SERVICE="cln"
CLN_K8S_NAMESPACE="lightning"
CLN_K8S_POD_SELECTOR="app=cln"

ensure_k3s_egress_guard_additive() { return 0; }
ensure_fallback_blackhole_rule() { return 0; }
resolve_svc_ip() {
    printf '%s\n' "10.43.0.11"
}
k8s_api() {
    printf '%s\n' '{"items":[{"metadata":{"name":"cln-0","labels":{"app":"cln"}},"spec":{"nodeName":"worker-b"},"status":{"phase":"Running","podIP":"10.42.2.8","conditions":[{"type":"Ready","status":"True"}]}}]}'
}

detect_k3s_target
[[ "${TARGET_IMPL}" == "cln" ]]
[[ "${TARGET_CONTAINER_NAME}" == "cln" ]]
[[ "${DOCKER_TARGET_IP}" == "10.42.2.8" ]]
[[ "${LN_TARGET_PORT}" == "9736" ]]
[[ -z "${LAST_ERROR}" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_cross_node_target_fails_closed_before_dataplane_activation():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
TUNNELSATS_K8S_NODE_NAME="worker-a"
LND_K8S_SERVICE="lnd"
LND_K8S_NAMESPACE="lightning"
LND_K8S_POD_SELECTOR="app=lnd"
CLN_K8S_SERVICE=""
CLEANUP_COUNT=0
WG_UP_COUNT=0
STATE_ERROR=""
STATE_SYNCED=""
STATE_TARGET_IP=""

resolve_svc_ip() {
    printf '%s\n' "10.43.0.10"
}
k8s_api() {
    printf '%s\n' '{"items":[{"metadata":{"name":"lnd-0","labels":{"app":"lnd"}},"spec":{"nodeName":"worker-b"},"status":{"phase":"Running","podIP":"10.42.2.7"}}]}'
}
cleanup_dataplane() {
    [[ "${1:-}" == "--keep-tunnel" ]]
    CLEANUP_COUNT=$((CLEANUP_COUNT + 1))
}
ensure_wg_up() {
    WG_UP_COUNT=$((WG_UP_COUNT + 1))
}
write_state() {
    STATE_ERROR="${LAST_ERROR}"
    STATE_SYNCED="${RULES_SYNCED}"
    STATE_TARGET_IP="${DOCKER_TARGET_IP}"
}

if reconcile_once "test"; then
    exit 1
fi

[[ "${CLEANUP_COUNT}" == "1" ]]
[[ "${WG_UP_COUNT}" == "0" ]]
[[ "${STATE_SYNCED}" == "false" ]]
[[ -z "${STATE_TARGET_IP}" ]]
[[ "${STATE_ERROR}" == *"Pod co-location required"* ]]
[[ "${STATE_ERROR}" == *"TunnelSats node=worker-a"* ]]
[[ "${STATE_ERROR}" == *"LND pod=lightning/lnd-0 node=worker-b"* ]]
[[ "${STATE_ERROR}" == *"Check podAffinity in k3s/deployment.yaml or node scheduling labels."* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_wireguard_failure_blackholes_new_target_before_returning():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
BLACKHOLE_COUNT=0
POLICY_COUNT=0
STATE_ERROR=""
STATE_SYNCED=""

detect_lightning_container() {
    TARGET_CONTAINER_NAME="lnd"
    TARGET_IMPL="lnd"
    DOCKER_TARGET_IP="10.42.1.7"
    return 0
}
ensure_docker_network() { return 0; }
ensure_container_attached() { return 0; }
resolve_bridge_name() { return 0; }
ensure_fallback_blackhole_rule() {
    [[ "$1" == "10.42.1.7" ]]
    BLACKHOLE_COUNT=$((BLACKHOLE_COUNT + 1))
    BLACKHOLE_CHANGED="1"
    return 0
}
ensure_wg_up() {
    LAST_ERROR="Failed to bring up WireGuard"
    return 1
}
ensure_policy_routing() {
    POLICY_COUNT=$((POLICY_COUNT + 1))
    return 0
}
write_state() {
    STATE_ERROR="${LAST_ERROR}"
    STATE_SYNCED="${RULES_SYNCED}"
}

if reconcile_once "test"; then
    exit 1
fi

[[ "${BLACKHOLE_COUNT}" == "1" ]]
[[ "${POLICY_COUNT}" == "0" ]]
[[ "${STATE_SYNCED}" == "false" ]]
[[ "${STATE_ERROR}" == "Failed to bring up WireGuard" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_blackhole_failure_keeps_emergency_egress_guard():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
GUARD_COUNT=0
GUARD_REMOVE_COUNT=0
WG_UP_COUNT=0
STATE_ERROR=""

detect_lightning_container() {
    TARGET_CONTAINER_NAME="lnd"
    TARGET_IMPL="lnd"
    DOCKER_TARGET_IP="10.42.1.7"
    return 0
}
ensure_k3s_egress_guard() {
    [[ "$1" == "10.42.1.7" ]]
    GUARD_COUNT=$((GUARD_COUNT + 1))
    return 0
}
remove_k3s_egress_guards() {
    GUARD_REMOVE_COUNT=$((GUARD_REMOVE_COUNT + 1))
    return 0
}
ensure_fallback_blackhole_rule() {
    LAST_ERROR="k3s: Failed to protect selected pod before WireGuard startup"
    return 1
}
ensure_wg_up() {
    WG_UP_COUNT=$((WG_UP_COUNT + 1))
    return 0
}
write_state() {
    STATE_ERROR="${LAST_ERROR}"
}

if reconcile_once "test"; then
    exit 1
fi

[[ "${GUARD_COUNT}" == "1" ]]
[[ "${GUARD_REMOVE_COUNT}" == "0" ]]
[[ "${WG_UP_COUNT}" == "0" ]]
[[ "${STATE_ERROR}" == *"Failed to protect selected pod"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_egress_guard_prunes_stale_recycled_ip_rules():
    result = run_bash(
        r'''
source "$1"

RULES=$'-A FORWARD -s 10.42.1.7/32 -m comment --comment tunnelsats-k3s-egress-guard -j DROP\n-A FORWARD -s 10.42.1.6/32 -m comment --comment tunnelsats-k3s-egress-guard -j DROP\n-A FORWARD -s 10.42.1.5/32 -m comment --comment foreign-guard -j DROP'
DELETED=""

iptables() {
    if [[ "$*" == "-S FORWARD" ]]; then
        printf '%s\n' "${RULES}"
        return 0
    fi
    if [[ "$*" == "-C FORWARD -s 10.42.1.7 -m comment --comment tunnelsats-k3s-egress-guard -j DROP" ]]; then
        return 0
    fi
    if [[ "$1 $2" == "-D FORWARD" ]]; then
        DELETED+="$*"$'\n'
        RULES="${RULES//$'-A FORWARD -s 10.42.1.6/32 -m comment --comment tunnelsats-k3s-egress-guard -j DROP\n'/}"
        return 0
    fi
    return 1
}

ensure_k3s_egress_guard "10.42.1.7"
[[ "${DELETED}" == *"-D FORWARD -s 10.42.1.6/32"* ]]
[[ "${DELETED}" != *"10.42.1.7"* ]]
[[ "${DELETED}" != *"foreign-guard"* ]]
[[ "${RULES}" == *"10.42.1.7/32"* ]]
[[ "${RULES}" == *"foreign-guard"* ]]
[[ "${RULES}" != *"10.42.1.6/32 -m comment --comment tunnelsats-k3s-egress-guard"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_isolation_failure_quarantines_target_pod_cidr():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
SUBNET_QUARANTINE_COUNT=0
STATE_ERROR=""

detect_lightning_container() {
    TARGET_CONTAINER_NAME="lnd"
    TARGET_IMPL="lnd"
    DOCKER_TARGET_IP="10.42.1.7"
    return 0
}
ensure_k3s_egress_guard() { return 1; }
ensure_fallback_blackhole_rule() {
    LAST_ERROR="k3s: Failed to protect selected pod before WireGuard startup"
    return 1
}
ensure_k3s_subnet_quarantine() {
    [[ "$1" == "10.42.1.7" ]]
    SUBNET_QUARANTINE_COUNT=$((SUBNET_QUARANTINE_COUNT + 1))
    K3S_QUARANTINE_CIDR="10.42.0.0/16"
    return 0
}
write_state() {
    STATE_ERROR="${LAST_ERROR}"
}

if reconcile_once "test"; then
    exit 1
fi

[[ "${SUBNET_QUARANTINE_COUNT}" == "1" ]]
[[ "${STATE_ERROR}" == *"quarantined pod CIDR"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_total_isolation_failure_deletes_target_pod():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
DELETE_COUNT=0
NETWORK_POLICY_COUNT=0
STATE_ERROR=""

detect_lightning_container() {
    TARGET_CONTAINER_NAME="lnd"
    TARGET_IMPL="lnd"
    DOCKER_TARGET_IP="10.42.1.7"
    K3S_TARGET_POD_NAMESPACE="lightning"
    K3S_TARGET_POD_NAME="lnd-0"
    return 0
}
ensure_k3s_egress_guard() { return 1; }
ensure_fallback_blackhole_rule() {
    LAST_ERROR="k3s: Failed to protect selected pod before WireGuard startup"
    return 1
}
ensure_k3s_subnet_quarantine() { return 1; }
ensure_k3s_emergency_network_policy() {
    NETWORK_POLICY_COUNT=$((NETWORK_POLICY_COUNT + 1))
    return 0
}
delete_k3s_target_pod() {
    [[ "${K3S_TARGET_POD_NAMESPACE}/${K3S_TARGET_POD_NAME}" == "lightning/lnd-0" ]]
    DELETE_COUNT=$((DELETE_COUNT + 1))
    return 0
}
write_state() {
    STATE_ERROR="${LAST_ERROR}"
}

if reconcile_once "test"; then
    exit 1
fi

[[ "${DELETE_COUNT}" == "1" ]]
[[ "${NETWORK_POLICY_COUNT}" == "1" ]]
[[ "${STATE_ERROR}" == *"deleted target pod lightning/lnd-0 to fail closed"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_total_isolation_failure_retries_until_target_is_contained():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
DELETE_COUNT=0
GUARD_COUNT=0
SLEEP_COUNT=0
STATE_ERROR=""

detect_lightning_container() {
    TARGET_CONTAINER_NAME="lnd"
    TARGET_IMPL="lnd"
    DOCKER_TARGET_IP="10.42.1.7"
    K3S_TARGET_POD_NAMESPACE="lightning"
    K3S_TARGET_POD_NAME="lnd-0"
    return 0
}
ensure_k3s_egress_guard() {
    GUARD_COUNT=$((GUARD_COUNT + 1))
    [[ "${GUARD_COUNT}" -ge 3 ]]
}
ensure_fallback_blackhole_rule() {
    LAST_ERROR="k3s: Failed to protect selected pod before WireGuard startup"
    return 1
}
ensure_k3s_subnet_quarantine() { return 1; }
ensure_k3s_emergency_network_policy() { return 1; }
delete_k3s_target_pod() {
    DELETE_COUNT=$((DELETE_COUNT + 1))
    return 1
}
sleep() { SLEEP_COUNT=$((SLEEP_COUNT + 1)); }
write_state() { STATE_ERROR="${LAST_ERROR}"; }

if reconcile_once "test"; then
    exit 1
fi

[[ "${GUARD_COUNT}" == "3" ]]
[[ "${DELETE_COUNT}" == "3" ]]
[[ "${SLEEP_COUNT}" == "0" ]]
[[ "${STATE_ERROR}" == *"egress guard installed after retry"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_deleted_target_waits_for_replacement_wide_isolation():
    result = run_bash(
        r'''
source "$1"

DOCKER_TARGET_IP="10.42.1.7"
K3S_TARGET_POD_NAMESPACE="lightning"
K3S_TARGET_POD_NAME="lnd-0"
DELETE_COUNT=0
GUARD_COUNT=0
QUARANTINE_COUNT=0

delete_k3s_target_pod() {
    DELETE_COUNT=$((DELETE_COUNT + 1))
    return 0
}
ensure_k3s_egress_guard() {
    GUARD_COUNT=$((GUARD_COUNT + 1))
    return 0
}
ensure_fallback_blackhole_rule() { return 0; }
ensure_k3s_subnet_quarantine() {
    QUARANTINE_COUNT=$((QUARANTINE_COUNT + 1))
    [[ "${QUARANTINE_COUNT}" -ge 2 ]]
}
ensure_k3s_emergency_network_policy() { return 1; }
write_state() { :; }

wait_for_k3s_emergency_isolation "initial isolation failure"
[[ "${DELETE_COUNT}" == "1" ]]
[[ "${GUARD_COUNT}" == "0" ]]
[[ "${QUARANTINE_COUNT}" == "2" ]]
[[ "${LAST_ERROR}" == *"pod CIDR quarantined after retry 2"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_emergency_network_policy_covers_replacement_pods_until_release():
    result = run_bash(
        r'''
source "$1"

K3S_TARGET_POD_NAMESPACE="lightning"
K3S_TARGET_POD_SELECTOR="app=lnd"
K3S_TARGET_POD_LABELS='{"app":"lnd","controller-revision-hash":"lnd-7f8d"}'
PAYLOAD_FILE="${POLICY_TEST_STATE_FILE}.network-policy"
DELETE_FILE="${POLICY_TEST_STATE_FILE}.network-policy-deleted"

k8s_api_write_status() {
    if [[ "$1" == "POST" ]]; then
        [[ "$2" == "/apis/networking.k8s.io/v1/namespaces/lightning/networkpolicies" ]]
        printf '%s' "$3" > "${PAYLOAD_FILE}"
        printf '%s' "201"
        return 0
    fi
    if [[ "$1" == "DELETE" ]]; then
        [[ "$2" == "/apis/networking.k8s.io/v1/namespaces/lightning/networkpolicies/tunnelsats-emergency-egress-deny" ]]
        [[ "$(printf '%s' "$3" | jq -r '.preconditions.uid')" == "owned-policy-uid" ]]
        touch "${DELETE_FILE}"
        printf '%s' "200"
        return 0
    fi
    if [[ "$1" == "GET" && -f "${DELETE_FILE}" ]]; then
        printf '%s' "404"
        return 0
    fi
    return 1
}
k8s_api() {
    if [[ -f "${DELETE_FILE}" ]]; then
        return 1
    fi
    jq '.metadata.uid = "owned-policy-uid"' "${PAYLOAD_FILE}"
}

ensure_k3s_emergency_network_policy
cat "${PAYLOAD_FILE}" | jq -e '
    .spec.podSelector.matchLabels.app == "lnd"
    and (.spec.podSelector.matchLabels | has("controller-revision-hash") | not)
    and .spec.policyTypes == ["Egress"]
    and .spec.egress == []
' >/dev/null

remove_k3s_emergency_network_policy
[[ -f "${DELETE_FILE}" ]]

# If DELETE returns 202 (pending finalizer) and the owned policy remains present,
# remove_k3s_emergency_network_policy must return non-zero rather than reporting success.
rm -f "${DELETE_FILE}"
K3S_NETPOL_DELETE_WAIT_ATTEMPTS=2
K3S_NETPOL_DELETE_WAIT_INTERVAL=0
k8s_api_write_status() {
    if [[ "$1" == "DELETE" ]]; then
        printf '%s' "202"
        return 0
    fi
    return 1
}
k8s_api() {
    jq '.metadata.uid = "owned-policy-uid"' "${PAYLOAD_FILE}"
}
if remove_k3s_emergency_network_policy; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"still present after deletion"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_emergency_network_policy_release_preserves_foreign_fixed_name():
    result = run_bash(
        r'''
source "$1"

K3S_TARGET_POD_NAMESPACE="lightning"
K3S_TARGET_POD_SELECTOR="app=lnd"
DELETE_FILE="${POLICY_TEST_STATE_FILE}.foreign-policy-deleted"

k8s_api() {
    printf '%s' '{"metadata":{"name":"tunnelsats-emergency-egress-deny","uid":"foreign-uid","annotations":{"managed-by":"another-controller"}},"spec":{"podSelector":{"matchLabels":{"app":"other"}},"policyTypes":["Egress"],"egress":[]}}'
}
k8s_api_write_status() {
    if [[ "$1" == "DELETE" ]]; then
        touch "${DELETE_FILE}"
    fi
    printf '%s' "200"
}

remove_k3s_emergency_network_policy
[[ ! -f "${DELETE_FILE}" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_emergency_network_policy_uid_conflict_requires_retry():
    result = run_bash(
        r'''
source "$1"

K3S_TARGET_POD_NAMESPACE="lightning"
K3S_TARGET_POD_SELECTOR="app=lnd"

k8s_api() {
    printf '%s' '{"metadata":{"name":"tunnelsats-emergency-egress-deny","uid":"owned-uid","annotations":{"tunnelsats.io/emergency-egress-deny":"true"}},"spec":{"podSelector":{"matchLabels":{"app":"lnd"}},"policyTypes":["Egress"],"egress":[]}}'
}
k8s_api_write_status() {
    [[ "$1" == "DELETE" ]]
    printf '%s' "409"
}

if remove_k3s_emergency_network_policy; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"changed during deletion; retrying cleanup"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_guard_release_clears_stale_guards_after_revalidation():
    result = run_bash(
        r'''
source "$1"

DOCKER_TARGET_IP="10.42.1.7"
SUBNET_REMOVE_COUNT=0
GUARD_REMOVE_COUNT=0
SYNC_COUNT=0

remove_k3s_subnet_quarantine() {
    SUBNET_REMOVE_COUNT=$((SUBNET_REMOVE_COUNT + 1))
    return 0
}
rules_are_synced() {
    SYNC_COUNT=$((SYNC_COUNT + 1))
    return 0
}
remove_k3s_egress_guards() {
    GUARD_REMOVE_COUNT=$((GUARD_REMOVE_COUNT + 1))
    return 0
}

release_k3s_reconcile_guards
[[ "${SUBNET_REMOVE_COUNT}" == "1" ]]
[[ "${SYNC_COUNT}" == "1" ]]
[[ "${GUARD_REMOVE_COUNT}" == "1" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_guard_release_retries_emergency_policy_cleanup():
    result = run_bash(
        r'''
source "$1"

DOCKER_TARGET_IP="10.42.1.7"
POLICY_REMOVE_COUNT=0
SLEEP_COUNT=0
STATE_ERROR=""

remove_k3s_subnet_quarantine() { return 0; }
rules_are_synced() { return 0; }
remove_k3s_egress_guards() { return 0; }
remove_k3s_emergency_network_policy() {
    POLICY_REMOVE_COUNT=$((POLICY_REMOVE_COUNT + 1))
    [[ "${POLICY_REMOVE_COUNT}" -ge 2 ]]
}
write_state() { STATE_ERROR="${LAST_ERROR}"; }
sleep() { SLEEP_COUNT=$((SLEEP_COUNT + 1)); }

release_k3s_reconcile_guards
[[ "${POLICY_REMOVE_COUNT}" == "2" ]]
[[ "${SLEEP_COUNT}" == "1" ]]
[[ "${STATE_ERROR}" == *"retrying emergency NetworkPolicy cleanup"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_guard_release_restores_quarantine_when_revalidation_fails():
    result = run_bash(
        r'''
source "$1"

DOCKER_TARGET_IP="10.42.1.7"
RESTORE_COUNT=0
GUARD_REMOVE_COUNT=0

remove_k3s_subnet_quarantine() { return 0; }
rules_are_synced() { return 1; }
ensure_k3s_subnet_quarantine() {
    [[ "$1" == "10.42.1.7" ]]
    RESTORE_COUNT=$((RESTORE_COUNT + 1))
    K3S_QUARANTINE_CIDR="10.42.0.0/16"
    return 0
}
remove_k3s_egress_guards() {
    GUARD_REMOVE_COUNT=$((GUARD_REMOVE_COUNT + 1))
    return 0
}

if release_k3s_reconcile_guards; then
    exit 1
fi
[[ "${RESTORE_COUNT}" == "1" ]]
[[ "${GUARD_REMOVE_COUNT}" == "0" ]]
[[ "${LAST_ERROR}" == *"failed after releasing emergency quarantine"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_target_resolution_fails_when_node_metadata_is_unavailable():
    result = run_bash(
        r'''
source "$1"

TUNNELSATS_K8S_NODE_NAME="worker-a"
k8s_api() {
    printf '%s\n' '{"items":[{"metadata":{"name":"lnd-0"},"spec":{},"status":{"phase":"Running","podIP":"10.42.1.7"}}]}'
}

if resolve_k3s_target_pod "lnd" "lightning" "app=lnd"; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"pod metadata incomplete"* ]]
[[ "${LAST_ERROR}" == *"node=missing"* ]]

TUNNELSATS_K8S_NODE_NAME=""
k8s_api() {
    printf '%s\n' '{"items":[{"metadata":{"name":"lnd-0"},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.7"}}]}'
}

if resolve_k3s_target_pod "lnd" "lightning" "app=lnd"; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"TunnelSats node name is unavailable"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_target_resolution_reports_api_and_selector_failures():
    result = run_bash(
        r'''
source "$1"

TUNNELSATS_K8S_NODE_NAME="worker-a"
k8s_api() {
    return 1
}

if resolve_k3s_target_pod "lnd" "lightning" "app=lnd"; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"Failed to query LND pods"* ]]
[[ "${LAST_ERROR}" == *"namespace=lightning"* ]]
[[ "${LAST_ERROR}" == *"selector=app=lnd"* ]]

k8s_api() {
    printf '%s\n' '{"items":[]}'
}

if resolve_k3s_target_pod "lnd" "lightning" "app=lnd"; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"No Running LND pod found"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_target_resolution_rejects_unready_or_terminating_local_pods():
    result = run_bash(
        r'''
source "$1"

TUNNELSATS_K8S_NODE_NAME="worker-a"
POLICY_ACTIVE=0
ensure_k3s_egress_guard_additive() { return 0; }
ensure_fallback_blackhole_rule() { return 0; }
k8s_api() {
    if [[ "$1" == "/apis/networking.k8s.io/v1/namespaces/lightning/networkpolicies/tunnelsats-emergency-egress-deny" ]]; then
        if [[ "${POLICY_ACTIVE}" == "1" ]]; then
            printf '%s\n' '{"metadata":{"name":"tunnelsats-emergency-egress-deny","annotations":{"tunnelsats.io/emergency-egress-deny":"true"}},"spec":{"podSelector":{"matchLabels":{"app":"lnd"}},"policyTypes":["Egress"],"egress":[]}}'
            return 0
        fi
        return 1
    fi
    printf '%s\n' '{"items":[{"metadata":{"name":"lnd-unready","labels":{"app":"lnd"}},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.5","conditions":[{"type":"Ready","status":"False"}]}},{"metadata":{"name":"lnd-terminating","deletionTimestamp":"2026-07-31T08:00:00Z"},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.6","conditions":[{"type":"Ready","status":"True"}]}}]}'
}

if resolve_k3s_target_pod "lnd" "lightning" "app=lnd"; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"No Ready non-terminating LND pod is co-located"* ]]
[[ "${LAST_ERROR}" == *"TunnelSats node=worker-a"* ]]

POLICY_ACTIVE=1
LAST_ERROR=""
resolve_k3s_target_pod "lnd" "lightning" "app=lnd"
[[ "${DOCKER_TARGET_IP}" == "10.42.1.5" ]]
[[ "${K3S_TARGET_POD_NAME}" == "lnd-unready" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_bypass_cidrs_are_normalized_and_unsafe_values_are_rejected():
    result = run_bash(
        r'''
source "$1"

K3S_BYPASS_CIDRS="10.43.0.1/16, 10.42.0.0/16,10.43.0.0/16"
normalize_k3s_bypass_cidrs
[[ "${K3S_BYPASS_CIDRS_NORMALIZED}" == "10.42.0.0/16,10.43.0.0/16" ]]

K3S_BYPASS_CIDRS="10.42.0.0/16,not-a-cidr"
if normalize_k3s_bypass_cidrs; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"Invalid K3S_BYPASS_CIDRS"* ]]

LAST_ERROR=""
K3S_BYPASS_CIDRS="0.0.0.0/0"
if normalize_k3s_bypass_cidrs; then
    exit 1
fi
[[ "${LAST_ERROR}" == "Invalid K3S_BYPASS_CIDRS: default route 0.0.0.0/0 is not allowed" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_rule_protocol_is_persisted_and_avoids_shared_host_tags():
    result = run_bash(
        r'''
source "$1"

unset K3S_RULE_PROTOCOL
K3S_MODE="true"
K3S_RULE_PROTOCOL_FILE="${POLICY_TEST_STATE_FILE}.protocol"
ip() {
    if [[ "$*" == "-N rule show" ]]; then
        printf '%s\n' $'32764:\tfrom 10.88.0.5 lookup 51820 proto 200'
        return 0
    fi
    return 1
}

initialize_k3s_rule_protocol
[[ "${K3S_RULE_PROTOCOL}" =~ ^[0-9]+$ ]]
[[ "${K3S_RULE_PROTOCOL}" != "200" ]]
[[ "$(awk '{print $2}' "${K3S_RULE_PROTOCOL_FILE}")" == "${K3S_RULE_PROTOCOL}" ]]
[[ "$(awk '{print $3}' "${K3S_RULE_PROTOCOL_FILE}")" == "${K3S_RULE_PREF_BASE}" ]]
[[ "${K3S_RULE_PREF_BASE}" != "32500" ]]
[[ "${K3S_BLACKHOLE_RULE_PREF}" -lt 32766 ]]

FIRST_PROTOCOL="${K3S_RULE_PROTOCOL}"
FIRST_PREF_BASE="${K3S_RULE_PREF_BASE}"
unset K3S_RULE_PROTOCOL
unset K3S_RULE_PREF_BASE
initialize_k3s_rule_protocol
[[ "${K3S_RULE_PROTOCOL}" == "${FIRST_PROTOCOL}" ]]
[[ "${K3S_RULE_PREF_BASE}" == "${FIRST_PREF_BASE}" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_rule_ownership_requires_boot_scoped_protocol_and_preference():
    result = run_bash(
        r'''
source "$1"

K3S_RULE_PROTOCOL="200"
K3S_BYPASS_RULE_PREF="32500"
K3S_QUARANTINE_RULE_PREF="32763"
K3S_TUNNEL_RULE_PREF="32764"
K3S_BLACKHOLE_RULE_PREF="32765"

k3s_policy_rule_is_owned $'32764:\tfrom 10.42.1.7 lookup 51820 proto 200'
if k3s_policy_rule_is_owned $'32766:\tfrom 10.42.9.9 lookup 999 proto 200'; then
    exit 1
fi
if k3s_policy_rule_is_owned $'32764:\tfrom 10.42.9.9 lookup 999 proto 201'; then
    exit 1
fi
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_rule_owner_upgrade_retains_legacy_protocol_until_cleanup():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
K3S_RULE_PROTOCOL_FILE="${POLICY_TEST_STATE_FILE}.protocol-upgrade"
printf '%s 199\n' "$(cat /proc/sys/kernel/random/boot_id)" > "${K3S_RULE_PROTOCOL_FILE}"
unset K3S_RULE_PROTOCOL
unset K3S_RULE_PREF_BASE
ip() {
    if [[ "$*" == "-N rule show" ]]; then
        printf '%s\n' $'32765:\tfrom 10.42.0.0/16 blackhole proto 199'
        return 0
    fi
    if [[ "$*" == "rule show" ]]; then
        printf '%s\n' $'32765:\tfrom 10.42.0.0/16 blackhole proto 199'
        return 0
    fi
    return 1
}

initialize_k3s_rule_protocol
[[ "${K3S_RULE_PROTOCOL}" != "199" ]]
[[ "${K3S_LEGACY_RULE_PROTOCOL}" == "199" ]]
[[ "$(awk '{print $4}' "${K3S_RULE_PROTOCOL_FILE}")" == "199" ]]
[[ "${K3S_BLACKHOLE_RULE_PREF}" -lt 32766 ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_policy_routes_external_traffic_with_only_explicit_local_bypasses():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
DOCKER_TARGET_IP="10.42.1.7"
K3S_BYPASS_CIDRS="10.42.0.0/16,10.43.0.0/16"
WG_IFACE="tunnelsatsv2"
RULES=""
ROUTES=""
ADD_COUNT=0
DELETE_LOG=""

ip() {
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '%s' "${RULES}" | grep '^32500:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '%s' "${RULES}" | grep '^32765:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32764" ]]; then
        printf '%s' "${RULES}" | grep '^32764:' || true
        return 0
    fi
    if [[ "$*" == "rule show" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "$1 $2" == "rule add" ]]; then
        ADD_COUNT=$((ADD_COUNT + 1))
        case "$*" in
            "rule add from 10.42.1.7 to 10.42.0.0/16 table main protocol 200 pref 32500")
                RULES+=$'32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main proto 200\n'
                ;;
            "rule add from 10.42.1.7 to 10.43.0.0/16 table main protocol 200 pref 32500")
                RULES+=$'32500:\tfrom 10.42.1.7 to 10.43.0.0/16 lookup main proto 200\n'
                ;;
            "rule add from 10.42.1.7 table 51820 protocol 200 pref 32764")
                RULES+=$'32764:\tfrom 10.42.1.7 lookup 51820 proto 200\n'
                ;;
            "rule add from 10.42.1.7 blackhole protocol 200 pref 32765")
                RULES+=$'32765:\tfrom 10.42.1.7 blackhole proto 200\n'
                ;;
            *)
                return 1
                ;;
        esac
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        DELETE_LOG+="$*"$'\n'
        return 0
    fi
    if [[ "$1 $2" == "route replace" ]]; then
        ROUTES+="$*"$'\n'
        return 0
    fi
    if [[ "$*" == "route del 10.9.0.0/24 table 51820" ]]; then
        return 0
    fi
    if [[ "$*" == "-4 addr show dev tunnelsatsv2" ]]; then
        printf '%s\n' "7: tunnelsatsv2    inet 10.9.0.2/24 scope global tunnelsatsv2"
        return 0
    fi
    return 1
}

ensure_policy_routing
[[ "${POLICY_CHANGED}" == "1" ]]
[[ "${RULES}" == *$'32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main'* ]]
[[ "${RULES}" == *$'32500:\tfrom 10.42.1.7 to 10.43.0.0/16 lookup main'* ]]
[[ "${RULES}" == *$'32764:\tfrom 10.42.1.7 lookup 51820'* ]]
[[ "${RULES}" == *$'32765:\tfrom 10.42.1.7 blackhole'* ]]
[[ "${RULES}" != *"fwmark"* ]]
[[ "${ROUTES}" == *"route replace default dev tunnelsatsv2 metric 2 table 51820"* ]]
[[ "${ROUTES}" == *"route replace blackhole default metric 3 table 51820"* ]]

FIRST_ADD_COUNT="${ADD_COUNT}"
ensure_policy_routing
[[ "${POLICY_CHANGED}" == "0" ]]
[[ "${ADD_COUNT}" == "${FIRST_ADD_COUNT}" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_policy_validation_failure_installs_blackhole_before_returning():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
DOCKER_TARGET_IP="10.42.1.7"
K3S_BYPASS_CIDRS="0.0.0.0/0"
RULES=""

ip() {
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "$*" == "rule add from 10.42.1.7 blackhole protocol 200 pref 32765" ]]; then
        RULES=$'32765:\tfrom 10.42.1.7 blackhole proto 200\n'
        return 0
    fi
    return 0
}

if ensure_policy_routing; then
    exit 1
fi
[[ "${RULES}" == *"from 10.42.1.7 blackhole"* ]]
[[ "${LAST_ERROR}" == "Invalid K3S_BYPASS_CIDRS: default route 0.0.0.0/0 is not allowed" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_policy_table_repair_suspends_source_rule_before_removing_default():
    result = run_bash(
        r'''
source "$1"

DOCKER_TARGET_IP="10.42.1.7"
WG_IFACE="tunnelsatsv2"
SOURCE_RULE=$'32764:\tfrom 10.42.1.7 lookup 51820 proto 200\n'
DELETE_LOG=""

ip() {
    if [[ "$*" == "route replace blackhole default metric 3 table 51820" ]] || \
       [[ "$*" == "route replace default dev tunnelsatsv2 metric 2 table 51820" ]]; then
        return 0
    fi
    if [[ "$*" == "route show table 51820" ]]; then
        printf '%s\n' \
            "default via 192.0.2.1 dev eth0 metric 1" \
            "default dev tunnelsatsv2 metric 2" \
            "blackhole default metric 3"
        return 0
    fi
    if [[ "$*" == "rule show pref 32764" ]]; then
        printf '%s' "${SOURCE_RULE}"
        return 0
    fi
    if [[ "$*" == "rule del from 10.42.1.7 lookup 51820 proto 200 pref 32764" ]]; then
        DELETE_LOG+="$*"$'\n'
        SOURCE_RULE=""
        return 0
    fi
    if [[ "$*" == "rule show" ]]; then
        printf '%s' "${SOURCE_RULE}"
        return 0
    fi
    if [[ "$*" == "route del table 51820 default via 192.0.2.1 dev eth0 metric 1" ]]; then
        DELETE_LOG+="$*"$'\n'
        return 0
    fi
    return 1
}

ensure_k3s_policy_table_defaults
[[ "${K3S_TABLE_CHANGED}" == "1" ]]
[[ "${DELETE_LOG}" == *"rule del from 10.42.1.7 lookup 51820 proto 200 pref 32764"* ]]
[[ "${DELETE_LOG}" == *"route del table 51820 default via 192.0.2.1 dev eth0 metric 1"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_rules_are_synced_requires_full_outbound_and_blackhole_routes():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
K3S_BYPASS_CIDRS="10.42.0.0/16,10.43.0.0/16"
FORWARDING_PORT="19735"
LN_TARGET_PORT="9735"
WG_IFACE="tunnelsatsv2"
RULES=$'32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main proto 200\n32500:\tfrom 10.42.1.7 to 10.43.0.0/16 lookup main proto 200\n32764:\tfrom 10.42.1.7 lookup 51820 proto 200\n32765:\tfrom 10.42.1.7 blackhole proto 200\n'
EXTRA_DEFAULT=0

ip() {
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '%s' "${RULES}" | grep '^32500:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '%s' "${RULES}" | grep '^32765:' || true
        return 0
    fi
    if [[ "$*" == "rule show" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "$*" == "route show table 51820" ]]; then
        printf '%s\n' \
            "default dev tunnelsatsv2 metric 2" \
            "blackhole default metric 3" \
            "10.9.0.0/24 dev tunnelsatsv2"
        if [ "${EXTRA_DEFAULT}" = "1" ]; then
            printf '%s\n' "default via 192.0.2.1 dev eth0 metric 1"
        fi
        return 0
    fi
    return 1
}
iptables() {
    if [[ "$*" == "-S FORWARD" ]]; then
        printf '%s\n' \
            "-A FORWARD -i tunnelsatsv2 -d 10.42.1.7 -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment tunnelsats-forward-in -j ACCEPT" \
            "-A FORWARD -i tunnelsatsv2 -d 10.42.1.7 -p tcp --dport 9735 -m conntrack --ctstate NEW -m comment --comment tunnelsats-forward-in -j ACCEPT"
        return 0
    fi
    return 0
}

rules_are_synced

EXTRA_DEFAULT=1
if rules_are_synced; then
    exit 1
fi
EXTRA_DEFAULT=0

RULES="${RULES//$'32764:\tfrom 10.42.1.7 lookup 51820 proto 200\n'/}"
if rules_are_synced; then
    exit 1
fi

RULES=$'32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main proto 200\n32500:\tfrom 10.42.1.7 to 10.43.0.0/16 lookup main proto 200\n30000:\tfrom 10.42.1.7 lookup 51820 proto 200\n32765:\tfrom 10.42.1.7 blackhole proto 200\n'
if rules_are_synced; then
    exit 1
fi

RULES=$'32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main proto 200\n32500:\tfrom 10.42.1.7 to 10.43.0.0/16 lookup main proto 200\n32500:\tfrom 10.42.1.7 to 192.168.0.0/16 lookup main proto 200\n32764:\tfrom 10.42.1.7 lookup 51820 proto 200\n32765:\tfrom 10.42.1.7 blackhole proto 200\n'
if rules_are_synced; then
    exit 1
fi
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_nat_reconcile_removes_legacy_connmark_rules():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
FORWARDING_PORT="19735"
LN_TARGET_PORT="9735"
WG_IFACE="tunnelsatsv2"
REMOVED=""

remove_tagged_iptables_rules() {
    REMOVED+="$1/$2/$3"$'\n'
}
iptables() {
    if [[ "$*" == "-t nat -S PREROUTING" ]]; then
        printf '%s\n' \
            "-A PREROUTING -i tunnelsatsv2 -p tcp --dport 19735 -m comment --comment tunnelsats-dnat -j DNAT --to-destination 10.42.1.7:9735" \
            "-A PREROUTING -i tunnelsatsv2 -p tcp --dport 9735 -m comment --comment tunnelsats-dnat -j DNAT --to-destination 10.42.1.7:9735"
        return 0
    fi
    if [[ "$*" == "-t nat -S POSTROUTING" ]]; then
        printf '%s\n' "-A POSTROUTING -s 10.42.1.7 -o tunnelsatsv2 -m comment --comment tunnelsats-masq -j MASQUERADE"
        return 0
    fi
    return 0
}

ensure_nat_forward_rules
[[ "${REMOVED}" == *"mangle/PREROUTING/tunnelsats-conn-restore"* ]]
[[ "${REMOVED}" == *"mangle/FORWARD/tunnelsats-conn-save"* ]]
[[ "${REMOVED}" == *"mangle/FORWARD/tunnelsats-wg-mark"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_stale_k3s_rules_are_removed_without_touching_current_source():
    result = run_bash(
        r'''
source "$1"

POLICY_CHANGED="0"
DELETED=""

ip() {
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '%s\n' \
            $'32500:\tfrom 10.42.0.9 to 10.42.0.0/16 lookup main proto 200' \
            $'32500:\tfrom 10.42.0.9 to 10.99.0.0/16 lookup main proto 201' \
            $'32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main' \
            $'32500:\tfrom 10.99.0.5 to 10.99.0.0/16 lookup main'
        return 0
    fi
    if [[ "$*" == "rule show pref 32764" ]]; then
        printf '%s\n' \
            $'32764:\tfrom 10.42.0.9 lookup 51820 proto 200' \
            $'32764:\tfrom 10.88.0.5 lookup 51820 proto 201' \
            $'32764:\tfrom 10.42.0.9 lookup 51820 proto 201' \
            $'32764:\tfrom 10.42.1.7 lookup 51820' \
            $'32764:\tfrom 10.99.0.5 lookup 51820'
        return 0
    fi
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '%s\n' \
            $'32765:\tfrom 10.42.0.9 blackhole proto 200' \
            $'32765:\tfrom 10.42.0.9 blackhole proto 201' \
            $'32765:\tfrom 10.42.0.0/16 blackhole proto 200' \
            $'32765:\tfrom 10.42.1.7 blackhole' \
            $'32765:\tfrom 10.99.0.5 blackhole'
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED+="$*"$'\n'
        return 0
    fi
    return 0
}

remove_stale_k3s_policy_rules "10.42.1.7"
[[ "${POLICY_CHANGED}" == "1" ]]
[[ "${DELETED}" == *"from 10.42.0.9 to 10.42.0.0/16 lookup main"* ]]
[[ "${DELETED}" == *"from 10.42.0.9 lookup 51820"* ]]
[[ "${DELETED}" == *"from 10.42.0.9 blackhole"* ]]
[[ "${DELETED}" != *"proto 201"* ]]
[[ "${DELETED}" != *"from 10.42.0.0/16"* ]]
[[ "${DELETED}" != *"from 10.42.1.7"* ]]
[[ "${DELETED}" != *"from 10.99.0.5"* ]]
[[ "${DELETED}" != *"from 10.88.0.5"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_legacy_fwmark_migration_requires_tagged_ownership_evidence():
    result = run_bash(
        r'''
source "$1"

OWNED=0
DELETED=""
ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '%s\n' $'32764:\tfrom all fwmark 0xca6c lookup 51820'
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED+="$*"$'\n'
        return 0
    fi
    return 1
}
iptables() {
    if [[ "${OWNED}" == "1" && "$*" == "-t mangle -S PREROUTING" ]]; then
        printf '%s\n' "-A PREROUTING -m comment --comment tunnelsats-conn-restore"
    elif [[ "${OWNED}" == "1" && "$*" == "-t mangle -S FORWARD" ]]; then
        printf '%s\n' "-A FORWARD -m comment --comment tunnelsats-conn-save"
    fi
    return 0
}

if remove_legacy_k3s_fwmark_rules; then
    exit 1
fi
[[ -z "${DELETED}" ]]
[[ "${LAST_ERROR}" == *"Unowned legacy fwmark rule"* ]]

OWNED=1
LAST_ERROR=""
remove_legacy_k3s_fwmark_rules
[[ "${DELETED}" == *"fwmark 0xca6c lookup 51820"* ]]
[[ -z "${LAST_ERROR}" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_subnet_quarantine_covers_replacement_ips_and_preserves_unowned_rules():
    result = run_bash(
        r'''
source "$1"

K3S_BYPASS_CIDRS="10.42.0.0/16,10.43.0.0/16"
RULES=$'32763:\tfrom 10.88.0.0/16 blackhole proto 201\n32765:\tfrom 10.42.0.0/16 blackhole proto 201\n32765:\tfrom 10.42.1.7 blackhole proto 200\n'
DELETED=""

ip() {
    if [[ "$*" == "rule show pref 32763" ]]; then
        printf '%s' "${RULES}" | grep '^32763:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '%s' "${RULES}" | grep '^32765:' || true
        return 0
    fi
    if [[ "$*" == "rule add from 10.42.0.0/16 blackhole protocol 200 pref 32763" ]]; then
        RULES+=$'32763:\tfrom 10.42.0.0/16 blackhole proto 200\n'
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED+="$*"$'\n'
        RULES="${RULES//$'32763:\tfrom 10.42.0.0/16 blackhole proto 200\n'/}"
        return 0
    fi
    return 1
}

ensure_k3s_subnet_quarantine "10.42.1.7"
[[ "${K3S_QUARANTINE_CIDR}" == "10.42.0.0/16" ]]
[[ "${RULES}" == *"proto 200"* ]]

remove_k3s_subnet_quarantine
[[ "${DELETED}" == *"from 10.42.0.0/16 blackhole proto 200"* ]]
[[ "${DELETED}" != *"proto 201"* ]]
[[ "${RULES}" == *"proto 201"* ]]
[[ "${RULES}" == *"from 10.88.0.0/16 blackhole proto 201"* ]]
[[ "${RULES}" == *"from 10.42.1.7 blackhole proto 200"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_recovery_preserves_ambiguous_legacy_quarantine():
    result = run_bash(
        r'''
source "$1"

K3S_RULE_PROTOCOL="200"
K3S_RULE_PREF_BASE="10000"
K3S_BYPASS_RULE_PREF="10000"
K3S_QUARANTINE_RULE_PREF="10263"
K3S_TUNNEL_RULE_PREF="10264"
K3S_BLACKHOLE_RULE_PREF="10265"
K3S_LEGACY_RULE_PROTOCOL="199"
RULES=$'32765:\tfrom 10.42.0.0/16 blackhole proto 199\n32765:\tfrom 10.88.0.0/16 blackhole proto 198\n10265:\tfrom 10.42.1.7 blackhole proto 200\n'
DELETED=""
CLEARED=0

ip() {
    if [[ "$*" == "rule show pref 10263" ]]; then
        printf '%s' "${RULES}" | grep '^10263:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '%s' "${RULES}" | grep '^32765:' || true
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED+="$*"$'\n'
        if [[ "$*" == *"proto 199 pref 32765"* ]]; then
            RULES="${RULES//$'32765:\tfrom 10.42.0.0/16 blackhole proto 199\n'/}"
        fi
        return 0
    fi
    return 1
}
clear_k3s_legacy_rule_protocol() {
    K3S_LEGACY_RULE_PROTOCOL=""
    CLEARED=1
}

if remove_k3s_subnet_quarantine; then
    exit 1
fi
[[ "${DELETED}" != *"from 10.42.0.0/16 blackhole proto 199 pref 32765"* ]]
[[ "${DELETED}" != *"proto 198"* ]]
[[ "${DELETED}" != *"from 10.42.1.7"* ]]
[[ "${RULES}" == *"proto 199"* ]]
[[ "${RULES}" == *"proto 198"* ]]
[[ "${RULES}" == *"from 10.42.1.7 blackhole proto 200"* ]]
[[ "${CLEARED}" == "0" ]]
[[ "${K3S_LEGACY_RULE_PROTOCOL}" == "199" ]]
[[ "${LAST_ERROR}" == *"ambiguous legacy pod-CIDR quarantine"* ]]
[[ "${LAST_ERROR}" == *"manual cleanup required"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_slash_32_quarantine_is_distinct_from_persistent_pod_fallback():
    result = run_bash(
        r'''
source "$1"

K3S_BYPASS_CIDRS="10.42.1.7/32"
RULES=$'32765:\tfrom 10.42.1.7 blackhole proto 200\n'
DELETED=""

ip() {
    if [[ "$*" == "rule show pref 32763" ]]; then
        printf '%s' "${RULES}" | grep '^32763:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '%s' "${RULES}" | grep '^32765:' || true
        return 0
    fi
    if [[ "$*" == "rule add from 10.42.1.7/32 blackhole protocol 200 pref 32763" ]]; then
        RULES+=$'32763:\tfrom 10.42.1.7 blackhole proto 200\n'
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED+="$*"$'\n'
        RULES="${RULES//$'32763:\tfrom 10.42.1.7 blackhole proto 200\n'/}"
        return 0
    fi
    return 1
}

ensure_k3s_subnet_quarantine "10.42.1.7"
[[ "${K3S_QUARANTINE_CIDR}" == "10.42.1.7/32" ]]
[[ "${RULES}" == *"32763:"* ]]

remove_k3s_subnet_quarantine
[[ "${DELETED}" == *"from 10.42.1.7 blackhole proto 200"* ]]
[[ "${RULES}" == *"32765:"* ]]
[[ "${RULES}" != *"32763:"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_cleanup_preserves_blackholes_only_when_tunnel_is_kept():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
DELETED=""
FLUSHED=0
RULES=$'32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main proto 200\n32500:\tfrom 10.99.0.5 to 10.99.0.0/16 lookup main proto 201\n32764:\tfrom 10.42.1.7 lookup 51820 proto 200\n32764:\tfrom 10.99.0.5 lookup 51820 proto 201\n32764:\tfrom all fwmark 0xca6c lookup 51820\n32765:\tfrom 10.42.1.7 blackhole proto 200\n32765:\tfrom 10.99.0.5 blackhole proto 201\n'

remove_tagged_iptables_rules() {
    return 0
}
ip() {
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '%s' "${RULES}" | grep '^32500:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32764" ]]; then
        printf '%s' "${RULES}" | grep '^32764:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '%s' "${RULES}" | grep '^32765:' || true
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED+="$*"$'\n'
        return 0
    fi
    if [[ "$*" == "route flush table 51820" ]]; then
        FLUSHED=$((FLUSHED + 1))
        return 0
    fi
    return 0
}
wg() {
    return 1
}

cleanup_dataplane --keep-tunnel
[[ "${DELETED}" == *"from 10.42.1.7 to 10.42.0.0/16 lookup main"* ]]
[[ "${DELETED}" == *"from 10.42.1.7 lookup 51820"* ]]
[[ "${DELETED}" != *"from 10.42.1.7 blackhole"* ]]
[[ "${DELETED}" != *"from 10.99.0.5"* ]]
[[ "${DELETED}" != *"fwmark 0xca6c"* ]]
[[ "${FLUSHED}" == "0" ]]

DELETED=""
cleanup_dataplane
[[ "${DELETED}" == *"from 10.42.1.7 blackhole"* ]]
[[ "${DELETED}" != *"from 10.99.0.5"* ]]
[[ "${DELETED}" != *"fwmark 0xca6c"* ]]
[[ "${FLUSHED}" == "1" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_sigterm_cleanup_preserves_fail_closed_guards_while_removing_forwarding():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
API_PID=""
DELETED_RULES=""
REMOVED_IPTABLES=""
EGRESS_GUARD_ENSURED=0
BLACKHOLE_ENSURED=0
NETPOL_ENSURED=0
IPV6_CLEANED=0
SUBNET_QUARANTINE_REMOVED=0
RULES=$'32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main proto 200\n32764:\tfrom 10.42.1.7 lookup 51820 proto 200\n32765:\tfrom 10.42.1.7 blackhole proto 200\n'

ensure_k3s_egress_guard() {
    if [[ "$1" == "10.42.1.7" ]]; then
        EGRESS_GUARD_ENSURED=1
        return 0
    fi
    return 1
}
ensure_fallback_blackhole_rule() {
    if [[ "$1" == "10.42.1.7" ]]; then
        BLACKHOLE_ENSURED=1
        return 0
    fi
    return 1
}
ensure_k3s_emergency_network_policy() {
    NETPOL_ENSURED=1
    return 0
}
remove_tagged_iptables_rules() {
    REMOVED_IPTABLES+="$1/$2/$3"$'\n'
}
cleanup_ipv6_containment() {
    IPV6_CLEANED=1
}
remove_k3s_subnet_quarantine() {
    SUBNET_QUARANTINE_REMOVED=1
}
ip() {
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '%s' "${RULES}" | grep '^32500:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32763" ]]; then
        printf '%s' "${RULES}" | grep '^32763:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32764" ]]; then
        printf '%s' "${RULES}" | grep '^32764:' || true
        return 0
    fi
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '%s' "${RULES}" | grep '^32765:' || true
        return 0
    fi
    if [[ "$*" == "rule add from 10.42.0.0/16 blackhole protocol 200 pref 32763" ]]; then
        RULES+=$'32763:\tfrom 10.42.0.0/16 blackhole proto 200\n'
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED_RULES+="$*"$'\n'
        return 0
    fi
    return 0
}

( cleanup )
[[ "$?" == "0" ]]
# Running in subshell above verified exit 0; now inspect effects by overriding exit
exit() { return 0; }
cleanup

[[ "${EGRESS_GUARD_ENSURED}" == "1" ]]
[[ "${BLACKHOLE_ENSURED}" == "1" ]]
[[ "${NETPOL_ENSURED}" == "1" ]]
[[ "${RULES}" != *"32763:"* ]]
[[ "${DELETED_RULES}" == *"from 10.42.1.7 to 10.42.0.0/16 lookup main"* ]]
[[ "${DELETED_RULES}" == *"from 10.42.1.7 lookup 51820"* ]]
[[ "${DELETED_RULES}" != *"from 10.42.1.7 blackhole"* ]]
[[ "${REMOVED_IPTABLES}" == *"nat/PREROUTING/tunnelsats-dnat"* ]]
[[ "${REMOVED_IPTABLES}" == *"filter/FORWARD/tunnelsats-forward-in"* ]]
[[ "${REMOVED_IPTABLES}" == *"filter/FORWARD/tunnelsats-forward-out"* ]]
[[ "${REMOVED_IPTABLES}" != *"tunnelsats-k3s-egress-guard"* ]]
[[ "${IPV6_CLEANED}" == "0" ]]
[[ "${SUBNET_QUARANTINE_REMOVED}" == "0" ]]

# When no target IP is known on exit and emergency NetworkPolicy succeeds,
# routine shutdown must NOT install shared-subnet quarantine (avoiding blocking
# unrelated pods on the node).
K3S_BYPASS_CIDRS="10.43.0.0/16,10.42.0.0/16"
K3S_QUARANTINE_CIDR=""
RULES="${RULES//$'32763:\tfrom 10.42.0.0/16 blackhole proto 200\n'/}"
DOCKER_TARGET_IP=""
MANAGED_K3S_TARGET_IP=""
K3S_POLICY_STATE_LOADED="true"
NETPOL_ENSURED=0
cleanup
[[ "${RULES}" != *"32763:"* ]]
[[ "${NETPOL_ENSURED}" == "1" ]]

# When target IP is known (10.42.1.7) and per-pod guard/blackhole both fail,
# preserve_fail_closed_dataplane falls back to subnet quarantine for that target IP
# AND still applies the selector-scoped emergency NetworkPolicy.
DOCKER_TARGET_IP="10.42.1.7"
QUARANTINE_ENSURED=0
NETPOL_ENSURED=0
ensure_k3s_egress_guard() { return 1; }
ensure_fallback_blackhole_rule() { return 1; }
ensure_k3s_subnet_quarantine() {
    if [[ "$1" == "10.42.1.7" ]]; then
        QUARANTINE_ENSURED=1
        return 0
    fi
    return 1
}
cleanup
[[ "${QUARANTINE_ENSURED}" == "1" ]]
[[ "${NETPOL_ENSURED}" == "1" ]]

# When the Kubernetes API is unavailable during SIGTERM (emergency NetworkPolicy
# creation fails) even though per-pod guard/blackhole succeed, shutdown must
# install and retain pod-CIDR subnet quarantine, attempt delete_k3s_target_pod,
# AND exit non-zero.
K3S_SHUTDOWN_NETPOL_ATTEMPTS=2
K3S_SHUTDOWN_RETRY_INTERVAL=0
DOCKER_TARGET_IP="10.42.1.7"
QUARANTINE_ENSURED=0
SUBNET_QUARANTINE_REMOVED=0
NETPOL_ATTEMPTS=0
POD_DELETED=0
ensure_k3s_egress_guard() { return 0; }
ensure_fallback_blackhole_rule() { return 0; }
ensure_k3s_subnet_quarantine() {
    if [[ "$1" == "10.42.1.7" ]]; then
        QUARANTINE_ENSURED=1
        return 0
    fi
    return 1
}
ensure_k3s_emergency_network_policy() {
    NETPOL_ATTEMPTS=$((NETPOL_ATTEMPTS + 1))
    return 1
}
delete_k3s_target_pod() {
    POD_DELETED=1
    return 0
}
unset -f exit
set +e
( cleanup )
CLEANUP_RC=$?
set -e
[[ "${CLEANUP_RC}" == "1" ]]
exit() { return 0; }
QUARANTINE_ENSURED=0
SUBNET_QUARANTINE_REMOVED=0
NETPOL_ATTEMPTS=0
POD_DELETED=0
! preserve_fail_closed_dataplane
[[ "${QUARANTINE_ENSURED}" == "1" ]]
[[ "${SUBNET_QUARANTINE_REMOVED}" == "0" ]]
[[ "${NETPOL_ATTEMPTS}" == "2" ]]
[[ "${POD_DELETED}" == "1" ]]

# If every fail-closed control (guard, blackhole, subnet quarantine, and emergency
# NetworkPolicy) fails, cleanup_dataplane --keep-tunnel must NOT be called.
CLEANUP_DATAPLANE_CALLED=0
cleanup_dataplane() {
    CLEANUP_DATAPLANE_CALLED=1
}
ensure_k3s_egress_guard() { return 1; }
ensure_fallback_blackhole_rule() { return 1; }
ensure_k3s_subnet_quarantine() { return 1; }
ensure_k3s_emergency_network_policy() { return 1; }
! preserve_fail_closed_dataplane
[[ "${CLEANUP_DATAPLANE_CALLED}" == "0" ]]

# When the first emergency NetworkPolicy attempt fails transiently and the
# second attempt succeeds, temporary pod-CIDR quarantine is installed during the
# retry window and removed once the selector NetworkPolicy succeeds, before
# cleanup_dataplane --keep-tunnel runs.
ORDER_LOG=""
SUBNET_QUARANTINE_REMOVED=0
NETPOL_ATTEMPTS=0
ensure_k3s_egress_guard() { return 0; }
ensure_fallback_blackhole_rule() { return 0; }
ensure_k3s_subnet_quarantine() {
    ORDER_LOG+="quarantine;"
    return 0
}
remove_k3s_subnet_quarantine() {
    SUBNET_QUARANTINE_REMOVED=1
    ORDER_LOG+="unquarantine;"
    return 0
}
ensure_k3s_emergency_network_policy() {
    NETPOL_ATTEMPTS=$((NETPOL_ATTEMPTS + 1))
    ORDER_LOG+="netpol:${NETPOL_ATTEMPTS};"
    [[ "${NETPOL_ATTEMPTS}" -ge 2 ]]
}
cleanup_dataplane() {
    ORDER_LOG+="cleanup:${1:-full};"
    return 0
}
preserve_fail_closed_dataplane
[[ "${ORDER_LOG}" == "netpol:1;quarantine;netpol:2;unquarantine;cleanup:--keep-tunnel;" ]]
[[ "${SUBNET_QUARANTINE_REMOVED}" == "1" ]]
[[ "${NETPOL_ATTEMPTS}" == "2" ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_docker_and_secure_mode_sigterm_cleanup_preserve_fail_closed_blackholes():
    result = run_bash(
        r'''
source "$1"

API_PID=""
exit() { return 0; }
remove_tagged_iptables_rules() { :; }

# 1. Docker mode
K3S_MODE="false"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.9.9.9"
DOCKER_POLICY_STATE_LOADED="true"
MANAGED_DOCKER_IPV4_ENDPOINTS=("172.18.0.5|172.18.0.0/16|172.18.0.1|0|0" "10.9.9.9|10.9.9.0/25|10.9.9.1|1|100")
KILL_SWITCH_CALLS=0
IPV6_CLEANED=0
DELETED_RULES=""

ensure_reconcile_kill_switch() {
    KILL_SWITCH_CALLS=$((KILL_SWITCH_CALLS + 1))
    return 0
}
cleanup_ipv6_containment() {
    IPV6_CLEANED=1
}
ip() {
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED_RULES+="$*"$'\n'
        return 0
    fi
    return 0
}

cleanup
[[ "${KILL_SWITCH_CALLS}" -ge 1 ]]
[[ "${IPV6_CLEANED}" == "0" ]]
[[ "${DELETED_RULES}" == *"from 172.18.0.5 to 172.18.0.0/16 table main pref 32500"* ]]
[[ "${DELETED_RULES}" == *"from 172.18.0.5 table 51820 pref 32764"* ]]
[[ "${DELETED_RULES}" != *"blackhole"* ]]
[[ "${#MANAGED_DOCKER_IPV4_ENDPOINTS[@]}" == "2" ]]

# 2. Secure Mode
SECURE_MODE="true"
DOCKER_TARGET_IP="10.21.21.9"
KILL_SWITCH_CALLS=0
DELETED_RULES=""

cleanup
[[ "${KILL_SWITCH_CALLS}" -ge 1 ]]
[[ "${IPV6_CLEANED}" == "0" ]]
[[ "${DELETED_RULES}" == *"from 10.21.21.9 table 51820 pref 32764"* ]]
[[ "${DELETED_RULES}" != *"blackhole"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_restart_trigger_bounces_wireguard_and_reconciles_while_preserving_fail_closed_guards():
    result = run_bash(
        r'''
source "$1"

RESTART_TRIGGER="${POLICY_TEST_STATE_FILE}.restart"
printf 'trigger' > "${RESTART_TRIGGER}"
K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
DECOMMISSIONED="true"
EVENTS_FILE="${POLICY_TEST_STATE_FILE}.events"
: > "${EVENTS_FILE}"
record_event() { printf '%s' "$1" >> "${EVENTS_FILE}"; }

ensure_k3s_egress_guard() {
    record_event "guard:$1;"
    return 0
}
ensure_fallback_blackhole_rule() {
    record_event "blackhole:$1;"
    return 0
}
ensure_k3s_subnet_quarantine() {
    record_event "quarantine:$1;"
    return 0
}
ensure_k3s_emergency_network_policy() {
    record_event "netpol;"
    return 0
}
cleanup_dataplane() {
    record_event "cleanup:${1:-full};"
    return 0
}
wg() {
    if [[ "$1 $2" == "show tunnelsatsv2" ]]; then
        return 0
    fi
    return 1
}
wg-quick() {
    record_event "wg-quick:$1:$2;"
    return 0
}
reconcile_once() {
    record_event "reconcile:$1;"
    return 0
}

handle_restart_trigger
[[ ! -f "${RESTART_TRIGGER}" ]]
[[ "${DECOMMISSIONED}" == "false" ]]
[[ "$(cat "${EVENTS_FILE}")" == "guard:10.42.1.7;blackhole:10.42.1.7;netpol;cleanup:--keep-tunnel;wg-quick:down:${WG_CONF_PATH};reconcile:restart;" ]]

# When emergency NetworkPolicy fails during restart (e.g. conflicting allow policy)
# but verified pod-CIDR quarantine is in place to protect replacement pods,
# handle_restart_trigger proceeds with WireGuard restart.
: > "${EVENTS_FILE}"
K3S_SHUTDOWN_NETPOL_ATTEMPTS=1
ensure_k3s_emergency_network_policy() {
    record_event "netpol:fail;"
    return 1
}
delete_k3s_target_pod() {
    record_event "delete;"
    return 0
}
handle_restart_trigger
[[ "$(cat "${EVENTS_FILE}")" == "guard:10.42.1.7;blackhole:10.42.1.7;netpol:fail;quarantine:10.42.1.7;cleanup:--keep-tunnel;wg-quick:down:${WG_CONF_PATH};reconcile:restart;" ]]

# If replacement-pod protection (both NetworkPolicy and pod-CIDR quarantine) fails
# during restart, handle_restart_trigger must return 1 and must NOT bring down WireGuard
# even when current-IP guards succeed.
: > "${EVENTS_FILE}"
ensure_k3s_subnet_quarantine() { return 1; }
if handle_restart_trigger; then
    exit 1
fi
[[ "$(cat "${EVENTS_FILE}")" != *"wg-quick:down"* ]]
[[ "$(cat "${EVENTS_FILE}")" != *"reconcile:restart"* ]]
'''
    )

    assert result.returncode == 0, result.stderr


def test_k3s_recreate_upgrade_persists_and_adopts_managed_target_state_across_restarts():
    result = run_bash(
        r'''
# Process 1: active k3s pod 10.42.1.7, exits on SIGTERM during Recreate upgrade.
(
    source "$1"
    K3S_MODE="true"
    SECURE_MODE="false"
    DOCKER_TARGET_IP="10.42.1.7"
    TARGET_IMPL="lnd"
    K3S_TARGET_POD_NAME="lnd-0"
    K3S_TARGET_POD_NAMESPACE="lightning"
    K3S_TARGET_POD_SELECTOR="app=lnd"
    ensure_k3s_egress_guard() { return 0; }
    ensure_fallback_blackhole_rule() { return 0; }
    ensure_k3s_emergency_network_policy() { return 0; }
    cleanup_dataplane() { return 0; }
    cleanup
)

[[ -f "${K3S_POLICY_STATE_FILE}" ]]
[[ "$(stat -c '%a' "${K3S_POLICY_STATE_FILE}")" == "600" ]]
jq -e '
    .version == 1
    and .target_ip == "10.42.1.7"
    and .target_impl == "lnd"
    and .pod_name == "lnd-0"
    and .pod_namespace == "lightning"
    and .pod_selector == "app=lnd"
    and .decommissioned == false
' "${K3S_POLICY_STATE_FILE}" >/dev/null

# Process 2: replacement TunnelSats pod starts on the same node before k8s API discovery runs.
(
    source "$1"
    K3S_MODE="true"
    SECURE_MODE="false"
    GUARDED_IP=""
    BLACKHOLED_IP=""
    ensure_k3s_egress_guard() {
        GUARDED_IP="$1"
        return 0
    }
    ensure_fallback_blackhole_rule() {
        BLACKHOLED_IP="$1"
        return 0
    }
    ensure_reconcile_kill_switch
    [[ "${DOCKER_TARGET_IP}" == "10.42.1.7" ]]
    [[ "${TARGET_IMPL}" == "lnd" ]]
    [[ "${K3S_TARGET_POD_NAME}" == "lnd-0" ]]
    [[ "${K3S_TARGET_POD_NAMESPACE}" == "lightning" ]]
    [[ "${K3S_TARGET_POD_SELECTOR}" == "app=lnd" ]]
    [[ "${GUARDED_IP}" == "10.42.1.7" ]]
    [[ "${BLACKHOLED_IP}" == "10.42.1.7" ]]

    # Switching from LND (lightning/app=lnd) to CLN (cln-ns/app=cln) must remove
    # LND's emergency NetworkPolicy before overwriting MANAGED_K3S_POD_NAMESPACE/SELECTOR.
    TUNNELSATS_K8S_NODE_NAME="node-1"
    REMOVED_TARGET=""
    k8s_api() {
        cat <<'JSON'
{"items":[{"metadata":{"name":"cln-0","labels":{"app":"cln"}},"spec":{"nodeName":"node-1"},"status":{"phase":"Running","podIP":"10.42.1.8","conditions":[{"type":"Ready","status":"True"}]}}]}
JSON
    }
    remove_k3s_emergency_network_policy() {
        REMOVED_TARGET="${K3S_TARGET_POD_NAMESPACE}:${K3S_TARGET_POD_SELECTOR}"
        return 1
    }
    if resolve_k3s_target_pod "cln" "cln-ns" "app=cln"; then
        exit 1
    fi
    [[ "${REMOVED_TARGET}" == "lightning:app=lnd" ]]
    [[ "${MANAGED_K3S_POD_NAMESPACE}" == "lightning" ]]
    [[ "${MANAGED_K3S_POD_SELECTOR}" == "app=lnd" ]]

    remove_k3s_emergency_network_policy() {
        REMOVED_TARGET="${K3S_TARGET_POD_NAMESPACE}:${K3S_TARGET_POD_SELECTOR}"
        return 0
    }
    resolve_k3s_target_pod "cln" "cln-ns" "app=cln"
    [[ "${REMOVED_TARGET}" == "lightning:app=lnd" ]]
    [[ "${MANAGED_K3S_POD_NAMESPACE}" == "cln-ns" ]]
    [[ "${MANAGED_K3S_POD_SELECTOR}" == "app=cln" ]]
)
'''
    )

    assert result.returncode == 0, result.stderr


def test_decommission_trigger_performs_full_teardown_and_skips_periodic_reconcile_until_manual():
    result = run_bash(
        r'''
source "$1"

STATE_FILE="${POLICY_TEST_STATE_FILE}.state.json"
DECOMMISSION_TRIGGER_DIR="${POLICY_TEST_STATE_FILE}.decomm_trigger.d"
DECOMMISSION_RESULT_DIR="${POLICY_TEST_STATE_FILE}.decomm_result.d"
RECONCILE_TRIGGER_DIR="${POLICY_TEST_STATE_FILE}.reconcile_trigger.d"
RECONCILE_RESULT_DIR="${POLICY_TEST_STATE_FILE}.reconcile_result.d"
RECONCILE_TRIGGER_LEGACY="${POLICY_TEST_STATE_FILE}.reconcile_trigger_legacy"
RECONCILE_RESULT_LEGACY="${POLICY_TEST_STATE_FILE}.reconcile_result_legacy.json"

K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
TARGET_IMPL="lnd"
K3S_TARGET_POD_NAME="lnd-0"
K3S_TARGET_POD_NAMESPACE="lightning"
K3S_TARGET_POD_SELECTOR="app=lnd"
MANAGED_K3S_TARGET_IP="10.42.1.7"
MANAGED_K3S_TARGET_IMPL="lnd"
MANAGED_K3S_POD_NAME="lnd-0"
MANAGED_K3S_POD_NAMESPACE="lightning"
MANAGED_K3S_POD_SELECTOR="app=lnd"
K3S_POLICY_STATE_LOADED="true"
persist_managed_k3s_policy_state

CLEANUP_ARG="unset"
NETPOL_REMOVED=0
DETECT_CALLS=0

iptables() { return 0; }
ip6tables() { return 0; }
ip() { return 0; }
cleanup_dataplane() {
    CLEANUP_ARG="${1:-full}"
    return 0
}
detect_lightning_container() {
    DETECT_CALLS=$((DETECT_CALLS + 1))
    return 1
}

# 1. If emergency NetworkPolicy removal fails, decommission must fail closed,
# preserve ownership, and report decommissioned=false.
remove_k3s_emergency_network_policy() {
    LAST_ERROR="k3s: Failed to remove emergency deny-egress NetworkPolicy"
    return 1
}
ensure_decommission_dirs
printf 'req-decomm-fail\n' > "${DECOMMISSION_TRIGGER_DIR}/req-decomm-fail.trigger"
process_decommission_triggers

[[ "${DECOMMISSIONED}" == "false" ]]
[[ "${MANAGED_K3S_TARGET_IP}" == "10.42.1.7" ]]
jq -e '.request_id == "req-decomm-fail" and .decommissioned == false and .state.decommissioned == false and (.state.last_error | contains("NetworkPolicy"))' \
    "${DECOMMISSION_RESULT_DIR}/req-decomm-fail.json" >/dev/null

# 2. When all guards are removed and verified, decommission succeeds and
# discards any already-queued manual reconcile or restart triggers so an older
# waiting activation request cannot undo the restore.
remove_k3s_emergency_network_policy() {
    NETPOL_REMOVED=1
    return 0
}
ensure_reconcile_dirs
RESTART_TRIGGER="${POLICY_TEST_STATE_FILE}.restart"
printf 'restart\n' > "${RESTART_TRIGGER}"
printf 'req-legacy-stale\n' > "${RECONCILE_TRIGGER_LEGACY}"
printf 'req-manual-stale\n' > "${RECONCILE_TRIGGER_DIR}/req-manual-stale.trigger"
printf 'req-decomm-1\n' > "${DECOMMISSION_TRIGGER_DIR}/req-decomm-1.trigger"
process_decommission_triggers

[[ ! -f "${DECOMMISSION_TRIGGER_DIR}/req-decomm-1.trigger" ]]
[[ ! -f "${RESTART_TRIGGER}" ]]
[[ ! -f "${RECONCILE_TRIGGER_LEGACY}" ]]
[[ ! -f "${RECONCILE_TRIGGER_DIR}/req-manual-stale.trigger" ]]
[[ "${NETPOL_REMOVED}" == "1" ]]
[[ "${CLEANUP_ARG}" == "full" ]]
[[ "${DECOMMISSIONED}" == "true" ]]
[[ -z "${DOCKER_TARGET_IP}" ]]
[[ -z "${MANAGED_K3S_TARGET_IP}" ]]
[[ -f "${DECOMMISSION_STATE_FILE}" ]]

jq -e '.decommissioned == true' "${DECOMMISSION_STATE_FILE}" >/dev/null
jq -e '.decommissioned == true and .target_ip == ""' "${K3S_POLICY_STATE_FILE}" >/dev/null
jq -e '.decommissioned == true and .rules_synced == false' "${STATE_FILE}" >/dev/null
jq -e '.request_id == "req-decomm-1" and .decommissioned == true and .state.decommissioned == true' \
    "${DECOMMISSION_RESULT_DIR}/req-decomm-1.json" >/dev/null
jq -e '.request_id == "req-manual-stale" and .changed == false and .state.rules_synced == false and .state.decommissioned == true' \
    "${RECONCILE_RESULT_DIR}/req-manual-stale.json" >/dev/null
jq -e '.request_id == "req-legacy-stale" and .changed == false and .state.rules_synced == false and .state.decommissioned == true' \
    "${RECONCILE_RESULT_DIR}/req-legacy-stale.json" >/dev/null

# 3. Container restart in Docker/Secure Mode or k3s reboot must preserve disabled state
# before startup installs guards or reconciles.
(
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    KILL_SWITCH_INSTALLED=0
    ensure_source_blackhole_rule() {
        KILL_SWITCH_INSTALLED=1
        return 0
    }
    ensure_reconcile_kill_switch
    [[ "${DECOMMISSIONED}" == "true" ]]
    [[ "${KILL_SWITCH_INSTALLED}" == "0" ]]
    reconcile_once "startup"
    [[ "${KILL_SWITCH_INSTALLED}" == "0" ]]
)

# 4. In Docker Standard Mode (K3S_MODE=false, SECURE_MODE=false), decommission_dataplane
# preserves DOCKER_TARGET_IP="10.9.9.9" so subsequent re-enable works without container restart.
# Also verify that if IPv6 FORWARD deletion fails early, saved IPv6 ownership is preserved on disk.
(
    source "$1"
    STATE_FILE="${POLICY_TEST_STATE_FILE}.docker_state.json"
    K3S_MODE="false"
    SECURE_MODE="false"
    DOCKER_TARGET_IP="10.9.9.9"
    IPV6_POLICY_STATE_LOADED="true"
    MANAGED_TARGET_IPV6_ADDRESSES=("2001:db8:42::7")
    IPV6_POLICY_TABLE_MANAGED="true"
    persist_managed_ipv6_policy_state
    iptables() { return 0; }
    ip6tables() {
        if [[ "$*" == "-S FORWARD" ]]; then
            printf '%s\n' "-A FORWARD -s 2001:db8:42::7/128 -m comment --comment ${IPV6_RULE_MARKER} -j DROP"
        fi
        return 0
    }
    ip() {
        if [[ "$*" == "-6 rule show pref ${IPV6_BLACKHOLE_RULE_PREF}" ]]; then
            printf '%s\n' "${IPV6_BLACKHOLE_RULE_PREF}: from 2001:db8:42::7 blackhole"
        fi
        return 0
    }
    if decommission_dataplane; then
        exit 1
    fi
    jq -e '.addresses == ["2001:db8:42::7"] and .table_managed == true' "${IPV6_POLICY_STATE_FILE}" >/dev/null

    ip6tables() { return 0; }
    ip() { return 0; }
    iptables() {
        if [[ "$*" == "-t nat -S POSTROUTING" ]]; then
            printf '%s\n' "-A POSTROUTING -m comment --comment tunnelsats-masq -j MASQUERADE"
        fi
        return 0
    }
    if decommission_dataplane; then
        exit 1
    fi
    [[ "${DECOMMISSIONED}" == "false" ]]

    iptables() { return 0; }
    decommission_dataplane
    [[ "${DECOMMISSIONED}" == "true" ]]
    [[ "${DOCKER_TARGET_IP}" == "10.9.9.9" ]]
    jq -e '.addresses == [] and .table_managed == false' "${IPV6_POLICY_STATE_FILE}" >/dev/null
)

# Periodic reconcile must be skipped while decommissioned.
reconcile_once "periodic"
[[ "${DETECT_CALLS}" == "0" ]]
[[ "${DECOMMISSIONED}" == "true" ]]

# Manual reconcile without any WireGuard config clears decommissioned state
# but stays in non-blocking standby (empty post-decommission state files must
# not falsely re-arm the kill switch).
reconcile_once "manual"
[[ "${DETECT_CALLS}" == "0" ]]
[[ "${DECOMMISSIONED}" == "false" ]]
[[ "${KILL_SWITCH_ARMED}" == "false" ]]
jq -e '.decommissioned == false' "${DECOMMISSION_STATE_FILE}" >/dev/null
jq -e '.decommissioned == false' "${K3S_POLICY_STATE_FILE}" >/dev/null
jq -e '.armed == false' "${KILL_SWITCH_ARMED_STATE_FILE}" >/dev/null

# Once a WireGuard config is present again, manual reconcile re-arms the kill
# switch and resumes normal protection.
printf '[Interface]\nPrivateKey = test\n' > "${WG_DATA_DIR}/tunnelsats.conf"
if reconcile_once "manual"; then
    exit 1
fi
[[ "${DETECT_CALLS}" == "1" ]]
[[ "${DECOMMISSIONED}" == "false" ]]
[[ "${KILL_SWITCH_ARMED}" == "true" ]]
jq -e '.armed == true' "${KILL_SWITCH_ARMED_STATE_FILE}" >/dev/null
'''
    )

    assert result.returncode == 0, result.stderr


def test_docker_protected_route_script_PreservesCleanupTrapAndTempStateFiles() -> None:
    script_path = os.path.join(REPO_ROOT, "scripts", "test-docker-protected-route.sh")
    with open(script_path, encoding="utf-8") as fh:
        script = fh.read()
    assert "cleanup_test_env()" in script
    assert "trap cleanup_test_env EXIT" in script
    assert 'export DOCKER_POLICY_STATE_FILE="${DOCKER_POLICY_STATE_TMP}"' in script
    assert 'export IPV6_POLICY_STATE_FILE="${IPV6_POLICY_STATE_TMP}"' in script
    assert 'export DECOMMISSION_STATE_FILE="${DECOMMISSION_STATE_TMP}"' in script
    assert 'STATE_FILE="${STATE_FILE_TMP}"' in script

    with tempfile.TemporaryDirectory() as temp_dir:
        docker_log = os.path.join(temp_dir, "docker.log")
        docker_bin = os.path.join(temp_dir, "docker")
        with open(docker_bin, "w", encoding="utf-8") as fh:
            fh.write(
                f"""#!/usr/bin/env bash
echo "$*" >> "{docker_log}"
if [[ "$1" == "version" ]]; then
    echo "1.48"
    exit 0
fi
if [[ "$1" == "inspect" ]]; then
    exit 42
fi
exit 0
"""
            )
        os.chmod(docker_bin, 0o755)
        env = os.environ.copy()
        env["PATH"] = f"{temp_dir}:{env.get('PATH', '')}"
        res = subprocess.run(
            ["bash", script_path],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert res.returncode == 42
        assert "Permission denied" not in res.stderr
        assert "/data" not in res.stderr
        with open(docker_log, encoding="utf-8") as fh:
            calls = fh.read()
        assert "rm -f ts-route-lnd-" in calls
        assert "network rm ts-clear-" in calls
        assert "network rm ts-protected-" in calls


def test_k3s_emergency_network_policy_rejects_conflicting_egress_allow_policies() -> None:
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
K3S_TARGET_POD_NAMESPACE="lightning"
K3S_TARGET_POD_SELECTOR="app=lnd"
K3S_SHUTDOWN_NETPOL_ATTEMPTS=1
K3S_SHUTDOWN_RETRY_INTERVAL=0
PAYLOAD_FILE="${POLICY_TEST_STATE_FILE}.network-policy"

k8s_api_write_status() {
    if [[ "$1" == "POST" ]]; then
        printf '%s' "$3" > "${PAYLOAD_FILE}"
        printf '%s' "201"
        return 0
    fi
    return 1
}

# 1. Non-overlapping egress policy (app=other) and Ingress-only policy on app=lnd do NOT conflict.
k8s_api() {
    if [[ "$1" == "/apis/networking.k8s.io/v1/namespaces/lightning/networkpolicies/tunnelsats-emergency-egress-deny" ]]; then
        jq '.metadata.uid = "owned-policy-uid"' "${PAYLOAD_FILE}"
        return 0
    fi
    if [[ "$1" == "/apis/networking.k8s.io/v1/namespaces/lightning/networkpolicies" ]]; then
        jq -cn --slurpfile owned "${PAYLOAD_FILE}" '{
            items: [
                $owned[0],
                {
                    metadata: {name: "allow-other-egress"},
                    spec: {
                        podSelector: {matchLabels: {app: "other"}},
                        policyTypes: ["Egress"],
                        egress: [{to: [{ipBlock: {cidr: "0.0.0.0/0"}}]}]
                    }
                },
                {
                    metadata: {name: "allow-lnd-ingress"},
                    spec: {
                        podSelector: {matchLabels: {app: "lnd"}},
                        policyTypes: ["Ingress"],
                        ingress: [{}]
                    }
                },
                {
                    metadata: {name: "default-deny-egress-omitted"},
                    spec: {
                        podSelector: {},
                        policyTypes: ["Egress"]
                    }
                }
            ]
        }'
        return 0
    fi
    return 1
}

ensure_k3s_emergency_network_policy
k3s_emergency_network_policy_is_active "lightning" "app=lnd"

# 2. Conflicting egress-allowing policy (podSelector: {} or matchLabels: {app: lnd})
# causes ensure_k3s_emergency_network_policy to fail and preserve_fail_closed_dataplane
# to install and retain pod-CIDR subnet quarantine and return 1.
k8s_api() {
    if [[ "$1" == "/apis/networking.k8s.io/v1/namespaces/lightning/networkpolicies/tunnelsats-emergency-egress-deny" ]]; then
        jq '.metadata.uid = "owned-policy-uid"' "${PAYLOAD_FILE}"
        return 0
    fi
    if [[ "$1" == "/apis/networking.k8s.io/v1/namespaces/lightning/networkpolicies" ]]; then
        jq -cn --slurpfile owned "${PAYLOAD_FILE}" '{
            items: [
                $owned[0],
                {
                    metadata: {name: "allow-all-egress"},
                    spec: {
                        podSelector: {},
                        policyTypes: ["Egress"],
                        egress: [{to: [{ipBlock: {cidr: "0.0.0.0/0"}}]}]
                    }
                }
            ]
        }'
        return 0
    fi
    return 1
}

if ensure_k3s_emergency_network_policy; then
    exit 1
fi
if k3s_emergency_network_policy_is_active "lightning" "app=lnd"; then
    exit 1
fi

QUARANTINE_ENSURED=0
ensure_k3s_egress_guard() { return 0; }
ensure_fallback_blackhole_rule() { return 0; }
ensure_k3s_subnet_quarantine() {
    QUARANTINE_ENSURED=1
    return 0
}
delete_k3s_target_pod() { return 0; }
cleanup_dataplane() { return 0; }
if preserve_fail_closed_dataplane; then
    exit 1
fi
[[ "${QUARANTINE_ENSURED}" == "1" ]]

# 3. In restart mode, failed NetworkPolicy installs pod-CIDR quarantine and proceeds
# only when replacement pods are protected by that fallback quarantine.
QUARANTINE_ENSURED=0
preserve_fail_closed_dataplane "restart"
[[ "${QUARANTINE_ENSURED}" == "1" ]]

ensure_k3s_subnet_quarantine() { return 1; }
if preserve_fail_closed_dataplane "restart"; then
    exit 1
fi

# 4. Reactivation from decommissioned state aborts if persist_decommissioned_state fails.
DECOMMISSIONED="true"
persist_decommissioned_state() { return 1; }
if reconcile_once "manual"; then
    exit 1
fi
[[ "${DECOMMISSIONED}" == "true" ]]
if handle_restart_trigger; then
    exit 1
fi
[[ "${DECOMMISSIONED}" == "true" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_dual_stack_restart_requires_ipv6_subnet_quarantine_when_netpol_fails() -> None:
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
K3S_TARGET_POD_NAMESPACE="lightning"
K3S_TARGET_POD_SELECTOR="app=lnd"
K3S_SHUTDOWN_NETPOL_ATTEMPTS=1
K3S_SHUTDOWN_RETRY_INTERVAL=0
K3S_BYPASS_CIDRS="10.42.0.0/16,10.43.0.0/16"
IPV6_POLICY_STATE_LOADED="true"
IPV6_POLICY_TABLE_MANAGED="true"
MANAGED_TARGET_IPV6_ADDRESSES=("2001:db8:42::7")
TARGET_IPV6_ADDRESSES=("2001:db8:42::7")
TARGET_HAS_IPV6_DEFAULT_ROUTE="true"

V4_RULES=""
V6_RULES=""
V6_FILTER_INSTALLED="false"
V4_DELETED=""
V6_DELETED=""

ensure_k3s_egress_guard() { return 0; }
ensure_fallback_blackhole_rule() { return 0; }
ensure_k3s_emergency_network_policy() { return 1; }
cleanup_dataplane() { return 0; }

ip() {
    case "$*" in
        "rule show pref 32763")
            printf '%s' "${V4_RULES}"
            return 0
            ;;
        "rule add from 10.42.0.0/16 blackhole protocol 200 pref 32763")
            V4_RULES=$'32763:\tfrom 10.42.0.0/16 blackhole proto 200\n'
            return 0
            ;;
        "rule del "*)
            V4_DELETED+="$*"$'\n'
            V4_RULES=""
            return 0
            ;;
        "-6 rule show pref 32763")
            printf '%s' "${V6_RULES}"
            return 0
            ;;
        "-6 rule add from 2001:db8:42::/64 blackhole protocol 200 pref 32763")
            V6_RULES=$'32763:\tfrom 2001:db8:42::/64 blackhole proto 200\n'
            return 0
            ;;
        "-6 rule del "*)
            V6_DELETED+="$*"$'\n'
            V6_RULES=""
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}
ip6tables() {
    if [[ "$*" == "-S FORWARD" ]]; then
        if [[ "${V6_FILTER_INSTALLED}" == "true" ]]; then
            printf '%s\n' "-A FORWARD -s 2001:db8:42::/64 ! -d fe80::/10 -m comment --comment ${K3S_IPV6_QUARANTINE_MARKER} -j DROP"
        fi
        printf '%s\n' "-A FORWARD -s 2001:db8:42::7/128 ! -d fe80::/10 -m comment --comment ${IPV6_RULE_MARKER} -j DROP"
        return 0
    fi
    if [[ "$1" == "-C" && "$*" == *"-s 2001:db8:42::/64"* ]]; then
        [[ "${V6_FILTER_INSTALLED}" == "true" ]]
        return
    fi
    if [[ "$1" == "-I" && "$*" == *"-s 2001:db8:42::/64"* ]]; then
        V6_FILTER_INSTALLED="true"
        return 0
    fi
    if [[ "$1" == "-D" && "$*" == *"-s 2001:db8:42::/64"* ]]; then
        V6_FILTER_INSTALLED="false"
        return 0
    fi
    return 1
}

# 1. Without a covering IPv6 pod CIDR (< /128) in K3S_IPV6_POD_CIDRS or local node routes,
# IPv4-only subnet quarantine is NOT sufficient to allow a restart when emergency NetworkPolicy
# fails in dual-stack k3s.
K3S_IPV6_POD_CIDRS=""
if preserve_fail_closed_dataplane "restart"; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"Cannot determine IPv6 pod CIDR"* ]]

# A /128 IPv6 prefix covers only the old pod, not replacement pods, so it must also fail.
K3S_IPV6_POD_CIDRS="2001:db8:42::7/128"
if preserve_fail_closed_dataplane "restart"; then
    exit 1
fi

# 2. When the local node IPv6 routing table exposes the CNI pod subnet route (without needing
# Kubernetes Node API RBAC), ensure_k3s_ipv6_subnet_quarantine discovers and installs it even
# when K3S_IPV6_POD_CIDRS is empty or uses the standard default range.
K3S_IPV6_POD_CIDRS="2001:cafe:42::/56,fd00:10:42::/56"
ip() {
    case "$*" in
        "rule show pref 32763")
            printf '%s' "${V4_RULES}"
            return 0
            ;;
        "rule add from 10.42.0.0/16 blackhole protocol 200 pref 32763")
            V4_RULES=$'32763:\tfrom 10.42.0.0/16 blackhole proto 200\n'
            return 0
            ;;
        "rule del "*)
            V4_DELETED+="$*"$'\n'
            V4_RULES=""
            return 0
            ;;
        "-6 route show")
            printf '%s\n' "2001:db8:42::/64 dev cni0 proto kernel metric 256 pref medium"
            return 0
            ;;
        "-6 rule show pref 32763")
            printf '%s' "${V6_RULES}"
            return 0
            ;;
        "-6 rule add from 2001:db8:42::/64 blackhole protocol 200 pref 32763")
            V6_RULES=$'32763:\tfrom 2001:db8:42::/64 blackhole proto 200\n'
            return 0
            ;;
        "-6 rule del "*)
            V6_DELETED+="$*"$'\n'
            V6_RULES=""
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}
preserve_fail_closed_dataplane "restart"
[[ "${K3S_QUARANTINE_CIDR}" == "10.42.0.0/16" ]]
[[ "${K3S_IPV6_QUARANTINE_CIDR}" == "2001:db8:42::/64" ]]
[[ "${V4_RULES}" == *"from 10.42.0.0/16 blackhole proto 200"* ]]
[[ "${V6_RULES}" == *"from 2001:db8:42::/64 blackhole proto 200"* ]]
[[ "${V6_FILTER_INSTALLED}" == "true" ]]

# 3. Removing subnet quarantine removes both IPv4 and IPv6 pod-CIDR quarantine
# rules while preserving per-pod IPv6 containment rules.
remove_k3s_subnet_quarantine
[[ -z "${V4_RULES}" ]]
[[ -z "${V6_RULES}" ]]
[[ "${V6_FILTER_INSTALLED}" == "false" ]]
[[ -z "${K3S_IPV6_QUARANTINE_CIDR}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_shutdown_uses_managed_target_and_cold_pod_cidr_fallback_when_discovery_failed() -> None:
    result = run_bash(
        r'''
source "$1"

API_PID=""
exit() { return 0; }
K3S_MODE="true"
SECURE_MODE="false"
K3S_SHUTDOWN_NETPOL_ATTEMPTS=1
K3S_SHUTDOWN_RETRY_INTERVAL=0
K3S_BYPASS_CIDRS="10.43.0.0/16,10.42.0.0/16"

# (a) After an earlier successful reconcile, a failed detect_k3s_target clears
# DOCKER_TARGET_IP and K3S_TARGET_POD_NAME while K3S_POLICY_STATE_LOADED is
# already "true" and MANAGED_K3S_TARGET_IP is still set in memory. When SIGTERM
# arrives while the k8s API is still unavailable, cleanup must backfill from
# MANAGED_K3S_*, install per-pod guards for 10.42.1.7, and install pod-CIDR
# subnet quarantine.
K3S_POLICY_STATE_LOADED="true"
MANAGED_K3S_TARGET_IP="10.42.1.7"
MANAGED_K3S_TARGET_IMPL="lnd"
MANAGED_K3S_POD_NAME="lnd-0"
MANAGED_K3S_POD_NAMESPACE="lightning"
MANAGED_K3S_POD_SELECTOR="app=lnd"
DOCKER_TARGET_IP=""
K3S_TARGET_POD_NAME=""

GUARD_IP=""
BLACKHOLE_IP=""
DELETED_POD=""
V4_RULES=""

ensure_k3s_egress_guard() {
    GUARD_IP="$1"
    return 0
}
ensure_fallback_blackhole_rule() {
    BLACKHOLE_IP="$1"
    return 0
}
ensure_k3s_emergency_network_policy() {
    return 1
}
delete_k3s_target_pod() {
    DELETED_POD="${K3S_TARGET_POD_NAMESPACE}/${K3S_TARGET_POD_NAME}"
    return 0
}
cleanup_dataplane() {
    return 0
}
ip() {
    case "$*" in
        "rule show pref 32763")
            printf '%s' "${V4_RULES}"
            return 0
            ;;
        "rule add from 10.42.0.0/16 blackhole protocol 200 pref 32763")
            V4_RULES=$'32763:\tfrom 10.42.0.0/16 blackhole proto 200\n'
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

cleanup
[[ "${DOCKER_TARGET_IP}" == "10.42.1.7" ]]
[[ "${GUARD_IP}" == "10.42.1.7" ]]
[[ "${BLACKHOLE_IP}" == "10.42.1.7" ]]
[[ "${DELETED_POD}" == "lightning/lnd-0" ]]
[[ "${K3S_QUARANTINE_CIDR}" == "10.42.0.0/16" ]]
[[ "${V4_RULES}" == *"from 10.42.0.0/16 blackhole proto 200"* ]]

# (b) Cold shutdown where both DOCKER_TARGET_IP and MANAGED_K3S_TARGET_IP are
# empty and emergency NetworkPolicy fails: ensure_k3s_subnet_quarantine must
# still install the fallback 10.42.0.0/16 blackhole rule.
DOCKER_TARGET_IP=""
MANAGED_K3S_TARGET_IP=""
K3S_TARGET_POD_NAME=""
MANAGED_K3S_POD_NAME=""
K3S_QUARANTINE_CIDR=""
V4_RULES=""
GUARD_IP=""
BLACKHOLE_IP=""

cleanup
[[ -z "${GUARD_IP}" ]]
[[ -z "${BLACKHOLE_IP}" ]]
[[ "${K3S_QUARANTINE_CIDR}" == "10.42.0.0/16" ]]
[[ "${V4_RULES}" == *"from 10.42.0.0/16 blackhole proto 200"* ]]

# (c) Cold shutdown in dual-stack k3s before pod discovery succeeds (no saved IPv6
# state, empty TARGET_IPV6_ADDRESSES): both configured K3S_IPV6_POD_CIDRS and
# node CNI IPv6 pod routes trigger IPv6 pod-CIDR quarantine alongside IPv4.
IPV6_POLICY_STATE_LOADED="true"
IPV6_POLICY_TABLE_MANAGED="false"
TARGET_HAS_IPV6_DEFAULT_ROUTE="false"
TARGET_IPV6_ADDRESSES=()
MANAGED_TARGET_IPV6_ADDRESSES=()
MANAGED_K3S_TARGET_IPV6_ADDRESSES=()
K3S_IPV6_POD_CIDRS="2001:db8:42::/64"
K3S_QUARANTINE_CIDR=""
K3S_IPV6_QUARANTINE_CIDR=""
V4_RULES=""
V6_RULES=""
V6_FILTER_INSTALLED="false"

ip() {
    case "$*" in
        "rule show pref 32763")
            printf '%s' "${V4_RULES}"
            return 0
            ;;
        "rule add from 10.42.0.0/16 blackhole protocol 200 pref 32763")
            V4_RULES=$'32763:\tfrom 10.42.0.0/16 blackhole proto 200\n'
            return 0
            ;;
        "-6 rule show pref 32763")
            printf '%s' "${V6_RULES}"
            return 0
            ;;
        "-6 rule add from 2001:db8:42::/64 blackhole protocol 200 pref 32763")
            V6_RULES=$'32763:\tfrom 2001:db8:42::/64 blackhole proto 200\n'
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}
ip6tables() {
    if [[ "$1" == "-C" && "$*" == *"-s 2001:db8:42::/64"* ]]; then
        [[ "${V6_FILTER_INSTALLED}" == "true" ]]
        return
    fi
    if [[ "$1" == "-I" && "$*" == *"-s 2001:db8:42::/64"* ]]; then
        V6_FILTER_INSTALLED="true"
        return 0
    fi
    return 1
}

cleanup
[[ "${K3S_QUARANTINE_CIDR}" == "10.42.0.0/16" ]]
[[ "${K3S_IPV6_QUARANTINE_CIDR}" == "2001:db8:42::/64" ]]
[[ "${V6_RULES}" == *"from 2001:db8:42::/64 blackhole proto 200"* ]]
[[ "${V6_FILTER_INSTALLED}" == "true" ]]

# Even if K3S_IPV6_POD_CIDRS retains the shipped defaults while the cluster uses
# a custom local pod route on cni0, cold shutdown must quarantine the local pod route.
K3S_IPV6_POD_CIDRS="2001:cafe:42::/56,fd00:10:42::/56"
K3S_QUARANTINE_CIDR=""
K3S_IPV6_QUARANTINE_CIDR=""
V4_RULES=""
V6_RULES=""
V6_FILTER_INSTALLED="false"
ip() {
    case "$*" in
        "rule show pref 32763")
            printf '%s' "${V4_RULES}"
            return 0
            ;;
        "rule add from 10.42.0.0/16 blackhole protocol 200 pref 32763")
            V4_RULES=$'32763:\tfrom 10.42.0.0/16 blackhole proto 200\n'
            return 0
            ;;
        "-6 route show")
            printf '%s\n' \
                "2001:db8:1::/64 dev eth0 proto kernel metric 256 pref medium" \
                "2001:db8:42::/64 dev cni0 proto kernel metric 256 pref medium"
            return 0
            ;;
        "-6 rule show pref 32763")
            printf '%s' "${V6_RULES}"
            return 0
            ;;
        "-6 rule add from 2001:db8:42::/64 blackhole protocol 200 pref 32763")
            V6_RULES=$'32763:\tfrom 2001:db8:42::/64 blackhole proto 200\n'
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}
cleanup
[[ "${K3S_QUARANTINE_CIDR}" == "10.42.0.0/16" ]]
[[ "${K3S_IPV6_QUARANTINE_CIDR}" == "2001:db8:42::/64" ]]
[[ "${V6_RULES}" == *"from 2001:db8:42::/64 blackhole proto 200"* ]]
[[ "${V6_FILTER_INSTALLED}" == "true" ]]

# (d) Custom cluster where service CIDR (10.0.0.0/16) sorts before pod CIDR
# (10.244.0.0/16): CNI route discovery and KUBERNETES_SERVICE_HOST select
# 10.244.0.0/16, and when neither is available all candidate subnets are
# quarantined so 10.244.0.0/16 is never left unblocked.
K3S_BYPASS_CIDRS="10.0.0.0/16,10.244.0.0/16"
K3S_IPV6_POD_CIDRS=""
K3S_QUARANTINE_CIDR=""
K3S_IPV6_QUARANTINE_CIDR=""
V4_RULES=""
ip() {
    case "$*" in
        "rule show pref 32763")
            printf '%s' "${V4_RULES}"
            return 0
            ;;
        "-4 route show")
            printf '%s\n' "10.244.0.0/24 dev cni0 proto kernel scope link src 10.244.0.1"
            return 0
            ;;
        "rule add from 10.244.0.0/16 blackhole protocol 200 pref 32763")
            V4_RULES+=$'32763:\tfrom 10.244.0.0/16 blackhole proto 200\n'
            return 0
            ;;
        "rule add from 10.0.0.0/16 blackhole protocol 200 pref 32763")
            V4_RULES+=$'32763:\tfrom 10.0.0.0/16 blackhole proto 200\n'
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}
cleanup
[[ "${K3S_QUARANTINE_CIDR}" == "10.244.0.0/16" ]]
[[ "${V4_RULES}" == *"from 10.244.0.0/16 blackhole proto 200"* ]]
[[ "${V4_RULES}" != *"from 10.0.0.0/16"* ]]

# Without CNI routes or KUBERNETES_SERVICE_HOST, all candidate non-service
# bypass subnets are quarantined so 10.244.0.0/16 is still protected.
KUBERNETES_SERVICE_HOST=""
K3S_QUARANTINE_CIDR=""
V4_RULES=""
ip() {
    case "$*" in
        "rule show pref 32763")
            printf '%s' "${V4_RULES}"
            return 0
            ;;
        "rule add from 10.244.0.0/16 blackhole protocol 200 pref 32763")
            V4_RULES+=$'32763:\tfrom 10.244.0.0/16 blackhole proto 200\n'
            return 0
            ;;
        "rule add from 10.0.0.0/16 blackhole protocol 200 pref 32763")
            V4_RULES+=$'32763:\tfrom 10.0.0.0/16 blackhole proto 200\n'
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}
cleanup
[[ "${K3S_QUARANTINE_CIDR}" == "10.0.0.0/16,10.244.0.0/16" ]]
[[ "${V4_RULES}" == *"from 10.244.0.0/16 blackhole proto 200"* ]]

# If all bypass CIDRs are excluded as host LAN or service ranges, cold shutdown
# must fail closed without re-adding host LAN or service source blackholes.
K3S_BYPASS_CIDRS="192.168.1.0/24,10.43.0.0/16"
K3S_QUARANTINE_CIDR=""
V4_RULES=""
ip() {
    case "$*" in
        "-4 route show")
            printf '%s\n' "192.168.1.0/24 dev eth0 proto kernel scope link src 192.168.1.10"
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}
if ensure_k3s_subnet_quarantine ""; then
    exit 1
fi
[[ -z "${K3S_QUARANTINE_CIDR}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_configured_selector_metadata_retained_when_service_or_pod_discovery_fails():
    result = run_bash(
        r'''
TUNNELSATS_META_PATH="${POLICY_TEST_STATE_FILE}.meta"
printf '%s\n' '{"nodeType":"lnd"}' > "${TUNNELSATS_META_PATH}"
source "$1"

K3S_MODE="true"
LND_K8S_SERVICE="lnd"
LND_K8S_NAMESPACE="lightning"
LND_K8S_POD_SELECTOR="app.kubernetes.io/name=lnd"
PRE_GUARD_SELECTOR_CALLS=""
resolve_svc_ip() { return 1; }
pre_guard_colocated_k3s_candidate_pods_for_selector() {
    PRE_GUARD_SELECTOR_CALLS+="$1|$2;"
    return 0
}

if detect_k3s_target; then
    exit 1
fi
[[ "${K3S_TARGET_POD_NAMESPACE}" == "lightning" ]]
[[ "${K3S_TARGET_POD_SELECTOR}" == "app.kubernetes.io/name=lnd" ]]
[[ "${PRE_GUARD_SELECTOR_CALLS}" == *"lightning|app.kubernetes.io/name=lnd;"* ]]
[[ "${LAST_ERROR}" == *"No LND/CLN service resolved"* ]]

PAYLOAD_FILE="${POLICY_TEST_STATE_FILE}.np"
k8s_api_write_status() {
    printf '%s' "$3" > "${PAYLOAD_FILE}"
    printf '201'
}
k8s_api() {
    if [[ "$1" == *"/networkpolicies/tunnelsats-emergency-egress-deny" ]]; then
        cat "${PAYLOAD_FILE}"
        return 0
    fi
    if [[ "$1" == *"/networkpolicies" ]]; then
        printf '{"items":[]}'
        return 0
    fi
    return 1
}

ensure_k3s_emergency_network_policy
jq -e '.spec.podSelector.matchLabels["app.kubernetes.io/name"] == "lnd"' "${PAYLOAD_FILE}" >/dev/null

# Also retain namespace and selector when service resolves but pod lookup fails.
resolve_svc_ip() { printf '10.43.0.10\n'; return 0; }
resolve_k3s_target_pod() {
    LAST_ERROR="k3s: No Running LND pod found"
    return 1
}
if detect_k3s_target; then
    exit 1
fi
[[ "${K3S_TARGET_POD_NAMESPACE}" == "lightning" ]]
[[ "${K3S_TARGET_POD_SELECTOR}" == "app.kubernetes.io/name=lnd" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_unready_colocated_replacement_pod_is_pre_guarded_before_ready():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
TUNNELSATS_K8S_NODE_NAME="worker-a"
PRE_GUARDED_IPS=""
BLACKHOLED_IPS=""
V6_FILTER_RULES=""
V6_BLACKHOLE_RULES=""

k8s_api() {
    printf '%s\n' '{
        "items": [
            {
                "metadata": {"name": "lnd-pending"},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Pending",
                    "podIP": "10.42.1.8",
                    "podIPs": [{"ip": "10.42.1.8"}, {"ip": "2001:db8:42::8"}],
                    "conditions": [{"type": "Ready", "status": "False"}]
                }
            },
            {
                "metadata": {"name": "lnd-terminating", "deletionTimestamp": "2026-04-12T00:00:00Z"},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Running",
                    "podIP": "10.42.1.7",
                    "podIPs": [{"ip": "10.42.1.7"}]
                }
            }
        ]
    }'
}
ensure_k3s_egress_guard_additive() {
    PRE_GUARDED_IPS+="$1,"
    return 0
}
ensure_fallback_blackhole_rule() {
    BLACKHOLED_IPS+="$1,"
    return 0
}
ip6tables() {
    if [[ "$1" == "-C" ]]; then
        return 1
    fi
    if [[ "$1" == "-I" ]]; then
        V6_FILTER_RULES+="$*"$'\n'
        return 0
    fi
    return 0
}
ip() {
    if [[ "$*" == "-6 rule show pref ${IPV6_BLACKHOLE_RULE_PREF}" ]]; then
        printf '%s' "${V6_BLACKHOLE_RULES}"
        return 0
    fi
    if [[ "$1 $2 $3" == "-6 rule add" ]]; then
        V6_BLACKHOLE_RULES+="${IPV6_BLACKHOLE_RULE_PREF}: from 2001:db8:42::8 blackhole"$'\n'
        return 0
    fi
    return 0
}

if resolve_k3s_target_pod "lnd" "lightning" "app=lnd"; then
    exit 1
fi
[[ "${K3S_POD_API_QUERY_OK}" == "true" ]]
[[ "${PRE_GUARDED_IPS}" == *"10.42.1.8,"* ]]
[[ "${PRE_GUARDED_IPS}" == *"10.42.1.7,"* ]]
[[ "${BLACKHOLED_IPS}" == *"10.42.1.8,"* ]]
[[ "${BLACKHOLED_IPS}" == *"10.42.1.7,"* ]]
[[ "${V6_FILTER_RULES}" == *"2001:db8:42::8"* ]]
[[ "${V6_BLACKHOLE_RULES}" == *"from 2001:db8:42::8 blackhole"* ]]
[[ ",${K3S_CANDIDATE_POD_IPS}," == *",10.42.1.8,"* ]]
[[ ",${K3S_CANDIDATE_POD_IPS}," == *",10.42.1.7,"* ]]
[[ ",${K3S_ALL_MATCHING_LOCAL_POD_IPS}," == *",10.42.1.8,"* ]]
[[ ",${K3S_ALL_MATCHING_LOCAL_POD_IPS}," == *",10.42.1.7,"* ]]

# Verify retire_stale_k3s_unmatched_ip_guards removes recycled IP 10.42.1.6
# (not in K3S_ALL_MATCHING_LOCAL_POD_IPS) while keeping 10.42.1.7 and 10.42.1.8.
FORWARD_RULES=$'-A FORWARD -s 10.42.1.6/32 -m comment --comment tunnelsats-k3s-egress-guard -j DROP\n-A FORWARD -s 10.42.1.7/32 -m comment --comment tunnelsats-k3s-egress-guard -j DROP\n-A FORWARD -s 10.42.1.8/32 -m comment --comment tunnelsats-k3s-egress-guard -j DROP\n'
RULE_32765=$'32765:\tfrom 10.42.1.6 blackhole proto 200\n32765:\tfrom 10.42.1.7 blackhole proto 200\n32765:\tfrom 10.42.1.8 blackhole proto 200\n'
iptables() {
    if [[ "$*" == "-S FORWARD" ]]; then
        printf '%s' "${FORWARD_RULES}"
        return 0
    fi
    if [[ "$1 $2" == "-D FORWARD" ]]; then
        if [[ "$*" == *"10.42.1.6"* ]]; then
            FORWARD_RULES="${FORWARD_RULES//$'-A FORWARD -s 10.42.1.6/32 -m comment --comment tunnelsats-k3s-egress-guard -j DROP\n'/}"
        fi
        if [[ "$*" == *"10.42.1.7"* ]]; then
            FORWARD_RULES="${FORWARD_RULES//$'-A FORWARD -s 10.42.1.7/32 -m comment --comment tunnelsats-k3s-egress-guard -j DROP\n'/}"
        fi
        return 0
    fi
    return 0
}
ip() {
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '%s' "${RULE_32765}"
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        if [[ "$*" == *"10.42.1.6"* ]]; then
            RULE_32765="${RULE_32765//$'32765:\tfrom 10.42.1.6 blackhole proto 200\n'/}"
        fi
        if [[ "$*" == *"10.42.1.7"* ]]; then
            RULE_32765="${RULE_32765//$'32765:\tfrom 10.42.1.7 blackhole proto 200\n'/}"
        fi
        return 0
    fi
    return 0
}

# When K3S_POD_API_QUERY_OK is false, nothing may be retired.
K3S_POD_API_QUERY_OK="false"
retire_stale_k3s_unmatched_ip_guards
[[ "${FORWARD_RULES}" == *"10.42.1.6/32"* ]]
[[ "${RULE_32765}" == *"from 10.42.1.6 blackhole"* ]]

# When K3S_POD_API_QUERY_OK is true, 10.42.1.6 is retired while 10.42.1.7 and 10.42.1.8 remain.
K3S_POD_API_QUERY_OK="true"
retire_stale_k3s_unmatched_ip_guards
[[ "${FORWARD_RULES}" != *"10.42.1.6/32"* ]]
[[ "${RULE_32765}" != *"from 10.42.1.6 blackhole"* ]]
[[ "${FORWARD_RULES}" == *"10.42.1.7/32"* ]]
[[ "${FORWARD_RULES}" == *"10.42.1.8/32"* ]]
[[ "${RULE_32765}" == *"from 10.42.1.7 blackhole"* ]]
[[ "${RULE_32765}" == *"from 10.42.1.8 blackhole"* ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_reconcile_quarantines_pod_cidr_and_network_policy_when_target_discovery_fails():
    result = run_bash(
        r'''
source "$1"

TEST_TMP="$(mktemp -d)"
trap 'rm -rf "${TEST_TMP}"' EXIT

K3S_MODE="true"
DECOMMISSION_STATE_FILE="${TEST_TMP}/decommissioned.json"
K3S_POLICY_STATE_FILE="${TEST_TMP}/k3s-policy-rules.json"
IPV6_POLICY_STATE_FILE="${TEST_TMP}/ipv6-policy-rules.json"
STATE_FILE="${TEST_TMP}/state.json"
RECONCILE_TRIGGER_DIR="${TEST_TMP}/triggers"
RECONCILE_RESULT_DIR="${TEST_TMP}/results"
TUNNELSATS_META_PATH="${TEST_TMP}/meta.json"
TUNNELSATS_K8S_NODE_NAME="worker-a"
LND_K8S_SERVICE="umbrel-lnd"
LND_K8S_NAMESPACE="lightning"
LND_K8S_POD_SELECTOR="app.kubernetes.io/name=lnd"
MANAGED_K3S_TARGET_IP="10.42.1.6"
K3S_POLICY_STATE_LOADED="true"

NETPOL_ENSURED=0
SUBNET_QUARANTINED=""
RETIRED_STALE=0
CLEANED_DATAPLANE=0

ensure_reconcile_kill_switch() { return 0; }
resolve_svc_ip() { printf '10.43.0.10\n'; }
k8s_api() {
    printf '%s\n' '{"items": []}'
}
ensure_k3s_emergency_network_policy() {
    NETPOL_ENSURED=$((NETPOL_ENSURED + 1))
    return 0
}
ensure_k3s_subnet_quarantine() {
    SUBNET_QUARANTINED="${1:-cidr}"
    K3S_QUARANTINE_CIDR="10.42.1.0/24"
    return 0
}
retire_stale_k3s_unmatched_ip_guards() {
    RETIRED_STALE=$((RETIRED_STALE + 1))
    return 0
}
cleanup_dataplane() {
    CLEANED_DATAPLANE=$((CLEANED_DATAPLANE + 1))
    return 0
}
write_state() { :; }

if reconcile_once "periodic"; then
    exit 1
fi
[[ "${NETPOL_ENSURED}" -ge 1 ]]
[[ -n "${SUBNET_QUARANTINED}" ]]
[[ "${RETIRED_STALE}" -ge 1 ]]
[[ "${CLEANED_DATAPLANE}" -ge 1 ]]
[[ "${K3S_TARGET_POD_NAMESPACE}" == "lightning" ]]
[[ "${K3S_TARGET_POD_SELECTOR}" == "app.kubernetes.io/name=lnd" ]]
[[ "${LAST_ERROR}" == *"No Running LND pod found"* ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_verify_target_routes_rejects_shadowing_rule_and_unsafe_route_get():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.8"
WG_IFACE="tunnelsatsv2"
K3S_BYPASS_CIDRS="10.42.0.0/16,10.43.0.0/16"
normalize_k3s_bypass_cidrs

RULE_LIST=$'0:\tfrom all lookup local\n32500:\tfrom 10.42.1.8 to 10.42.0.0/16 lookup main proto 200\n32500:\tfrom 10.42.1.8 to 10.43.0.0/16 lookup main proto 200\n32764:\tfrom 10.42.1.8 lookup 51820 proto 200\n32765:\tfrom 10.42.1.8 blackhole proto 200\n'
ROUTE_GET_OUT="1.1.1.1 dev tunnelsatsv2 table 51820 src 10.42.1.8 uid 0"

ip() {
    if [[ "$*" == "rule show" ]] || [[ "$*" == "-4 rule show" ]]; then
        printf '%s' "${RULE_LIST}"
        return 0
    fi
    if [[ "$1 $2 $3" == "-4 route get" ]] || [[ "$1 $2" == "route get" ]]; then
        printf '%s\n' "${ROUTE_GET_OUT}"
        return 0
    fi
    return 0
}

# Clean owned rules + WireGuard route get must pass.
verify_k3s_target_routes

# Unrelated rules (e.g. non-zero fwmark or LAN destination not covering public probes) must not block a healthy tunnel.
RULE_LIST=$'0:\tfrom all lookup local\n100:\tfrom all to 192.168.1.0/24 lookup main\n101:\tfrom all fwmark 0x4000/0x4000 lookup main\n32500:\tfrom 10.42.1.8 to 10.42.0.0/16 lookup main proto 200\n32764:\tfrom 10.42.1.8 lookup 51820 proto 200\n32765:\tfrom 10.42.1.8 blackhole proto 200\n'
verify_k3s_target_routes

# A port/protocol-qualified rule matching Lightning traffic at pref 100 must fail.
RULE_LIST=$'0:\tfrom all lookup local\n100:\tfrom 10.42.1.0/24 ipproto tcp dport 9735 lookup main\n32764:\tfrom 10.42.1.8 lookup 51820 proto 200\n32765:\tfrom 10.42.1.8 blackhole proto 200\n'
if verify_k3s_target_routes; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"shadows target pod routing"* ]]

# An unowned higher-priority rule matching 10.42.1.0/24 at pref 100 must fail.
RULE_LIST=$'0:\tfrom all lookup local\n100:\tfrom 10.42.1.0/24 lookup main\n32764:\tfrom 10.42.1.8 lookup 51820 proto 200\n32765:\tfrom 10.42.1.8 blackhole proto 200\n'
if verify_k3s_target_routes; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"shadows target pod routing"* ]]

# Inverted rule `not from 10.42.1.8 lookup main` (no extra selectors, to all)
# never matches target_ip 10.42.1.8 and must pass, whereas `not from all to 0.0.0.0/4`
# or `not from 10.42.1.8 fwmark 0x1` matches target traffic and must fail.
RULE_LIST=$'0:\tfrom all lookup local\n100:\tnot from 10.42.1.8 lookup main\n32764:\tfrom 10.42.1.8 lookup 51820 proto 200\n32765:\tfrom 10.42.1.8 blackhole proto 200\n'
verify_k3s_target_routes

RULE_LIST=$'0:\tfrom all lookup local\n100:\tnot from all to 0.0.0.0/4 lookup main\n32764:\tfrom 10.42.1.8 lookup 51820 proto 200\n32765:\tfrom 10.42.1.8 blackhole proto 200\n'
if verify_k3s_target_routes; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"shadows target pod routing"* ]]

RULE_LIST=$'0:\tfrom all lookup local\n100:\tnot from 10.42.1.8 fwmark 0x1 lookup main\n32764:\tfrom 10.42.1.8 lookup 51820 proto 200\n32765:\tfrom 10.42.1.8 blackhole proto 200\n'
if verify_k3s_target_routes; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"shadows target pod routing"* ]]

# Restore clean rule list, but make route get resolve via clear0 instead of tunnelsatsv2.
RULE_LIST=$'0:\tfrom all lookup local\n32764:\tfrom 10.42.1.8 lookup 51820 proto 200\n32765:\tfrom 10.42.1.8 blackhole proto 200\n'
ROUTE_GET_OUT="1.1.1.1 via 192.0.2.2 dev clear0 src 10.42.1.8 uid 0"
if verify_k3s_target_routes; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"Unsafe k3s route"* ]]

# When owned pod-CIDR quarantine is active at pref 32763, kernel ip route get
# returns RTNETLINK answers: Invalid argument. Pre-release sync check must pass
# with K3S_ALLOW_ACTIVE_QUARANTINE_DURING_SYNC=true and fail once false.
RULE_LIST=$'0:\tfrom all lookup local\n32500:\tfrom 10.42.1.8 to 10.42.0.0/16 lookup main proto 200\n32763:\tfrom 10.42.0.0/16 blackhole proto 200\n32764:\tfrom 10.42.1.8 lookup 51820 proto 200\n32765:\tfrom 10.42.1.8 blackhole proto 200\n'
ROUTE_GET_OUT="RTNETLINK answers: Invalid argument"
K3S_ALLOW_ACTIVE_QUARANTINE_DURING_SYNC="true" verify_k3s_target_routes
if K3S_ALLOW_ACTIVE_QUARANTINE_DURING_SYNC="false" verify_k3s_target_routes; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"Emergency quarantine rule"* ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_pod_watch_event_immediately_pre_guards_pod_and_writes_reconcile_trigger():
    result = run_bash(
        r'''
source "$1"

TEST_TMP="$(mktemp -d)"
trap 'rm -rf "${TEST_TMP}"' EXIT

K3S_MODE="true"
TUNNELSATS_K8S_NODE_NAME="worker-a"
LND_K8S_SERVICE="umbrel-lnd"
LND_K8S_NAMESPACE="lightning"
LND_K8S_POD_SELECTOR="app.kubernetes.io/name=lnd"
K3S_TARGET_POD_NAMESPACE="lightning"
K3S_TARGET_POD_SELECTOR="app.kubernetes.io/name=lnd"
RECONCILE_TRIGGER_DIR="${TEST_TMP}/triggers"
RECONCILE_RESULT_DIR="${TEST_TMP}/results"
K3S_POLICY_STATE_FILE="${TEST_TMP}/k3s-policy.json"
IPV6_POLICY_STATE_FILE="${TEST_TMP}/ipv6-policy.json"
WATCH_URL_FILE="${TEST_TMP}/watch_url"
PRE_GUARDED=""
BLACKHOLED=""

k8s_watch_api() {
    printf '%s' "$1" > "${WATCH_URL_FILE}"
    printf '%s\n' '{"type":"MODIFIED","object":{"metadata":{"name":"umbrel-lnd-0","labels":{"app.kubernetes.io/name":"lnd"}},"spec":{"nodeName":"worker-a"},"status":{"phase":"Pending","podIP":"10.42.1.9","podIPs":[{"ip":"10.42.1.9"},{"ip":"2001:db8:42::9"}]}}}'
}
ensure_k3s_egress_guard_additive() {
    PRE_GUARDED+="$1,"
    return 0
}
ensure_fallback_blackhole_rule() {
    BLACKHOLED+="$1,"
    return 0
}
ensure_ipv6_source_blackhole_rule() {
    return 0
}
ip6tables() {
    return 0
}

watch_k3s_target_pods_once "lightning" "app.kubernetes.io/name=lnd"
[[ "${PRE_GUARDED}" == *"10.42.1.9,"* ]]
[[ "${BLACKHOLED}" == *"10.42.1.9,"* ]]
[[ "${K3S_WATCHED_CANDIDATE_POD_IPS}" == *"10.42.1.9"* ]]
[[ "${K3S_WATCHED_CANDIDATE_POD_IPV6_ADDRESSES}" == *"2001:db8:42::9"* ]]
[[ -f "${RECONCILE_TRIGGER_DIR}/k3s-pod-watch.trigger" ]]

# A successful full pod list during detect_k3s_target replaces stale watched
# candidates (10.42.1.9) with the fresh pod list (10.42.1.10), records
# resourceVersion, and a subsequent watch resumes from resourceVersion.
resolve_svc_ip() { printf '10.43.0.10\n'; }
k8s_api() {
    printf '%s\n' '{
        "metadata": {"resourceVersion": "420"},
        "items": [
            {
                "metadata": {"name": "umbrel-lnd-1", "resourceVersion": "419", "labels": {"app.kubernetes.io/name": "lnd"}},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Running",
                    "podIP": "10.42.1.10",
                    "podIPs": [{"ip": "10.42.1.10"}, {"ip": "2001:db8:42::10"}],
                    "conditions": [{"type": "Ready", "status": "True"}]
                }
            }
        ]
    }'
}
detect_k3s_target
[[ "${K3S_WATCH_RESOURCE_VERSION}" == "420" ]]
[[ "${K3S_CANDIDATE_POD_IPS}" == "10.42.1.10" ]]
[[ "${K3S_ALL_MATCHING_LOCAL_POD_IPS}" == "10.42.1.10" ]]
[[ "${K3S_WATCHED_CANDIDATE_POD_IPS}" == "10.42.1.10" ]]
[[ "${K3S_CANDIDATE_POD_IPV6_ADDRESSES}" == "2001:db8:42::10" ]]
[[ "${K3S_WATCHED_CANDIDATE_POD_IPV6_ADDRESSES}" == "2001:db8:42::10" ]]

# Unchanged replay of the already-synced active pod updates resourceVersion
# without writing a reconcile trigger.
rm -f "${RECONCILE_TRIGGER_DIR}/k3s-pod-watch.trigger"
RULES_SYNCED="true"
k8s_watch_api() {
    printf '%s' "$1" > "${WATCH_URL_FILE}"
    printf '%s\n' '{"type":"ADDED","object":{"metadata":{"name":"umbrel-lnd-1","resourceVersion":"421","labels":{"app.kubernetes.io/name":"lnd"}},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.10","podIPs":[{"ip":"10.42.1.10"},{"ip":"2001:db8:42::10"}],"conditions":[{"type":"Ready","status":"True"}]}}}'
}
watch_k3s_target_pods_once "lightning" "app.kubernetes.io/name=lnd"
[[ "$(cat "${WATCH_URL_FILE}")" == *"resourceVersion=420"* ]]
[[ "${K3S_WATCH_RESOURCE_VERSION}" == "421" ]]
[[ ! -f "${RECONCILE_TRIGGER_DIR}/k3s-pod-watch.trigger" ]]

# Explicit DELETED watch event removes the deleted pod address immediately and triggers reconcile.
k8s_watch_api() {
    printf '%s' "$1" > "${WATCH_URL_FILE}"
    printf '%s\n' '{"type":"DELETED","object":{"metadata":{"name":"umbrel-lnd-1","resourceVersion":"422","labels":{"app.kubernetes.io/name":"lnd"}},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.10","podIPs":[{"ip":"10.42.1.10"},{"ip":"2001:db8:42::10"}]}}}'
}
watch_k3s_target_pods_once "lightning" "app.kubernetes.io/name=lnd"
[[ "$(cat "${WATCH_URL_FILE}")" == *"resourceVersion=421"* ]]
[[ "${K3S_WATCH_RESOURCE_VERSION}" == "422" ]]
[[ -f "${RECONCILE_TRIGGER_DIR}/k3s-pod-watch.trigger" ]]
[[ -z "${K3S_CANDIDATE_POD_IPS}" ]]
[[ -z "${K3S_ALL_MATCHING_LOCAL_POD_IPS}" ]]
[[ -z "${K3S_WATCHED_CANDIDATE_POD_IPS}" ]]
[[ -z "${K3S_CANDIDATE_POD_IPV6_ADDRESSES}" ]]
[[ -z "${K3S_WATCHED_CANDIDATE_POD_IPV6_ADDRESSES}" ]]

# Watch ERROR event (e.g. 410 Gone) resets K3S_WATCH_RESOURCE_VERSION and returns non-zero.
k8s_watch_api() {
    printf '%s\n' '{"type":"ERROR","object":{"kind":"Status","code":410}}'
}
if watch_k3s_target_pods_once "lightning" "app.kubernetes.io/name=lnd"; then
    exit 1
fi
[[ -z "${K3S_WATCH_RESOURCE_VERSION}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_failed_replacement_pod_pre_guard_stops_reconcile_and_retains_quarantine():
    result = run_bash(
        r'''
source "$1"

TEST_TMP="$(mktemp -d)"
trap 'rm -rf "${TEST_TMP}"' EXIT

K3S_MODE="true"
SECURE_MODE="false"
TUNNELSATS_K8S_NODE_NAME="worker-a"
LND_K8S_SERVICE="umbrel-lnd"
LND_K8S_NAMESPACE="lightning"
LND_K8S_POD_SELECTOR="app=lnd"
DECOMMISSION_STATE_FILE="${TEST_TMP}/decommissioned.json"
K3S_POLICY_STATE_FILE="${TEST_TMP}/k3s-policy.json"
IPV6_POLICY_STATE_FILE="${TEST_TMP}/ipv6-policy.json"
STATE_FILE="${TEST_TMP}/state.json"
QUARANTINED=0
NETPOL_COUNT=0
WG_UP_COUNT=0

resolve_svc_ip() { printf '10.43.0.10\n'; }
k8s_api() {
    printf '%s\n' '{
        "items": [
            {
                "metadata": {"name": "lnd-ready", "labels": {"app": "lnd"}},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Running",
                    "podIP": "10.42.1.7",
                    "conditions": [{"type": "Ready", "status": "True"}]
                }
            },
            {
                "metadata": {"name": "lnd-replacement", "labels": {"app": "lnd"}},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Pending",
                    "podIP": "10.42.1.8",
                    "conditions": [{"type": "Ready", "status": "False"}]
                }
            }
        ]
    }'
}
# Replacement pod 10.42.1.8 fails both iptables DROP and source blackhole.
ensure_k3s_egress_guard_additive() {
    [[ "$1" == "10.42.1.7" ]]
}
ensure_fallback_blackhole_rule() {
    [[ "$1" == "10.42.1.7" ]]
}
ensure_k3s_emergency_network_policy() {
    NETPOL_COUNT=$((NETPOL_COUNT + 1))
    return 0
}
ensure_k3s_subnet_quarantine() {
    QUARANTINED=$((QUARANTINED + 1))
    K3S_QUARANTINE_CIDR="10.42.0.0/16"
    return 0
}
cleanup_dataplane() { return 0; }
ensure_wg_up() {
    WG_UP_COUNT=$((WG_UP_COUNT + 1))
    return 0
}
write_state() { :; }

if reconcile_once "periodic"; then
    exit 1
fi
[[ "${WG_UP_COUNT}" == "0" ]]
[[ "${QUARANTINED}" -ge 1 ]]
[[ "${NETPOL_COUNT}" -ge 1 ]]
[[ "${K3S_CANDIDATE_PODS_GUARDED}" == "false" ]]
[[ "${LAST_ERROR}" == *"Failed to pre-guard co-located candidate pod 10.42.1.8"* ]]

# Also verify k3s_candidate_pod_guards_are_synced rejects missing per-pod guards
# for any non-selected candidate pod before shared quarantine can be released.
DOCKER_TARGET_IP="10.42.1.7"
K3S_CANDIDATE_POD_IPS="10.42.1.7,10.42.1.8"
K3S_CANDIDATE_PODS_GUARDED="true"
ip() { return 1; }
iptables() { return 1; }
if k3s_candidate_pod_guards_are_synced; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"10.42.1.8 is missing per-pod isolation guard"* ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_pending_unassigned_replacement_and_pre_release_discovery_refresh():
    result = run_bash(
        r'''
source "$1"

TEST_TMP="$(mktemp -d)"
trap 'stop_k3s_pod_watcher; rm -rf "${TEST_TMP}"' EXIT

K3S_MODE="true"
SECURE_MODE="false"
TUNNELSATS_K8S_NODE_NAME="worker-a"
K3S_TARGET_POD_NAMESPACE="lightning"
K3S_TARGET_POD_SELECTOR="app=lnd"
DOCKER_TARGET_IP="10.42.1.7"
K3S_POD_API_QUERY_OK="true"
K3S_POLICY_STATE_FILE="${TEST_TMP}/k3s-policy.json"
IPV6_POLICY_STATE_FILE="${TEST_TMP}/ipv6-policy.json"
RECONCILE_TRIGGER_DIR="${TEST_TMP}/triggers"

EVENTS=""
ensure_k3s_egress_guard_additive() {
    EVENTS+="guard:$1;"
    return 0
}
ensure_fallback_blackhole_rule() {
    EVENTS+="blackhole:$1;"
    return 0
}
ensure_k3s_emergency_network_policy() {
    EVENTS+="netpol:ensure;"
    return 0
}
ensure_k3s_subnet_quarantine() {
    EVENTS+="quarantine:ensure;"
    K3S_QUARANTINE_CIDR="10.42.0.0/16"
    return 0
}
remove_k3s_subnet_quarantine() {
    EVENTS+="quarantine:remove;"
    return 0
}
remove_k3s_egress_guards() {
    EVENTS+="guards:remove;"
    return 0
}
remove_k3s_emergency_network_policy() {
    EVENTS+="netpol:remove;"
    return 0
}
rules_are_synced() {
    return 0
}

# 1. While replacement pod lnd-replacement has no assigned podIP yet,
# release_k3s_reconcile_guards must keep pre-discovery containment and refuse
# to remove subnet quarantine or emergency NetworkPolicy.
k8s_api() {
    printf '%s\n' '{
        "metadata": {"resourceVersion": "500"},
        "items": [
            {
                "metadata": {"name": "lnd-0", "labels": {"app": "lnd"}},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Running",
                    "podIP": "10.42.1.7",
                    "conditions": [{"type": "Ready", "status": "True"}]
                }
            },
            {
                "metadata": {"name": "lnd-replacement", "labels": {"app": "lnd"}},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Pending",
                    "podIP": ""
                }
            }
        ]
    }'
}
if release_k3s_reconcile_guards; then
    exit 1
fi
[[ "${K3S_UNSEEN_REPLACEMENT_PENDING}" == "true" ]]
[[ "${LAST_ERROR}" == *"pending IP assignment"* ]]
[[ "${EVENTS}" != *"quarantine:remove"* ]]
[[ "${EVENTS}" != *"netpol:remove"* ]]
[[ "${EVENTS}" == *"quarantine:ensure"* ]]

# 2. Once CNI assigns podIP 10.42.1.8 to lnd-replacement during guard release,
# refresh_k3s_discovery_before_guard_release pre-guards 10.42.1.8 BEFORE
# subnet quarantine and emergency NetworkPolicy are removed.
EVENTS=""
k8s_api() {
    printf '%s\n' '{
        "metadata": {"resourceVersion": "501"},
        "items": [
            {
                "metadata": {"name": "lnd-0", "labels": {"app": "lnd"}},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Running",
                    "podIP": "10.42.1.7",
                    "conditions": [{"type": "Ready", "status": "True"}]
                }
            },
            {
                "metadata": {"name": "lnd-replacement", "labels": {"app": "lnd"}},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Pending",
                    "podIP": "10.42.1.8",
                    "conditions": [{"type": "Ready", "status": "False"}]
                }
            }
        ]
    }'
}
release_k3s_reconcile_guards
[[ "${K3S_UNSEEN_REPLACEMENT_PENDING}" == "false" ]]
[[ ",${K3S_CANDIDATE_POD_IPS}," == *",10.42.1.8,"* ]]
[[ "${EVENTS}" == *"guard:10.42.1.8;blackhole:10.42.1.8;quarantine:remove;"* ]]
[[ "${EVENTS}" == *"netpol:remove;"* ]]
[[ "${EVENTS}" == *"guards:remove;" ]]

# 3. Background watcher starts, persists watch state across subshell boundary,
# refreshes promoted replacement pod state from disk without re-blocking the
# healthy promoted pod, and stops cleanly via stop_k3s_pod_watcher.
BG_GUARD_LOG="${TEST_TMP}/bg-guards.log"
: > "${BG_GUARD_LOG}"
ensure_k3s_egress_guard_additive() {
    printf '%s\n' "$1" >> "${BG_GUARD_LOG}"
    return 0
}
iptables() {
    if [[ "$1" == "-S" && "$2" == "FORWARD" ]]; then
        return 0
    fi
    return 0
}
ip() {
    if [[ "$1" == "rule" && "$2" == "show" && "${3:-}" == "pref" && "${4:-}" == "${K3S_TUNNEL_RULE_PREF}" ]]; then
        printf '%s\n' "${K3S_TUNNEL_RULE_PREF}: from 10.42.1.8 lookup 51820 proto ${K3S_RULE_PROTOCOL}"
        return 0
    fi
    if [[ "$1" == "route" && "$2" == "show" && "${3:-}" == "table" && "${4:-}" == "51820" ]]; then
        printf 'default dev %s metric 2\n' "${WG_IFACE}"
        return 0
    fi
    return 0
}
WATCH_EVENT_FILE="${TEST_TMP}/watch-event.json"
printf '%s\n' '{"type":"MODIFIED","object":{"metadata":{"name":"lnd-bg","resourceVersion":"555","labels":{"app":"lnd"}},"spec":{"nodeName":"worker-a"},"status":{"phase":"Pending","podIP":"10.42.1.11","podIPs":[{"ip":"10.42.1.11"}]}}}' > "${WATCH_EVENT_FILE}.tmp"
mv -f "${WATCH_EVENT_FILE}.tmp" "${WATCH_EVENT_FILE}"
k8s_watch_api() {
    cat "${WATCH_EVENT_FILE}"
    sleep 0.2
}
ensure_k3s_pod_watcher_running
[[ -n "${K3S_WATCHER_PID}" ]]
kill -0 "${K3S_WATCHER_PID}"
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    load_k3s_pod_watch_state
    if [[ "${K3S_WATCH_RESOURCE_VERSION}" == "555" ]]; then
        break
    fi
    sleep 0.1
done
[[ "${K3S_WATCH_RESOURCE_VERSION}" == "555" ]]
[[ ",${K3S_WATCHED_CANDIDATE_POD_IPS}," == *",10.42.1.11,"* ]]
grep -Fxq "10.42.1.11" "${BG_GUARD_LOG}"

# Simulate promotion of replacement pod lnd-replacement (10.42.1.8) in the
# parent process while the background watcher stays running.
MANAGED_K3S_TARGET_IP="10.42.1.8"
MANAGED_K3S_TARGET_IMPL="lnd"
MANAGED_K3S_POD_NAME="lnd-replacement"
MANAGED_K3S_POD_NAMESPACE="lightning"
MANAGED_K3S_POD_SELECTOR="app=lnd"
K3S_POLICY_STATE_LOADED="true"
persist_managed_k3s_policy_state
jq -n '{target_ip:"10.42.1.8", rules_synced:true}' > "${STATE_FILE}.tmp"
mv -f "${STATE_FILE}.tmp" "${STATE_FILE}"
printf '%s\n' '{"type":"MODIFIED","object":{"metadata":{"name":"lnd-replacement","resourceVersion":"556","labels":{"app":"lnd"}},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.8","podIPs":[{"ip":"10.42.1.8"}],"conditions":[{"type":"Ready","status":"True"}]}}}' > "${WATCH_EVENT_FILE}.tmp"
mv -f "${WATCH_EVENT_FILE}.tmp" "${WATCH_EVENT_FILE}"
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    load_k3s_pod_watch_state
    if [[ "${K3S_WATCH_RESOURCE_VERSION}" == "556" ]]; then
        break
    fi
    sleep 0.1
done
[[ "${K3S_WATCH_RESOURCE_VERSION}" == "556" ]]

: > "${BG_GUARD_LOG}"
rm -f "${RECONCILE_TRIGGER_DIR}/k3s-pod-watch.trigger"
printf '%s\n' '{"type":"MODIFIED","object":{"metadata":{"name":"lnd-replacement","resourceVersion":"557","labels":{"app":"lnd"}},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.8","podIPs":[{"ip":"10.42.1.8"}],"conditions":[{"type":"Ready","status":"True"}]}}}' > "${WATCH_EVENT_FILE}.tmp"
mv -f "${WATCH_EVENT_FILE}.tmp" "${WATCH_EVENT_FILE}"
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    load_k3s_pod_watch_state
    if [[ "${K3S_WATCH_RESOURCE_VERSION}" == "557" ]]; then
        break
    fi
    sleep 0.1
done
[[ "${K3S_WATCH_RESOURCE_VERSION}" == "557" ]]
! grep -Fxq "10.42.1.8" "${BG_GUARD_LOG}"
[[ ! -f "${RECONCILE_TRIGGER_DIR}/k3s-pod-watch.trigger" ]]

stop_k3s_pod_watcher
[[ -z "${K3S_WATCHER_PID}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_pod_watch_state_locking_and_error_propagation():
    result = run_bash(
        r'''
source "$1"

TEST_TMP="$(mktemp -d)"
trap 'rm -rf "${TEST_TMP}"' EXIT

K3S_POLICY_STATE_FILE="${TEST_TMP}/k3s-policy.json"
K3S_WATCH_SCOPE="lightning|app=lnd"
K3S_WATCH_RESOURCE_VERSION="700"
K3S_WATCHED_CANDIDATE_POD_IPS="10.42.1.8"
K3S_WATCHED_CANDIDATE_POD_IPV6_ADDRESSES="2001:db8:42::8"
K3S_UNSEEN_REPLACEMENT_PENDING="true"

# 1. persist_k3s_pod_watch_state must fail closed (non-zero) when the target
# path cannot be written, rather than silently returning 0.
K3S_WATCH_STATE_FILE="/dev/null/impossible/watch.json"
if persist_k3s_pod_watch_state; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"watch state"* ]]

# 2. Concurrent parent and background subshell writers sharing $$ must use
# unique temp files and lock serialization without colliding on .$$.
K3S_WATCH_STATE_FILE="${TEST_TMP}/watch-state.json"
for idx in $(seq 1 15); do
    (
        K3S_WATCH_RESOURCE_VERSION="bg-${idx}"
        K3S_WATCHED_CANDIDATE_POD_IPS="10.42.1.${idx}"
        persist_k3s_pod_watch_state
    ) &
    K3S_WATCH_RESOURCE_VERSION="fg-${idx}"
    K3S_WATCHED_CANDIDATE_POD_IPS="10.42.2.${idx}"
    persist_k3s_pod_watch_state
done
wait

[[ ! -e "${K3S_WATCH_STATE_FILE}.$$" ]]
jq -e '.scope == "lightning|app=lnd" and (.resource_version | length > 0)' "${K3S_WATCH_STATE_FILE}" >/dev/null
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_ipv6_containment_preserves_watcher_guarded_replacement_pod_ipv6():
    result = run_bash(
        r'''
source "$1"

TEST_TMP="$(mktemp -d)"
trap 'rm -rf "${TEST_TMP}"' EXIT

K3S_MODE="true"
SECURE_MODE="false"
TUNNELSATS_K8S_NODE_NAME="worker-a"
IPV6_POLICY_STATE_FILE="${TEST_TMP}/ipv6-policy.json"
K3S_POLICY_STATE_FILE="${TEST_TMP}/k3s-policy.json"
K3S_WATCH_STATE_FILE="${TEST_TMP}/watch-state.json"

# Parent took its pod snapshot with only 2001:db8:42::7
DOCKER_TARGET_IP="10.42.1.7"
TARGET_IPV6_ADDRESSES=("2001:db8:42::7")
TARGET_IPV6_MACS=()
TARGET_HAS_IPV6_DEFAULT_ROUTE="true"
K3S_CANDIDATE_POD_IPS="10.42.1.7"
K3S_CANDIDATE_POD_IPV6_ADDRESSES="2001:db8:42::7"

V6_FILTER_RULES=$'-A FORWARD -s 2001:db8:42::7/128 ! -d fe80::/10 -m comment --comment tunnelsats-ipv6-deny -j DROP\n-A FORWARD -s 2001:db8:42::8/128 ! -d fe80::/10 -m comment --comment tunnelsats-ipv6-deny -j DROP\n'
V6_BLACKHOLE_RULES=$'32765:\tfrom 2001:db8:42::7 blackhole\n32765:\tfrom 2001:db8:42::8 blackhole\n'
V6_POLICY_RULES=$'32764:\tfrom 2001:db8:42::7 lookup 51821\n'
V6_TABLE_ROUTES=$'blackhole default dev lo metric 42760\n'
DELETED_V6_FILTER=""
DELETED_V6_BLACKHOLE=""

ip6tables() {
    case "$1" in
        -S)
            printf '%s' "${V6_FILTER_RULES}"
            return 0
            ;;
        -C)
            [[ "${V6_FILTER_RULES}" == *" -s $3/128 "* || "${V6_FILTER_RULES}" == *" -s $3 "* ]]
            return
            ;;
        -I)
            V6_FILTER_RULES+="-A FORWARD -s $4/128 ! -d fe80::/10 -m comment --comment tunnelsats-ipv6-deny -j DROP"$'\n'
            return 0
            ;;
        -D)
            DELETED_V6_FILTER+="$*"$'\n'
            return 0
            ;;
    esac
    return 0
}
ip() {
    if [[ "$1" == "-6" && "$2" == "rule" && "$3" == "show" && "$4" == "pref" && "$5" == "32765" ]]; then
        printf '%s' "${V6_BLACKHOLE_RULES}"
        return 0
    fi
    if [[ "$1" == "-6" && "$2" == "rule" && "$3" == "show" && "$4" == "pref" && "$5" == "32764" ]]; then
        printf '%s' "${V6_POLICY_RULES}"
        return 0
    fi
    if [[ "$1" == "-6" && "$2" == "route" && "$3" == "show" && "$4" == "table" && "$5" == "51821" ]]; then
        printf '%s' "${V6_TABLE_ROUTES}"
        return 0
    fi
    if [[ "$1" == "-6" && "$2" == "rule" && "$3" == "add" && "$4" == "from" && "$6" == "table" ]]; then
        V6_POLICY_RULES+="32764:	from $5 lookup 51821"$'\n'
        return 0
    fi
    if [[ "$1" == "-6" && "$2" == "rule" && "$3" == "add" && "$4" == "from" && "$6" == "blackhole" ]]; then
        V6_BLACKHOLE_RULES+="32765:	from $5 blackhole"$'\n'
        return 0
    fi
    if [[ "$1" == "-6" && "$2" == "rule" && "$3" == "del" && "$4" == "from" && "$6" == "blackhole" ]]; then
        DELETED_V6_BLACKHOLE+="$5,"
        return 1
    fi
    return 0
}

# Simulate background watcher having guarded replacement pod 2001:db8:42::8
# after the parent took its snapshot.
IPV6_POLICY_STATE_LOADED="true"
IPV6_POLICY_TABLE_MANAGED="true"
MANAGED_TARGET_IPV6_ADDRESSES=("2001:db8:42::7" "2001:db8:42::8")
persist_managed_ipv6_policy_state

K3S_WATCH_SCOPE="lightning|app=lnd"
K3S_WATCH_RESOURCE_VERSION="600"
K3S_WATCHED_CANDIDATE_POD_IPS="10.42.1.7,10.42.1.8"
K3S_WATCHED_CANDIDATE_POD_IPV6_ADDRESSES="2001:db8:42::7,2001:db8:42::8"
K3S_UNSEEN_REPLACEMENT_PENDING="false"
persist_k3s_pod_watch_state

# Reset parent's in-memory watched state to simulate stale parent snapshot
K3S_WATCHED_CANDIDATE_POD_IPS="10.42.1.7"
K3S_WATCHED_CANDIDATE_POD_IPV6_ADDRESSES="2001:db8:42::7"
MANAGED_TARGET_IPV6_ADDRESSES=("2001:db8:42::7")

ensure_ipv6_containment
ipv6_containment_is_synced
[[ "${DELETED_V6_FILTER}" != *"2001:db8:42::8"* ]]
[[ "${DELETED_V6_BLACKHOLE}" != *"2001:db8:42::8"* ]]
[[ " ${TARGET_IPV6_ADDRESSES[*]} " == *" 2001:db8:42::8 "* ]]
[[ " ${MANAGED_TARGET_IPV6_ADDRESSES[*]} " == *" 2001:db8:42::8 "* ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_unknown_pod_containment_and_watch_failure_fail_closed():
    result = run_bash(
        r'''
source "$1"

TEST_TMP="$(mktemp -d)"
trap 'rm -rf "${TEST_TMP}"' EXIT

K3S_MODE="true"
SECURE_MODE="false"
K3S_ENFORCE_UNKNOWN_POD_CONTAINMENT="true"
TUNNELSATS_K8S_NODE_NAME="worker-a"
K3S_TARGET_POD_NAMESPACE="lightning"
K3S_TARGET_POD_SELECTOR="app=lnd"
DOCKER_TARGET_IP="10.42.1.7"
K3S_BYPASS_CIDRS="10.42.0.0/16,10.43.0.0/16"
K3S_IPV6_POD_CIDRS="2001:cafe:42::/56"
TARGET_IPV6_ADDRESSES=("2001:cafe:42::7")
TARGET_HAS_IPV6_DEFAULT_ROUTE="true"
WG_IFACE="tunnelsatsv2"
K3S_POLICY_STATE_FILE="${TEST_TMP}/k3s-policy.json"
IPV6_POLICY_STATE_FILE="${TEST_TMP}/ipv6-policy.json"
RECONCILE_TRIGGER_DIR="${TEST_TMP}/triggers"

RULES=""
V6_RULES=""
MANGLE_RULES=""
V6_MANGLE_RULES=""
ROUTES=$'default dev tunnelsatsv2 metric 2\nblackhole default metric 3\n'
iptables() {
    if [[ "${1:-} ${2:-}" == "-t mangle" ]]; then
        shift 2
        if [[ "${1:-} ${2:-}" == "-S PREROUTING" ]]; then
            printf '%s' "${MANGLE_RULES}"
            return 0
        fi
        if [[ "${1:-} ${2:-}" == "-C PREROUTING" ]]; then
            [[ "${MANGLE_RULES}" == *"-A PREROUTING -i cni0 -s 10.42.1.50/32 -m mac --mac-source 02:42:0a:2a:01:32 -m comment --comment tunnelsats-k3s-non-target -j MARK --set-xmark 0xca6d/0xffffffff"* ]]
            return
        fi
        if [[ "${1:-} ${2:-}" == "-I PREROUTING" ]]; then
            if [[ "$*" == *"-i cni0 -s 10.42.1.50"* && "$*" == *"--mac-source 02:42:0a:2a:01:32"* && "$*" == *"--set-xmark 0xca6d/0xffffffff"* ]]; then
                MANGLE_RULES+=$'-A PREROUTING -i cni0 -s 10.42.1.50/32 -m mac --mac-source 02:42:0a:2a:01:32 -m comment --comment tunnelsats-k3s-non-target -j MARK --set-xmark 0xca6d/0xffffffff\n'
                return 0
            fi
            return 1
        fi
        if [[ "${1:-} ${2:-}" == "-D PREROUTING" ]]; then
            if [[ "$*" == *"10.42.1.50"* ]]; then
                MANGLE_RULES=""
            fi
            return 0
        fi
    fi
    return 0
}
ip6tables() {
    if [[ "${1:-} ${2:-}" == "-t mangle" ]]; then
        shift 2
        if [[ "${1:-} ${2:-}" == "-S PREROUTING" ]]; then
            printf '%s' "${V6_MANGLE_RULES}"
            return 0
        fi
        if [[ "${1:-} ${2:-}" == "-C PREROUTING" ]]; then
            [[ "${V6_MANGLE_RULES}" == *"-A PREROUTING -i cni0 -s 2001:cafe:42::50/128 -m mac --mac-source 02:42:0a:2a:01:32 -m comment --comment tunnelsats-k3s-non-target -j MARK --set-xmark 0xca6d/0xffffffff"* ]]
            return
        fi
        if [[ "${1:-} ${2:-}" == "-I PREROUTING" ]]; then
            if [[ "$*" == *"-i cni0 -s 2001:cafe:42::50"* && "$*" == *"--mac-source 02:42:0a:2a:01:32"* && "$*" == *"--set-xmark 0xca6d/0xffffffff"* ]]; then
                V6_MANGLE_RULES+=$'-A PREROUTING -i cni0 -s 2001:cafe:42::50/128 -m mac --mac-source 02:42:0a:2a:01:32 -m comment --comment tunnelsats-k3s-non-target -j MARK --set-xmark 0xca6d/0xffffffff\n'
                return 0
            fi
            return 1
        fi
        if [[ "${1:-} ${2:-}" == "-D PREROUTING" ]]; then
            if [[ "$*" == *"2001:cafe:42::50"* ]]; then
                V6_MANGLE_RULES=""
            fi
            return 0
        fi
    fi
    return 0
}
ip() {
    if [[ "${1:-}" == "-6" ]]; then
        if [[ "${2:-} ${3:-} ${4:-}" == "rule show pref" ]]; then
            printf '%s' "${V6_RULES}" | grep "^${5:-}:" || true
            return 0
        fi
        if [[ "${2:-} ${3:-}" == "rule show" ]]; then
            printf '%s' "${V6_RULES}"
            return 0
        fi
        if [[ "${2:-} ${3:-}" == "rule add" ]]; then
            case "$*" in
                "-6 rule add from 2001:cafe:42::50 fwmark 0xca6d/0xffffffff iif cni0 table main protocol 200 pref 32500")
                    V6_RULES+=$'32500:\tfrom 2001:cafe:42::50 fwmark 0xca6d/0xffffffff iif cni0 lookup main proto 200\n'
                    return 0
                    ;;
                "-6 rule add from 2001:cafe:42::/56 blackhole protocol 200 pref 32765")
                    V6_RULES+=$'32765:\tfrom 2001:cafe:42::/56 blackhole proto 200\n'
                    return 0
                    ;;
            esac
            return 1
        fi
        if [[ "${2:-} ${3:-}" == "rule del" ]]; then
            if [[ "$*" == *"from 2001:cafe:42::50 "* && "$*" == *"pref 32500"* ]]; then
                V6_RULES="${V6_RULES//$'32500:\tfrom 2001:cafe:42::50 fwmark 0xca6d/0xffffffff iif cni0 lookup main proto 200\n'/}"
            fi
            if [[ "$*" == *"from 2001:cafe:42::/56 blackhole proto 200 pref 32765"* ]]; then
                V6_RULES="${V6_RULES//$'32765:\tfrom 2001:cafe:42::/56 blackhole proto 200\n'/}"
            fi
            return 0
        fi
        if [[ "$*" == "-6 route get 2001:cafe:42::50" ]]; then
            printf '2001:cafe:42::50 dev cni0 src 2001:cafe:42::1 metric 256\n'
            return 0
        fi
        if [[ "$*" == "-6 neigh show to 2001:cafe:42::50 dev cni0" ]]; then
            printf '2001:cafe:42::50 lladdr 02:42:0a:2a:01:32 REACHABLE\n'
            return 0
        fi
        if [[ "${2:-} ${3:-}" == "route show" ]]; then
            printf '2001:cafe:42::/56 dev cni0 metric 256\n'
            return 0
        fi
        return 0
    fi
    if [[ "$*" == "-4 route get 10.42.1.50" ]]; then
        printf '10.42.1.50 dev cni0 src 10.42.0.1 uid 0\n'
        return 0
    fi
    if [[ "$*" == "-4 neigh show to 10.42.1.50 dev cni0" ]]; then
        printf '10.42.1.50 lladdr 02:42:0a:2a:01:32 REACHABLE\n'
        return 0
    fi
    if [[ "${1:-} ${2:-} ${3:-}" == "rule show pref" ]]; then
        printf '%s' "${RULES}" | grep "^${4:-}:" || true
        return 0
    fi
    if [[ "${1:-} ${2:-}" == "rule show" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "${1:-} ${2:-}" == "rule add" ]]; then
        case "$*" in
            "rule add from 10.42.1.7 to 10.42.0.0/16 table main protocol 200 pref 32500")
                RULES+=$'32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main proto 200\n'
                ;;
            "rule add from 10.42.1.7 to 10.43.0.0/16 table main protocol 200 pref 32500")
                RULES+=$'32500:\tfrom 10.42.1.7 to 10.43.0.0/16 lookup main proto 200\n'
                ;;
            "rule add from 10.42.0.0/16 to 10.42.0.0/16 table main protocol 200 pref 32500")
                RULES+=$'32500:\tfrom 10.42.0.0/16 to 10.42.0.0/16 lookup main proto 200\n'
                ;;
            "rule add from 10.42.0.0/16 to 10.43.0.0/16 table main protocol 200 pref 32500")
                RULES+=$'32500:\tfrom 10.42.0.0/16 to 10.43.0.0/16 lookup main proto 200\n'
                ;;
            "rule add from 10.42.1.50 fwmark 0xca6d/0xffffffff iif cni0 table main protocol 200 pref 32500")
                RULES+=$'32500:\tfrom 10.42.1.50 fwmark 0xca6d/0xffffffff iif cni0 lookup main proto 200\n'
                ;;
            "rule add from 10.42.1.7 table 51820 protocol 200 pref 32764")
                RULES+=$'32764:\tfrom 10.42.1.7 lookup 51820 proto 200\n'
                ;;
            "rule add from 10.42.1.7 blackhole protocol 200 pref 32765")
                RULES+=$'32765:\tfrom 10.42.1.7 blackhole proto 200\n'
                ;;
            "rule add from 10.42.0.0/16 blackhole protocol 200 pref 32765")
                RULES+=$'32765:\tfrom 10.42.0.0/16 blackhole proto 200\n'
                ;;
            *)
                return 1
                ;;
        esac
        return 0
    fi
    if [[ "${1:-} ${2:-}" == "rule del" ]]; then
        if [[ "$*" == *"from 10.42.1.7 to 10.42.0.0/16 "* ]]; then
            RULES="${RULES//$'32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main proto 200\n'/}"
        fi
        if [[ "$*" == *"from 10.42.1.7 to 10.43.0.0/16 "* ]]; then
            RULES="${RULES//$'32500:\tfrom 10.42.1.7 to 10.43.0.0/16 lookup main proto 200\n'/}"
        fi
        if [[ "$*" == *"from 10.42.0.0/16 to 10.42.0.0/16 "* ]]; then
            RULES="${RULES//$'32500:\tfrom 10.42.0.0/16 to 10.42.0.0/16 lookup main proto 200\n'/}"
        fi
        if [[ "$*" == *"from 10.42.0.0/16 to 10.43.0.0/16 "* ]]; then
            RULES="${RULES//$'32500:\tfrom 10.42.0.0/16 to 10.43.0.0/16 lookup main proto 200\n'/}"
        fi
        if [[ "$*" == *"from 10.42.1.50 "* && "$*" == *"pref 32500"* ]]; then
            RULES="${RULES//$'32500:\tfrom 10.42.1.50 fwmark 0xca6d/0xffffffff iif cni0 lookup main proto 200\n'/}"
        fi
        if [[ "$*" == *"from 10.42.1.7 lookup 51820 "* || "$*" == *"from 10.42.1.7 table 51820 "* ]]; then
            RULES="${RULES//$'32764:\tfrom 10.42.1.7 lookup 51820 proto 200\n'/}"
        fi
        if [[ "$*" == *"from 10.42.1.7 blackhole proto 200 pref 32765"* ]]; then
            RULES="${RULES//$'32765:\tfrom 10.42.1.7 blackhole proto 200\n'/}"
        fi
        if [[ "$*" == *"from 10.42.0.0/16 blackhole proto 200 pref 32765"* ]]; then
            RULES="${RULES//$'32765:\tfrom 10.42.0.0/16 blackhole proto 200\n'/}"
        fi
        return 0
    fi
    if [[ "${1:-} ${2:-}" == "route replace" || "$*" == "route del 10.9.0.0/24 table 51820" ]]; then
        return 0
    fi
    if [[ "$*" == "route show table 51820" ]]; then
        printf '%s' "${ROUTES}"
        return 0
    fi
    if [[ "$*" == "-4 addr show dev tunnelsatsv2" ]]; then
        printf '%s\n' "7: tunnelsatsv2    inet 10.9.0.2/24 scope global tunnelsatsv2"
        return 0
    fi
    return 0
}

k8s_api() {
    printf '%s\n' '{
        "items": [
            {
                "metadata": {"name": "lnd-0", "namespace": "lightning", "labels": {"app": "lnd"}},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Running",
                    "podIP": "10.42.1.7",
                    "podIPs": [{"ip": "10.42.1.7"}, {"ip": "2001:cafe:42::7"}]
                }
            },
            {
                "metadata": {"name": "lnd-replacement", "namespace": "lightning", "labels": {"app": "lnd"}},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Running",
                    "podIP": "10.42.1.8",
                    "podIPs": [{"ip": "10.42.1.8"}, {"ip": "2001:cafe:42::8"}]
                }
            },
            {
                "metadata": {"name": "bitcoind-0", "namespace": "lightning", "labels": {"app": "bitcoind"}},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Running",
                    "podIP": "10.42.1.50",
                    "podIPs": [{"ip": "10.42.1.50"}, {"ip": "2001:cafe:42::50"}]
                }
            },
            {
                "metadata": {"name": "hostnet-helper", "namespace": "lightning"},
                "spec": {"nodeName": "worker-a", "hostNetwork": true},
                "status": {
                    "phase": "Running",
                    "podIP": "192.168.1.10",
                    "podIPs": [{"ip": "192.168.1.10"}]
                }
            }
        ]
    }'
    return 0
}

# 1. ensure_policy_routing installs pod-CIDR cluster-local bypasses at 32500,
# attachment-bound (fwmark + iif + MAC) table-main outbound rules at 32500 for
# known non-target pods on the same node (10.42.1.50 / 2001:cafe:42::50), and
# pod-CIDR fallback blackholes at 32765 (IPv4 and IPv6).
ensure_policy_routing
[[ "${RULES}" == *$'32500:\tfrom 10.42.0.0/16 to 10.42.0.0/16 lookup main proto 200'* ]]
[[ "${RULES}" == *$'32500:\tfrom 10.42.0.0/16 to 10.43.0.0/16 lookup main proto 200'* ]]
[[ "${RULES}" == *$'32500:\tfrom 10.42.1.50 fwmark 0xca6d/0xffffffff iif cni0 lookup main proto 200'* ]]
[[ "${RULES}" != *$'32500:\tfrom 10.42.1.7 lookup main'* ]]
[[ "${RULES}" != *$'32500:\tfrom 10.42.1.8 lookup main'* ]]
[[ "${RULES}" == *$'32765:\tfrom 10.42.0.0/16 blackhole proto 200'* ]]
[[ "${V6_RULES}" == *$'32500:\tfrom 2001:cafe:42::50 fwmark 0xca6d/0xffffffff iif cni0 lookup main proto 200'* ]]
[[ "${V6_RULES}" != *$'32500:\tfrom 2001:cafe:42::7 lookup main'* ]]
[[ "${V6_RULES}" != *$'32500:\tfrom 2001:cafe:42::8 lookup main'* ]]
[[ "${V6_RULES}" == *$'32765:\tfrom 2001:cafe:42::/56 blackhole proto 200'* ]]
[[ "${MANGLE_RULES}" == *"--mac-source 02:42:0a:2a:01:32"* ]]
[[ "${V6_MANGLE_RULES}" == *"--mac-source 02:42:0a:2a:01:32"* ]]
verify_k3s_target_routes

# 1a. Unlabeled pods and hostNetwork pods in the watched namespace must NOT be
# pre-guarded as Lightning candidates during watch events, and unlabeled Running
# pods in the namespace must be recognized as non-target pods in resolve_k3s_non_target_pod_addresses.
GUARDED_IPS=""
ensure_k3s_egress_guard_additive() {
    GUARDED_IPS+="$1,"
    return 0
}
k8s_watch_api() {
    printf '%s\n' '{"type":"ADDED","object":{"metadata":{"name":"unlabeled-job","namespace":"lightning","resourceVersion":"775"},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.51","podIPs":[{"ip":"10.42.1.51"}]}}}'
    printf '%s\n' '{"type":"ADDED","object":{"metadata":{"name":"hostnet-helper","namespace":"lightning","resourceVersion":"775"},"spec":{"nodeName":"worker-a","hostNetwork":true},"status":{"phase":"Running","podIP":"192.168.1.10","podIPs":[{"ip":"192.168.1.10"}]}}}'
    return 0
}
watch_k3s_target_pods_once "lightning" "app=lnd"
[[ -z "${GUARDED_IPS}" ]]
[[ ",${K3S_CANDIDATE_POD_IPS}," != *",10.42.1.51,"* ]]
[[ ",${K3S_CANDIDATE_POD_IPS}," != *",192.168.1.10,"* ]]

# Also verify resolve_k3s_non_target_pod_addresses includes an unlabeled Running pod in the namespace.
orig_k8s_api="$(declare -f k8s_api)"
k8s_api() {
    printf '%s\n' '{
        "items": [
            {
                "metadata": {"name": "unlabeled-job", "namespace": "lightning"},
                "spec": {"nodeName": "worker-a"},
                "status": {
                    "phase": "Running",
                    "podIP": "10.42.1.51",
                    "podIPs": [{"ip": "10.42.1.51"}, {"ip": "2001:cafe:42::51"}]
                }
            }
        ]
    }'
    return 0
}
resolve_k3s_non_target_pod_addresses "10.42.0.0/16" "2001:cafe:42::/56"
[[ ",${K3S_KNOWN_NON_TARGET_POD_IPS}," == *",10.42.1.51,"* ]]
[[ ",${K3S_KNOWN_NON_TARGET_POD_IPV6_ADDRESSES}," == *",2001:cafe:42::51,"* ]]
eval "${orig_k8s_api}"

# 1b. When a non-target pod (bitcoind-0 at 10.42.1.50 / 2001:cafe:42::50) terminates,
# watch_k3s_target_pods_once observes the event and immediately revokes its 32500
# policy rules and mangle mark rules without falsely marking an unseen target replacement.
WATCHED_PATH=""
k8s_watch_api() {
    WATCHED_PATH="$1"
    printf '%s\n' '{"type":"DELETED","object":{"metadata":{"name":"bitcoind-0","namespace":"lightning","resourceVersion":"776","labels":{"app":"bitcoind"}},"spec":{"nodeName":"worker-a"},"status":{"phase":"Running","podIP":"10.42.1.50","podIPs":[{"ip":"10.42.1.50"},{"ip":"2001:cafe:42::50"}]}}}'
    return 0
}
watch_k3s_target_pods_once "lightning" "app=lnd"
[[ "${WATCHED_PATH}" != *"labelSelector="* ]]
[[ "${RULES}" != *"from 10.42.1.50"* ]]
[[ "${V6_RULES}" != *"from 2001:cafe:42::50"* ]]
[[ -z "${MANGLE_RULES}" ]]
[[ -z "${V6_MANGLE_RULES}" ]]
[[ "${K3S_UNSEEN_REPLACEMENT_PENDING:-false}" == "false" ]]

# 1c. If a known Running non-target pod's network attachment (MAC/iif) cannot be
# resolved, ensure_k3s_unknown_pod_containment must fail closed (non-zero) with a
# descriptive LAST_ERROR rather than silently succeeding while leaving the pod blackholed.
orig_resolve_attachment="$(declare -f resolve_k3s_non_target_pod_attachment)"
resolve_k3s_non_target_pod_attachment() {
    return 1
}
if ensure_k3s_unknown_pod_containment "10.42.1.7"; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"Cannot resolve live network attachment for non-target pod"* ]]
eval "${orig_resolve_attachment}"

# Re-establish policy routing before testing watch failure and cleanup modes.
ensure_policy_routing
[[ "${RULES}" == *"from 10.42.1.50 fwmark 0xca6d/0xffffffff iif cni0"* ]]
[[ "${V6_RULES}" == *"from 2001:cafe:42::50 fwmark 0xca6d/0xffffffff iif cni0"* ]]

# 2. When k8s_watch_api fails (non-zero exit) or emits an ERROR event,
# watch_k3s_target_pods_once must NOT swallow the failure: it must reset
# K3S_WATCH_RESOURCE_VERSION, mark K3S_UNSEEN_REPLACEMENT_PENDING="true",
# restore pre-discovery containment, write a reconcile trigger, and return non-zero.
CONTAINMENT_CALLS=0
ensure_k3s_pre_discovery_containment() {
    CONTAINMENT_CALLS=$((CONTAINMENT_CALLS + 1))
    return 0
}
K3S_WATCH_SCOPE="lightning|app=lnd"
K3S_WATCH_RESOURCE_VERSION="777"
K3S_UNSEEN_REPLACEMENT_PENDING="false"
persist_k3s_pod_watch_state

k8s_watch_api() {
    return 22
}
if watch_k3s_target_pods_once "lightning" "app=lnd"; then
    exit 1
fi
load_k3s_pod_watch_state
[[ -z "${K3S_WATCH_RESOURCE_VERSION}" ]]
[[ "${K3S_UNSEEN_REPLACEMENT_PENDING}" == "true" ]]
[[ "${CONTAINMENT_CALLS}" -ge 1 ]]
[[ -f "${RECONCILE_TRIGGER_DIR}/k3s-pod-watch.trigger" ]]

rm -f "${RECONCILE_TRIGGER_DIR}/k3s-pod-watch.trigger"
CONTAINMENT_CALLS=0
K3S_WATCH_RESOURCE_VERSION="778"
K3S_UNSEEN_REPLACEMENT_PENDING="false"
persist_k3s_pod_watch_state
k8s_watch_api() {
    printf '%s\n' '{"type":"ERROR","object":{"kind":"Status","code":410}}'
    return 0
}
if watch_k3s_target_pods_once "lightning" "app=lnd"; then
    exit 1
fi
load_k3s_pod_watch_state
[[ -z "${K3S_WATCH_RESOURCE_VERSION}" ]]
[[ "${K3S_UNSEEN_REPLACEMENT_PENDING}" == "true" ]]
[[ "${CONTAINMENT_CALLS}" -ge 1 ]]
[[ -f "${RECONCILE_TRIGGER_DIR}/k3s-pod-watch.trigger" ]]

# 3. cleanup_k3s_policy_rules "true" (shutdown/restart) must remove 32764 tunnel
# rules while preserving ALL 32765 blackholes AND preserving attachment-bound
# 32500 non-target exemptions + mangle rules + pod-CIDR local bypasses so
# unrelated pods keep Internet and cluster-local access while TunnelSats is stopped.
cleanup_k3s_policy_rules "true"
[[ "${RULES}" != *"32764:"* ]]
[[ "${RULES}" != *"from 10.42.1.7 to "* ]]
[[ "${RULES}" == *$'32500:\tfrom 10.42.0.0/16 to 10.42.0.0/16 lookup main proto 200'* ]]
[[ "${RULES}" == *$'32500:\tfrom 10.42.0.0/16 to 10.43.0.0/16 lookup main proto 200'* ]]
[[ "${RULES}" == *$'32500:\tfrom 10.42.1.50 fwmark 0xca6d/0xffffffff iif cni0 lookup main proto 200'* ]]
[[ "${RULES}" == *$'32765:\tfrom 10.42.1.7 blackhole proto 200'* ]]
[[ "${RULES}" == *$'32765:\tfrom 10.42.0.0/16 blackhole proto 200'* ]]
[[ "${V6_RULES}" == *$'32500:\tfrom 2001:cafe:42::50 fwmark 0xca6d/0xffffffff iif cni0 lookup main proto 200'* ]]
[[ "${V6_RULES}" == *$'32765:\tfrom 2001:cafe:42::/56 blackhole proto 200'* ]]
[[ "${MANGLE_RULES}" == *"--mac-source 02:42:0a:2a:01:32"* ]]
[[ "${V6_MANGLE_RULES}" == *"--mac-source 02:42:0a:2a:01:32"* ]]

# 4. cleanup_k3s_policy_rules "false" (decommission) removes all remaining
# owned IPv4 and IPv6 policy rules (32500 and 32765) and non-target mangle rules.
cleanup_k3s_policy_rules "false"
[[ -z "${RULES}" ]]
[[ -z "${V6_RULES}" ]]
[[ -z "${MANGLE_RULES}" ]]
[[ -z "${V6_MANGLE_RULES}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_dns_protection_interception_dot_blocking_ipv6_and_sync_verification():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
TARGET_IPV6_ADDRESSES=("2001:db8:42::7")
WG_IFACE="tunnelsatsv2"
[[ "${K3S_DNS_PROXY_PORT}" == "15353" ]]
STATE_FILE="${POLICY_TEST_STATE_FILE}"

NAT_PREROUTING=""
FILTER_INPUT=""
FILTER_FORWARD=""
V6_INPUT=""
V6_FORWARD=""
CONNTRACK_CALLS=""
SS_CALLS=""

conntrack() {
    CONNTRACK_CALLS="${CONNTRACK_CALLS}conntrack $*"$'\n'
    return 0
}

ss() {
    SS_CALLS="${SS_CALLS}ss $*"$'\n'
    return 0
}

iptables() {
    local table="filter"
    if [[ "${1:-}" == "-t" ]]; then
        table="$2"
        shift 2
    fi
    local op="$1"
    local chain="$2"
    shift 2

    if [[ "${op}" == "-S" ]]; then
        case "${table}/${chain}" in
            nat/PREROUTING) printf '%s' "${NAT_PREROUTING}" ;;
            filter/INPUT) printf '%s' "${FILTER_INPUT}" ;;
            filter/FORWARD) printf '%s' "${FILTER_FORWARD}" ;;
        esac
        return 0
    fi
    if [[ "${op}" == "-C" ]]; then
        case "${table}/${chain}" in
            nat/PREROUTING) [[ "${NAT_PREROUTING}" == *"-A PREROUTING $*"* ]] ;;
            filter/INPUT) [[ "${FILTER_INPUT}" == *"-A INPUT $*"* ]] ;;
            filter/FORWARD) [[ "${FILTER_FORWARD}" == *"-A FORWARD $*"* ]] ;;
            *) return 1 ;;
        esac
        return
    fi
    if [[ "${op}" == "-I" ]]; then
        shift
        case "${table}/${chain}" in
            nat/PREROUTING) NAT_PREROUTING="-A PREROUTING $*"$'\n'"${NAT_PREROUTING}" ;;
            filter/INPUT) FILTER_INPUT="-A INPUT $*"$'\n'"${FILTER_INPUT}" ;;
            filter/FORWARD) FILTER_FORWARD="-A FORWARD $*"$'\n'"${FILTER_FORWARD}" ;;
        esac
        return 0
    fi
    if [[ "${op}" == "-D" ]]; then
        case "${table}/${chain}" in
            nat/PREROUTING) NAT_PREROUTING="${NAT_PREROUTING//"-A PREROUTING $*"$'\n'/}" ;;
            filter/INPUT) FILTER_INPUT="${FILTER_INPUT//"-A INPUT $*"$'\n'/}" ;;
            filter/FORWARD) FILTER_FORWARD="${FILTER_FORWARD//"-A FORWARD $*"$'\n'/}" ;;
        esac
        return 0
    fi
    return 0
}

ip6tables() {
    local op="$1"
    local chain="$2"
    shift 2
    if [[ "${op}" == "-S" ]]; then
        case "${chain}" in
            INPUT) printf '%s' "${V6_INPUT}" ;;
            FORWARD) printf '%s' "${V6_FORWARD}" ;;
        esac
        return 0
    fi
    if [[ "${op}" == "-C" ]]; then
        case "${chain}" in
            INPUT) [[ "${V6_INPUT}" == *"-A INPUT $*"* ]] ;;
            FORWARD) [[ "${V6_FORWARD}" == *"-A FORWARD $*"* ]] ;;
            *) return 1 ;;
        esac
        return
    fi
    if [[ "${op}" == "-I" ]]; then
        shift
        case "${chain}" in
            INPUT) V6_INPUT="-A INPUT $*"$'\n'"${V6_INPUT}" ;;
            FORWARD) V6_FORWARD="-A FORWARD $*"$'\n'"${V6_FORWARD}" ;;
        esac
        return 0
    fi
    if [[ "${op}" == "-D" ]]; then
        case "${chain}" in
            INPUT) V6_INPUT="${V6_INPUT//"-A INPUT $*"$'\n'/}" ;;
            FORWARD) V6_FORWARD="${V6_FORWARD//"-A FORWARD $*"$'\n'/}" ;;
        esac
        return 0
    fi
    return 0
}

# Pre-seed stale rules for an old pod IP (10.42.1.6) and KUBE-SERVICES in PREROUTING
NAT_PREROUTING=$'-A PREROUTING -s 10.42.1.6 -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns -j REDIRECT --to-ports 15353\n-A PREROUTING -m comment --comment "kubernetes service portals" -j KUBE-SERVICES\n'

ensure_k3s_dns_protection

# 1. Stale 10.42.1.6 DNS redirect rule removed; 10.42.1.7 UDP/53 and TCP/53 rules sit ahead of KUBE-SERVICES on 15353
[[ "${NAT_PREROUTING}" != *"10.42.1.6"* ]]
[[ "${NAT_PREROUTING}" == *"-A PREROUTING -s 10.42.1.7 -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns -j REDIRECT --to-ports 15353"* ]]
[[ "${NAT_PREROUTING}" == *"-A PREROUTING -s 10.42.1.7 -p tcp --dport 53 -m comment --comment tunnelsats-k3s-dns -j REDIRECT --to-ports 15353"* ]]

# 2. INPUT accepts 10.42.1.7 on 15353, drops non-target/non-lo on 15353, and drops direct 53/853 on INPUT
[[ "${FILTER_INPUT}" == *"-A INPUT -s 10.42.1.7 -p udp --dport 15353 -m comment --comment tunnelsats-k3s-dns-in -j ACCEPT"* ]]
[[ "${FILTER_INPUT}" == *"-A INPUT -s 10.42.1.7 -p tcp --dport 15353 -m comment --comment tunnelsats-k3s-dns-in -j ACCEPT"* ]]
[[ "${FILTER_INPUT}" == *"-A INPUT ! -s 10.42.1.7 ! -i lo -p udp --dport 15353 -m comment --comment tunnelsats-k3s-dns-in -j DROP"* ]]
[[ "${FILTER_INPUT}" == *"-A INPUT -s 10.42.1.7 -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]
[[ "${FILTER_INPUT}" == *"-A INPUT -s 10.42.1.7 -p tcp --dport 853 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]

# 3. FORWARD drops unintercepted 53 and DoT 853 outside tunnelsatsv2
[[ "${FILTER_FORWARD}" == *"-A FORWARD -s 10.42.1.7 ! -o tunnelsatsv2 -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]
[[ "${FILTER_FORWARD}" == *"-A FORWARD -s 10.42.1.7 ! -o tunnelsatsv2 -p tcp --dport 53 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]
[[ "${FILTER_FORWARD}" == *"-A FORWARD -s 10.42.1.7 ! -o tunnelsatsv2 -p udp --dport 853 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]
[[ "${FILTER_FORWARD}" == *"-A FORWARD -s 10.42.1.7 ! -o tunnelsatsv2 -p tcp --dport 853 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]

# 4. IPv6 DNS and DoT (53/853) dropped in both ip6tables INPUT and FORWARD
[[ "${V6_INPUT}" == *"-A INPUT -s 2001:db8:42::7 -p udp --dport 53 -m comment --comment tunnelsats-k3s-ipv6-dns-guard -j DROP"* ]]
[[ "${V6_FORWARD}" == *"-A FORWARD -s 2001:db8:42::7 -p tcp --dport 853 -m comment --comment tunnelsats-k3s-ipv6-dns-guard -j DROP"* ]]

# 4b. Installing interception flushes stale conntrack / socket DNS flows for 10.42.1.7 and 2001:db8:42::7
[[ "${CONNTRACK_CALLS}" == *"conntrack -D -f ipv4 -s 10.42.1.7 -p udp --dport 53"* ]]
[[ "${CONNTRACK_CALLS}" == *"conntrack -D -f ipv4 -s 10.42.1.7 -p tcp --dport 53"* ]]
[[ "${CONNTRACK_CALLS}" == *"conntrack -D -f ipv6 -s 2001:db8:42::7 -p udp --dport 53"* ]]
[[ "${SS_CALLS}" == *"ss -K -4 src 10.42.1.7 dport = :53"* ]]

k3s_dns_protection_is_synced
[[ "${DNS_PROTECTED}" == "true" ]]
RULES_SYNCED="true"
IPV4_RULES_SYNCED="true"
IPV6_RULES_SYNCED="true"
write_state
[[ "$(jq -r '.dns_protected' "${STATE_FILE}")" == "true" ]]

# 5. If KUBE-SERVICES jumps ahead of tunnelsats-k3s-dns in nat PREROUTING, sync check fails!
NAT_PREROUTING="-A PREROUTING -m comment --comment \"kubernetes service portals\" -j KUBE-SERVICES"$'\n'"${NAT_PREROUTING}"
if k3s_dns_protection_is_synced; then
    exit 1
fi
[[ "${DNS_PROTECTED}" == "false" ]]

# 6. Re-running ensure_k3s_dns_protection restores tunnelsats-k3s-dns ahead of KUBE-SERVICES
ensure_k3s_dns_protection
k3s_dns_protection_is_synced
[[ "${DNS_PROTECTED}" == "true" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_k3s_dns_honors_vpn_dns_override_discovers_custom_cluster_dns_and_scopes_ipv6_guards():
    result = run_bash(
        r'''
set -euo pipefail
source "$1"
K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
WG_IFACE="tunnelsatsv2"
K3S_DNS_PROXY_PORT="15353"

# 1. K3S_VPN_DNS override takes precedence over WG_CONF_PATH and filters local/cluster DNS
WG_CONF_TMP="$(mktemp)"
cat > "${WG_CONF_TMP}" <<'EOF_WG'
[Interface]
PrivateKey = dGVzdA==
Address = 10.9.0.2/32
DNS = 127.0.0.53, 10.43.0.10, 9.9.9.9
EOF_WG
WG_CONF_PATH="${WG_CONF_TMP}"
K3S_VPN_DNS="127.0.0.53, 10.43.0.10, 10.9.0.1, 1.0.0.1"
[[ "$(resolve_k3s_vpn_dns_servers)" == "10.9.0.1,1.0.0.1" ]]
K3S_VPN_DNS="127.0.0.53, 169.254.169.254, 10.43.0.10"
[[ "$(resolve_k3s_vpn_dns_servers)" == "9.9.9.9" ]]
unset K3S_VPN_DNS
[[ "$(resolve_k3s_vpn_dns_servers)" == "9.9.9.9" ]]
cat > "${WG_CONF_TMP}" <<'EOF_WG'
[Interface]
PrivateKey = dGVzdA==
Address = 10.9.0.2/32
DNS = 127.0.0.53, 10.43.0.10, 0.0.0.0, 224.0.0.1
EOF_WG
[[ "$(resolve_k3s_vpn_dns_servers)" == "1.1.1.1,9.9.9.9" ]]
rm -f "${WG_CONF_TMP}"

# 2. Custom cluster DNS discovery works when normalize_k3s_bypass_cidrs sorts 10.96.0.0/12 before 10.244.0.0/16
unset K3S_CLUSTER_DNS_IP
DOCKER_TARGET_IP="10.244.1.7"
K3S_BYPASS_CIDRS="10.244.0.0/16,10.96.0.0/12"
normalize_k3s_bypass_cidrs
[[ "${K3S_BYPASS_CIDRS_NORMALIZED}" == "10.96.0.0/12,10.244.0.0/16" ]]
RESOLV_TMP="$(mktemp)"
printf 'nameserver 10.96.0.10\n' > "${RESOLV_TMP}"
K3S_RESOLV_CONF_PATH="${RESOLV_TMP}"
[[ "$(resolve_k3s_cluster_dns_endpoint)" == "10.96.0.10:53" ]]
printf 'nameserver 192.168.1.1\n' > "${RESOLV_TMP}"
[[ "$(resolve_k3s_cluster_dns_endpoint)" == "10.96.0.10:53" ]]
DOCKER_TARGET_IP="172.20.1.7"
K3S_BYPASS_CIDRS="172.20.0.0/16,172.16.0.0/16"
normalize_k3s_bypass_cidrs
[[ "${K3S_BYPASS_CIDRS_NORMALIZED}" == "172.16.0.0/16,172.20.0.0/16" ]]
[[ "$(resolve_k3s_cluster_dns_endpoint)" == "172.16.0.10:53" ]]
DOCKER_TARGET_IP="10.42.1.7"
K3S_BYPASS_CIDRS="10.42.0.0/16,10.43.0.0/16,192.168.1.25/32"
normalize_k3s_bypass_cidrs
[[ "$(resolve_k3s_cluster_dns_endpoint)" == "10.43.0.10:53" ]]
rm -f "${RESOLV_TMP}"

# 3. IPv4-only pod does not install node-wide ip6tables drops; MAC/IPv6-scoped pods do,
# and unknown/replacement pods in pod CIDR without non-target fwmark are blocked on port 53/853
NAT_PREROUTING=""
FILTER_INPUT=""
FILTER_FORWARD=""
V6_INPUT=$'-A INPUT ! -i tunnelsatsv2 -p udp --dport 53 -m comment --comment tunnelsats-k3s-ipv6-dns-guard -j DROP\n'
V6_FORWARD=$'-A FORWARD -s 2001:db8:42::dead -p udp --dport 53 -m comment --comment tunnelsats-k3s-ipv6-dns-guard -j DROP\n'

iptables() {
    local table="filter"
    if [[ "${1:-}" == "-t" ]]; then
        table="$2"
        shift 2
    fi
    local op="$1"
    local chain="$2"
    shift 2
    if [[ "${op}" == "-S" ]]; then
        case "${table}/${chain}" in
            nat/PREROUTING) printf '%s' "${NAT_PREROUTING}" ;;
            filter/INPUT) printf '%s' "${FILTER_INPUT}" ;;
            filter/FORWARD) printf '%s' "${FILTER_FORWARD}" ;;
        esac
        return 0
    fi
    if [[ "${op}" == "-C" ]]; then
        case "${table}/${chain}" in
            nat/PREROUTING) [[ "${NAT_PREROUTING}" == *"-A PREROUTING $*"* ]] ;;
            filter/INPUT) [[ "${FILTER_INPUT}" == *"-A INPUT $*"* ]] ;;
            filter/FORWARD) [[ "${FILTER_FORWARD}" == *"-A FORWARD $*"* ]] ;;
            *) return 1 ;;
        esac
        return
    fi
    if [[ "${op}" == "-I" ]]; then
        shift
        case "${table}/${chain}" in
            nat/PREROUTING) NAT_PREROUTING="-A PREROUTING $*"$'\n'"${NAT_PREROUTING}" ;;
            filter/INPUT) FILTER_INPUT="-A INPUT $*"$'\n'"${FILTER_INPUT}" ;;
            filter/FORWARD) FILTER_FORWARD="-A FORWARD $*"$'\n'"${FILTER_FORWARD}" ;;
        esac
        return 0
    fi
    if [[ "${op}" == "-D" ]]; then
        case "${table}/${chain}" in
            nat/PREROUTING) NAT_PREROUTING="${NAT_PREROUTING//"-A PREROUTING $*"$'\n'/}" ;;
            filter/INPUT) FILTER_INPUT="${FILTER_INPUT//"-A INPUT $*"$'\n'/}" ;;
            filter/FORWARD) FILTER_FORWARD="${FILTER_FORWARD//"-A FORWARD $*"$'\n'/}" ;;
        esac
        return 0
    fi
    return 0
}

ip6tables() {
    local op="$1"
    local chain="$2"
    shift 2
    if [[ "${op}" == "-S" ]]; then
        case "${chain}" in
            INPUT) printf '%s' "${V6_INPUT}" ;;
            FORWARD) printf '%s' "${V6_FORWARD}" ;;
        esac
        return 0
    fi
    if [[ "${op}" == "-C" ]]; then
        case "${chain}" in
            INPUT) [[ "${V6_INPUT}" == *"-A INPUT $*"* ]] ;;
            FORWARD) [[ "${V6_FORWARD}" == *"-A FORWARD $*"* ]] ;;
            *) return 1 ;;
        esac
        return
    fi
    if [[ "${op}" == "-I" ]]; then
        shift
        case "${chain}" in
            INPUT) V6_INPUT="-A INPUT $*"$'\n'"${V6_INPUT}" ;;
            FORWARD) V6_FORWARD="-A FORWARD $*"$'\n'"${V6_FORWARD}" ;;
        esac
        return 0
    fi
    if [[ "${op}" == "-D" ]]; then
        case "${chain}" in
            INPUT) V6_INPUT="${V6_INPUT//"-A INPUT $*"$'\n'/}" ;;
            FORWARD) V6_FORWARD="${V6_FORWARD//"-A FORWARD $*"$'\n'/}" ;;
        esac
        return 0
    fi
    return 0
}

TARGET_IPV6_ADDRESSES=()
TARGET_IPV6_MACS=()
ensure_k3s_dns_protection
k3s_dns_protection_is_synced
[[ "${V6_INPUT}" == "" ]]
[[ "${V6_FORWARD}" == "" ]]
[[ "${FILTER_INPUT}" == *"-A INPUT -s 10.42.0.0/16 -i cni+ -m mark ! --mark ${K3S_NON_TARGET_FWMARK}/${K3S_NON_TARGET_FWMARK_MASK} -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]
[[ "${FILTER_FORWARD}" == *"-A FORWARD -s 10.42.0.0/16 -i cni+ ! -o tunnelsatsv2 -m mark ! --mark ${K3S_NON_TARGET_FWMARK}/${K3S_NON_TARGET_FWMARK_MASK} -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]

# Multi-node CNI routing table narrows unknown-pod DNS guard to local node pod CIDR (10.42.1.0/24) and local bridge (cni0)
ip() {
    if [[ "${1:-}" == "-4" && "${2:-}" == "route" && "${3:-}" == "get" ]]; then
        printf '10.42.1.7 dev cni0 src 10.42.1.1 uid 0\n'
        return 0
    fi
    if [[ "${1:-}" == "-4" && "${2:-}" == "route" && "${3:-}" == "show" ]] || [[ "${1:-}" == "route" && "${2:-}" == "show" ]]; then
        cat <<'EOF_ROUTES'
default via 192.168.1.1 dev eth0
10.42.0.0/24 via 10.42.0.0 dev flannel.1 onlink
10.42.1.0/24 dev cni0 proto kernel scope link src 10.42.1.1
10.42.2.0/24 via 10.42.2.0 dev flannel.1 onlink
EOF_ROUTES
        return 0
    fi
    return 0
}
[[ "$(resolve_k3s_local_pod_cidrs "10.42.1.7")" == "10.42.1.0/24" ]]
[[ "$(resolve_k3s_local_pod_interfaces "10.42.1.7")" == "cni0" ]]

TARGET_IPV6_MACS=("02:42:0a:2a:01:07")
ensure_k3s_dns_protection
k3s_dns_protection_is_synced
[[ "${FILTER_INPUT}" != *"-s 10.42.0.0/16"* ]]
[[ "${FILTER_FORWARD}" != *"-s 10.42.0.0/16"* ]]
[[ "${FILTER_INPUT}" == *"-A INPUT -s 10.42.1.0/24 -i cni0 -m mark ! --mark ${K3S_NON_TARGET_FWMARK}/${K3S_NON_TARGET_FWMARK_MASK} -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]
[[ "${FILTER_FORWARD}" == *"-A FORWARD -s 10.42.1.0/24 -i cni0 ! -o tunnelsatsv2 -m mark ! --mark ${K3S_NON_TARGET_FWMARK}/${K3S_NON_TARGET_FWMARK_MASK} -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]
[[ "${V6_INPUT}" == *"-A INPUT -m mac --mac-source 02:42:0a:2a:01:07 -p udp --dport 53 -m comment --comment tunnelsats-k3s-ipv6-dns-guard -j DROP"* ]]
[[ "${V6_FORWARD}" == *"-A FORWARD -m mac --mac-source 02:42:0a:2a:01:07 -p tcp --dport 853 -m comment --comment tunnelsats-k3s-ipv6-dns-guard -j DROP"* ]]

# Per-pod veth CNI (Calico) normalizes interface to cali+ wildcard
ip() {
    if [[ "${1:-}" == "-4" && "${2:-}" == "route" && "${3:-}" == "get" ]]; then
        printf '10.42.1.7 dev cali9f8e7d scope link src 192.168.1.10\n'
        return 0
    fi
    if [[ "${1:-}" == "-4" && "${2:-}" == "route" && "${3:-}" == "show" ]]; then
        printf '10.42.1.7 dev cali9f8e7d scope link\n10.42.2.0/24 via 192.168.1.12 dev tunl0 proto bird onlink\n'
        return 0
    fi
    return 0
}
[[ "$(resolve_k3s_local_pod_interfaces "10.42.1.7")" == "cali+" ]]

# 4. Proxy startup failures preserve stderr diagnostics in K3S_DNS_PROXY_LOG_FILE and LAST_ERROR,
# while ensure_k3s_dns_protection still installs fail-closed DNS/DoT guard rules and strips stale PREROUTING redirects.
BAD_PROXY_SCRIPT="$(mktemp)"
cat > "${BAD_PROXY_SCRIPT}" <<'EOF_BAD_PROXY'
import sys
sys.stderr.write("OSError: [Errno 98] Address already in use\n")
sys.exit(1)
EOF_BAD_PROXY
K3S_DNS_PROXY_SCRIPT="${BAD_PROXY_SCRIPT}"
K3S_DNS_PROXY_PID_FILE="$(mktemp -u)"
K3S_DNS_PROXY_LOG_FILE="$(mktemp)"
K3S_DNS_ENFORCE_PROXY_PROCESS="true"
FILTER_INPUT=""
FILTER_FORWARD=""
V6_INPUT=""
V6_FORWARD=""
NAT_PREROUTING=$'-A PREROUTING -s 10.42.1.7 -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns -j REDIRECT --to-ports 15353\n'
if ensure_k3s_dns_protection; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"Address already in use"* ]]
grep -Fq "Address already in use" "${K3S_DNS_PROXY_LOG_FILE}"
[[ "${NAT_PREROUTING}" == "" ]]
[[ "${FILTER_INPUT}" != *"tunnelsats-k3s-dns-in"* ]]
[[ "${FILTER_INPUT}" == *"-A INPUT -s 10.42.1.7 -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]
[[ "${FILTER_FORWARD}" == *"-A FORWARD -s 10.42.1.7 ! -o tunnelsatsv2 -p udp --dport 53 -m comment --comment tunnelsats-k3s-dns-guard -j DROP"* ]]
[[ "${V6_INPUT}" == *"-A INPUT -m mac --mac-source 02:42:0a:2a:01:07 -p udp --dport 53 -m comment --comment tunnelsats-k3s-ipv6-dns-guard -j DROP"* ]]
rm -f "${BAD_PROXY_SCRIPT}" "${K3S_DNS_PROXY_LOG_FILE}" "${K3S_DNS_PROXY_PID_FILE}" "${K3S_DNS_PROXY_PID_FILE}.args"

# 5. cleanup_k3s_dns_protection "true" (--keep-tunnel) removes nat PREROUTING redirect and proxy INPUT rules
# while preserving fail-closed tunnelsats-k3s-dns-guard and tunnelsats-k3s-ipv6-dns-guard rules.
K3S_DNS_ENFORCE_PROXY_PROCESS="false"
ensure_k3s_dns_protection
[[ "${NAT_PREROUTING}" == *"tunnelsats-k3s-dns"* ]]
[[ "${FILTER_INPUT}" == *"tunnelsats-k3s-dns-in"* ]]
cleanup_k3s_dns_protection "true"
[[ "${NAT_PREROUTING}" == "" ]]
[[ "${FILTER_INPUT}" != *"tunnelsats-k3s-dns-in"* ]]
[[ "${FILTER_INPUT}" == *"tunnelsats-k3s-dns-guard"* ]]
[[ "${FILTER_FORWARD}" == *"tunnelsats-k3s-dns-guard"* ]]
[[ "${V6_INPUT}" == *"tunnelsats-k3s-ipv6-dns-guard"* ]]

# 6. k3s_dns_protection_is_synced verifies the oif ${WG_IFACE} lookup 51820 rule when K3S_DNS_ENFORCE_OIF_RULE=true
OIF_RULE_PRESENT="1"
ip() {
    if [[ "${1:-}" == "rule" && "${2:-}" == "show" ]]; then
        if [[ "${OIF_RULE_PRESENT}" == "1" ]]; then
            printf '32764:\tfrom all oif tunnelsatsv2 lookup 51820\n'
        fi
        return 0
    fi
    if [[ "${1:-}" == "-4" && "${2:-}" == "route" && "${3:-}" == "get" ]]; then
        printf '10.42.1.7 dev cni0 src 10.42.1.1 uid 0\n'
        return 0
    fi
    if [[ "${1:-}" == "-4" && "${2:-}" == "route" && "${3:-}" == "show" ]]; then
        printf '10.42.1.0/24 dev cni0 proto kernel scope link src 10.42.1.1\n'
        return 0
    fi
    return 0
}
K3S_DNS_ENFORCE_OIF_RULE="true"
ensure_k3s_dns_protection
k3s_dns_protection_is_synced
OIF_RULE_PRESENT="0"
if k3s_dns_protection_is_synced; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"Tunnel oif policy rule"* ]]
'''
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("mode_name", "k3s_mode", "secure_mode"),
    [
        ("docker", "false", "false"),
        ("secure", "false", "true"),
        ("k3s", "true", "false"),
    ],
)
def test_fresh_install_standby_installs_zero_guards_across_modes_and_lifecycle(
    mode_name, k3s_mode, secure_mode
):
    result = run_bash(
        f'''
K3S_MODE="{k3s_mode}"
SECURE_MODE="{secure_mode}"
source "$1"

STATE_FILE="${{POLICY_TEST_STATE_FILE}}.{mode_name}.state.json"
RECONCILE_RESULT_DIR="${{POLICY_TEST_STATE_FILE}}.{mode_name}.results"
RESTART_TRIGGER="${{POLICY_TEST_STATE_FILE}}.{mode_name}.restart"
mkdir -p "${{RECONCILE_RESULT_DIR}}"

GUARD_CALLS=0
NETPOL_CALLS=0
QUARANTINE_CALLS=0
WATCH_LOOP_CALLS=0
CLEANUP_CALLS=0
DETECT_CALLS=0

wg() {{ return 1; }}
ensure_source_blackhole_rule() {{ GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }}
ensure_fallback_blackhole_rule() {{ GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }}
ensure_k3s_egress_guard() {{ GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }}
ensure_k3s_emergency_network_policy() {{ NETPOL_CALLS=$((NETPOL_CALLS + 1)); return 0; }}
ensure_k3s_subnet_quarantine() {{ QUARANTINE_CALLS=$((QUARANTINE_CALLS + 1)); return 0; }}
ensure_k3s_pre_discovery_containment() {{ QUARANTINE_CALLS=$((QUARANTINE_CALLS + 1)); return 0; }}
k3s_pod_watch_loop() {{ WATCH_LOOP_CALLS=$((WATCH_LOOP_CALLS + 1)); }}
cleanup_dataplane() {{ CLEANUP_CALLS=$((CLEANUP_CALLS + 1)); return 0; }}
detect_lightning_container() {{ DETECT_CALLS=$((DETECT_CALLS + 1)); return 0; }}
ensure_ipv6_containment() {{ GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }}
ensure_docker_network() {{ GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }}
ensure_container_attached() {{ GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }}

ensure_reconcile_kill_switch
[[ "${{KILL_SWITCH_ARMED}}" == "false" ]]
[[ "${{GUARD_CALLS}}" == "0" ]]

K3S_ENABLE_BACKGROUND_WATCHER="true"
ensure_k3s_pod_watcher_running
[[ "${{WATCH_LOOP_CALLS}}" == "0" ]]
[[ -z "${{K3S_WATCHER_PID}}" ]]

reconcile_once "startup"
[[ "${{KILL_SWITCH_ARMED}}" == "false" ]]
[[ "${{GUARD_CALLS}}" == "0" ]]
[[ "${{NETPOL_CALLS}}" == "0" ]]
[[ "${{QUARANTINE_CALLS}}" == "0" ]]
[[ "${{DETECT_CALLS}}" == "0" ]]
jq -e '.kill_switch_armed == false and .rules_synced == false and .last_error == "No WireGuard config found in /data"' "${{STATE_FILE}}" >/dev/null

reconcile_once "periodic" "req-standby-1"
jq -e '.request_id == "req-standby-1" and .changed == false and .state.kill_switch_armed == false' "${{RECONCILE_RESULT_DIR}}/req-standby-1.json" >/dev/null

touch "${{RESTART_TRIGGER}}"
handle_restart_trigger
[[ "${{KILL_SWITCH_ARMED}}" == "false" ]]
[[ "${{GUARD_CALLS}}" == "0" ]]
[[ "${{NETPOL_CALLS}}" == "0" ]]
[[ "${{QUARANTINE_CALLS}}" == "0" ]]

preserve_fail_closed_dataplane "shutdown"
[[ "${{GUARD_CALLS}}" == "0" ]]
[[ "${{NETPOL_CALLS}}" == "0" ]]
[[ "${{QUARANTINE_CALLS}}" == "0" ]]
[[ "${{CLEANUP_CALLS}}" == "0" ]]

(
    cleanup
)
[[ "$?" == "0" ]]
[[ "${{GUARD_CALLS}}" == "0" ]]
[[ "${{NETPOL_CALLS}}" == "0" ]]
[[ "${{QUARANTINE_CALLS}}" == "0" ]]
[[ "${{CLEANUP_CALLS}}" == "0" ]]
[[ ! -e "${{KILL_SWITCH_ARMED_STATE_FILE}}" ]]
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_kill_switch_auto_arms_on_config_migration_backup_state_and_wg_signals():
    result = run_bash(
        r'''
# 1. Standby transitions to armed as soon as /data/tunnelsats.conf is created
(
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    STATE_FILE="${POLICY_TEST_STATE_FILE}.wg.state.json"
    GUARD_CALLS=0
    wg() { return 1; }
    ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }
    detect_lightning_container() { return 1; }
    cleanup_dataplane() { return 0; }

    reconcile_once "startup"
    [[ "${KILL_SWITCH_ARMED}" == "false" ]]
    [[ "${GUARD_CALLS}" == "0" ]]

    printf '[Interface]\nPrivateKey = abc\n' > "${WG_DATA_DIR}/tunnelsats.conf"
    if reconcile_once "periodic"; then
        exit 1
    fi
    [[ "${KILL_SWITCH_ARMED}" == "true" ]]
    [[ "${GUARD_CALLS}" -gt 0 ]]
    [[ "$(stat -c %a "${KILL_SWITCH_ARMED_STATE_FILE}")" == "600" ]]
    jq -e '.version == 1 and .armed == true' "${KILL_SWITCH_ARMED_STATE_FILE}" >/dev/null
    jq -e '.kill_switch_armed == true' "${STATE_FILE}" >/dev/null
)

# 2. Legacy /migration_source/tunnelsats.conf arms kill switch before migration copy
(
    rm -f "${WG_DATA_DIR}"/tunnelsats* "${KILL_SWITCH_ARMED_STATE_FILE}"
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="false"
    GUARD_CALLS=0
    wg() { return 1; }
    ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }
    ensure_expected_docker_fallback_blackhole() { return 0; }

    printf '[Interface]\nPrivateKey = legacy\n' > "${MIGRATION_SOURCE_DIR}/tunnelsats.conf"
    ensure_reconcile_kill_switch
    [[ "${KILL_SWITCH_ARMED}" == "true" ]]
    [[ "${GUARD_CALLS}" -gt 0 ]]
    jq -e '.version == 1 and .armed == true' "${KILL_SWITCH_ARMED_STATE_FILE}" >/dev/null
)

# 3. Backup file in WG_DATA_DIR arms kill switch
(
    rm -f "${MIGRATION_SOURCE_DIR}"/tunnelsats* "${KILL_SWITCH_ARMED_STATE_FILE}"
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    GUARD_CALLS=0
    wg() { return 1; }
    ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }

    printf '[Interface]\n' > "${WG_DATA_DIR}/tunnelsats.conf.bak.1"
    ensure_reconcile_kill_switch
    [[ "${KILL_SWITCH_ARMED}" == "true" ]]
    [[ "${GUARD_CALLS}" -gt 0 ]]
)

# 4. Pre-existing v3.6.0 dataplane state files each independently arm kill switch
for state_var in DOCKER_TARGET_STATE_FILE DOCKER_POLICY_STATE_FILE IPV6_POLICY_STATE_FILE K3S_POLICY_STATE_FILE; do
    (
        rm -f "${WG_DATA_DIR}"/tunnelsats* "${KILL_SWITCH_ARMED_STATE_FILE}" \
            "${DOCKER_TARGET_STATE_FILE}" "${DOCKER_POLICY_STATE_FILE}" \
            "${IPV6_POLICY_STATE_FILE}" "${K3S_POLICY_STATE_FILE}"
        source "$1"
        K3S_MODE="false"
        SECURE_MODE="true"
        GUARD_CALLS=0
        wg() { return 1; }
        ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }

        printf '{}\n' > "${!state_var}"
        ensure_reconcile_kill_switch
        [[ "${KILL_SWITCH_ARMED}" == "true" ]]
        [[ "${GUARD_CALLS}" -gt 0 ]]
    )
done

# 5. Active WireGuard interface arms kill switch
(
    rm -f "${WG_DATA_DIR}"/tunnelsats* "${KILL_SWITCH_ARMED_STATE_FILE}" \
        "${DOCKER_TARGET_STATE_FILE}" "${DOCKER_POLICY_STATE_FILE}" \
        "${IPV6_POLICY_STATE_FILE}" "${K3S_POLICY_STATE_FILE}"
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    GUARD_CALLS=0
    wg() { [[ "$1 $2" == "show ${WG_IFACE}" ]]; }
    ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }

    ensure_reconcile_kill_switch
    [[ "${KILL_SWITCH_ARMED}" == "true" ]]
    [[ "${GUARD_CALLS}" -gt 0 ]]
)
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_lightning_config_markers_arm_on_active_directives_and_ignore_comments():
    result = run_bash(
        r'''
# 1. Commented-out Restore lines, semicolon comments, inline comments, and unrelated directives must NOT arm
(
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    GUARD_CALLS=0
    wg() { return 1; }
    ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }

    cat > "${LND_CONFIG_PATH}" <<'EOF'
[Application Options]
alias=tunnelsats.com-fan
# TunnelSats disabled managed: externalhosts=us3.tunnelsats.com:23217
; externalhosts=eu1.tunnelsats.com:23217
   # externalip=10.9.9.9:9735
externalhosts=example.com:9735 # old us3.tunnelsats.com:23217
externalip=10.9.9.90:9735 ; not 10.9.9.9
EOF
    mkdir -p "${CLN_DATA_DIR}/bitcoin"
    cat > "${CLN_DATA_DIR}/bitcoin/config" <<'EOF'
# TunnelSats disabled managed: announce-addr=us3.tunnelsats.com:23217
announce-addr=node.example.org:9735 # us3.tunnelsats.com
EOF

    if lightning_config_has_tunnelsats_markers; then
        exit 1
    fi
    ensure_reconcile_kill_switch
    [[ "${KILL_SWITCH_ARMED}" == "false" ]]
    [[ "${GUARD_CALLS}" == "0" ]]
)

# 2. Active LND markers (case-insensitive tunnelsats.com and 10.9.9.9) arm kill switch
for marker_line in \
    "externalhosts=US3.TUNNELSATS.COM:23217" \
    "tlsextradomain = eu2.tunnelsats.com" \
    "externalip=10.9.9.9:9735"; do
    (
        rm -f "${KILL_SWITCH_ARMED_STATE_FILE}" "${LND_CONFIG_PATH}" "${CLN_DATA_DIR}/config" "${CLN_DATA_DIR}/bitcoin/config"
        source "$1"
        K3S_MODE="false"
        SECURE_MODE="true"
        GUARD_CALLS=0
        wg() { return 1; }
        ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }

        printf '[Application Options]\n%s\n' "${marker_line}" > "${LND_CONFIG_PATH}"
        lightning_config_has_tunnelsats_markers
        ensure_reconcile_kill_switch
        [[ "${KILL_SWITCH_ARMED}" == "true" ]]
        [[ "${GUARD_CALLS}" -gt 0 ]]
    )
done

# 3. Active CLN markers in root and network subdirectory config files arm kill switch
for cln_spec in \
    "${CLN_DATA_DIR}/config|announce-addr=10.9.9.9:9735" \
    "${CLN_DATA_DIR}/bitcoin/config|announce-addr=us3.tunnelsats.com:23217"; do
    cln_path="${cln_spec%%|*}"
    cln_line="${cln_spec#*|}"
    (
        rm -f "${KILL_SWITCH_ARMED_STATE_FILE}" "${LND_CONFIG_PATH}" "${CLN_DATA_DIR}/config" "${CLN_DATA_DIR}/bitcoin/config"
        source "$1"
        K3S_MODE="false"
        SECURE_MODE="true"
        GUARD_CALLS=0
        wg() { return 1; }
        ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }

        mkdir -p "$(dirname "${cln_path}")"
        printf '%s\n' "${cln_line}" > "${cln_path}"
        lightning_config_has_tunnelsats_markers
        ensure_reconcile_kill_switch
        [[ "${KILL_SWITCH_ARMED}" == "true" ]]
        [[ "${GUARD_CALLS}" -gt 0 ]]
    )
done
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_armed_latch_persists_across_config_deletion_and_fails_closed():
    result = run_bash(
        r'''
# Arm from WireGuard config, then delete the config completely.
(
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    wg() { return 1; }
    ensure_source_blackhole_rule() { return 0; }
    printf '[Interface]\nPrivateKey = abc\n' > "${WG_DATA_DIR}/tunnelsats.conf"
    ensure_reconcile_kill_switch
    [[ "${KILL_SWITCH_ARMED}" == "true" ]]
)

rm -f "${WG_DATA_DIR}/tunnelsats.conf"

# Subsequent startup kill switch, periodic reconcile, and SIGTERM cleanup MUST stay fail-closed.
(
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    STATE_FILE="${POLICY_TEST_STATE_FILE}.deleted.state.json"
    GUARD_CALLS=0
    wg() { return 1; }
    ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }
    detect_lightning_container() { return 0; }
    ensure_ipv6_containment() { return 0; }
    ipv6_containment_is_synced() { return 0; }
    ensure_docker_network() { return 0; }
    ensure_container_attached() { return 0; }
    resolve_bridge_name() { return 0; }
    cleanup_dataplane() { return 0; }

    ensure_reconcile_kill_switch
    [[ "${KILL_SWITCH_ARMED}" == "true" ]]
    [[ "${GUARD_CALLS}" == "2" ]]

    GUARD_CALLS=0
    if reconcile_once "periodic"; then
        exit 1
    fi
    [[ "${GUARD_CALLS}" -gt 0 ]]
    jq -e '.kill_switch_armed == true and .rules_synced == false and .last_error == "No WireGuard config found in /data"' "${STATE_FILE}" >/dev/null

    GUARD_CALLS=0
    (
        cleanup
    )
    [[ "$?" == "0" ]]
    # Subshell cannot propagate GUARD_CALLS back, so verify directly via preserve_fail_closed_dataplane too.
    preserve_fail_closed_dataplane "shutdown"
    [[ "${GUARD_CALLS}" -gt 0 ]]
)
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_corrupted_armed_state_or_unreadable_lightning_config_fails_closed():
    result = run_bash(
        r'''
# 1. Corrupted JSON in KILL_SWITCH_ARMED_STATE_FILE fails closed on startup, reconcile, and cleanup
for bad_payload in '{not-json' '{"version":2,"armed":false}' '{"version":1,"armed":"false"}'; do
    (
        printf '%s\n' "${bad_payload}" > "${KILL_SWITCH_ARMED_STATE_FILE}"
        source "$1"
        K3S_MODE="false"
        SECURE_MODE="true"
        STATE_FILE="${POLICY_TEST_STATE_FILE}.corrupt.state.json"
        GUARD_CALLS=0
        wg() { return 1; }
        ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }
        cleanup_dataplane() { return 0; }

        if ensure_reconcile_kill_switch; then
            exit 1
        fi
        [[ "${KILL_SWITCH_ARMED}" == "true" ]]
        [[ "${GUARD_CALLS}" == "2" ]]

        GUARD_CALLS=0
        KILL_SWITCH_ARMED="false"
        KILL_SWITCH_ARMED_STATE_LOADED="false"
        if reconcile_once "periodic"; then
            exit 1
        fi
        [[ "${GUARD_CALLS}" -gt 0 ]]
        jq -e '.kill_switch_armed == true and .rules_synced == false' "${STATE_FILE}" >/dev/null

        set +e
        (
            KILL_SWITCH_ARMED="false"
            KILL_SWITCH_ARMED_STATE_LOADED="false"
            cleanup
        )
        cleanup_rc=$?
        set -e
        [[ "${cleanup_rc}" -ne 0 ]]
    )
done

# 2. Unreadable existing Lightning config fails closed (return 2 -> armed + error)
(
    rm -f "${KILL_SWITCH_ARMED_STATE_FILE}" "${LND_CONFIG_PATH}"
    mkdir -p "${LND_CONFIG_PATH}"
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    GUARD_CALLS=0
    wg() { return 1; }
    ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }

    rc=0
    lightning_config_has_tunnelsats_markers || rc=$?
    [[ "${rc}" == "2" ]]

    if ensure_reconcile_kill_switch; then
        exit 1
    fi
    [[ "${KILL_SWITCH_ARMED}" == "true" ]]
    [[ "${GUARD_CALLS}" == "2" ]]
)
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_decommission_disarms_latch_and_takes_precedence_over_leftover_config():
    result = run_bash(
        r'''
printf '[Interface]\nPrivateKey = abc\n' > "${WG_DATA_DIR}/tunnelsats.conf"

# 1. Rollback check: if persist_kill_switch_armed_state fails during decommission, both flags roll back
(
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    STATE_FILE="${POLICY_TEST_STATE_FILE}.decomm_rb.state.json"
    KILL_SWITCH_ARMED="true"
    persist_kill_switch_armed_state
    iptables() { return 0; }
    ip6tables() { return 0; }
    ip() { return 0; }
    wg() { return 1; }
    cleanup_dataplane() { return 0; }
    persist_kill_switch_armed_state() {
        LAST_ERROR="Simulated armed state write failure"
        return 1
    }

    if decommission_dataplane; then
        exit 1
    fi
    [[ "${DECOMMISSIONED}" == "false" ]]
    [[ "${KILL_SWITCH_ARMED}" == "true" ]]
    jq -e '.decommissioned == false' "${DECOMMISSION_STATE_FILE}" >/dev/null
    jq -e '.armed == true' "${KILL_SWITCH_ARMED_STATE_FILE}" >/dev/null
)

# 2. Successful decommission sets DECOMMISSIONED=true AND KILL_SWITCH_ARMED=false
(
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    STATE_FILE="${POLICY_TEST_STATE_FILE}.decomm_ok.state.json"
    KILL_SWITCH_ARMED="true"
    persist_kill_switch_armed_state
    iptables() { return 0; }
    ip6tables() { return 0; }
    ip() { return 0; }
    wg() { return 1; }
    cleanup_dataplane() { return 0; }

    decommission_dataplane
    [[ "${DECOMMISSIONED}" == "true" ]]
    [[ "${KILL_SWITCH_ARMED}" == "false" ]]
    jq -e '.version == 1 and .decommissioned == true' "${DECOMMISSION_STATE_FILE}" >/dev/null
    jq -e '.version == 1 and .armed == false' "${KILL_SWITCH_ARMED_STATE_FILE}" >/dev/null
    jq -e '.decommissioned == true and .kill_switch_armed == false' "${STATE_FILE}" >/dev/null
)

# 3. Leftover tunnelsats.conf must NOT re-arm while DECOMMISSIONED=true across startup/periodic/cleanup
(
    source "$1"
    K3S_MODE="false"
    SECURE_MODE="true"
    STATE_FILE="${POLICY_TEST_STATE_FILE}.decomm_stay.state.json"
    GUARD_CALLS=0
    CLEANUP_CALLS=0
    wg() { return 1; }
    ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }
    cleanup_dataplane() { CLEANUP_CALLS=$((CLEANUP_CALLS + 1)); return 0; }
    detect_lightning_container() { return 1; }

    ensure_reconcile_kill_switch
    [[ "${DECOMMISSIONED}" == "true" ]]
    [[ "${KILL_SWITCH_ARMED}" == "false" ]]
    [[ "${GUARD_CALLS}" == "0" ]]

    reconcile_once "startup"
    reconcile_once "periodic"
    [[ "${KILL_SWITCH_ARMED}" == "false" ]]
    [[ "${GUARD_CALLS}" == "0" ]]

    # Explicit manual reconcile clears DECOMMISSIONED, detects tunnelsats.conf, and re-arms!
    if reconcile_once "manual"; then
        exit 1
    fi
    [[ "${DECOMMISSIONED}" == "false" ]]
    [[ "${KILL_SWITCH_ARMED}" == "true" ]]
    [[ "${GUARD_CALLS}" -gt 0 ]]
    jq -e '.armed == true' "${KILL_SWITCH_ARMED_STATE_FILE}" >/dev/null
)
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_failed_armed_state_persist_retries_until_durable_for_k3s_watcher():
    result = run_bash(
        r'''
source "$1"
K3S_MODE="true"
SECURE_MODE="false"

# Simulate post-decommission disk state (armed: false on disk, DECOMMISSIONED cleared)
printf '{"version":1,"armed":false}\n' > "${KILL_SWITCH_ARMED_STATE_FILE}"
printf '{"version":1,"decommissioned":false}\n' > "${DECOMMISSION_STATE_FILE}"
printf '[Interface]\nPrivateKey = reactivate\n' > "${WG_DATA_DIR}/tunnelsats.conf"

PERSIST_ATTEMPTS=0
FAIL_PERSIST="true"
orig_persist="$(declare -f persist_kill_switch_armed_state)"
eval "${orig_persist/persist_kill_switch_armed_state ()/_real_persist_kill_switch_armed_state ()}"

persist_kill_switch_armed_state() {
    PERSIST_ATTEMPTS=$((PERSIST_ATTEMPTS + 1))
    if [ "${FAIL_PERSIST}" = "true" ]; then
        LAST_ERROR="Simulated disk failure writing armed state"
        return 1
    fi
    _real_persist_kill_switch_armed_state
}

# Attempt 1 fails to persist: must stay fail-closed in memory AND leave disk untouched.
if evaluate_kill_switch_arming; then
    exit 1
fi
[[ "${KILL_SWITCH_ARMED}" == "true" ]]
[[ "${KILL_SWITCH_ARMED_PERSISTED}" == "false" ]]
[[ "${PERSIST_ATTEMPTS}" == "1" ]]
jq -e '.armed == false' "${KILL_SWITCH_ARMED_STATE_FILE}" >/dev/null

# Attempt 2 while disk is still failing MUST retry persist and MUST NOT succeed
# (otherwise k3s_pod_watch_loop would reload armed:false from disk and sleep).
if evaluate_kill_switch_arming; then
    exit 1
fi
[[ "${KILL_SWITCH_ARMED}" == "true" ]]
[[ "${KILL_SWITCH_ARMED_PERSISTED}" == "false" ]]
[[ "${PERSIST_ATTEMPTS}" == "2" ]]
jq -e '.armed == false' "${KILL_SWITCH_ARMED_STATE_FILE}" >/dev/null

# Attempt 3 after disk recovers MUST write armed:true and mark persisted.
FAIL_PERSIST="false"
evaluate_kill_switch_arming
[[ "${KILL_SWITCH_ARMED}" == "true" ]]
[[ "${KILL_SWITCH_ARMED_PERSISTED}" == "true" ]]
[[ "${PERSIST_ATTEMPTS}" == "3" ]]
jq -e '.version == 1 and .armed == true' "${KILL_SWITCH_ARMED_STATE_FILE}" >/dev/null

# Attempt 4 now sees persisted=true and does not rewrite disk unnecessarily.
evaluate_kill_switch_arming
[[ "${PERSIST_ATTEMPTS}" == "3" ]]
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_k3s_startup_latch_error_after_reboot_installs_selector_and_subnet_containment():
    result = run_bash(
        r'''
source "$1"
K3S_MODE="true"
SECURE_MODE="false"
LND_K8S_NAMESPACE="lightning"
LND_K8S_POD_SELECTOR="app=lnd"
K3S_POD_API_QUERY_OK="false"

# Prior-boot persisted k3s state (boot_id does not match current host boot, so
# load_managed_k3s_policy_state clears MANAGED_K3S_TARGET_IP).
printf '{"version":1,"boot_id":"stale-boot-id","target_ip":"10.42.1.7","target_ipv6_addresses":[],"target_impl":"lnd","pod_name":"lnd-0","pod_namespace":"lightning","pod_selector":"app=lnd","decommissioned":false}\n' \
    > "${K3S_POLICY_STATE_FILE}"

# Malformed armed-state latch triggers arm_rc != 0 during startup.
printf '{corrupt-json\n' > "${KILL_SWITCH_ARMED_STATE_FILE}"

NETPOL_CALLS=0
QUARANTINE_CALLS=0
ensure_k3s_emergency_network_policy() {
    NETPOL_CALLS=$((NETPOL_CALLS + 1))
    return 0
}
ensure_k3s_subnet_quarantine() {
    QUARANTINE_CALLS=$((QUARANTINE_CALLS + 1))
    return 0
}

if ensure_reconcile_kill_switch; then
    exit 1
fi
[[ -z "${MANAGED_K3S_TARGET_IP}" ]]
[[ "${NETPOL_CALLS}" -ge 1 ]]
[[ "${QUARANTINE_CALLS}" -ge 1 ]]
[[ "${LAST_ERROR}" == *"malformed"* ]]
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_cln_include_directives_detect_markers_and_fail_closed_on_unresolvable_includes():
    result = run_bash(
        r'''
source "$1"

# 1. Space-separated relative include pointing to TunnelSats announce-addr -> marker found (0)
mkdir -p "${CLN_DATA_DIR}/bitcoin/extra"
printf 'alias=my-node\ninclude tunnelsats.conf\n' > "${CLN_DATA_DIR}/bitcoin/config"
printf 'announce-addr=us3.tunnelsats.com:23217\n' > "${CLN_DATA_DIR}/bitcoin/tunnelsats.conf"
lightning_config_has_tunnelsats_markers

# 2. Nested '=' include syntax with quotes -> marker found (0)
rm -f "${CLN_DATA_DIR}/bitcoin/tunnelsats.conf"
printf 'include="extra/nested.conf"\n' > "${CLN_DATA_DIR}/bitcoin/config"
printf 'include=deep.conf\n' > "${CLN_DATA_DIR}/bitcoin/extra/nested.conf"
printf 'announce-addr=10.9.9.9:9735\n' > "${CLN_DATA_DIR}/bitcoin/extra/deep.conf"
lightning_config_has_tunnelsats_markers

# 3. Clean include + cycle (config -> safe.conf -> config) + commented include -> no markers (1)
printf '# include tunnelsats.conf\ninclude safe.conf\n' > "${CLN_DATA_DIR}/bitcoin/config"
printf 'alias=clean-node\ninclude config\n' > "${CLN_DATA_DIR}/bitcoin/safe.conf"
rc=0
lightning_config_has_tunnelsats_markers || rc=$?
[[ "${rc}" -eq 1 ]]

# 4. Missing included file -> fail closed (2)
printf 'include does-not-exist.conf\n' > "${CLN_DATA_DIR}/bitcoin/config"
rc=0
lightning_config_has_tunnelsats_markers || rc=$?
[[ "${rc}" -eq 2 ]]

# 5. Absolute container path outside mounted CLN_DATA_DIR -> fail closed (2)
printf 'include /root/.lightning/tunnelsats.conf\n' > "${CLN_DATA_DIR}/bitcoin/config"
rc=0
lightning_config_has_tunnelsats_markers || rc=$?
[[ "${rc}" -eq 2 ]]

# 6. Relative path escaping CLN_DATA_DIR -> fail closed (2)
printf 'alias=outside\n' > "${CLN_DATA_DIR}/../outside.conf"
printf 'include ../../outside.conf\n' > "${CLN_DATA_DIR}/bitcoin/config"
rc=0
lightning_config_has_tunnelsats_markers || rc=$?
[[ "${rc}" -eq 2 ]]

# 7. Verify unresolvable include causes reconcile_once to fail closed (not standby)
K3S_MODE="false"
SECURE_MODE="true"
GUARD_CALLS=0
wg() { return 1; }
ensure_source_blackhole_rule() { GUARD_CALLS=$((GUARD_CALLS + 1)); return 0; }
cleanup_dataplane() { return 0; }
if reconcile_once "startup"; then
    exit 1
fi
[[ "${KILL_SWITCH_ARMED}" == "true" ]]
[[ "${GUARD_CALLS}" -ge 2 ]]
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_k3s_runtime_arming_error_and_api_exit_from_standby_install_pre_discovery_containment():
    result = run_bash(
        r'''
source "$1"
K3S_MODE="true"
SECURE_MODE="false"
LND_K8S_NAMESPACE="lightning"
LND_K8S_POD_SELECTOR="app=lnd"
DOCKER_TARGET_IP="10.9.9.9"
MANAGED_K3S_TARGET_IP=""
K3S_CANDIDATE_POD_IPS=""
K3S_UNSEEN_REPLACEMENT_PENDING="false"
K3S_POD_API_QUERY_OK="false"

NETPOL_CALLS=0
QUARANTINE_CALLS=0
QUARANTINE_HINT="unset"
PRESERVE_CALLS=0

ensure_k3s_emergency_network_policy() {
    NETPOL_CALLS=$((NETPOL_CALLS + 1))
    return 0
}
ensure_k3s_subnet_quarantine() {
    QUARANTINE_CALLS=$((QUARANTINE_CALLS + 1))
    QUARANTINE_HINT="${1:-}"
    return 0
}
wg() { return 1; }

# 1. Start cleanly in standby
reconcile_once "startup"
[[ "${KILL_SWITCH_ARMED}" == "false" ]]
[[ "${NETPOL_CALLS}" == "0" ]]
[[ "${QUARANTINE_CALLS}" == "0" ]]

# 2. Runtime arming failure in K3S_MODE=true from standby (malformed latch)
#    must install selector NetworkPolicy + pod-CIDR quarantine and filter 10.9.9.9.
printf '{corrupt-json\n' > "${KILL_SWITCH_ARMED_STATE_FILE}"
if reconcile_once "periodic"; then
    exit 1
fi
[[ "${KILL_SWITCH_ARMED}" == "true" ]]
[[ "${NETPOL_CALLS}" -ge 1 ]]
[[ "${QUARANTINE_CALLS}" -ge 1 ]]
[[ "${QUARANTINE_HINT}" == "" ]]
jq -e '.kill_switch_armed == true and (.last_error | contains("malformed"))' "${STATE_FILE}" >/dev/null

# 3. Unexpected API_PID exit in main_loop under K3S_MODE=true must call
#    preserve_fail_closed_dataplane before exiting 1.
(
    preserve_fail_closed_dataplane() {
        printf 'preserved\n' > "${POLICY_TEST_STATE_FILE}.api_exit_preserved"
        return 0
    }
    API_PID=999999
    kill() { return 1; }
    main_loop
) && exit 1
[[ -f "${POLICY_TEST_STATE_FILE}.api_exit_preserved" ]]
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_lightning_config_scan_error_overwrites_stale_standby_last_error():
    result = run_bash(
        r'''
source "$1"
K3S_MODE="false"
SECURE_MODE="true"
wg() { return 1; }
ensure_source_blackhole_rule() { return 0; }
cleanup_dataplane() { return 0; }

# 1. Standby sets LAST_ERROR="No WireGuard config found in /data"
reconcile_once "startup"
[[ "${LAST_ERROR}" == "No WireGuard config found in /data" ]]

# 2. Directory at LND_CONFIG_PATH must overwrite stale standby LAST_ERROR
mkdir -p "${LND_CONFIG_PATH}"
if reconcile_once "periodic"; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"Failed to inspect Lightning config"* ]]
[[ "${LAST_ERROR}" != "No WireGuard config found in /data" ]]
jq -e '.last_error | contains("Failed to inspect Lightning config")' "${STATE_FILE}" >/dev/null

# 3. Reset to standby, then directory at CLN config must also overwrite stale LAST_ERROR
rmdir "${LND_CONFIG_PATH}"
KILL_SWITCH_ARMED="false"
KILL_SWITCH_ARMED_PERSISTED="false"
KILL_SWITCH_ARMED_STATE_LOADED="false"
rm -f "${KILL_SWITCH_ARMED_STATE_FILE}"
reconcile_once "startup"
[[ "${LAST_ERROR}" == "No WireGuard config found in /data" ]]

mkdir -p "${CLN_DATA_DIR}/bitcoin/config"
if reconcile_once "periodic"; then
    exit 1
fi
[[ "${LAST_ERROR}" == *"Failed to inspect CLN config"* ]]
[[ "${LAST_ERROR}" != "No WireGuard config found in /data" ]]
jq -e '.last_error | contains("Failed to inspect CLN config")' "${STATE_FILE}" >/dev/null
''',
        armed=False,
    )
    assert result.returncode == 0, result.stderr


def test_k3s_preserve_fail_closed_retains_kernel_quarantine_when_no_pod_ip_and_cni_unenforced():
    result = run_bash(
        r'''
source "$1"
K3S_MODE="true"
SECURE_MODE="false"
LND_K8S_NAMESPACE="lightning"
LND_K8S_POD_SELECTOR="app=lnd"
DOCKER_TARGET_IP="10.9.9.9"
MANAGED_K3S_TARGET_IP=""
K3S_SHUTDOWN_NETPOL_ATTEMPTS=2
K3S_SHUTDOWN_RETRY_INTERVAL=0
cleanup_dataplane() { return 0; }
ensure_k3s_ipv6_subnet_quarantine() { return 0; }
remove_k3s_ipv6_subnet_quarantine() { return 0; }

# 1. Unenforced CNI + no target pod IP + NetworkPolicy succeeds on retry 2:
#    kernel subnet quarantine MUST be installed and MUST NOT be removed on retry.
K3S_CNI_ENFORCES_NETWORK_POLICY="false"
QUARANTINE_CALLS=0
UNQUARANTINE_CALLS=0
NETPOL_ATTEMPTS=0
ensure_k3s_subnet_quarantine() { QUARANTINE_CALLS=$((QUARANTINE_CALLS + 1)); return 0; }
remove_k3s_subnet_quarantine() { UNQUARANTINE_CALLS=$((UNQUARANTINE_CALLS + 1)); return 0; }
ensure_k3s_emergency_network_policy() {
    NETPOL_ATTEMPTS=$((NETPOL_ATTEMPTS + 1))
    [[ "${NETPOL_ATTEMPTS}" -ge 2 ]]
}

preserve_fail_closed_dataplane "api-crash"
[[ "${QUARANTINE_CALLS}" -ge 1 ]]
[[ "${UNQUARANTINE_CALLS}" == "0" ]]
[[ "${NETPOL_ATTEMPTS}" == "2" ]]

# Also verify routine shutdown retry with no target IP & unenforced CNI never removes quarantine.
QUARANTINE_CALLS=0
UNQUARANTINE_CALLS=0
NETPOL_ATTEMPTS=0
preserve_fail_closed_dataplane "shutdown"
[[ "${QUARANTINE_CALLS}" -ge 1 ]]
[[ "${UNQUARANTINE_CALLS}" == "0" ]]
[[ "${NETPOL_ATTEMPTS}" == "2" ]]

# 2. Unenforced CNI + no target pod IP + API crash + NetworkPolicy succeeds on attempt 1:
#    kernel subnet quarantine MUST still be installed.
QUARANTINE_CALLS=0
UNQUARANTINE_CALLS=0
NETPOL_ATTEMPTS=0
ensure_k3s_emergency_network_policy() { NETPOL_ATTEMPTS=$((NETPOL_ATTEMPTS + 1)); return 0; }

preserve_fail_closed_dataplane "api-crash"
[[ "${QUARANTINE_CALLS}" -ge 1 ]]
[[ "${UNQUARANTINE_CALLS}" == "0" ]]
[[ "${NETPOL_ATTEMPTS}" == "1" ]]

# 3. Enforcing CNI + no target pod IP + API crash + NetworkPolicy succeeds on retry 2:
#    temporary kernel quarantine during retry IS lifted once enforcing policy succeeds.
K3S_CNI_ENFORCES_NETWORK_POLICY="true"
QUARANTINE_CALLS=0
UNQUARANTINE_CALLS=0
NETPOL_ATTEMPTS=0
ensure_k3s_emergency_network_policy() {
    NETPOL_ATTEMPTS=$((NETPOL_ATTEMPTS + 1))
    [[ "${NETPOL_ATTEMPTS}" -ge 2 ]]
}

preserve_fail_closed_dataplane "api-crash"
[[ "${QUARANTINE_CALLS}" == "1" ]]
[[ "${UNQUARANTINE_CALLS}" == "1" ]]
[[ "${NETPOL_ATTEMPTS}" == "2" ]]
''',
        armed=True,
    )
    assert result.returncode == 0, result.stderr


def test_remove_tagged_iptables_rules_suppresses_stderr_on_nftables_mangle_error():
    result = run_bash(
        r'''
source "$1"

iptables() {
    if [[ "$1 $2 $3" == "-t mangle -S" ]]; then
        printf "iptables v1.8.11 (nf_tables): table 'mangle' is incompatible, use 'nft' tool.\n" >&2
        return 4
    fi
    return 0
}

err_file="${POLICY_TEST_STATE_FILE}.stderr"
remove_tagged_iptables_rules mangle PREROUTING "tunnelsats-conn-restore" 2>"${err_file}"
[[ "${IPTABLES_RULES_REMOVED}" == "0" ]]
[[ ! -s "${err_file}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_secure_mode_nat_reconcile_and_sync_succeed_without_mangle_table_and_clean_legacy_rules():
    result = run_bash(
        r'''
source "$1"

# 1. Native nftables mangle incompatibility in SECURE_MODE=true must not fail
#    ensure_nat_forward_rules or ipv4_rules_are_synced and must produce zero stderr noise.
K3S_MODE="false"
SECURE_MODE="true"
DOCKER_TARGET_IP="10.21.21.9"
FORWARDING_PORT="19735"
LN_TARGET_PORT="9735"
WG_IFACE="tunnelsatsv2"
MANGLE_MUTATIONS=0
K3S_DNS_CALLS=0

ensure_k3s_dns_protection() { K3S_DNS_CALLS=$((K3S_DNS_CALLS + 1)); return 0; }
fail_closed_policy_prerequisites_are_synced() { return 0; }
get_target_subnet() { printf '10.21.21.0/24\n'; }
ip() {
    if [[ "$*" == "rule show pref 32762" ]]; then
        printf '32762:\tfrom 10.21.21.96 blackhole\n'
        return 0
    fi
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main\n'
        printf '32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main\n'
        printf '32500:\tfrom 10.21.21.9 ipproto tcp sport 10009 lookup main\n'
        return 0
    fi
    if [[ "$*" == "rule show" ]]; then
        printf '32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main\n'
        printf '32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main\n'
        printf '32500:\tfrom 10.21.21.9 ipproto tcp sport 10009 lookup main\n'
        printf '32764:\tfrom 10.21.21.9 lookup 51820\n'
        return 0
    fi
    return 0
}
iptables() {
    if [[ "$1 $2" == "-t mangle" ]]; then
        if [[ "$3" == "-S" ]]; then
            printf "iptables v1.8.11 (nf_tables): table 'mangle' is incompatible, use 'nft' tool.\n" >&2
            return 4
        fi
        MANGLE_MUTATIONS=$((MANGLE_MUTATIONS + 1))
        return 99
    fi
    if [[ "$*" == "-S FORWARD" ]]; then
        printf '%s\n' \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 8080 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 10009 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment tunnelsats-forward-in -j ACCEPT" \
            "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -p tcp --dport 9735 -m conntrack --ctstate NEW -m comment --comment tunnelsats-forward-in -j ACCEPT"
        return 0
    fi
    if [[ "$*" == "-t nat -S PREROUTING" ]]; then
        printf '%s\n' \
            "-A PREROUTING -i tunnelsatsv2 -p tcp --dport 19735 -m comment --comment tunnelsats-dnat -j DNAT --to-destination 10.21.21.9:9735" \
            "-A PREROUTING -i tunnelsatsv2 -p tcp --dport 9735 -m comment --comment tunnelsats-dnat -j DNAT --to-destination 10.21.21.9:9735"
        return 0
    fi
    if [[ "$*" == "-t nat -S POSTROUTING" ]]; then
        printf '%s\n' "-A POSTROUTING -s 10.21.21.9 -o tunnelsatsv2 -m comment --comment tunnelsats-masq -j MASQUERADE"
        return 0
    fi
    return 0
}

err_file="${POLICY_TEST_STATE_FILE}.secure.stderr"
ensure_nat_forward_rules 2>"${err_file}"
[[ "$(cat "${err_file}")" != *"incompatible"* ]]
[[ "$(cat "${err_file}")" != *"nf_tables"* ]]
[[ "${MANGLE_MUTATIONS}" == "0" ]]
[[ "${K3S_DNS_CALLS}" == "0" ]]

ipv4_rules_are_synced 2>"${err_file}"
[[ ! -s "${err_file}" ]]
[[ "${MANGLE_MUTATIONS}" == "0" ]]

# 2. Legacy CONNMARK mangle rules present during upgrade in SECURE_MODE=true are cleaned up
#    while leaving k3s non-target 0xca6d mangle rules untouched.
DELETED_MANGLE=""
iptables() {
    if [[ "$*" == "-t mangle -S PREROUTING" ]]; then
        printf '%s\n' \
            "-A PREROUTING ! -i tunnelsatsv2 -s 10.21.21.9 -m comment --comment tunnelsats-conn-restore -j CONNMARK --restore-mark --mask 0xca6c" \
            "-A PREROUTING -s 10.42.0.5 -m comment --comment tunnelsats-k3s-non-target -j MARK --set-xmark 0xca6d/0xffffffff"
        return 0
    fi
    if [[ "$*" == "-t mangle -S FORWARD" ]]; then
        printf '%s\n' \
            "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -m comment --comment tunnelsats-conn-save -j CONNMARK --set-mark 0xca6c/0xca6c" \
            "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -m comment --comment tunnelsats-wg-mark -j MARK --set-mark 0xca6c"
        return 0
    fi
    if [[ "${1:-} ${2:-} ${3:-}" == "-t mangle -D" ]]; then
        DELETED_MANGLE+="$*"$'\n'
        return 0
    fi
    if [[ "${1:-} ${2:-}" == "-t mangle" ]]; then
        MANGLE_MUTATIONS=$((MANGLE_MUTATIONS + 1))
        return 99
    fi
    if [[ "$*" == "-S FORWARD" ]]; then
        printf '%s\n' \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 8080 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 10009 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment tunnelsats-forward-in -j ACCEPT" \
            "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -p tcp --dport 9735 -m conntrack --ctstate NEW -m comment --comment tunnelsats-forward-in -j ACCEPT"
        return 0
    fi
    if [[ "$*" == "-t nat -S PREROUTING" ]]; then
        printf '%s\n' \
            "-A PREROUTING -i tunnelsatsv2 -p tcp --dport 19735 -m comment --comment tunnelsats-dnat -j DNAT --to-destination 10.21.21.9:9735" \
            "-A PREROUTING -i tunnelsatsv2 -p tcp --dport 9735 -m comment --comment tunnelsats-dnat -j DNAT --to-destination 10.21.21.9:9735"
        return 0
    fi
    if [[ "$*" == "-t nat -S POSTROUTING" ]]; then
        printf '%s\n' "-A POSTROUTING -s 10.21.21.9 -o tunnelsatsv2 -m comment --comment tunnelsats-masq -j MASQUERADE"
        return 0
    fi
    return 0
}

ensure_nat_forward_rules
[[ "${NAT_CHANGED}" == "1" ]]
[[ "${MANGLE_MUTATIONS}" == "0" ]]
[[ "${DELETED_MANGLE}" == *"tunnelsats-conn-restore"* ]]
[[ "${DELETED_MANGLE}" == *"tunnelsats-conn-save"* ]]
[[ "${DELETED_MANGLE}" == *"tunnelsats-wg-mark"* ]]
[[ "${DELETED_MANGLE}" != *"tunnelsats-k3s-non-target"* ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_docker_api_applies_bounded_timeouts_noproxy_and_socket_fast_fail():
    result = run_bash(
        r'''
source "$1"

[[ "${DOCKER_API_CONNECT_TIMEOUT}" == "5" ]]
[[ "${DOCKER_API_MAX_TIME}" == "10" ]]

CURL_CALLS_FILE="${POLICY_TEST_STATE_FILE}.curl_calls"
: > "${CURL_CALLS_FILE}"
curl() {
    printf '%s\n' "$*" >> "${CURL_CALLS_FILE}"
    printf 'HTTPSTATUS:200'
    return 0
}

# 1. Missing socket fast-fails without invoking curl
DOCKER_SOCK="${POLICY_TEST_STATE_FILE}.missing.sock"
if docker_api GET /version; then exit 1; fi
out=""
rc=0
out="$(docker_api_with_code GET /version)" || rc=$?
[[ "${rc}" -ne 0 ]]
[[ "${out}" == "HTTPSTATUS:000" ]]
[[ ! -s "${CURL_CALLS_FILE}" ]]

# 2. Existing socket passes --noproxy *, --connect-timeout, and --max-time
DOCKER_SOCK="${POLICY_TEST_STATE_FILE}.live.sock"
python3 -c 'import socket, sys; s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1])' "${DOCKER_SOCK}"

DOCKER_API_CONNECT_TIMEOUT=3
DOCKER_API_MAX_TIME=7
docker_api GET /version >/dev/null
docker_api POST /networks/create '{"Name":"test"}' >/dev/null
docker_api_with_code GET /networks/docker-tunnelsats >/dev/null
docker_api_with_code POST /networks/docker-tunnelsats/disconnect '{"Container":"abc"}' >/dev/null

line_count="$(wc -l < "${CURL_CALLS_FILE}")"
[[ "${line_count}" == "4" ]]
while IFS= read -r line; do
    [[ "${line}" == *"--noproxy *"* ]]
    [[ "${line}" == *"--connect-timeout 3"* ]]
    [[ "${line}" == *"--max-time 7"* ]]
done < "${CURL_CALLS_FILE}"

# 3. resolve_svc_ip uses timeout 5 getent hosts when timeout is available
TIMEOUT_CALLS_FILE="${POLICY_TEST_STATE_FILE}.timeout_calls"
: > "${TIMEOUT_CALLS_FILE}"
timeout() {
    printf '%s\n' "$*" >> "${TIMEOUT_CALLS_FILE}"
    printf '10.43.0.10 lnd.default.svc.cluster.local\n'
    return 0
}
ip_out="$(resolve_svc_ip "lnd.default.svc.cluster.local" "lnd")"
[[ "${ip_out}" == "10.43.0.10" ]]
[[ "$(cat "${TIMEOUT_CALLS_FILE}")" == *"5 getent hosts lnd.default.svc.cluster.local"* ]]

# 4. resolve_svc_ip falls back gracefully when timeout is unavailable
unset -f timeout
command() {
    if [[ "$1" == "-v" && "$2" == "timeout" ]]; then
        return 1
    fi
    builtin command "$@"
}
getent() {
    [[ "$1" == "hosts" ]]
    printf '10.43.0.11 lnd.default.svc.cluster.local\n'
    return 0
}
ip_out="$(resolve_svc_ip "lnd.default.svc.cluster.local" "lnd")"
[[ "${ip_out}" == "10.43.0.11" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_reconcile_kill_switch_is_clear_enforced_after_release_and_mode_aware():
    result = run_bash(
        r'''
source "$1"

[[ "${ALLOW_RECONCILE_KILL_SWITCH_DURING_SYNC}" == "false" ]]

# 1. Secure Mode: inactive candidate at pref 32762 is allowed; active target at pref 32762 fails.
K3S_MODE="false"
SECURE_MODE="true"
DOCKER_TARGET_IP="10.21.21.9"
UMBREL_LND_IP="10.21.21.9"
UMBREL_CLN_IP="10.21.21.96"
FORWARDING_PORT="19735"
LN_TARGET_PORT="9735"
KS_RULES=$'32762:\tfrom 10.21.21.96 blackhole'

fail_closed_policy_prerequisites_are_synced() { return 0; }
get_target_subnet() { printf '10.21.21.0/24\n'; }
iptables() {
    if [[ "$*" == "-S FORWARD" ]]; then
        printf '%s\n' \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 8080 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 10009 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment tunnelsats-forward-in -j ACCEPT" \
            "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -p tcp --dport 9735 -m conntrack --ctstate NEW -m comment --comment tunnelsats-forward-in -j ACCEPT"
        return 0
    fi
    return 0
}
ip() {
    if [[ "$*" == "rule show pref 32762" ]]; then
        printf '%s\n' "${KS_RULES}"
        return 0
    fi
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main\n'
        printf '32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main\n'
        printf '32500:\tfrom 10.21.21.9 ipproto tcp sport 10009 lookup main\n'
        return 0
    fi
    if [[ "$*" == "rule show" ]]; then
        printf '32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main\n'
        printf '32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main\n'
        printf '32500:\tfrom 10.21.21.9 ipproto tcp sport 10009 lookup main\n'
        printf '32764:\tfrom 10.21.21.9 lookup 51820\n'
        return 0
    fi
    return 0
}

reconcile_kill_switch_is_clear
ipv4_rules_are_synced

KS_RULES=$'32762:\tfrom 10.21.21.9 blackhole\n32762:\tfrom 10.21.21.96 blackhole'
if reconcile_kill_switch_is_clear; then exit 1; fi
if ipv4_rules_are_synced; then exit 1; fi

ALLOW_RECONCILE_KILL_SWITCH_DURING_SYNC="true"
ipv4_rules_are_synced
ALLOW_RECONCILE_KILL_SWITCH_DURING_SYNC="false"

# 2. Standard Mode: checks subnet, target IP, TARGET_IPV4_ENDPOINTS, MANAGED_DOCKER_IPV4_ENDPOINTS
SECURE_MODE="false"
DOCKER_NETWORK_SUBNET="10.9.9.0/25"
DOCKER_TARGET_IP="10.9.9.9"
TARGET_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.0.9|10.21.0.0/16|10.21.0.1|0|0")
MANAGED_DOCKER_IPV4_ENDPOINTS=("10.22.0.9|10.22.0.0/16|10.22.0.1|0|0")

KS_RULES=""
reconcile_kill_switch_is_clear

KS_RULES=$'32762:\tfrom 10.9.9.0/25 blackhole'
if reconcile_kill_switch_is_clear; then exit 1; fi

KS_RULES=$'32762:\tfrom 10.9.9.9 blackhole'
if reconcile_kill_switch_is_clear; then exit 1; fi

KS_RULES=$'32762:\tfrom 10.21.0.9 blackhole'
if reconcile_kill_switch_is_clear; then exit 1; fi

KS_RULES=$'32762:\tfrom 10.22.0.9 blackhole'
if reconcile_kill_switch_is_clear; then exit 1; fi

# 3. k3s mode ignores pref 32762
K3S_MODE="true"
reconcile_kill_switch_is_clear

# 4. reconcile_once wraps ONLY pre-release rules_are_synced with ALLOW=true,
#    and fails closed if pref 32762 remains after remove_reconcile_kill_switch.
K3S_MODE="false"
SECURE_MODE="true"
DOCKER_TARGET_IP="10.21.21.9"
ALLOW_FLAGS=""
VERIFY_SEQ=0

ensure_source_blackhole_rule() { return 0; }
detect_lightning_container() {
    DOCKER_TARGET_IP="10.21.21.9"
    TARGET_CONTAINER_NAME="lightning_lnd_1"
    TARGET_IMPL="lnd"
    LN_TARGET_PORT="9735"
    return 0
}
ensure_ipv6_containment() { return 0; }
ipv6_containment_is_synced() { return 0; }
ensure_docker_network() { return 0; }
ensure_container_attached() { return 0; }
resolve_bridge_name() { return 0; }
ensure_wg_up() { FORWARDING_PORT="19735"; return 0; }
wireguard_handshake_is_fresh() { return 0; }
ensure_policy_routing() { POLICY_CHANGED="0"; return 0; }
ensure_nat_forward_rules() { NAT_CHANGED="0"; return 0; }
remove_reconcile_kill_switch() { return 0; }
cleanup_dataplane() { return 0; }
write_state() { return 0; }

KS_RULES=$'32762:\tfrom 10.21.21.9 blackhole'
rules_are_synced() {
    VERIFY_SEQ=$((VERIFY_SEQ + 1))
    ALLOW_FLAGS+="${ALLOW_RECONCILE_KILL_SWITCH_DURING_SYNC};"
    ipv4_rules_are_synced
}

if reconcile_once "manual"; then exit 1; fi
[[ "${VERIFY_SEQ}" == "2" ]]
[[ "${ALLOW_FLAGS}" == "true;false;" ]]
[[ "${RULES_SYNCED}" == "false" ]]
[[ "${LAST_ERROR}" == *"failed verification after kill-switch release"* ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_run_reconcile_with_watchdog_propagates_globals_and_kills_hung_worker_without_collateral_damage():
    result = run_bash(
        r'''
source "$1"

# 1. Normal completion propagates scalar and array globals and leaves no orphan sleep timer.
K3S_MODE="false"
SECURE_MODE="false"
RECONCILE_CYCLE_TIMEOUT=30

reconcile_once() {
    RULES_SYNCED="true"
    IPV4_RULES_SYNCED="true"
    IPV6_RULES_SYNCED="true"
    LAST_RECONCILE_EPOCH=1700000123
    TARGET_CONTAINER_NAME="lightning_lnd_1"
    TARGET_CONTAINER_ID="cid-123"
    TARGET_IMPL="lnd"
    FORWARDING_PORT="19735"
    BRIDGE_NAME="br-abcdef012345"
    LAST_SYNCED_WG_CFG_SIG="/data/tunnelsats.conf|deadbeef"
    TARGET_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.0.9|10.21.0.0/16|10.21.0.1|0|0")
    TARGET_IPV6_ADDRESSES=("2001:db8::9")
    LAST_ERROR=""
    return 0
}

run_reconcile_with_watchdog "periodic"
[[ "${RULES_SYNCED}" == "true" ]]
[[ "${LAST_RECONCILE_EPOCH}" == "1700000123" ]]
[[ "${TARGET_CONTAINER_NAME}" == "lightning_lnd_1" ]]
[[ "${TARGET_CONTAINER_ID}" == "cid-123" ]]
[[ "${LAST_SYNCED_WG_CFG_SIG}" == "/data/tunnelsats.conf|deadbeef" ]]
[[ "${#TARGET_IPV4_ENDPOINTS[@]}" == "2" ]]
[[ "${TARGET_IPV4_ENDPOINTS[1]}" == "10.21.0.9|10.21.0.0/16|10.21.0.1|0|0" ]]
[[ "${#TARGET_IPV6_ADDRESSES[@]}" == "1" ]]
[[ "${TARGET_IPV6_ADDRESSES[0]}" == "2001:db8::9" ]]
[[ -z "${ACTIVE_RECONCILE_WORKER_PID}" ]]
[[ -z "${ACTIVE_RECONCILE_TIMER_PID}" ]]

# 2. Timeout kills hung worker and its grandchild while preserving sibling API_PID,
#    K3S_WATCHER_PID, and K3S_DNS_PROXY_PID_FILE process.
sleep 60 &
SIBLING_API_PID=$!
API_PID="${SIBLING_API_PID}"
sleep 60 &
SIBLING_WATCHER_PID=$!
K3S_WATCHER_PID="${SIBLING_WATCHER_PID}"

GRANDCHILD_PID_FILE="${POLICY_TEST_STATE_FILE}.grandchild.pid"
DNS_PROXY_READY_FILE="${POLICY_TEST_STATE_FILE}.dnsproxy.ready"
FAIL_CLOSED_FILE="${POLICY_TEST_STATE_FILE}.fail_closed"

fail_reconcile_closed() {
    printf '%s|%s\n' "${1:-}" "${LAST_ERROR}" > "${FAIL_CLOSED_FILE}"
    return 1
}

reconcile_once() {
    sleep 60 &
    printf '%s\n' "$!" > "${GRANDCHILD_PID_FILE}"
    sleep 60 &
    printf '%s\n' "$!" > "${K3S_DNS_PROXY_PID_FILE}"
    touch "${DNS_PROXY_READY_FILE}"
    sleep 60
}

RECONCILE_CYCLE_TIMEOUT=1
LAST_RECONCILE_EPOCH=0
if run_reconcile_with_watchdog "periodic" "req-timeout-1"; then
    kill "${SIBLING_API_PID}" "${SIBLING_WATCHER_PID}" 2>/dev/null || true
    exit 1
fi

GRANDCHILD_PID="$(cat "${GRANDCHILD_PID_FILE}" 2>/dev/null || true)"
DNS_PROXY_PID="$(cat "${K3S_DNS_PROXY_PID_FILE}" 2>/dev/null || true)"

# Cleanup helper before assertions in case any assertion fails
cleanup_test_procs() {
    kill -KILL "${SIBLING_API_PID}" "${SIBLING_WATCHER_PID}" "${GRANDCHILD_PID:-}" "${DNS_PROXY_PID:-}" 2>/dev/null || true
}
trap cleanup_test_procs EXIT

[[ "${LAST_ERROR}" == "Reconciliation timed out after 1s" ]]
[[ "${RULES_SYNCED}" == "false" ]]
[[ "${IPV4_RULES_SYNCED}" == "false" ]]
[[ "${IPV6_RULES_SYNCED}" == "false" ]]
[[ "${DNS_PROTECTED}" == "false" ]]
[[ "${LAST_RECONCILE_EPOCH}" -gt 0 ]]
[[ "$(cat "${FAIL_CLOSED_FILE}")" == "req-timeout-1|Reconciliation timed out after 1s" ]]
[[ -n "${GRANDCHILD_PID}" ]]
! kill -0 "${GRANDCHILD_PID}" 2>/dev/null
kill -0 "${SIBLING_API_PID}" 2>/dev/null
kill -0 "${SIBLING_WATCHER_PID}" 2>/dev/null
[[ -n "${DNS_PROXY_PID}" ]]
kill -0 "${DNS_PROXY_PID}" 2>/dev/null

# 3. k3s mode disables background watcher inside worker and starts it in parent on normal exit.
K3S_MODE="true"
K3S_ENABLE_BACKGROUND_WATCHER="true"
KILL_SWITCH_ARMED="true"
DECOMMISSIONED="false"
RECONCILE_CYCLE_TIMEOUT=10
WORKER_WATCHER_ENV_FILE="${POLICY_TEST_STATE_FILE}.worker_watcher_env"
PARENT_WATCHER_CALLS=0

ensure_k3s_pod_watcher_running() {
    PARENT_WATCHER_CALLS=$((PARENT_WATCHER_CALLS + 1))
    return 0
}
reconcile_once() {
    printf '%s\n' "${K3S_ENABLE_BACKGROUND_WATCHER}" > "${WORKER_WATCHER_ENV_FILE}"
    KILL_SWITCH_ARMED="true"
    DECOMMISSIONED="false"
    return 0
}

run_reconcile_with_watchdog "periodic"
[[ "$(cat "${WORKER_WATCHER_ENV_FILE}")" == "false" ]]
[[ "${PARENT_WATCHER_CALLS}" == "1" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_supervisor_routes_all_reconcile_sites_through_watchdog():
    source = open(ENTRYPOINT_PATH, encoding="utf-8").read()
    lines = source.splitlines()
    direct_calls = [
        (idx + 1, line.strip())
        for idx, line in enumerate(lines)
        if "reconcile_once" in line
        and not line.strip().startswith("#")
        and not line.strip().startswith("reconcile_once()")
    ]
    # Only the worker invocation inside run_reconcile_with_watchdog should call reconcile_once
    assert len(direct_calls) == 1, f"Unexpected direct reconcile_once calls: {direct_calls}"
    assert source.count("run_reconcile_with_watchdog ") >= 6


def test_periodic_reconcile_steady_state_fast_path_avoids_kill_switch_and_falls_back_on_drift():
    result = run_bash(
        r'''
source "$1"

WG_CFG="${WG_DATA_DIR}/tunnelsatsv2.conf"
printf '[Interface]\nPrivateKey = key-v1\n# VPNPort: 19735\n' > "${WG_CFG}"

DOCKER_SOCK="${POLICY_TEST_STATE_FILE}.docker.sock"
python3 -c 'import socket, sys; s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1])' "${DOCKER_SOCK}"

# 1. Standard Mode steady-state periodic fast path skips pref 32762 and repair
K3S_MODE="false"
SECURE_MODE="false"
KS_INSTALL_CALLS=0
POLICY_CALLS=0
NAT_CALLS=0
WG_UP_CALLS=0
HANDSHAKE_OK="true"
RULES_OK="true"
CURRENT_CID="cid-target-1"
CURRENT_BRIDGE_ID="1234567890abcdef"
EXTRA_CONTAINER=""

ensure_reconcile_kill_switch() { KS_INSTALL_CALLS=$((KS_INSTALL_CALLS + 1)); return 0; }
remove_reconcile_kill_switch() { return 0; }
detect_lightning_container() {
    TARGET_CONTAINER_ID="${CURRENT_CID}"
    TARGET_CONTAINER_NAME="lightning_lnd_1"
    TARGET_IMPL="lnd"
    DOCKER_TARGET_IP="10.9.9.9"
    LN_TARGET_PORT="9735"
    return 0
}
ensure_ipv6_containment() { return 0; }
ipv6_containment_is_synced() { return 0; }
ensure_docker_network() { return 0; }
ensure_container_attached() { return 0; }
resolve_bridge_name() { BRIDGE_NAME="br-${CURRENT_BRIDGE_ID:0:12}"; return 0; }
ensure_wg_up() { WG_UP_CALLS=$((WG_UP_CALLS + 1)); FORWARDING_PORT="19735"; return 0; }
wg() {
    if [[ "$1 $2" == "show tunnelsatsv2" ]]; then return 0; fi
    return 0
}
wireguard_handshake_is_fresh() { [[ "${HANDSHAKE_OK}" == "true" ]]; }
ensure_policy_routing() { POLICY_CALLS=$((POLICY_CALLS + 1)); POLICY_CHANGED="0"; return 0; }
ensure_nat_forward_rules() { NAT_CALLS=$((NAT_CALLS + 1)); NAT_CHANGED="0"; return 0; }
rules_are_synced() {
    if [[ "${RULES_OK}" != "true" ]]; then return 1; fi
    IPV4_RULES_SYNCED="true"
    IPV6_RULES_SYNCED="true"
    return 0
}
cleanup_dataplane() { return 0; }
docker_api() {
    if [[ "$1 $2" == "GET /networks/docker-tunnelsats" ]]; then
        if [[ -n "${EXTRA_CONTAINER}" ]]; then
            printf '{"Id":"%s","Containers":{"%s":{"Name":"lightning_lnd_1","IPv4Address":"10.9.9.9/25"},"%s":{"Name":"rogue","IPv4Address":"10.9.9.10/25"}}}\n' \
                "${CURRENT_BRIDGE_ID}" "${CURRENT_CID}" "${EXTRA_CONTAINER}"
        else
            printf '{"Id":"%s","Containers":{"%s":{"Name":"lightning_lnd_1","IPv4Address":"10.9.9.9/25"}}}\n' \
                "${CURRENT_BRIDGE_ID}" "${CURRENT_CID}"
        fi
        return 0
    fi
    return 1
}

# Initial startup reconcile always runs full path and records LAST_SYNCED_WG_CFG_SIG
reconcile_once "startup"
[[ "${RULES_SYNCED}" == "true" ]]
[[ -n "${LAST_SYNCED_WG_CFG_SIG}" ]]
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]

# Healthy periodic reconcile takes steady-state fast path with ZERO kill-switch installs
KS_INSTALL_CALLS=0
POLICY_CALLS=0
NAT_CALLS=0
WG_UP_CALLS=0
steady_log="${POLICY_TEST_STATE_FILE}.steady.log"
reconcile_once "periodic" "req-steady-1" >"${steady_log}" 2>&1
log_out="$(cat "${steady_log}")"
[[ "${log_out}" == *"reconcile_steady"* ]]
[[ "${KS_INSTALL_CALLS}" == "0" ]]
[[ "${POLICY_CALLS}" == "0" ]]
[[ "${NAT_CALLS}" == "0" ]]
[[ "${WG_UP_CALLS}" == "0" ]]
[[ "${RULES_SYNCED}" == "true" ]]
jq -e '.request_id == "req-steady-1" and .changed == false and .state.rules_synced == true' \
    "${RECONCILE_RESULT_DIR}/req-steady-1.json" >/dev/null

# Manual reconcile MUST NOT take steady-state fast path
KS_INSTALL_CALLS=0
reconcile_once "manual"
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]

# Drift 1: WireGuard config changed -> falls through to full reconcile
KS_INSTALL_CALLS=0
printf '[Interface]\nPrivateKey = key-v2\n# VPNPort: 19735\n' > "${WG_CFG}"
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]
[[ "${WG_UP_CALLS}" -ge 1 ]]

# Drift 2: Foreign container attached to docker-tunnelsats -> falls through to full reconcile
KS_INSTALL_CALLS=0
EXTRA_CONTAINER="cid-rogue-2"
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]
EXTRA_CONTAINER=""

# Drift 3: Bridge changed -> falls through to full reconcile
KS_INSTALL_CALLS=0
CURRENT_BRIDGE_ID="fedcba0987654321"
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]

# Drift 4: Target container recreated with new ID -> falls through to full reconcile
KS_INSTALL_CALLS=0
CURRENT_CID="cid-target-2"
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]

# Drift 5: rules_are_synced fails -> falls through to full repair and fails closed
KS_INSTALL_CALLS=0
RULES_OK="false"
if reconcile_once "periodic"; then exit 1; fi
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]
[[ "${RULES_SYNCED}" == "false" ]]
[[ -z "${LAST_SYNCED_WG_CFG_SIG}" ]]

# 2. Secure Mode steady-state periodic fast path also skips pref 32762
SECURE_MODE="true"
RULES_OK="true"
HANDSHAKE_OK="true"
BRIDGE_NAME=""
TARGET_CONTAINER_ID=""
detect_lightning_container() {
    TARGET_CONTAINER_ID=""
    TARGET_CONTAINER_NAME="lightning_lnd_1"
    TARGET_IMPL="lnd"
    DOCKER_TARGET_IP="10.21.21.9"
    LN_TARGET_PORT="9735"
    return 0
}
resolve_bridge_name() { BRIDGE_NAME=""; return 0; }

reconcile_once "startup"
[[ "${RULES_SYNCED}" == "true" ]]
[[ -n "${LAST_SYNCED_WG_CFG_SIG}" ]]

KS_INSTALL_CALLS=0
POLICY_CALLS=0
NAT_CALLS=0
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" == "0" ]]
[[ "${POLICY_CALLS}" == "0" ]]
[[ "${NAT_CALLS}" == "0" ]]
[[ "${RULES_SYNCED}" == "true" ]]

# Stale handshake in Secure Mode falls through to full fail-closed path
KS_INSTALL_CALLS=0
HANDSHAKE_OK="false"
if reconcile_once "periodic"; then exit 1; fi
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]
[[ "${RULES_SYNCED}" == "false" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_cleanup_terminates_active_reconcile_worker_and_timer_trees():
    result = run_bash(
        r'''
source "$1"

WORKER_PID_FILE="${POLICY_TEST_STATE_FILE}.cleanup_worker.pid"
TIMER_PID_FILE="${POLICY_TEST_STATE_FILE}.cleanup_timer.pid"
STATE_TMP="${POLICY_TEST_STATE_FILE}.active_state"
TIMEOUT_TMP="${POLICY_TEST_STATE_FILE}.active_timeout"
touch "${STATE_TMP}" "${TIMEOUT_TMP}"

(
    preserve_fail_closed_dataplane() { return 0; }
    stop_k3s_pod_watcher() { return 0; }
    stop_k3s_dns_proxy() { return 0; }

    sleep 60 &
    ACTIVE_RECONCILE_WORKER_PID=$!
    printf '%s\n' "${ACTIVE_RECONCILE_WORKER_PID}" > "${WORKER_PID_FILE}"

    sleep 60 &
    ACTIVE_RECONCILE_TIMER_PID=$!
    printf '%s\n' "${ACTIVE_RECONCILE_TIMER_PID}" > "${TIMER_PID_FILE}"

    ACTIVE_RECONCILE_STATE_DUMP="${STATE_TMP}"
    ACTIVE_RECONCILE_TIMEOUT_FLAG="${TIMEOUT_TMP}"

    cleanup
)

WORKER_PID="$(cat "${WORKER_PID_FILE}")"
TIMER_PID="$(cat "${TIMER_PID_FILE}")"
! kill -0 "${WORKER_PID}" 2>/dev/null
! kill -0 "${TIMER_PID}" 2>/dev/null
[[ ! -e "${STATE_TMP}" ]]
[[ ! -e "${TIMEOUT_TMP}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_periodic_reconcile_steady_state_rejects_dropped_docker_endpoint_and_ipv6_selector():
    result = run_bash(
        r'''
source "$1"

WG_CFG="${WG_DATA_DIR}/tunnelsatsv2.conf"
printf '[Interface]\nPrivateKey = key-v1\n# VPNPort: 19735\n' > "${WG_CFG}"

DOCKER_SOCK="${POLICY_TEST_STATE_FILE}.docker.sock"
python3 -c 'import socket, sys; s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1])' "${DOCKER_SOCK}"

K3S_MODE="false"
SECURE_MODE="false"
KS_INSTALL_CALLS=0
POLICY_CALLS=0
IPV6_ENSURE_CALLS=0
CURRENT_V4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|100"
    "10.21.0.9|10.21.0.0/16|10.21.0.1|0|0"
)
CURRENT_V6_ADDRS=("2001:db8::9" "2001:db8::10")
CURRENT_V6_MACS=("aa:bb:cc:dd:ee:01")
CURRENT_V6_DEFAULT="true"

ensure_reconcile_kill_switch() { KS_INSTALL_CALLS=$((KS_INSTALL_CALLS + 1)); return 0; }
remove_reconcile_kill_switch() { return 0; }
detect_lightning_container() {
    TARGET_CONTAINER_ID="cid-target-1"
    TARGET_CONTAINER_NAME="lightning_lnd_1"
    TARGET_IMPL="lnd"
    DOCKER_TARGET_IP="10.9.9.9"
    LN_TARGET_PORT="9735"
    if [[ "${SECURE_MODE}" == "true" ]]; then
        TARGET_CONTAINER_ID=""
        DOCKER_TARGET_IP="10.21.21.9"
        TARGET_IPV6_ADDRESSES=("${CURRENT_V6_ADDRS[@]}")
        TARGET_IPV6_MACS=("${CURRENT_V6_MACS[@]}")
        TARGET_HAS_IPV6_DEFAULT_ROUTE="${CURRENT_V6_DEFAULT}"
    fi
    return 0
}
ensure_docker_network() { return 0; }
ensure_container_attached() { return 0; }
resolve_bridge_name() {
    if [[ "${SECURE_MODE}" == "true" ]]; then BRIDGE_NAME=""; else BRIDGE_NAME="br-1234567890ab"; fi
    return 0
}
ensure_wg_up() { FORWARDING_PORT="19735"; return 0; }
wg() { return 0; }
wireguard_handshake_is_fresh() { return 0; }
ensure_policy_routing() {
    POLICY_CALLS=$((POLICY_CALLS + 1))
    POLICY_CHANGED="0"
    TARGET_IPV4_ENDPOINTS=("${CURRENT_V4_ENDPOINTS[@]}")
    MANAGED_DOCKER_IPV4_ENDPOINTS=("${CURRENT_V4_ENDPOINTS[@]}")
    TARGET_IPV6_ADDRESSES=("${CURRENT_V6_ADDRS[@]}")
    TARGET_IPV6_MACS=("${CURRENT_V6_MACS[@]}")
    TARGET_HAS_IPV6_DEFAULT_ROUTE="${CURRENT_V6_DEFAULT}"
    return 0
}
ensure_ipv6_containment() {
    IPV6_ENSURE_CALLS=$((IPV6_ENSURE_CALLS + 1))
    MANAGED_TARGET_IPV6_ADDRESSES=("${CURRENT_V6_ADDRS[@]}")
    if [ "${#CURRENT_V6_ADDRS[@]}" -gt 0 ] || [ "${#CURRENT_V6_MACS[@]}" -gt 0 ] || [ "${CURRENT_V6_DEFAULT}" = "true" ]; then
        IPV6_POLICY_TABLE_MANAGED="true"
    else
        IPV6_POLICY_TABLE_MANAGED="false"
    fi
    return 0
}
ipv6_containment_is_synced() { return 0; }
ensure_nat_forward_rules() { NAT_CHANGED="0"; return 0; }
rules_are_synced() {
    # Mimics real Standard Mode refresh_docker_target_endpoints inside rules_are_synced:
    # updates current TARGET_* arrays without retiring stale entries from MANAGED_*.
    if [[ "${SECURE_MODE}" != "true" ]]; then
        TARGET_IPV4_ENDPOINTS=("${CURRENT_V4_ENDPOINTS[@]}")
        TARGET_IPV6_ADDRESSES=("${CURRENT_V6_ADDRS[@]}")
        TARGET_IPV6_MACS=("${CURRENT_V6_MACS[@]}")
        TARGET_HAS_IPV6_DEFAULT_ROUTE="${CURRENT_V6_DEFAULT}"
    fi
    IPV4_RULES_SYNCED="true"
    IPV6_RULES_SYNCED="true"
    return 0
}
cleanup_dataplane() { return 0; }
docker_api() {
    if [[ "$1 $2" == "GET /networks/docker-tunnelsats" ]]; then
        printf '{"Id":"1234567890abcdef","Containers":{"cid-target-1":{"Name":"lightning_lnd_1","IPv4Address":"10.9.9.9/25"}}}\n'
        return 0
    fi
    return 1
}

# Initial full reconcile establishes 2 IPv4 endpoints and 2 IPv6 addresses
reconcile_once "startup"
[[ "${RULES_SYNCED}" == "true" ]]
[[ "${#MANAGED_DOCKER_IPV4_ENDPOINTS[@]}" == "2" ]]
[[ "${#MANAGED_TARGET_IPV6_ADDRESSES[@]}" == "2" ]]

# Unchanged periodic tick uses fast path
KS_INSTALL_CALLS=0
POLICY_CALLS=0
IPV6_ENSURE_CALLS=0
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" == "0" ]]
[[ "${POLICY_CALLS}" == "0" ]]
[[ "${IPV6_ENSURE_CALLS}" == "0" ]]

# Drop second Docker IPv4 network -> MUST fall through to full reconcile so stale rules are retired
CURRENT_V4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100")
KS_INSTALL_CALLS=0
POLICY_CALLS=0
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]
[[ "${POLICY_CALLS}" -ge 1 ]]
[[ "${#MANAGED_DOCKER_IPV4_ENDPOINTS[@]}" == "1" ]]

# Drop second IPv6 address -> MUST fall through to full reconcile so stale IPv6 rules are retired
CURRENT_V6_ADDRS=("2001:db8::9")
KS_INSTALL_CALLS=0
IPV6_ENSURE_CALLS=0
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]
[[ "${IPV6_ENSURE_CALLS}" -ge 1 ]]
[[ "${#MANAGED_TARGET_IPV6_ADDRESSES[@]}" == "1" ]]

# Secure Mode: dropping an IPv6 address or MAC selector MUST also fall through to full reconcile
SECURE_MODE="true"
CURRENT_V6_ADDRS=("2001:db8::9")
CURRENT_V6_MACS=("aa:bb:cc:dd:ee:01")
CURRENT_V6_DEFAULT="true"
reconcile_once "startup"
[[ "${RULES_SYNCED}" == "true" ]]

KS_INSTALL_CALLS=0
IPV6_ENSURE_CALLS=0
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" == "0" ]]
[[ "${IPV6_ENSURE_CALLS}" == "0" ]]

CURRENT_V6_ADDRS=()
CURRENT_V6_MACS=()
CURRENT_V6_DEFAULT="false"
KS_INSTALL_CALLS=0
IPV6_ENSURE_CALLS=0
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]
[[ "${IPV6_ENSURE_CALLS}" -ge 1 ]]
[[ "${IPV6_POLICY_TABLE_MANAGED}" == "false" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_watchdog_timeout_kills_term_ignoring_grandchild_after_worker_exits():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
RECONCILE_CYCLE_TIMEOUT=1
STUBBORN_PID_FILE="${POLICY_TEST_STATE_FILE}.stubborn.pid"
FAIL_CLOSED_FILE="${POLICY_TEST_STATE_FILE}.stubborn.fail_closed"

fail_reconcile_closed() {
    printf '%s\n' "${1:-}" > "${FAIL_CLOSED_FILE}"
    return 1
}

reconcile_once() {
    # Grandchild ignores SIGTERM so it survives worker_pid's immediate exit on TERM
    # and can only be terminated by SIGKILL from terminate_process_tree.
    bash -c 'trap "" TERM; echo "$$" > "$1"; sleep 30' _ "${STUBBORN_PID_FILE}" &
    while [ ! -s "${STUBBORN_PID_FILE}" ]; do
        sleep 0.05
    done
    sleep 30
}

if run_reconcile_with_watchdog "periodic" "req-stubborn-1"; then
    exit 1
fi

STUBBORN_PID="$(cat "${STUBBORN_PID_FILE}" 2>/dev/null || true)"
cleanup_stubborn() {
    [ -n "${STUBBORN_PID:-}" ] && kill -KILL "${STUBBORN_PID}" 2>/dev/null || true
}
trap cleanup_stubborn EXIT

[[ -n "${STUBBORN_PID}" ]]
[[ "$(cat "${FAIL_CLOSED_FILE}")" == "req-stubborn-1" ]]
! kill -0 "${STUBBORN_PID}" 2>/dev/null
'''
    )
    assert result.returncode == 0, result.stderr


def test_reconcile_records_applied_wg_config_signature_and_retries_mid_cycle_port_change():
    result = run_bash(
        r'''
source "$1"

WG_CFG="${WG_DATA_DIR}/tunnelsatsv2.conf"
WG_CONF_PATH="${POLICY_TEST_STATE_FILE}.runtime.conf"
cat > "${WG_CFG}" <<'EOF'
[Interface]
PrivateKey = key-v1
# VPNPort: 19735

[Peer]
PublicKey = peer-pub
AllowedIPs = 0.0.0.0/0
EOF

DOCKER_SOCK="${POLICY_TEST_STATE_FILE}.docker.sock"
python3 -c 'import socket, sys; s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1])' "${DOCKER_SOCK}"

K3S_MODE="false"
SECURE_MODE="false"
KS_INSTALL_CALLS=0
NAT_APPLIED_PORT=""
SIMULATE_MID_CYCLE_PORT_UPDATE="true"
SIMULATE_POST_RELEASE_PORT_UPDATE="false"

ensure_reconcile_kill_switch() { KS_INSTALL_CALLS=$((KS_INSTALL_CALLS + 1)); return 0; }
remove_reconcile_kill_switch() {
    if [[ "${SIMULATE_POST_RELEASE_PORT_UPDATE}" == "true" ]]; then
        SIMULATE_POST_RELEASE_PORT_UPDATE="false"
        cat > "${WG_CFG}" <<'EOF'
[Interface]
PrivateKey = key-v1
# VPNPort: 39735

[Peer]
PublicKey = peer-pub
AllowedIPs = 0.0.0.0/0
EOF
    fi
    return 0
}
detect_lightning_container() {
    TARGET_CONTAINER_ID="cid-target-1"
    TARGET_CONTAINER_NAME="lightning_lnd_1"
    TARGET_IMPL="lnd"
    DOCKER_TARGET_IP="10.9.9.9"
    LN_TARGET_PORT="9735"
    return 0
}
ensure_docker_network() { return 0; }
ensure_container_attached() { return 0; }
resolve_bridge_name() { BRIDGE_NAME="br-1234567890ab"; return 0; }
wg() { return 0; }
wg-quick() {
    if [[ "$1" == "strip" ]]; then
        cat "$2"
        return 0
    fi
    return 0
}
wireguard_handshake_is_fresh() { return 0; }
ensure_policy_routing() { POLICY_CHANGED="0"; return 0; }
ensure_ipv6_containment() { return 0; }
ipv6_containment_is_synced() { return 0; }
ensure_nat_forward_rules() {
    NAT_APPLIED_PORT="${FORWARDING_PORT}"
    NAT_CHANGED="1"
    if [[ "${SIMULATE_MID_CYCLE_PORT_UPDATE}" == "true" ]]; then
        SIMULATE_MID_CYCLE_PORT_UPDATE="false"
        cat > "${WG_CFG}" <<'EOF'
[Interface]
PrivateKey = key-v1
# VPNPort: 29735

[Peer]
PublicKey = peer-pub
AllowedIPs = 0.0.0.0/0
EOF
    fi
    return 0
}
rules_are_synced() {
    IPV4_RULES_SYNCED="true"
    IPV6_RULES_SYNCED="true"
    return 0
}
cleanup_dataplane() { return 0; }
docker_api() {
    if [[ "$1 $2" == "GET /networks/docker-tunnelsats" ]]; then
        printf '{"Id":"1234567890abcdef","Containers":{"cid-target-1":{"Name":"lightning_lnd_1","IPv4Address":"10.9.9.9/25"}}}\n'
        return 0
    fi
    return 1
}

# 1. Background apply_vpn_port() updates VPNPort from 19735 -> 29735 after ensure_wg_up()
#    and during ensure_nat_forward_rules(). reconcile_once must detect the change and retry
#    in-cycle so FORWARDING_PORT and NAT rules both converge to 29735.
reconcile_once "startup"
[[ "${RULES_SYNCED}" == "true" ]]
[[ "${FORWARDING_PORT}" == "29735" ]]
[[ "${NAT_APPLIED_PORT}" == "29735" ]]
SIG_29735="$(compute_wg_config_signature)"
[[ "${LAST_SYNCED_WG_CFG_SIG}" == "${SIG_29735}" ]]

# 2. Background apply_vpn_port() updates VPNPort from 29735 -> 39735 right during
#    remove_reconcile_kill_switch(). LAST_SYNCED_WG_CFG_SIG MUST stay tied to 29735
#    (the config actually applied), so the next periodic tick rejects the fast path
#    and applies 39735.
SIMULATE_POST_RELEASE_PORT_UPDATE="true"
reconcile_once "manual"
[[ "${RULES_SYNCED}" == "true" ]]
[[ "${FORWARDING_PORT}" == "29735" ]]
[[ "${NAT_APPLIED_PORT}" == "29735" ]]
[[ "${LAST_SYNCED_WG_CFG_SIG}" == "${SIG_29735}" ]]
SIG_39735="$(compute_wg_config_signature)"
[[ "${LAST_SYNCED_WG_CFG_SIG}" != "${SIG_39735}" ]]

KS_INSTALL_CALLS=0
reconcile_once "periodic"
[[ "${KS_INSTALL_CALLS}" -ge 1 ]]
[[ "${FORWARDING_PORT}" == "39735" ]]
[[ "${NAT_APPLIED_PORT}" == "39735" ]]
[[ "${LAST_SYNCED_WG_CFG_SIG}" == "${SIG_39735}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_watchdog_timeout_and_sigterm_reload_disk_state_during_decommissioned_reactivation():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
RECONCILE_CYCLE_TIMEOUT=1

# Seed parent with cached decommissioned=true and armed=false (pre-reactivation)
DECOMMISSIONED="true"
persist_decommissioned_state
DECOMMISSION_STATE_LOADED="true"
KILL_SWITCH_ARMED="false"
KILL_SWITCH_ARMED_PERSISTED="false"
KILL_SWITCH_ARMED_STATE_LOADED="true"
DOCKER_POLICY_STATE_LOADED="true"
MANAGED_DOCKER_IPV4_ENDPOINTS=()

KS_CALLED_DECOMM_FILE="${POLICY_TEST_STATE_FILE}.ks_decomm"
BLACKHOLED_SOURCES_FILE="${POLICY_TEST_STATE_FILE}.blackholed"
: > "${BLACKHOLED_SOURCES_FILE}"

ensure_source_blackhole_rule() {
    printf '%s|%s\n' "$1" "$2" >> "${BLACKHOLED_SOURCES_FILE}"
    return 0
}
ensure_expected_docker_fallback_blackhole() { return 0; }
cleanup_dataplane() { return 0; }

reconcile_once() {
    # Simulate manual reactivation persisting new disk state before hanging.
    DECOMMISSIONED="false"
    persist_decommissioned_state
    KILL_SWITCH_ARMED="true"
    persist_kill_switch_armed_state
    MANAGED_DOCKER_IPV4_ENDPOINTS=("10.21.0.99|10.21.0.0/16|10.21.0.1|0|0")
    persist_managed_docker_policy_state
    sleep 30
}

# 1. Watchdog timeout during reactivation must reload disk state, blackhole newly
#    persisted Docker endpoints, keep DECOMMISSIONED=false in STATE_FILE, and preserve timeout error.
if run_reconcile_with_watchdog "manual" "req-reactivate-timeout"; then
    exit 1
fi

[[ "${DECOMMISSIONED}" == "false" ]]
[[ "${KILL_SWITCH_ARMED}" == "true" ]]
[[ "${RULES_SYNCED}" == "false" ]]
[[ "${LAST_ERROR}" == "Reconciliation timed out after 1s" ]]
jq -e '.decommissioned == false and .rules_synced == false' "${STATE_FILE}" >/dev/null
grep -Fq "10.21.0.99|${KILL_SWITCH_PREF}" "${BLACKHOLED_SOURCES_FILE}"

# 2. SIGTERM in cleanup() while a worker is mid-reactivation must reload disk state
#    and call preserve_fail_closed_dataplane instead of tearing down via cleanup_dataplane.
CLEANUP_MARKER="${POLICY_TEST_STATE_FILE}.cleanup_path"
(
    DECOMMISSIONED="true"
    persist_decommissioned_state
    DECOMMISSION_STATE_LOADED="true"
    KILL_SWITCH_ARMED="false"
    KILL_SWITCH_ARMED_PERSISTED="false"
    KILL_SWITCH_ARMED_STATE_LOADED="true"

    stop_k3s_pod_watcher() { return 0; }
    stop_k3s_dns_proxy() { return 0; }
    cleanup_dataplane() { printf 'cleanup_dataplane\n' > "${CLEANUP_MARKER}"; return 0; }
    preserve_fail_closed_dataplane() { printf 'preserve_fail_closed\n' > "${CLEANUP_MARKER}"; return 0; }

    # Worker persists reactivation to disk, then hangs while SIGTERM triggers cleanup().
    (
        DECOMMISSIONED="false"
        persist_decommissioned_state
        KILL_SWITCH_ARMED="true"
        persist_kill_switch_armed_state
        sleep 30
    ) &
    ACTIVE_RECONCILE_WORKER_PID=$!
    # Wait until worker has written decommissioned=false to disk.
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        if jq -e '.decommissioned == false' "${DECOMMISSION_STATE_FILE}" >/dev/null 2>&1; then
            break
        fi
        sleep 0.05
    done

    cleanup
)
[[ "$(cat "${CLEANUP_MARKER}")" == "preserve_fail_closed" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_watchdog_persists_k3s_guard_globals_and_reloads_k3s_policy_state_on_timeout():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="true"
SECURE_MODE="false"
K3S_ENABLE_BACKGROUND_WATCHER="false"
RECONCILE_CYCLE_TIMEOUT=10

# 1. Normal completion propagates all k3s guard globals back to parent.
reconcile_once() {
    K3S_CANDIDATE_PODS_GUARDED="false"
    K3S_UNSEEN_REPLACEMENT_PENDING="true"
    K3S_WATCH_RESOURCE_VERSION="rv-42"
    K3S_WATCH_SCOPE="ns-lnd:app=lnd"
    return 0
}

run_reconcile_with_watchdog "periodic"
[[ "${K3S_CANDIDATE_PODS_GUARDED}" == "false" ]]
[[ "${K3S_UNSEEN_REPLACEMENT_PENDING}" == "true" ]]
[[ "${K3S_WATCH_RESOURCE_VERSION}" == "rv-42" ]]
[[ "${K3S_WATCH_SCOPE}" == "ns-lnd:app=lnd" ]]

# 2. Timeout reloads newly persisted K3S_POLICY_STATE_FILE (10.42.0.9) instead of stale 10.42.0.5
#    and reloads pod watch state before fail_reconcile_closed.
RECONCILE_CYCLE_TIMEOUT=1
DECOMMISSIONED="false"
persist_decommissioned_state
DECOMMISSION_STATE_LOADED="true"
MANAGED_K3S_TARGET_IP="10.42.0.5"
DOCKER_TARGET_IP="10.42.0.5"
MANAGED_K3S_TARGET_IMPL="lnd"
MANAGED_K3S_POD_NAME="lnd-old"
MANAGED_K3S_POD_NAMESPACE="default"
MANAGED_K3S_POD_SELECTOR="app=lnd"
K3S_POLICY_STATE_LOADED="true"
persist_managed_k3s_policy_state

WATCH_RELOAD_FILE="${POLICY_TEST_STATE_FILE}.watch_reloaded"
FAIL_CLOSED_IP_FILE="${POLICY_TEST_STATE_FILE}.fail_closed_ip"

load_k3s_pod_watch_state() {
    printf 'reloaded\n' > "${WATCH_RELOAD_FILE}"
    return 0
}
fail_reconcile_closed() {
    printf '%s|%s\n' "${DOCKER_TARGET_IP}" "${MANAGED_K3S_TARGET_IP}" > "${FAIL_CLOSED_IP_FILE}"
    return 1
}

reconcile_once() {
    MANAGED_K3S_TARGET_IP="10.42.0.9"
    DOCKER_TARGET_IP="10.42.0.9"
    MANAGED_K3S_POD_NAME="lnd-new"
    persist_managed_k3s_policy_state
    sleep 30
}

if run_reconcile_with_watchdog "periodic" "req-k3s-timeout"; then
    exit 1
fi

[[ "$(cat "${WATCH_RELOAD_FILE}" 2>/dev/null || true)" == "reloaded" ]]
[[ "$(cat "${FAIL_CLOSED_IP_FILE}" 2>/dev/null || true)" == "10.42.0.9|10.42.0.9" ]]
[[ "${MANAGED_K3S_TARGET_IP}" == "10.42.0.9" ]]
[[ "${DOCKER_TARGET_IP}" == "10.42.0.9" ]]
[[ "${LAST_ERROR}" == "Reconciliation timed out after 1s" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_rpc_bypass_ports_normalization_defaults_and_denylist():
    result = run_bash(
        r'''
source "$1"

# 1. Defaults based on TARGET_IMPL and UMBREL_* fallback
RPC_BYPASS_PORTS=""
TARGET_IMPL="lnd"
DOCKER_TARGET_IP="10.9.9.9"
LN_TARGET_PORT="9735"
FORWARDING_PORT="19735"
normalize_rpc_bypass_ports
[[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "8080,10009" ]]

TARGET_IMPL="cln"
LN_TARGET_PORT="9736"
normalize_rpc_bypass_ports
[[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "2106,2107,2110" ]]

# Unknown TARGET_IMPL falls back to UMBREL_LND_IP / UMBREL_CLN_IP or empty
TARGET_IMPL=""
LN_TARGET_PORT="9735"
DOCKER_TARGET_IP="${UMBREL_LND_IP}"
normalize_rpc_bypass_ports
[[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "8080,10009" ]]

DOCKER_TARGET_IP="${UMBREL_CLN_IP}"
normalize_rpc_bypass_ports
[[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "2106,2107,2110" ]]

DOCKER_TARGET_IP="10.9.9.9"
normalize_rpc_bypass_ports
[[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "" ]]

# 2. Explicit disable via none / off (case-insensitive, trimmed)
TARGET_IMPL="lnd"
for disabled_val in "none" "NONE" " off " "Off"; do
    RPC_BYPASS_PORTS="${disabled_val}"
    normalize_rpc_bypass_ports
    [[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "" ]]
done

# 3. Custom ports: comma/whitespace split, deduplicate, sort numerically ascending
RPC_BYPASS_PORTS="10009, 8080  9999,8080"
normalize_rpc_bypass_ports
[[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "8080,9999,10009" ]]

# 4. Invalid syntax tokens rejected fail-closed
for bad_val in "8080-8085" "+8080" "-8080" "8080;id" "abc" "8080,none" "0" "65536" ","; do
    RPC_BYPASS_PORTS="${bad_val}"
    RPC_BYPASS_PORTS_NORMALIZED="8080"
    LAST_ERROR=""
    if normalize_rpc_bypass_ports; then
        echo "Expected rejection for: ${bad_val}" >&2
        exit 1
    fi
    [[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "" ]]
    [[ "${LAST_ERROR}" == "Invalid RPC_BYPASS_PORTS:"* ]]
done

# 5. Mandatory deny-list ports rejected fail-closed
LN_TARGET_PORT="9737"
FORWARDING_PORT="19735"
for denied_port in "9735" "9736" "53" "9737" "19735" "8080,9735"; do
    RPC_BYPASS_PORTS="${denied_port}"
    RPC_BYPASS_PORTS_NORMALIZED="8080"
    LAST_ERROR=""
    if normalize_rpc_bypass_ports; then
        echo "Expected deny-list rejection for: ${denied_port}" >&2
        exit 1
    fi
    [[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "" ]]
    [[ "${LAST_ERROR}" == "Invalid RPC_BYPASS_PORTS:"* ]]
done

# 6. write_state exports rpc_bypass_ports and RECONCILE_PERSISTED_GLOBALS persists it
STATE_FILE="${POLICY_TEST_STATE_FILE}.rpc.state.json"
RPC_BYPASS_PORTS="10009,8080"
normalize_rpc_bypass_ports
write_state
[[ "$(jq -c '.rpc_bypass_ports' "${STATE_FILE}")" == "[8080,10009]" ]]

RPC_BYPASS_PORTS="off"
normalize_rpc_bypass_ports
write_state
[[ "$(jq -c '.rpc_bypass_ports' "${STATE_FILE}")" == "[]" ]]

found_persisted=0
for g in "${RECONCILE_PERSISTED_GLOBALS[@]}"; do
    if [ "${g}" = "RPC_BYPASS_PORTS_NORMALIZED" ]; then
        found_persisted=1
    fi
done
[[ "${found_persisted}" == "1" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_rpc_bypass_rule_matching_and_helpers_across_iproute2_formats():
    result = run_bash(
        r'''
source "$1"

# 1. Matching across iproute2 formats
rpc_bypass_rule_matches_line $'32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main' "10.21.21.9" "8080"
rpc_bypass_rule_matches_line $'32500:\tfrom 10.21.21.9/32 ipproto 6 sport 10009 lookup main' "10.21.21.9" "10009"
rpc_bypass_rule_matches_line $'32500:\tfrom 10.21.21.9 ipproto ipproto-6 sport 2106 table main' "10.21.21.9" "2106"

if rpc_bypass_rule_matches_line $'32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main' "10.21.21.9" "8080"; then exit 1; fi
if rpc_bypass_rule_matches_line $'32501:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main' "10.21.21.9" "8080"; then exit 1; fi
if rpc_bypass_rule_matches_line $'32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup 51820' "10.21.21.9" "8080"; then exit 1; fi

# 2. ensure_rpc_bypass_rules_for_source installs missing, sweeps stale, and is idempotent
RULES=$'32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main\n32500:\tfrom 10.21.21.9 ipproto 6 sport 9090 lookup main\n32500:\tfrom 10.21.21.9 ipproto tcp sport 8080-8085 lookup main\n'
ADDED=""
DELETED=""
SILENT_DROP_ADD=0

ip() {
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '%s' "${RULES}" | grep '^32500:' || true
        return 0
    fi
    if [[ "$1 $2" == "rule add" ]]; then
        ADDED+="$*"$'\n'
        if [ "${SILENT_DROP_ADD}" = "1" ]; then
            return 0
        fi
        if [[ "$*" =~ ^rule\ add\ from\ ([^[:space:]]+)\ ipproto\ tcp\ sport\ ([0-9]+)\ table\ main\ pref\ 32500$ ]]; then
            RULES+=$'32500:\tfrom '"${BASH_REMATCH[1]}"$' ipproto tcp sport '"${BASH_REMATCH[2]}"$' lookup main\n'
            return 0
        fi
        return 1
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        DELETED+="$*"$'\n'
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ ipproto\ (tcp|6|ipproto-6)\ sport\ ([0-9]+(-[0-9]+)?)\ (table|lookup)\ main\ pref\ 32500$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local prt="${BASH_REMATCH[3]}"
            RULES="$(printf '%s' "${RULES}" | grep -vE "^32500:[[:space:]]+from[[:space:]]+${src//./\\.}(/32)?[[:space:]]+ipproto[[:space:]]+(tcp|6|ipproto-6)[[:space:]]+sport[[:space:]]+${prt}[[:space:]]+(lookup|table)[[:space:]]+main([[:space:]]|$)" || true)"
            [ -n "${RULES}" ] && RULES+=$'\n'
            return 0
        fi
        return 1
    fi
    return 1
}
iptables() {
    return 0
}

RPC_BYPASS_PORTS_NORMALIZED="8080,10009"
ensure_rpc_bypass_rules_for_source "10.21.21.9"
[[ "${RPC_BYPASS_CHANGED}" == "1" ]]
[[ "${DELETED}" == *"sport 9090"* ]]
[[ "${DELETED}" == *"sport 8080-8085"* ]]
[[ "${RULES}" == *"to 10.21.21.0/24 lookup main"* ]]
[[ "${RULES}" == *"sport 8080 lookup main"* ]]
[[ "${RULES}" == *"sport 10009 lookup main"* ]]
rpc_bypass_rules_are_synced_for_source "10.21.21.9"

# Idempotent second call
ADDED=""
DELETED=""
ensure_rpc_bypass_rules_for_source "10.21.21.9"
[[ "${RPC_BYPASS_CHANGED}" == "0" ]]
[[ -z "${ADDED}" ]]
[[ -z "${DELETED}" ]]

# Sync fails when an unexpected sport rule appears
RULES+=$'32500:\tfrom 10.21.21.9 ipproto ipproto-6 sport 7777 lookup main\n'
if rpc_bypass_rules_are_synced_for_source "10.21.21.9"; then exit 1; fi

# Sync fails when disabled (empty) but sport rules remain
RPC_BYPASS_PORTS_NORMALIZED=""
if rpc_bypass_rules_are_synced_for_source "10.21.21.9"; then exit 1; fi
ensure_rpc_bypass_rules_for_source "10.21.21.9"
[[ "${RPC_BYPASS_CHANGED}" == "1" ]]
rpc_bypass_rules_are_synced_for_source "10.21.21.9"
[[ "${RULES}" == *"to 10.21.21.0/24 lookup main"* ]]
[[ "${RULES}" != *"sport"* ]]

# Fail-closed when ip rule add exits 0 but rule is missing from ip rule show pref 32500
SILENT_DROP_ADD=1
RPC_BYPASS_PORTS_NORMALIZED="8080"
LAST_ERROR=""
if ensure_rpc_bypass_rules_for_source "10.21.21.9"; then exit 1; fi
[[ -n "${LAST_ERROR}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_secure_mode_rpc_bypass_lifecycle_fail_closed_and_tight_greps():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
DOCKER_TARGET_IP="10.21.21.9"
UMBREL_LND_IP="10.21.21.9"
UMBREL_CLN_IP="10.21.21.96"
TARGET_IMPL="lnd"
LN_TARGET_PORT="9735"
FORWARDING_PORT="19735"
WG_IFACE="tunnelsatsv2"

get_target_subnet() { printf '10.21.21.0/24\n'; }
fail_closed_policy_prerequisites_are_synced() { return 0; }
reconcile_kill_switch_is_clear() { return 0; }

RULES=""
FAIL_SUBNET_ADD=0

ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "$*" == "rule show pref "* ]]; then
        local pref="${4}"
        printf '%s' "${RULES}" | grep "^${pref}:" || true
        return 0
    fi
    if [[ "$1 $2" == "rule add" ]]; then
        case "$*" in
            "rule add from "*" blackhole pref 32765")
                RULES+=$'32765:\tfrom '"$4"$' blackhole\n'
                return 0
                ;;
            "rule add from "*" ipproto tcp sport "*" table main pref 32500")
                RULES+=$'32500:\tfrom '"$4"$' ipproto tcp sport '"$8"$' lookup main\n'
                return 0
                ;;
            "rule add from "*" to "*" table main pref 32500")
                if [ "${FAIL_SUBNET_ADD}" = "1" ]; then
                    return 1
                fi
                RULES+=$'32500:\tfrom '"$4"$' to '"$6"$' lookup main\n'
                return 0
                ;;
            "rule add from "*" table 51820 pref 32764")
                RULES+=$'32764:\tfrom '"$4"$' lookup 51820\n'
                return 0
                ;;
            *) return 1 ;;
        esac
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ ipproto\ (tcp|6|ipproto-6)\ sport\ ([0-9]+)\ (table|lookup)\ main\ pref\ 32500$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local prt="${BASH_REMATCH[3]}"
            RULES="$(printf '%s' "${RULES}" | grep -vE "^32500:[[:space:]]+from[[:space:]]+${src//./\\.}(/32)?[[:space:]]+ipproto[[:space:]]+(tcp|6|ipproto-6)[[:space:]]+sport[[:space:]]+${prt}[[:space:]]+(lookup|table)[[:space:]]+main([[:space:]]|$)" || true)"
            [ -n "${RULES}" ] && RULES+=$'\n'
            return 0
        fi
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ to\ ([^[:space:]]+)\ table\ main\ pref\ 32500$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local sub="${BASH_REMATCH[2]}"
            RULES="$(printf '%s' "${RULES}" | grep -vF "from ${src} to ${sub}" || true)"
            [ -n "${RULES}" ] && RULES+=$'\n'
            return 0
        fi
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ table\ 51820\ pref\ 32764$ ]]; then
            local src="${BASH_REMATCH[1]}"
            RULES="$(printf '%s' "${RULES}" | grep -vF "32764:"$'\t'"from ${src} lookup 51820" || true)"
            [ -n "${RULES}" ] && RULES+=$'\n'
            return 0
        fi
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ blackhole\ pref\ 32765$ ]]; then
            local src="${BASH_REMATCH[1]}"
            RULES="$(printf '%s' "${RULES}" | grep -vF "32765:"$'\t'"from ${src} blackhole" || true)"
            [ -n "${RULES}" ] && RULES+=$'\n'
            return 0
        fi
        return 0
    fi
    if [[ "$*" == "-4 addr show dev "* ]]; then
        printf '    inet 10.9.0.2/24 scope global %s\n' "${WG_IFACE}"
        return 0
    fi
    if [[ "$1" == "route" ]]; then
        return 0
    fi
    return 1
}

iptables() {
    if [[ "$*" == "-S FORWARD" ]]; then
        printf '%s\n' \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 8080 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 10009 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment tunnelsats-forward-in -j ACCEPT" \
            "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -p tcp --dport 9735 -m conntrack --ctstate NEW -m comment --comment tunnelsats-forward-in -j ACCEPT"
        return 0
    fi
    return 0
}

# 1. Invalid RPC_BYPASS_PORTS fails closed AFTER installing pref 32765 blackhole
RPC_BYPASS_PORTS="9735"
if ensure_policy_routing; then exit 1; fi
[[ "${LAST_ERROR}" == "Invalid RPC_BYPASS_PORTS:"* ]]
[[ "${RULES}" == *$'32765:\tfrom 10.21.21.9 blackhole'* ]]
[[ "${RULES}" != *"32500:"* ]]
[[ "${RULES}" != *"32764:"* ]]

# 2. Valid Secure Mode installs LND sport bypasses and sweeps stale sport rules on other_ip
RULES+=$'32500:\tfrom 10.21.21.96 ipproto tcp sport 2106 lookup main\n'
RULES+=$'32500:\tfrom 10.21.21.96 to 10.21.21.0/24 lookup main\n'
RPC_BYPASS_PORTS=""
ensure_policy_routing
[[ "${RULES}" == *$'32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main'* ]]
[[ "${RULES}" == *$'32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main'* ]]
[[ "${RULES}" == *$'32500:\tfrom 10.21.21.9 ipproto tcp sport 10009 lookup main'* ]]
[[ "${RULES}" != *"10.21.21.96"* ]]
ipv4_rules_are_synced

# 3. Missing sport rule fails ipv4_rules_are_synced
RULES="$(printf '%s' "${RULES}" | grep -vF "sport 10009" || true)"$'\n'
if ipv4_rules_are_synced; then exit 1; fi

# 4. Tightened line 7150 fallback grep: sport rule at pref 32500 MUST NOT mask failed to-subnet add
RULES=$'32765:\tfrom 10.21.21.9 blackhole\n32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main\n'
FAIL_SUBNET_ADD=1
LAST_ERROR=""
if ensure_policy_routing; then exit 1; fi
[[ "${LAST_ERROR}" == *"Failed to add local bypass rule"* ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_docker_automatic_mode_rpc_bypass_multi_endpoint_stale_sweep_and_tight_greps():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
TARGET_CONTAINER_NAME="core-lightning_bitcoind_1"
TARGET_IMPL="cln"
DOCKER_TARGET_IP="10.9.9.9"
DOCKER_NETWORK_SUBNET="10.9.9.0/25"
BRIDGE_NAME="br-123456789abc"
LN_TARGET_PORT="9736"
FORWARDING_PORT="19735"
WG_IFACE="tunnelsatsv2"

refresh_docker_target_endpoints() {
    TARGET_IPV4_ENDPOINTS=(
        "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
        "10.21.21.9|10.21.0.0/16|10.21.0.1|0|100"
    )
}
fail_closed_policy_prerequisites_are_synced() { return 0; }
reconcile_kill_switch_is_clear() { return 0; }
verify_docker_target_routes() { return 0; }
check_docker_bridge_rp_filter() { return 0; }

RULES=""
FAIL_BRIDGE_BYPASS_ADD=0

ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "$*" == "rule show pref "* ]]; then
        local pref="${4}"
        printf '%s' "${RULES}" | grep "^${pref}:" || true
        return 0
    fi
    if [[ "$1 $2" == "rule add" ]]; then
        case "$*" in
            "rule add from "*" blackhole pref 32765")
                RULES+=$'32765:\tfrom '"$4"$' blackhole\n'
                return 0
                ;;
            "rule add from 10.9.9.0/25 to 10.9.9.0/25 table main pref 32500")
                if [ "${FAIL_BRIDGE_BYPASS_ADD}" = "1" ]; then
                    return 1
                fi
                RULES+=$'32500:\tfrom 10.9.9.0/25 to 10.9.9.0/25 lookup main\n'
                return 0
                ;;
            "rule add from "*" ipproto tcp sport "*" table main pref 32500")
                RULES+=$'32500:\tfrom '"$4"$' ipproto tcp sport '"$8"$' lookup main\n'
                return 0
                ;;
            "rule add from "*" to "*" table main pref 32500")
                RULES+=$'32500:\tfrom '"$4"$' to '"$6"$' lookup main\n'
                return 0
                ;;
            "rule add from "*" table 51820 pref 32764")
                RULES+=$'32764:\tfrom '"$4"$' lookup 51820\n'
                return 0
                ;;
            "rule add from "*" table 51820 pref 32763")
                RULES+=$'32763:\tfrom '"$4"$' lookup 51820\n'
                return 0
                ;;
            *) return 1 ;;
        esac
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ ipproto\ (tcp|6|ipproto-6)\ sport\ ([0-9]+)\ (table|lookup)\ main\ pref\ 32500$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local prt="${BASH_REMATCH[3]}"
            RULES="$(printf '%s' "${RULES}" | grep -vE "^32500:[[:space:]]+from[[:space:]]+${src//./\\.}(/32)?[[:space:]]+ipproto[[:space:]]+(tcp|6|ipproto-6)[[:space:]]+sport[[:space:]]+${prt}[[:space:]]+(lookup|table)[[:space:]]+main([[:space:]]|$)" || true)"
            [ -n "${RULES}" ] && RULES+=$'\n'
            return 0
        fi
        return 0
    fi
    if [[ "$*" == "-4 addr show dev "* ]]; then
        printf '    inet 10.9.0.2/24 scope global %s\n' "${WG_IFACE}"
        return 0
    fi
    if [[ "$1" == "route" ]]; then
        return 0
    fi
    return 1
}

iptables() {
    if [[ "$*" == "-S FORWARD" ]]; then
        printf '%s\n' \
            "-A FORWARD -s 10.9.9.9 ! -o tunnelsatsv2 -p tcp --sport 2106 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -s 10.9.9.9 ! -o tunnelsatsv2 -p tcp --sport 2107 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -s 10.9.9.9 ! -o tunnelsatsv2 -p tcp --sport 2110 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 2106 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 2107 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 2110 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP" \
            "-A FORWARD -i tunnelsatsv2 -o br-123456789abc -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment tunnelsats-forward-in -j ACCEPT" \
            "-A FORWARD -i tunnelsatsv2 -o br-123456789abc -d 10.9.9.9 -p tcp --dport 9736 -m conntrack --ctstate NEW -m comment --comment tunnelsats-forward-in -j ACCEPT"
        return 0
    fi
    return 0
}

# 1. Invalid RPC_BYPASS_PORTS fails closed AFTER installing pref 32765 blackholes for all endpoints
RPC_BYPASS_PORTS="53"
if ensure_docker_source_policy_rules; then exit 1; fi
[[ "${LAST_ERROR}" == "Invalid RPC_BYPASS_PORTS:"* ]]
[[ "${RULES}" == *$'32765:\tfrom 10.9.9.9 blackhole'* ]]
[[ "${RULES}" == *$'32765:\tfrom 10.21.21.9 blackhole'* ]]
[[ "${RULES}" != *"32500:"* ]]
[[ "${RULES}" != *"32764:"* ]]

# 2. Valid CLN installs sport 2106,2107,2110 for BOTH endpoints (10.9.9.9 and 10.21.21.9)
RPC_BYPASS_PORTS=""
ensure_policy_routing
for ep in "10.9.9.9" "10.21.21.9"; do
    for prt in 2106 2107 2110; do
        [[ "${RULES}" == *"32500:"$'\t'"from ${ep} ipproto tcp sport ${prt} lookup main"* ]]
    done
done
ipv4_rules_are_synced

# 3. Missing bridge local-to-local rule MUST NOT be masked by sport rules in ipv4_rules_are_synced or ensure_policy_routing
RULES="$(printf '%s' "${RULES}" | grep -vF "from 10.9.9.0/25 to 10.9.9.0/25" || true)"$'\n'
if ipv4_rules_are_synced; then exit 1; fi

FAIL_BRIDGE_BYPASS_ADD=1
LAST_ERROR=""
if ensure_policy_routing; then exit 1; fi
[[ "${LAST_ERROR}" == *"Failed to add local-to-local bypass rule"* ]]
FAIL_BRIDGE_BYPASS_ADD=0

# 4. Stale endpoint sweep removes sport rules for retired source
MANAGED_DOCKER_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
    "10.21.21.9|10.21.0.0/16|10.21.0.1|0|100"
    "10.21.0.99|10.21.0.0/16|10.21.0.1|0|100"
)
RULES+=$'32500:\tfrom 10.21.0.99 ipproto tcp sport 2106 lookup main\n'
remove_stale_docker_source_policy_rules
[[ "${DOCKER_STALE_POLICY_CHANGED}" == "1" ]]
[[ "${RULES}" != *"from 10.21.0.99 ipproto tcp sport 2106"* ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_rpc_bypass_cleanup_keep_tunnel_vs_full_decommission_and_k3s_exclusion():
    result = run_bash(
        r'''
source "$1"

remove_tagged_iptables_rules() { :; }
cleanup_legacy_connmark_mangle_rules() { :; }
cleanup_ipv6_containment() { :; }
get_target_subnet() { printf '10.21.21.0/24\n'; }
wg() { return 1; }
wg-quick() { return 0; }
iptables() { return 0; }
ip6tables() { return 0; }

# 1. --keep-tunnel preserves sport rules at pref 32500 while removing to-subnet and 51820
K3S_MODE="false"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.9.9.9"
DOCKER_NETWORK_SUBNET="10.9.9.0/25"
MANAGED_DOCKER_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
    "10.21.21.9|10.21.0.0/16|10.21.0.1|0|100"
)
DOCKER_POLICY_STATE_LOADED="true"
persist_managed_docker_policy_state

RULES=$'32500:\tfrom 10.9.9.9 to 10.9.9.0/25 lookup main\n32500:\tfrom 10.9.9.9 ipproto tcp sport 8080 lookup main\n32500:\tfrom 10.21.21.9 to 10.21.0.0/16 lookup main\n32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main\n32500:\tfrom 10.21.21.96 ipproto tcp sport 2106 lookup main\n32500:\tfrom 10.9.9.0/25 to 10.9.9.0/25 lookup main\n32764:\tfrom 10.9.9.9 lookup 51820\n32764:\tfrom 10.21.21.9 lookup 51820\n32765:\tfrom 10.9.9.9 blackhole\n32765:\tfrom 10.21.21.9 blackhole\n'

ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "$*" == "rule show pref "* ]]; then
        local pref="${4}"
        printf '%s' "${RULES}" | grep "^${pref}:" || true
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ ipproto\ (tcp|6|ipproto-6)\ sport\ ([0-9]+)\ (table|lookup)\ main\ pref\ 32500$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local prt="${BASH_REMATCH[3]}"
            RULES="$(printf '%s' "${RULES}" | grep -vE "^32500:[[:space:]]+from[[:space:]]+${src//./\\.}(/32)?[[:space:]]+ipproto[[:space:]]+(tcp|6|ipproto-6)[[:space:]]+sport[[:space:]]+${prt}[[:space:]]+(lookup|table)[[:space:]]+main([[:space:]]|$)" || true)"
            [ -n "${RULES}" ] && RULES+=$'\n'
            return 0
        fi
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ to\ ([^[:space:]]+)\ table\ main\ pref\ 32500$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local sub="${BASH_REMATCH[2]}"
            RULES="$(printf '%s' "${RULES}" | grep -vF "32500:"$'\t'"from ${src} to ${sub}" || true)"
            [ -n "${RULES}" ] && RULES+=$'\n'
            return 0
        fi
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ table\ 51820\ pref\ 32764$ ]]; then
            local src="${BASH_REMATCH[1]}"
            RULES="$(printf '%s' "${RULES}" | grep -vF "32764:"$'\t'"from ${src} lookup 51820" || true)"
            [ -n "${RULES}" ] && RULES+=$'\n'
            return 0
        fi
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ blackhole\ pref\ ([0-9]+)$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local prf="${BASH_REMATCH[2]}"
            RULES="$(printf '%s' "${RULES}" | grep -vF "${prf}:"$'\t'"from ${src} blackhole" || true)"
            [ -n "${RULES}" ] && RULES+=$'\n'
            return 0
        fi
        return 0
    fi
    return 0
}

cleanup_dataplane "--keep-tunnel"
[[ "${RULES}" == *"from 10.9.9.9 ipproto tcp sport 8080 lookup main"* ]]
[[ "${RULES}" == *"from 10.21.21.9 ipproto tcp sport 8080 lookup main"* ]]
[[ "${RULES}" == *"32765:"$'\t'"from 10.9.9.9 blackhole"* ]]
[[ "${RULES}" != *"from 10.9.9.9 to 10.9.9.0/25"* ]]
[[ "${RULES}" != *"32764:"* ]]

# 2. Full cleanup / decommission removes ALL sport rules and passes _verify_dataplane_decommissioned_inner
DECOMMISSION_SAVED_DOCKER_ENDPOINTS=("${MANAGED_DOCKER_IPV4_ENDPOINTS[@]}")
DECOMMISSION_SAVED_IPV6_ADDRESSES=()
DECOMMISSION_SAVED_IPV6_TABLE_MANAGED="false"
cleanup_dataplane
[[ "${RULES}" != *"sport"* ]]
[[ "${RULES}" != *"32500:"* ]]
[[ "${#MANAGED_DOCKER_IPV4_ENDPOINTS[@]}" == "0" ]]
_verify_dataplane_decommissioned_inner

# 3. K3S_MODE=true MUST NOT install any sport rules at pref 32500
K3S_MODE="true"
SECURE_MODE="false"
TARGET_IMPL="lnd"
DOCKER_TARGET_IP="10.42.1.7"
RPC_BYPASS_PORTS="8080,10009"
K3S_BYPASS_CIDRS="10.42.0.0/16"
K3S_BYPASS_RULE_PREF="32500"
K3S_TUNNEL_RULE_PREF="32764"
K3S_BLACKHOLE_RULE_PREF="32765"
K3S_RULE_PROTOCOL="200"
K3S_ADDED=""
remove_legacy_k3s_fwmark_rules() { K3S_LEGACY_POLICY_CHANGED="0"; return 0; }
ensure_k3s_policy_table_defaults() { K3S_TABLE_CHANGED="0"; return 0; }
remove_stale_k3s_policy_rules() { return 0; }
ensure_k3s_unknown_pod_containment() { return 0; }
RULES=""
ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "$*" == "rule show pref "* ]]; then
        local pref="${4}"
        printf '%s' "${RULES}" | grep "^${pref}:" || true
        return 0
    fi
    if [[ "$1 $2" == "rule add" ]]; then
        K3S_ADDED+="$*"$'\n'
        case "$*" in
            "rule add from "*" blackhole protocol 200 pref 32765")
                RULES+=$'32765:\tfrom '"$4"$' blackhole proto 200\n'
                return 0
                ;;
            "rule add from "*" to "*" table main protocol 200 pref 32500")
                RULES+=$'32500:\tfrom '"$4"$' to '"$6"$' lookup main proto 200\n'
                return 0
                ;;
            "rule add from "*" table 51820 protocol 200 pref 32764")
                RULES+=$'32764:\tfrom '"$4"$' lookup 51820 proto 200\n'
                return 0
                ;;
            *) return 1 ;;
        esac
    fi
    if [[ "$*" == "-4 addr show dev "* ]]; then
        printf '    inet 10.9.0.2/24 scope global %s\n' "${WG_IFACE}"
        return 0
    fi
    if [[ "$1" == "route" ]]; then
        return 0
    fi
    return 0
}
ensure_policy_routing
[[ "${K3S_ADDED}" != *"sport"* ]]
[[ "${RULES}" != *"sport"* ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_forward_in_hardening_all_modes_and_legacy_broad_rule_rejection():
    result = run_bash(
        r'''
source "$1"

WG_IFACE="tunnelsatsv2"
FORWARDING_PORT="19735"
LN_TARGET_PORT="9735"
BRIDGE_NAME="br-abcdef012345"
DOCKER_NETWORK_SUBNET="10.9.9.0/25"

fail_closed_policy_prerequisites_are_synced() { return 0; }
reconcile_kill_switch_is_clear() { return 0; }
get_target_subnet() { printf '10.21.21.0/24\n'; }
cleanup_legacy_connmark_mangle_rules() { LEGACY_MANGLE_RULES_REMOVED="0"; return 0; }
ensure_k3s_dns_protection() { K3S_DNS_CHANGED="0"; return 0; }
k3s_candidate_pod_guards_are_synced() { return 0; }
k3s_dns_protection_is_synced() { return 0; }
verify_k3s_target_routes() { return 0; }
verify_docker_target_routes() { return 0; }
docker_source_policy_rules_are_synced() { return 0; }

# Minimal stateful filter FORWARD + nat mock
FWD_RULES=""
NAT_PREROUTING=""
NAT_POSTROUTING=""

remove_tagged_iptables_rules() {
    local tbl="$1" chain="$2" tag="$3"
    if [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
        FWD_RULES="$(printf '%s' "${FWD_RULES}" | grep -vF "${tag}" || true)"
        if [ -n "${FWD_RULES}" ]; then FWD_RULES+=$'\n'; fi
    elif [ "${tbl}" = "nat" ] && [ "${chain}" = "PREROUTING" ]; then
        NAT_PREROUTING="$(printf '%s' "${NAT_PREROUTING}" | grep -vF "${tag}" || true)"
        if [ -n "${NAT_PREROUTING}" ]; then NAT_PREROUTING+=$'\n'; fi
    elif [ "${tbl}" = "nat" ] && [ "${chain}" = "POSTROUTING" ]; then
        NAT_POSTROUTING="$(printf '%s' "${NAT_POSTROUTING}" | grep -vF "${tag}" || true)"
        if [ -n "${NAT_POSTROUTING}" ]; then NAT_POSTROUTING+=$'\n'; fi
    fi
    return 0
}

iptables() {
    local tbl="filter"
    if [ "$1" = "-t" ]; then
        tbl="$2"
        shift 2
    fi
    local op="$1"
    local chain="$2"
    shift 2
    if [ "${op}" = "-S" ]; then
        if [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
            printf '%s' "${FWD_RULES}"
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "PREROUTING" ]; then
            printf '%s' "${NAT_PREROUTING}"
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "POSTROUTING" ]; then
            printf '%s' "${NAT_POSTROUTING}"
        fi
        return 0
    fi
    if [ "${op}" = "-I" ]; then
        if [[ "$1" =~ ^[0-9]+$ ]]; then
            shift
        fi
        local rule="-A ${chain} $*"
        if [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
            FWD_RULES+="${rule}"$'\n'
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "PREROUTING" ]; then
            NAT_PREROUTING+="${rule}"$'\n'
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "POSTROUTING" ]; then
            NAT_POSTROUTING="${rule}"$'\n'"${NAT_POSTROUTING}"
        fi
        return 0
    fi
    if [ "${op}" = "-C" ]; then
        local rule="-A ${chain} $*"
        if [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
            printf '%s' "${FWD_RULES}" | grep -qxF -- "${rule}"
            return $?
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "PREROUTING" ]; then
            printf '%s' "${NAT_PREROUTING}" | grep -qxF -- "${rule}"
            return $?
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "POSTROUTING" ]; then
            printf '%s' "${NAT_POSTROUTING}" | grep -qxF -- "${rule}"
            return $?
        fi
    fi
    return 0
}

# --- Case A: Secure Mode ---
K3S_MODE="false"
SECURE_MODE="true"
TARGET_IMPL="lnd"
DOCKER_TARGET_IP="10.21.21.9"
RPC_BYPASS_PORTS="off"
ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main\n32764:\tfrom 10.21.21.9 lookup 51820\n'
        return 0
    fi
    return 0
}

# Seed legacy broad rule
FWD_RULES=$'-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -m comment --comment tunnelsats-forward-in -j ACCEPT\n'
NAT_PREROUTING=""
NAT_POSTROUTING=""

ensure_nat_forward_rules
[[ "${NAT_CHANGED}" == "1" ]]
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-forward-in')" == "2" ]]
printf '%s' "${FWD_RULES}" | grep -qxF -- "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment tunnelsats-forward-in -j ACCEPT"
printf '%s' "${FWD_RULES}" | grep -qxF -- "-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -p tcp --dport 9735 -m conntrack --ctstate NEW -m comment --comment tunnelsats-forward-in -j ACCEPT"
ipv4_rules_are_synced

# Idempotent second call
ensure_nat_forward_rules
[[ "${NAT_CHANGED}" == "0" ]]

# Extra legacy broad rule alongside the 2 hardened rules MUST fail ipv4_rules_are_synced
FWD_RULES+=$'-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -m comment --comment tunnelsats-forward-in -j ACCEPT\n'
if ipv4_rules_are_synced; then exit 1; fi
ensure_nat_forward_rules
[[ "${NAT_CHANGED}" == "1" ]]
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-forward-in')" == "2" ]]
ipv4_rules_are_synced

# Missing NEW P2P rule fails ipv4_rules_are_synced
FWD_RULES="$(printf '%s' "${FWD_RULES}" | grep -vF -- '--ctstate NEW' || true)"$'\n'
if ipv4_rules_are_synced; then exit 1; fi

# --- Case B: Docker Automatic Mode ---
K3S_MODE="false"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.9.9.9"
LN_TARGET_PORT="9736"
ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '32500:\tfrom 10.9.9.0/25 to 10.9.9.0/25 lookup main\n32763:\tfrom 10.9.9.1 lookup 51820\n32764:\tfrom 10.9.9.0/25 lookup 51820\n'
        return 0
    fi
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '32500:\tfrom 10.9.9.0/25 to 10.9.9.0/25 lookup main\n'
        return 0
    fi
    if [[ "$*" == "rule show pref 32763" ]]; then
        printf '32763:\tfrom 10.9.9.1 lookup 51820\n'
        return 0
    fi
    return 0
}

FWD_RULES=$'-A FORWARD -i tunnelsatsv2 -o br-abcdef012345 -m comment --comment tunnelsats-forward-in -j ACCEPT\n'
NAT_PREROUTING=""
NAT_POSTROUTING=""

ensure_nat_forward_rules
[[ "${NAT_CHANGED}" == "1" ]]
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-forward-in')" == "2" ]]
printf '%s' "${FWD_RULES}" | grep -qxF -- "-A FORWARD -i tunnelsatsv2 -o br-abcdef012345 -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment tunnelsats-forward-in -j ACCEPT"
printf '%s' "${FWD_RULES}" | grep -qxF -- "-A FORWARD -i tunnelsatsv2 -o br-abcdef012345 -d 10.9.9.9 -p tcp --dport 9736 -m conntrack --ctstate NEW -m comment --comment tunnelsats-forward-in -j ACCEPT"
ipv4_rules_are_synced

# Extra legacy broad rule in Docker Automatic Mode fails sync and gets cleaned
FWD_RULES+=$'-A FORWARD -i tunnelsatsv2 -o br-abcdef012345 -m comment --comment tunnelsats-forward-in -j ACCEPT\n'
if ipv4_rules_are_synced; then exit 1; fi
ensure_nat_forward_rules
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-forward-in')" == "2" ]]
ipv4_rules_are_synced

# --- Case C: k3s Mode ---
K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
LN_TARGET_PORT="9735"
K3S_BYPASS_CIDRS="10.42.0.0/16"
K3S_BYPASS_RULE_PREF="32500"
K3S_TUNNEL_RULE_PREF="32764"
K3S_BLACKHOLE_RULE_PREF="32765"
K3S_RULE_PROTOCOL="200"
ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main proto 200\n32764:\tfrom 10.42.1.7 lookup 51820 proto 200\n32765:\tfrom 10.42.1.7 blackhole proto 200\n'
        return 0
    fi
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '32500:\tfrom 10.42.1.7 to 10.42.0.0/16 lookup main proto 200\n'
        return 0
    fi
    if [[ "$*" == "rule show pref 32765" ]]; then
        printf '32765:\tfrom 10.42.1.7 blackhole proto 200\n'
        return 0
    fi
    if [[ "$*" == "route show table 51820" ]]; then
        printf 'default dev tunnelsatsv2 metric 2\nblackhole default metric 3\n'
        return 0
    fi
    return 0
}

FWD_RULES=""
NAT_PREROUTING=""
NAT_POSTROUTING=""
ensure_nat_forward_rules
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-forward-in')" == "2" ]]
ipv4_rules_are_synced
'''
    )
    assert result.returncode == 0, result.stderr


def test_docker_automatic_mode_rp_filter_diagnostic_check():
    result = run_bash(
        r'''
source "$1"

CONF_DIR="${POLICY_TEST_STATE_FILE}.proc_conf"
BRIDGE_NAME="br-test123456"
mkdir -p "${CONF_DIR}/all" "${CONF_DIR}/${BRIDGE_NAME}"
PROC_SYS_NET_IPV4_CONF_DIR="${CONF_DIR}"
K3S_MODE="false"
SECURE_MODE="false"
RPC_BYPASS_PORTS_NORMALIZED="8080,10009"

err_file="${POLICY_TEST_STATE_FILE}.rpfilter.stderr"

# 1. all=1, bridge=0 -> max=1 -> WARN with sysctl advice, rc 0
printf '1\n' > "${CONF_DIR}/all/rp_filter"
printf '0\n' > "${CONF_DIR}/${BRIDGE_NAME}/rp_filter"
check_docker_bridge_rp_filter 2>"${err_file}"
[[ "$(cat "${err_file}")" == *"[WARN]"* ]]
[[ "$(cat "${err_file}")" == *"sudo sysctl -w net.ipv4.conf.all.rp_filter=2"* ]]

# 2. all=0, bridge=1 -> max=1 -> WARN
printf '0\n' > "${CONF_DIR}/all/rp_filter"
printf '1\n' > "${CONF_DIR}/${BRIDGE_NAME}/rp_filter"
check_docker_bridge_rp_filter 2>"${err_file}"
[[ "$(cat "${err_file}")" == *"[WARN]"* ]]

# 3. all=1, bridge=1 -> max=1 -> WARN
printf '1\n' > "${CONF_DIR}/all/rp_filter"
printf '1\n' > "${CONF_DIR}/${BRIDGE_NAME}/rp_filter"
check_docker_bridge_rp_filter 2>"${err_file}"
[[ "$(cat "${err_file}")" == *"[WARN]"* ]]

# 4. all=2, bridge=1 -> max=2 (loose) -> NO WARN
printf '2\n' > "${CONF_DIR}/all/rp_filter"
printf '1\n' > "${CONF_DIR}/${BRIDGE_NAME}/rp_filter"
check_docker_bridge_rp_filter 2>"${err_file}"
[[ ! -s "${err_file}" ]]

# 5. all=0, bridge=0 -> max=0 -> NO WARN
printf '0\n' > "${CONF_DIR}/all/rp_filter"
printf '0\n' > "${CONF_DIR}/${BRIDGE_NAME}/rp_filter"
check_docker_bridge_rp_filter 2>"${err_file}"
[[ ! -s "${err_file}" ]]

# 6. Disabled RPC bypass -> NO WARN even when all=1, bridge=1
printf '1\n' > "${CONF_DIR}/all/rp_filter"
printf '1\n' > "${CONF_DIR}/${BRIDGE_NAME}/rp_filter"
RPC_BYPASS_PORTS_NORMALIZED=""
check_docker_bridge_rp_filter 2>"${err_file}"
[[ ! -s "${err_file}" ]]

# 7. Non-Docker modes -> NO WARN
RPC_BYPASS_PORTS_NORMALIZED="8080,10009"
SECURE_MODE="true"
check_docker_bridge_rp_filter 2>"${err_file}"
[[ ! -s "${err_file}" ]]

SECURE_MODE="false"
K3S_MODE="true"
check_docker_bridge_rp_filter 2>"${err_file}"
[[ ! -s "${err_file}" ]]

# 8. Missing directory -> silent rc 0
K3S_MODE="false"
PROC_SYS_NET_IPV4_CONF_DIR="${CONF_DIR}.missing"
check_docker_bridge_rp_filter 2>"${err_file}"
[[ ! -s "${err_file}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_rpc_bypass_rejects_ephemeral_ports_default_and_custom_range():
    result = run_bash(
        r'''
source "$1"

TARGET_IMPL="lnd"
LN_TARGET_PORT="9735"
FORWARDING_PORT="19735"

# 1. Fallback range (32768-60999) when file is missing or malformed
PROC_SYS_NET_IPV4_LOCAL_PORT_RANGE="${POLICY_TEST_STATE_FILE}.missing_port_range"
for ephem_port in "32768" "40000" "60999" "8080,40000"; do
    RPC_BYPASS_PORTS="${ephem_port}"
    RPC_BYPASS_PORTS_NORMALIZED="8080"
    LAST_ERROR=""
    if normalize_rpc_bypass_ports; then
        echo "Expected ephemeral rejection for ${ephem_port}" >&2
        exit 1
    fi
    [[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "" ]]
    [[ "${LAST_ERROR}" == "Invalid RPC_BYPASS_PORTS:"* ]]
    [[ "${LAST_ERROR}" == *"overlaps host ephemeral port range (32768-60999)"* ]]
done

# Boundary ports outside 32768-60999 are accepted
RPC_BYPASS_PORTS="32767,61000"
normalize_rpc_bypass_ports
[[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "32767,61000" ]]

# Malformed file also falls back to 32768-60999
RANGE_FILE="${POLICY_TEST_STATE_FILE}.port_range"
printf 'not-a-range\n' > "${RANGE_FILE}"
PROC_SYS_NET_IPV4_LOCAL_PORT_RANGE="${RANGE_FILE}"
RPC_BYPASS_PORTS="40000"
if normalize_rpc_bypass_ports; then exit 1; fi
[[ "${LAST_ERROR}" == *"overlaps host ephemeral port range (32768-60999)"* ]]

# 2. Custom host ip_local_port_range file is honored
printf '15000\t20000\n' > "${RANGE_FILE}"
for ephem_port in "15000" "18000" "20000"; do
    RPC_BYPASS_PORTS="${ephem_port}"
    LAST_ERROR=""
    if normalize_rpc_bypass_ports; then
        echo "Expected custom ephemeral rejection for ${ephem_port}" >&2
        exit 1
    fi
    [[ "${LAST_ERROR}" == *"overlaps host ephemeral port range (15000-20000)"* ]]
done

RPC_BYPASS_PORTS="40000"
normalize_rpc_bypass_ports
[[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "40000" ]]

# Default LND and CLN ports remain valid
RPC_BYPASS_PORTS=""
TARGET_IMPL="lnd"
normalize_rpc_bypass_ports
[[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "8080,10009" ]]
TARGET_IMPL="cln"
LN_TARGET_PORT="9736"
normalize_rpc_bypass_ports
[[ "${RPC_BYPASS_PORTS_NORMALIZED}" == "2106,2107,2110" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_rpc_reply_only_forward_guard_lifecycle_and_decommission():
    result = run_bash(
        r'''
source "$1"

WG_IFACE="tunnelsatsv2"
FORWARDING_PORT="19735"
BRIDGE_NAME="br-abcdef012345"
DOCKER_NETWORK_SUBNET="10.9.9.0/25"

fail_closed_policy_prerequisites_are_synced() { return 0; }
reconcile_kill_switch_is_clear() { return 0; }
get_target_subnet() { printf '10.21.21.0/24\n'; }
cleanup_legacy_connmark_mangle_rules() { LEGACY_MANGLE_RULES_REMOVED="0"; return 0; }
cleanup_ipv6_containment() { :; }
ensure_k3s_dns_protection() { K3S_DNS_CHANGED="0"; return 0; }
k3s_candidate_pod_guards_are_synced() { return 0; }
k3s_dns_protection_is_synced() { return 0; }
verify_k3s_target_routes() { return 0; }
verify_docker_target_routes() { return 0; }
docker_source_policy_rules_are_synced() { return 0; }
wg() { return 1; }
wg-quick() { return 0; }
ip6tables() { return 0; }

FWD_RULES=""
NAT_PREROUTING=""
NAT_POSTROUTING=""

remove_tagged_iptables_rules() {
    local tbl="$1" chain="$2" tag="$3"
    if [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
        FWD_RULES="$(printf '%s' "${FWD_RULES}" | grep -vF "${tag}" || true)"
        if [ -n "${FWD_RULES}" ]; then FWD_RULES+=$'\n'; fi
    elif [ "${tbl}" = "nat" ] && [ "${chain}" = "PREROUTING" ]; then
        NAT_PREROUTING="$(printf '%s' "${NAT_PREROUTING}" | grep -vF "${tag}" || true)"
        if [ -n "${NAT_PREROUTING}" ]; then NAT_PREROUTING+=$'\n'; fi
    elif [ "${tbl}" = "nat" ] && [ "${chain}" = "POSTROUTING" ]; then
        NAT_POSTROUTING="$(printf '%s' "${NAT_POSTROUTING}" | grep -vF "${tag}" || true)"
        if [ -n "${NAT_POSTROUTING}" ]; then NAT_POSTROUTING+=$'\n'; fi
    fi
    return 0
}

iptables() {
    local tbl="filter"
    if [ "$1" = "-t" ]; then
        tbl="$2"
        shift 2
    fi
    local op="$1"
    local chain="$2"
    shift 2
    if [ "${op}" = "-S" ]; then
        if [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
            printf '%s' "${FWD_RULES}"
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "PREROUTING" ]; then
            printf '%s' "${NAT_PREROUTING}"
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "POSTROUTING" ]; then
            printf '%s' "${NAT_POSTROUTING}"
        fi
        return 0
    fi
    if [ "${op}" = "-I" ]; then
        local pos=""
        if [[ "$1" =~ ^[0-9]+$ ]]; then
            pos="$1"
            shift
        fi
        local rule="-A ${chain} $*"
        if [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
            if [ "${pos}" = "1" ]; then
                FWD_RULES="${rule}"$'\n'"${FWD_RULES}"
            else
                FWD_RULES+="${rule}"$'\n'
            fi
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "PREROUTING" ]; then
            NAT_PREROUTING+="${rule}"$'\n'
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "POSTROUTING" ]; then
            NAT_POSTROUTING="${rule}"$'\n'"${NAT_POSTROUTING}"
        fi
        return 0
    fi
    if [ "${op}" = "-C" ]; then
        local rule="-A ${chain} $*"
        if [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
            printf '%s' "${FWD_RULES}" | grep -qxF -- "${rule}"
            return $?
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "PREROUTING" ]; then
            printf '%s' "${NAT_PREROUTING}" | grep -qxF -- "${rule}"
            return $?
        elif [ "${tbl}" = "nat" ] && [ "${chain}" = "POSTROUTING" ]; then
            printf '%s' "${NAT_POSTROUTING}" | grep -qxF -- "${rule}"
            return $?
        fi
    fi
    if [ "${op}" = "-D" ]; then
        local rule="-A ${chain} $*"
        if [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
            FWD_RULES="$(printf '%s' "${FWD_RULES}" | awk -v target="${rule}" 'BEGIN{done=0} !done && $0==target {done=1; next} {print}')"
            if [ -n "${FWD_RULES}" ]; then FWD_RULES+=$'\n'; fi
            return 0
        fi
    fi
    return 0
}

# --- 1. Secure Mode: installs reply-only DROP guards at top of FORWARD ---
K3S_MODE="false"
SECURE_MODE="true"
TARGET_IMPL="lnd"
DOCKER_TARGET_IP="10.21.21.9"
LN_TARGET_PORT="9735"
RPC_BYPASS_PORTS=""
ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main\n32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main\n32500:\tfrom 10.21.21.9 ipproto tcp sport 10009 lookup main\n32764:\tfrom 10.21.21.9 lookup 51820\n'
        return 0
    fi
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main\n32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main\n32500:\tfrom 10.21.21.9 ipproto tcp sport 10009 lookup main\n'
        return 0
    fi
    return 0
}

FWD_RULES=""
NAT_PREROUTING=""
NAT_POSTROUTING=""

ensure_nat_forward_rules
[[ "${NAT_CHANGED}" == "1" ]]
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-rpc-reply-only')" == "2" ]]
printf '%s' "${FWD_RULES}" | grep -qxF -- "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 8080 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP"
printf '%s' "${FWD_RULES}" | grep -qxF -- "-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 10009 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP"
# Inserted at top of FORWARD
[[ "$(printf '%s' "${FWD_RULES}" | head -n 1)" == *"tunnelsats-rpc-reply-only"* ]]
ipv4_rules_are_synced

# Idempotent second call
ensure_nat_forward_rules
[[ "${NAT_CHANGED}" == "0" ]]

# Drift detection: extra stale guard fails sync and is cleaned by ensure_nat_forward_rules
FWD_RULES+=$'-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 9999 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP\n'
if ipv4_rules_are_synced; then exit 1; fi
ensure_nat_forward_rules
[[ "${NAT_CHANGED}" == "1" ]]
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-rpc-reply-only')" == "2" ]]
ipv4_rules_are_synced

# Drift detection: missing guard fails sync
FWD_RULES="$(printf '%s' "${FWD_RULES}" | grep -vF -- '--sport 10009' || true)"$'\n'
if ipv4_rules_are_synced; then exit 1; fi

# Disabling with RPC_BYPASS_PORTS=none removes all rpc-reply-only guards
RPC_BYPASS_PORTS="none"
ensure_nat_forward_rules
[[ "${NAT_CHANGED}" == "1" ]]
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-rpc-reply-only')" == "0" ]]

# Stray guard when disabled fails ipv4_rules_are_synced
ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main\n32764:\tfrom 10.21.21.9 lookup 51820\n'
        return 0
    fi
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '32500:\tfrom 10.21.21.9 to 10.21.21.0/24 lookup main\n'
        return 0
    fi
    return 0
}
ipv4_rules_are_synced
FWD_RULES+=$'-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 8080 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP\n'
if ipv4_rules_are_synced; then exit 1; fi

# --- 2. Docker Automatic Mode: multi-endpoint CLN installs 6 guards (2 sources x 3 ports) ---
K3S_MODE="false"
SECURE_MODE="false"
TARGET_IMPL="cln"
DOCKER_TARGET_IP="10.9.9.9"
LN_TARGET_PORT="9736"
RPC_BYPASS_PORTS=""
TARGET_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
    "10.21.21.9|10.21.0.0/16|10.21.0.1|0|100"
)
ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '32500:\tfrom 10.9.9.0/25 to 10.9.9.0/25 lookup main\n32763:\tfrom 10.9.9.1 lookup 51820\n32764:\tfrom 10.9.9.0/25 lookup 51820\n'
        return 0
    fi
    if [[ "$*" == "rule show pref 32500" ]]; then
        printf '32500:\tfrom 10.9.9.0/25 to 10.9.9.0/25 lookup main\n'
        return 0
    fi
    if [[ "$*" == "rule show pref 32763" ]]; then
        printf '32763:\tfrom 10.9.9.1 lookup 51820\n'
        return 0
    fi
    return 0
}

FWD_RULES=""
NAT_PREROUTING=""
NAT_POSTROUTING=""
ensure_nat_forward_rules
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-rpc-reply-only')" == "6" ]]
for ep in "10.9.9.9" "10.21.21.9"; do
    for prt in 2106 2107 2110; do
        printf '%s' "${FWD_RULES}" | grep -qxF -- "-A FORWARD -s ${ep} ! -o tunnelsatsv2 -p tcp --sport ${prt} -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP"
    done
done
ipv4_rules_are_synced

# Missing one endpoint guard fails sync
FWD_RULES="$(printf '%s' "${FWD_RULES}" | grep -vF -- '-s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 2110' || true)"$'\n'
if ipv4_rules_are_synced; then exit 1; fi
ensure_nat_forward_rules
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-rpc-reply-only')" == "6" ]]

# --- 3. cleanup_dataplane --keep-tunnel preserves rpc-reply-only; full cleanup removes it ---
MANAGED_DOCKER_IPV4_ENDPOINTS=()
DOCKER_POLICY_STATE_LOADED="true"
persist_managed_docker_policy_state
cleanup_dataplane "--keep-tunnel"
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-rpc-reply-only')" == "6" ]]
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-forward-in')" == "0" ]]

# Residual rpc-reply-only rule MUST fail _verify_dataplane_decommissioned_inner
ip() { return 0; }
DECOMMISSION_SAVED_DOCKER_ENDPOINTS=()
DECOMMISSION_SAVED_IPV6_ADDRESSES=()
DECOMMISSION_SAVED_IPV6_TABLE_MANAGED="false"
if _verify_dataplane_decommissioned_inner; then exit 1; fi
[[ "${LAST_ERROR}" == *"Failed to remove tagged IPv4 dataplane iptables rules"* ]]

# Full cleanup removes rpc-reply-only and passes decommission verification
cleanup_dataplane
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-rpc-reply-only')" == "0" ]]
_verify_dataplane_decommissioned_inner

# --- 4. K3S_MODE=true does NOT install tunnelsats-rpc-reply-only ---
K3S_MODE="true"
SECURE_MODE="false"
TARGET_IMPL="lnd"
DOCKER_TARGET_IP="10.42.1.7"
LN_TARGET_PORT="9735"
RPC_BYPASS_PORTS="8080,10009"
FWD_RULES=""
NAT_PREROUTING=""
NAT_POSTROUTING=""
ensure_nat_forward_rules
[[ "$(printf '%s' "${FWD_RULES}" | grep -c 'tunnelsats-rpc-reply-only')" == "0" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_rpc_bypass_strict_fail_closed_guard_ordering_and_keep_tunnel_pruning():
    result = run_bash(
        r'''
source "$1"

WG_IFACE="tunnelsatsv2"
DOCKER_NETWORK_SUBNET="10.9.9.0/25"
get_target_subnet() { printf '10.21.21.0/24\n'; }
cleanup_legacy_connmark_mangle_rules() { :; }
cleanup_ipv6_containment() { :; }
wg() { return 1; }
wg-quick() { return 0; }
ip6tables() { return 0; }

# --- 1. ensure_rpc_bypass_rules_for_source installs FORWARD guard BEFORE ip rule add sport ---
RULES=""
FWD_RULES=""
EVENTS=""
FAIL_GUARD_INSTALL=0

ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "$*" == "rule show pref "* ]]; then
        local pref="${4}"
        printf '%s' "${RULES}" | grep "^${pref}:" || true
        return 0
    fi
    if [[ "$1 $2" == "rule add" ]]; then
        if [[ "$*" =~ ^rule\ add\ from\ ([^[:space:]]+)\ ipproto\ tcp\ sport\ ([0-9]+)\ table\ main\ pref\ 32500$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local prt="${BASH_REMATCH[2]}"
            EVENTS+="ip_add:${src}:${prt}"$'\n'
            RULES+=$'32500:\tfrom '"${src}"$' ipproto tcp sport '"${prt}"$' lookup main\n'
            return 0
        fi
        case "$*" in
            "rule add from "*" blackhole pref 32765")
                RULES+=$'32765:\tfrom '"$4"$' blackhole\n'
                return 0
                ;;
            "rule add from "*" to "*" table main pref 32500")
                RULES+=$'32500:\tfrom '"$4"$' to '"$6"$' lookup main\n'
                return 0
                ;;
            "rule add from "*" table 51820 pref 32764")
                RULES+=$'32764:\tfrom '"$4"$' lookup 51820\n'
                return 0
                ;;
            *) return 1 ;;
        esac
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ ipproto\ (tcp|6|ipproto-6)\ sport\ ([0-9]+(-[0-9]+)?)\ (table|lookup)\ main\ pref\ 32500$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local prt="${BASH_REMATCH[3]}"
            EVENTS+="ip_del:${src}:${prt}"$'\n'
            RULES="$(printf '%s' "${RULES}" | grep -vE "^32500:[[:space:]]+from[[:space:]]+${src//./\\.}(/32)?[[:space:]]+ipproto[[:space:]]+(tcp|6|ipproto-6)[[:space:]]+sport[[:space:]]+${prt}[[:space:]]+(lookup|table)[[:space:]]+main([[:space:]]|$)" || true)"
            if [ -n "${RULES}" ]; then RULES+=$'\n'; fi
            return 0
        fi
        return 0
    fi
    if [[ "$*" == "-4 addr show dev "* ]]; then
        printf '    inet 10.9.0.2/24 scope global %s\n' "${WG_IFACE}"
        return 0
    fi
    if [[ "$1" == "route" ]]; then
        return 0
    fi
    return 0
}

iptables() {
    local tbl="filter"
    if [ "$1" = "-t" ]; then
        tbl="$2"
        shift 2
    fi
    local op="$1"
    local chain="$2"
    shift 2
    if [ "${op}" = "-S" ] && [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
        printf '%s' "${FWD_RULES}"
        return 0
    fi
    if [ "${op}" = "-C" ] && [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
        local rule="-A ${chain} $*"
        printf '%s' "${FWD_RULES}" | grep -qxF -- "${rule}"
        return $?
    fi
    if [ "${op}" = "-I" ] && [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
        if [ "${FAIL_GUARD_INSTALL}" = "1" ]; then
            EVENTS+="ipt_add_fail"$'\n'
            return 1
        fi
        if [[ "$1" =~ ^[0-9]+$ ]]; then
            shift
        fi
        local rule="-A ${chain} $*"
        if [[ "${rule}" =~ -s\ ([^[:space:]]+)\ .*\ --sport\ ([0-9]+)\ .*\ tunnelsats-rpc-reply-only ]]; then
            EVENTS+="ipt_add:${BASH_REMATCH[1]}:${BASH_REMATCH[2]}"$'\n'
        fi
        FWD_RULES="${rule}"$'\n'"${FWD_RULES}"
        return 0
    fi
    return 0
}

# 1a. If iptables -I FORWARD fails, ZERO pref 32500 sport rules are installed
FAIL_GUARD_INSTALL=1
RPC_BYPASS_PORTS_NORMALIZED="8080,10009"
LAST_ERROR=""
if ensure_rpc_bypass_rules_for_source "10.21.21.9"; then exit 1; fi
[[ "${LAST_ERROR}" == *"Failed to install reply-only FORWARD guard for 10.21.21.9 sport 8080"* ]]
[[ "${RULES}" != *"sport"* ]]
[[ "${EVENTS}" == $'ipt_add_fail\n' ]]

# 1b. Normal Secure Mode ensure_policy_routing installs guard BEFORE sport rule for every port
FAIL_GUARD_INSTALL=0
RULES=""
FWD_RULES=""
EVENTS=""
K3S_MODE="false"
SECURE_MODE="true"
TARGET_IMPL="lnd"
DOCKER_TARGET_IP="10.21.21.9"
LN_TARGET_PORT="9735"
FORWARDING_PORT="19735"
RPC_BYPASS_PORTS="8080,10009"
ensure_policy_routing
expected_events=$'ipt_add:10.21.21.9:8080\nip_add:10.21.21.9:8080\nipt_add:10.21.21.9:10009\nip_add:10.21.21.9:10009\n'
[[ "${EVENTS}" == "${expected_events}" ]]

# --- 2. cleanup_dataplane --keep-tunnel prunes unguarded sport rules and preserves guarded ones ---
# Keep guard ONLY for 10.21.21.9:8080; omit guard for 10.21.21.9:10009 and 10.9.9.9:2106
K3S_MODE="false"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.9.9.9"
MANAGED_DOCKER_IPV4_ENDPOINTS=(
    "10.9.9.9|10.9.9.0/25|10.9.9.1|1|101"
    "10.21.21.9|10.21.0.0/16|10.21.0.1|0|100"
)
DOCKER_POLICY_STATE_LOADED="true"
persist_managed_docker_policy_state

RULES=$'32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main\n32500:\tfrom 10.21.21.9 ipproto tcp sport 10009 lookup main\n32500:\tfrom 10.9.9.9 ipproto tcp sport 2106 lookup main\n32765:\tfrom 10.9.9.9 blackhole\n32765:\tfrom 10.21.21.9 blackhole\n'
FWD_RULES=$'-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 8080 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP\n'
EVENTS=""

remove_tagged_iptables_rules() {
    local tbl="$1" chain="$2" tag="$3"
    EVENTS+="rm_ipt:${tbl}:${chain}:${tag}"$'\n'
    if [ "${tbl}" = "filter" ] && [ "${chain}" = "FORWARD" ]; then
        FWD_RULES="$(printf '%s' "${FWD_RULES}" | grep -vF "${tag}" || true)"
        if [ -n "${FWD_RULES}" ]; then FWD_RULES+=$'\n'; fi
    fi
    return 0
}

cleanup_dataplane "--keep-tunnel"
# Guarded 10.21.21.9:8080 is preserved; unguarded 10.21.21.9:10009 and 10.9.9.9:2106 are deleted
[[ "${RULES}" == *"from 10.21.21.9 ipproto tcp sport 8080 lookup main"* ]]
[[ "${RULES}" != *"sport 10009"* ]]
[[ "${RULES}" != *"sport 2106"* ]]
[[ "${FWD_RULES}" == *"tunnelsats-rpc-reply-only"* ]]
[[ "${EVENTS}" != *"rm_ipt:filter:FORWARD:tunnelsats-rpc-reply-only"* ]]

# --- 3. Full cleanup_dataplane deletes pref 32500 sport rules BEFORE removing tunnelsats-rpc-reply-only ---
EVENTS=""
cleanup_dataplane
[[ "${RULES}" != *"sport"* ]]
[[ "${FWD_RULES}" != *"tunnelsats-rpc-reply-only"* ]]
ip_del_line="$(printf '%s' "${EVENTS}" | grep -n '^ip_del:10.21.21.9:8080$' | head -n 1 | cut -d: -f1)"
rm_guard_line="$(printf '%s' "${EVENTS}" | grep -n '^rm_ipt:filter:FORWARD:tunnelsats-rpc-reply-only$' | head -n 1 | cut -d: -f1)"
[[ -n "${ip_del_line}" && -n "${rm_guard_line}" ]]
[[ "${ip_del_line}" -lt "${rm_guard_line}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_rpc_reply_only_forward_pruning_never_wipes_active_guards_and_deduplicates_safely():
    """Deduplicating and pruning stale FORWARD guards must never wipe active guards or mis-match prefix IPs."""
    result = run_bash(
        r'''
source "$1"

SECURE_MODE="true"
K3S_MODE="false"
WG_IFACE="tunnelsatsv2"
DOCKER_TARGET_IP="10.21.21.9"
TARGET_IMPL="lnd"
LN_TARGET_PORT="9735"
FORWARDING_PORT="12345"
RPC_BYPASS_PORTS="8080"

RULE_8080="-A FORWARD -s 10.21.21.9/32 ! -o tunnelsatsv2 -p tcp -m tcp --sport 8080 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP"
RULE_96_8080="-A FORWARD -s 10.21.21.96/32 ! -o tunnelsatsv2 -p tcp -m tcp --sport 8080 -m conntrack --ctstate NEW,INVALID -m comment --comment tunnelsats-rpc-reply-only -j DROP"

# Seed a duplicate active guard for 10.21.21.9:8080 AND a prefix-colliding stale guard for 10.21.21.96:8080
FWD_RULES="${RULE_8080}
${RULE_8080}
${RULE_96_8080}
"
IP_RULES=$'32500:\tfrom 10.21.21.9 ipproto tcp sport 8080 lookup main\n'
MIN_ACTIVE_8080_COUNT=999
EVENTS=""

record_min_8080() {
    local cnt
    cnt="$(printf '%s' "${FWD_RULES}" | grep -Fc -- "${RULE_8080}" || true)"
    if [ "${cnt}" -lt "${MIN_ACTIVE_8080_COUNT}" ]; then
        MIN_ACTIVE_8080_COUNT="${cnt}"
    fi
}

ip() {
    if [[ "$1" == "rule" && "$2" == "show" ]]; then
        printf '%s' "${IP_RULES}"
        return 0
    fi
    if [[ "$1" == "rule" && "$2" == "del" ]]; then
        EVENTS+="ip_del:$*"$'\n'
        IP_RULES=""
        return 0
    fi
    return 0
}

iptables() {
    local args="$*"
    if [[ "${args}" == *"-S FORWARD"* ]]; then
        printf '%s' "${FWD_RULES}"
        return 0
    fi
    if [[ "${args}" == *"-C FORWARD"* ]]; then
        if [[ "${args}" == *"-s 10.21.21.9 "* && "${args}" == *"--sport 8080"* ]]; then
            printf '%s' "${FWD_RULES}" | grep -Fq -- "${RULE_8080}"
            return $?
        fi
        return 1
    fi
    if [[ "${args}" == *"-D FORWARD"* ]]; then
        EVENTS+="ipt_del:${args}"$'\n'
        # Remove only the FIRST matching copy (matching real iptables -D semantics)
        if [[ "${args}" == *"-s 10.21.21.96/32"* ]]; then
            FWD_RULES="$(printf '%s' "${FWD_RULES}" | awk -v target="${RULE_96_8080}" 'BEGIN{done=0} !done && $0==target {done=1; next} {print}')"$'\n'
        elif [[ "${args}" == *"-s 10.21.21.9/32"* ]]; then
            FWD_RULES="$(printf '%s' "${FWD_RULES}" | awk -v target="${RULE_8080}" 'BEGIN{done=0} !done && $0==target {done=1; next} {print}')"$'\n'
        fi
        record_min_8080
        return 0
    fi
    return 0
}

ensure_rpc_reply_only_forward_rules
# 1. Exact deduplication + stale 10.21.21.96 removal
final_cnt="$(printf '%s' "${FWD_RULES}" | grep -Fc -- "tunnelsats-rpc-reply-only" || true)"
[[ "${final_cnt}" -eq 1 ]]
printf '%s' "${FWD_RULES}" | grep -Fq -- "${RULE_8080}"
! printf '%s' "${FWD_RULES}" | grep -Fq -- "${RULE_96_8080}"
# 2. Active guard for 10.21.21.9:8080 NEVER dropped to 0 during pruning
[[ "${MIN_ACTIVE_8080_COUNT}" -ge 1 ]]

# 3. Disabling via RPC_BYPASS_PORTS=none must delete pref 32500 sport rule BEFORE removing FORWARD guard
RPC_BYPASS_PORTS="none"
EVENTS=""
ensure_rpc_reply_only_forward_rules
[[ -z "${IP_RULES}" ]]
final_cnt="$(printf '%s' "${FWD_RULES}" | grep -Fc -- "tunnelsats-rpc-reply-only" || true)"
[[ "${final_cnt}" -eq 0 ]]
ip_line="$(printf '%s' "${EVENTS}" | grep -n '^ip_del:' | head -n 1 | cut -d: -f1)"
ipt_line="$(printf '%s' "${EVENTS}" | grep -n '^ipt_del:' | head -n 1 | cut -d: -f1)"
[[ -n "${ip_line}" && -n "${ipt_line}" ]]
[[ "${ip_line}" -lt "${ipt_line}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_decommission_dataplane_clears_rpc_bypass_ports_in_written_state():
    """decommission_dataplane must clear RPC_BYPASS_PORTS_NORMALIZED before write_state."""
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
WG_IFACE="tunnelsatsv2"
DOCKER_TARGET_IP="10.21.21.9"
TARGET_IMPL="lnd"
RPC_BYPASS_PORTS_NORMALIZED="8080,10009"

cleanup_dataplane() { return 0; }
verify_dataplane_decommissioned() { return 0; }
persist_decommissioned_state() { return 0; }
persist_kill_switch_armed_state() { return 0; }
persist_protected_target_state() { return 0; }
discard_pending_activation_triggers() { return 0; }
ip() { return 0; }
wg() { return 1; }
wg-quick() { return 0; }

decommission_dataplane "req-rpc-clear"
[[ -z "${RPC_BYPASS_PORTS_NORMALIZED}" ]]
python3 - "${STATE_FILE}" <<'PYEOF'
import json, sys
with open(sys.argv[1], encoding="utf-8") as fh:
    state = json.load(fh)
assert state["decommissioned"] is True, state
assert state["rpc_bypass_ports"] == [], state
PYEOF
'''
    )
    assert result.returncode == 0, result.stderr


def test_issue_223_reconcile_failed_logs_last_error_and_cross_grade_recovery_hint():
    """Issue #223: every failed reconcile logs reconcile_failed + LAST_ERROR and emits cross-grade WARN hint in Secure Mode."""
    result = run_bash(
        r'''
source "$1"

LOG_FILE="${POLICY_TEST_STATE_FILE}.log"
log() {
    printf '%s %s\n' "$1" "$2" >> "${LOG_FILE}"
}

# 1. Secure Mode + kill_switch_armed=true + missing /data config + 10.9.9.* host remnants
K3S_MODE="false"
SECURE_MODE="true"
DOCKER_TARGET_IP="10.9.9.9"
ensure_reconcile_kill_switch() { return 0; }
ensure_ipv6_containment() { return 0; }
ipv6_containment_is_synced() { return 0; }
cleanup_dataplane() { return 0; }
detect_lightning_container() {
    DOCKER_TARGET_IP="10.21.21.9"
    TARGET_IMPL="lnd"
    TARGET_CONTAINER_NAME="lightning_lnd_1"
    return 0
}
ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '32762:\tfrom 10.9.9.0/25 blackhole\n32762:\tfrom 10.9.9.9 blackhole\n'
        return 0
    fi
    if [[ "$*" == "rule show pref 32762" ]]; then
        printf '32762:\tfrom 10.9.9.0/25 blackhole\n32762:\tfrom 10.9.9.9 blackhole\n'
        return 0
    fi
    if [[ "$*" == "route show" ]]; then
        printf '10.9.9.0/25 dev br-abc123 proto kernel scope link src 10.9.9.1\n'
        return 0
    fi
    return 0
}
iptables() { return 0; }

LAST_RECONCILE_EPOCH=0
if reconcile_once "periodic"; then
    exit 1
fi
[[ "${LAST_RECONCILE_EPOCH}" -gt 0 ]]
[[ "${LAST_RECONCILE_FAILED}" == "true" ]]
[[ "${LAST_FAILED_WG_CFG_SIG}" == "" ]]
grep -qF 'ERROR reconcile_failed reason=periodic error=No WireGuard config found in /data' "${LOG_FILE}"
grep -qE '^WARN .*app-data/tunnelsats-data/.*tunnelsats-community' "${LOG_FILE}"
grep -qF '10.9.9.*' "${LOG_FILE}"
python3 - "${LOG_FILE}" <<'PYEOF'
import sys
text = open(sys.argv[1], encoding="utf-8").read()
assert "\u2014" not in text, f"Found em dash in log output: {text!r}"
PYEOF

# 2. Secure Mode + kill_switch_armed=true + missing /data config WITHOUT 10.9.9.* remnants
: > "${LOG_FILE}"
ip() { return 0; }
if reconcile_once "periodic"; then
    exit 1
fi
grep -qF 'ERROR reconcile_failed reason=periodic error=No WireGuard config found in /data' "${LOG_FILE}"
grep -qE '^WARN .*app-data/tunnelsats-data/.*tunnelsats-community' "${LOG_FILE}"
! grep -qF '10.9.9.*' "${LOG_FILE}"

# 3. Standard Mode failure path logs reconcile_failed + exact LAST_ERROR
: > "${LOG_FILE}"
SECURE_MODE="false"
DOCKER_SOCK="${POLICY_TEST_STATE_FILE}.missing.sock"
LAST_RECONCILE_EPOCH=0
if reconcile_once "manual" "req-std-fail"; then
    exit 1
fi
[[ "${LAST_RECONCILE_EPOCH}" -gt 0 ]]
grep -qF 'ERROR reconcile_failed reason=manual error=Docker socket unavailable' "${LOG_FILE}"
[[ "$(grep -c '^ERROR reconcile_failed ' "${LOG_FILE}")" == "1" ]]

# 4. k3s failure path logs reconcile_failed + exact LAST_ERROR
: > "${LOG_FILE}"
K3S_MODE="true"
SECURE_MODE="false"
detect_lightning_container() {
    LAST_ERROR="k3s: No running LND/CLN pod detected"
    return 1
}
ensure_k3s_pre_discovery_containment() { return 0; }
LAST_RECONCILE_EPOCH=0
if reconcile_once "periodic"; then
    exit 1
fi
[[ "${LAST_RECONCILE_EPOCH}" -gt 0 ]]
grep -qF 'ERROR reconcile_failed reason=periodic error=k3s: No running LND/CLN pod detected' "${LOG_FILE}"

# 5. Secure Mode detect_lightning_container failure clears default DOCKER_TARGET_IP="10.9.9.9"
unset -f detect_lightning_container
source "$1"
K3S_MODE="false"
SECURE_MODE="true"
DOCKER_TARGET_IP="10.9.9.9"
timeout() { return 1; }
if detect_lightning_container; then
    exit 1
fi
[[ -z "${DOCKER_TARGET_IP}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_issue_223_main_loop_failure_backoff_and_immediate_triggers():
    """Issue #223: persistent failures back off to RECONCILE_INTERVAL while manual, restart, and config_change run immediately."""
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
RECONCILE_INTERVAL=30
STATE_FILE="${POLICY_TEST_STATE_FILE}.state.json"
RECONCILE_TRIGGER_DIR="${POLICY_TEST_STATE_FILE}.reconcile_trigger.d"
RECONCILE_RESULT_DIR="${POLICY_TEST_STATE_FILE}.reconcile_result.d"
RECONCILE_TRIGGER_LEGACY="${POLICY_TEST_STATE_FILE}.reconcile_trigger_legacy"
RECONCILE_RESULT_LEGACY="${POLICY_TEST_STATE_FILE}.reconcile_result_legacy.json"
DECOMMISSION_TRIGGER_DIR="${POLICY_TEST_STATE_FILE}.decomm_trigger.d"
DECOMMISSION_RESULT_DIR="${POLICY_TEST_STATE_FILE}.decomm_result.d"
RESTART_TRIGGER="${POLICY_TEST_STATE_FILE}.restart_trigger"

CALL_LOG="${POLICY_TEST_STATE_FILE}.calls"
: > "${CALL_LOG}"
TICK_FILE="${POLICY_TEST_STATE_FILE}.tick"
printf '0\n' > "${TICK_FILE}"
CLOCK_FILE="${POLICY_TEST_STATE_FILE}.clock"
printf '1000\n' > "${CLOCK_FILE}"

# Deterministic virtual clock + tick driver inside main_loop
date() {
    if [[ "${1:-}" == "+%s" ]]; then
        cat "${CLOCK_FILE}"
        return 0
    fi
    command date "$@"
}

ensure_reconcile_kill_switch() { return 0; }
ensure_ipv6_containment() { return 0; }
ipv6_containment_is_synced() { return 0; }
cleanup_dataplane() { return 0; }
preserve_fail_closed_dataplane() { return 0; }
detect_lightning_container() {
    DOCKER_TARGET_IP="10.21.21.9"
    TARGET_IMPL="lnd"
    TARGET_CONTAINER_NAME="lightning_lnd_1"
    return 0
}
ensure_wg_up() {
    local cfg
    cfg="$(read_wg_config_path)"
    if [ -z "${cfg}" ]; then
        LAST_ERROR="No WireGuard config found in /data"
        return 1
    fi
    LAST_ERROR="Simulated post-config failure"
    return 1
}
wg() { return 1; }
ip() { return 0; }
iptables() { return 0; }

# Spy around run_reconcile_with_watchdog by wrapping it cleanly in test harness
eval "$(declare -f run_reconcile_with_watchdog | sed '1s/^run_reconcile_with_watchdog/_orig_run_reconcile_with_watchdog/')"
run_reconcile_with_watchdog() {
    printf '%s|%s|%s\n' "$(cat "${CLOCK_FILE}")" "$1" "${2:-}" >> "${CALL_LOG}"
    _orig_run_reconcile_with_watchdog "$@"
}

sleep() {
    # Let the watchdog timer subshell (sleep ${RECONCILE_CYCLE_TIMEOUT}) run real sleep
    if [ "${1:-}" != "2" ]; then
        command sleep "$@"
        return $?
    fi
    local tick
    tick="$(cat "${TICK_FILE}")"
    tick=$((tick + 1))
    printf '%s\n' "${tick}" > "${TICK_FILE}"
    case "${tick}" in
        1) printf '1002\n' > "${CLOCK_FILE}" ;;
        2) printf '1010\n' > "${CLOCK_FILE}" ;;
        3) printf '1025\n' > "${CLOCK_FILE}" ;;
        4)
            printf '1027\n' > "${CLOCK_FILE}"
            ensure_reconcile_dirs
            printf 'req-manual-1\n' > "${RECONCILE_TRIGGER_DIR}/req-manual-1.trigger"
            ;;
        5)
            printf '1029\n' > "${CLOCK_FILE}"
            printf 'restart\n' > "${RESTART_TRIGGER}"
            ;;
        6)
            printf '1031\n' > "${CLOCK_FILE}"
            printf '[Interface]\nPrivateKey = fake\n# VPNPort: 19735\n' > "${WG_DATA_DIR}/tunnelsats.conf"
            ;;
        7)
            # Same failing config -> backoff must hold at 1033 (< 30s after 1031)
            printf '1033\n' > "${CLOCK_FILE}"
            ;;
        8)
            # 34s after 1031 -> periodic retry fires
            printf '1065\n' > "${CLOCK_FILE}"
            ;;
        *)
            exit 0
            ;;
    esac
}

( main_loop )

python3 - "${CALL_LOG}" <<'PYEOF'
import sys
rows = [line.strip() for line in open(sys.argv[1], encoding="utf-8") if line.strip()]
expected = [
    "1000|periodic|",
    "1027|manual|req-manual-1",
    "1029|restart|",
    "1031|config_change|",
    "1065|periodic|",
]
assert rows == expected, f"Expected {expected}, got {rows}"
PYEOF
'''
    )
    assert result.returncode == 0, result.stderr


def test_issue_223_concurrent_config_import_during_failure_or_timeout_retries_immediately():
    """Issue #223: config replaced mid-failure or mid-timeout must not poison LAST_FAILED_WG_CFG_SIG."""
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="true"
STATE_FILE="${POLICY_TEST_STATE_FILE}.state.json"
WG_CFG="${WG_DATA_DIR}/tunnelsats.conf"
printf '[Interface]\nPrivateKey = old-broken-key\n# VPNPort: 19735\n' > "${WG_CFG}"
OLD_SIG="$(compute_wg_config_signature)"

ensure_reconcile_kill_switch() { return 0; }
ensure_ipv6_containment() { return 0; }
ipv6_containment_is_synced() { return 0; }
cleanup_dataplane() { return 0; }
detect_lightning_container() {
    DOCKER_TARGET_IP="10.21.21.9"
    TARGET_IMPL="lnd"
    TARGET_CONTAINER_NAME="lightning_lnd_1"
    return 0
}
ip() { return 0; }
iptables() { return 0; }
wg() { return 1; }
wg-quick() { return 0; }

# 1. Config is replaced AFTER ensure_wg_up reads the old config (during downstream failure / fail_reconcile_closed).
#    LAST_FAILED_WG_CFG_SIG MUST keep OLD_SIG so main_loop immediately detects NEW_SIG != LAST_FAILED_WG_CFG_SIG.
ensure_wg_up() {
    APPLIED_WG_CFG_SIG="$(compute_wg_config_signature)"
    FORWARDING_PORT="19735"
    return 0
}
wireguard_handshake_is_fresh() {
    # Simulate an operator importing a corrected config while this cycle fails closed
    printf '[Interface]\nPrivateKey = new-fixed-key\n# VPNPort: 19735\n' > "${WG_CFG}"
    LAST_ERROR="WireGuard handshake stale"
    return 1
}

if reconcile_once "periodic"; then
    exit 1
fi
NEW_SIG="$(compute_wg_config_signature)"
[[ "${NEW_SIG}" != "${OLD_SIG}" ]]
[[ "${LAST_RECONCILE_FAILED}" == "true" ]]
[[ "${LAST_FAILED_WG_CFG_SIG}" == "${OLD_SIG}" ]]
[[ "${LAST_FAILED_WG_CFG_SIG}" != "${NEW_SIG}" ]]

# 2. Config is replaced while a reconcile worker hangs and hits the watchdog timeout.
#    LAST_FAILED_WG_CFG_SIG MUST keep pre-timeout signature (NEW_SIG), NOT POST_TIMEOUT_SIG.
RECONCILE_CYCLE_TIMEOUT=1
_run_reconcile_cycle() {
    printf '[Interface]\nPrivateKey = newer-post-timeout-key\n# VPNPort: 19735\n' > "${WG_CFG}"
    sleep 5
    return 0
}
if run_reconcile_with_watchdog "periodic"; then
    exit 1
fi
POST_TIMEOUT_SIG="$(compute_wg_config_signature)"
[[ "${POST_TIMEOUT_SIG}" != "${NEW_SIG}" ]]
[[ "${LAST_RECONCILE_FAILED}" == "true" ]]
[[ "${LAST_FAILED_WG_CFG_SIG}" == "${NEW_SIG}" ]]
[[ "${LAST_FAILED_WG_CFG_SIG}" != "${POST_TIMEOUT_SIG}" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_issue_223_secure_mode_decommission_sweeps_standard_mode_remnants_and_preserves_keep_tunnel_and_k3s():
    """Issue #223: Secure Mode decommission sweeps all 10.9.9.* remnants; keep_tunnel=true preserves them; k3s untouched."""
    result = run_bash(
        r'''
source "$1"

remove_tagged_iptables_rules() { :; }
cleanup_legacy_connmark_mangle_rules() { :; }
cleanup_ipv6_containment() { :; }
# Simulate bridge already gone so get_target_subnet 10.9.9.9 falls back to 10.21.0.0/16
get_target_subnet() { printf '10.21.0.0/16\n'; }
wg() { return 1; }
wg-quick() { return 0; }
iptables() { return 0; }
ip6tables() { return 0; }
persist_decommissioned_state() { return 0; }
persist_kill_switch_armed_state() { return 0; }
discard_pending_activation_triggers() { return 0; }

INITIAL_RULES=$'32500:\tfrom 10.9.9.0/25 to 10.9.9.0/25 lookup main\n32500:\tfrom 10.9.9.9 to 10.9.9.0/25 lookup main\n32500:\tfrom 10.9.9.9 ipproto tcp sport 8080 lookup main\n32500:\tfrom 10.21.21.9 to 10.21.0.0/16 lookup main\n32762:\tfrom 10.9.9.0/25 blackhole\n32762:\tfrom 10.9.9.0/25 blackhole\n32762:\tfrom 10.9.9.9 blackhole\n32762:\tfrom 10.21.21.9 blackhole\n32762:\tfrom 10.21.21.96 blackhole\n32763:\tfrom 10.9.9.1 lookup 51820\n32764:\tfrom 10.9.9.0/25 table 51820\n32764:\tfrom 10.9.9.9 lookup 51820\n32764:\tfrom 10.21.21.9 lookup 51820\n32765:\tfrom 10.9.9.0/25 blackhole\n32765:\tfrom 10.9.9.9 blackhole\n32765:\tfrom 10.21.21.9 blackhole\n'

RULES="${INITIAL_RULES}"
STUBBORN_RULE=""

remove_first_matching_rule() {
    local pattern="$1"
    RULES="$(python3 - "$RULES" "$pattern" "$STUBBORN_RULE" <<'PYEOF'
import re, sys
lines = [l for l in sys.argv[1].splitlines() if l]
pat = re.compile(sys.argv[2])
stubborn = sys.argv[3]
removed = False
out = []
for line in lines:
    if not removed and pat.search(line):
        if stubborn and stubborn in line:
            out.append(line)
        else:
            removed = True
        continue
    out.append(line)
print("\n".join(out) + ("\n" if out else ""), end="")
PYEOF
)"
}

ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "$*" == "rule show pref "* ]]; then
        local pref="$4"
        printf '%s' "${RULES}" | grep "^${pref}:" || true
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ ipproto\ (tcp|6|ipproto-6)\ sport\ ([0-9]+)\ (table|lookup)\ main\ pref\ 32500$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local prt="${BASH_REMATCH[3]}"
            remove_first_matching_rule "^32500:\s+from\s+${src//./\\.}(?:/32)?\s+ipproto\s+(?:tcp|6|ipproto-6)\s+sport\s+${prt}\s+(?:lookup|table)\s+main(?:\s|$)"
            return 0
        fi
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ to\ ([^[:space:]]+)\ (table|lookup)\ main\ pref\ 32500$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local sub="${BASH_REMATCH[2]}"
            remove_first_matching_rule "^32500:\s+from\s+${src//./\\.}(?:/32)?\s+to\s+${sub//./\\.}\s+(?:lookup|table)\s+main(?:\s|$)"
            return 0
        fi
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ (table|lookup)\ 51820\ pref\ ([0-9]+)$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local prf="${BASH_REMATCH[3]}"
            remove_first_matching_rule "^${prf}:\s+from\s+${src//./\\.}(?:/32)?\s+(?:lookup|table)\s+51820(?:\s|$)"
            return 0
        fi
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ (table|lookup)\ 51820$ ]]; then
            local src="${BASH_REMATCH[1]}"
            remove_first_matching_rule "^\d+:\s+from\s+${src//./\\.}(?:/32)?\s+(?:lookup|table)\s+51820(?:\s|$)"
            return 0
        fi
        if [[ "$*" =~ ^rule\ del\ from\ ([^[:space:]]+)\ blackhole\ pref\ ([0-9]+)$ ]]; then
            local src="${BASH_REMATCH[1]}"
            local prf="${BASH_REMATCH[2]}"
            remove_first_matching_rule "^${prf}:\s+from\s+${src//./\\.}(?:/32)?\s+blackhole(?:\s|$)"
            return 0
        fi
        return 0
    fi
    return 0
}

# 1. Secure Mode keep_tunnel=true MUST NOT delete ANY 10.9.9.* rules (even if DOCKER_TARGET_IP is 10.9.9.9)
K3S_MODE="false"
SECURE_MODE="true"
DOCKER_TARGET_IP="10.9.9.9"
cleanup_dataplane "--keep-tunnel"
[[ "${RULES}" == *"32500:"$'\t'"from 10.9.9.0/25 to 10.9.9.0/25 lookup main"* ]]
[[ "${RULES}" == *"32500:"$'\t'"from 10.9.9.9 to 10.9.9.0/25 lookup main"* ]]
[[ "${RULES}" == *"32500:"$'\t'"from 10.9.9.9 ipproto tcp sport 8080 lookup main"* ]]
[[ "${RULES}" == *"32762:"$'\t'"from 10.9.9.0/25 blackhole"* ]]
[[ "${RULES}" == *"32762:"$'\t'"from 10.9.9.9 blackhole"* ]]
[[ "${RULES}" == *"32763:"$'\t'"from 10.9.9.1 lookup 51820"* ]]
[[ "${RULES}" == *"32764:"$'\t'"from 10.9.9.0/25 table 51820"* ]]
[[ "${RULES}" == *"32764:"$'\t'"from 10.9.9.9 lookup 51820"* ]]
[[ "${RULES}" == *"32765:"$'\t'"from 10.9.9.0/25 blackhole"* ]]
[[ "${RULES}" == *"32765:"$'\t'"from 10.9.9.9 blackhole"* ]]

# 2. Secure Mode explicit decommission (keep_tunnel=false) removes ALL 10.9.9.* rules and verifies clean
RULES="${INITIAL_RULES}"
DOCKER_TARGET_IP="10.21.21.9"
decommission_dataplane "req-sec-decomm"
[[ "${DECOMMISSIONED}" == "true" ]]
! printf '%s' "${RULES}" | grep -qE '10\.9\.9\.'
[[ -z "${RULES}" ]]

# 3. Secure Mode verification MUST fail closed if a 10.9.9.* rule survives teardown
RULES="${INITIAL_RULES}"
STUBBORN_RULE="from 10.9.9.9 blackhole"
DECOMMISSIONED="false"
if decommission_dataplane "req-sec-decomm-stuck"; then
    exit 1
fi
[[ "${DECOMMISSIONED}" == "false" ]]
[[ "${RULES}" == *"from 10.9.9.9 blackhole"* ]]
STUBBORN_RULE=""

# 3b. Secure Mode decommission / cleanup / verification MUST fail non-destructively when a live
#     Community (Standard Mode) daemon owns 10.9.9.0/25: zero 10.9.9.* rules, iptables, table 51820,
#     or WireGuard interface may be torn down.
RULES="${INITIAL_RULES}"
ROUTES=$'10.9.9.0/25 dev br-abc123 proto kernel scope link src 10.9.9.1\n'
NAT_POSTROUTING=$'-A POSTROUTING -s 10.9.9.0/25 -o tunnelsatsv2 -m comment --comment "tunnelsats-masq" -j MASQUERADE\n'
FLUSH_CALLS=0
WG_DOWN_CALLS=0
IPT_REMOVE_CALLS=0
remove_tagged_iptables_rules() { IPT_REMOVE_CALLS=$((IPT_REMOVE_CALLS + 1)); }
wg() { return 0; }
wg-quick() { WG_DOWN_CALLS=$((WG_DOWN_CALLS + 1)); return 0; }
iptables() {
    if [[ "$*" == "-t nat -S POSTROUTING" ]]; then
        printf '%s' "${NAT_POSTROUTING}"
        return 0
    fi
    return 0
}
eval "$(declare -f ip | sed '1s/^ip/_base_ip/')"
ip() {
    if [[ "$*" == "route show" ]]; then
        printf '%s' "${ROUTES}"
        return 0
    fi
    if [[ "$*" == "route flush table 51820" ]]; then
        FLUSH_CALLS=$((FLUSH_CALLS + 1))
        return 0
    fi
    _base_ip "$@"
}
DECOMMISSIONED="false"
DOCKER_TARGET_IP="10.21.21.9"
if decommission_dataplane "req-sec-decomm-live-community"; then
    exit 1
fi
[[ "${DECOMMISSIONED}" == "false" ]]
[[ "${LAST_ERROR}" == "SecureMode: Active Standard Mode"* ]]
[[ "${FLUSH_CALLS}" == "0" ]]
[[ "${WG_DOWN_CALLS}" == "0" ]]
[[ "${IPT_REMOVE_CALLS}" == "0" ]]
[[ "${RULES}" == "${INITIAL_RULES}" ]]
if cleanup_dataplane; then
    exit 1
fi
[[ "${IPT_REMOVE_CALLS}" == "0" ]]
[[ "${RULES}" == "${INITIAL_RULES}" ]]
if _verify_dataplane_decommissioned_inner; then
    exit 1
fi
[[ "${RULES}" == "${INITIAL_RULES}" ]]
ROUTES=""
NAT_POSTROUTING=""
wg() { return 1; }
remove_tagged_iptables_rules() { :; }

# 4. K3S_MODE=true MUST leave 10.9.9.* rules 100% untouched during full cleanup and verification
RULES=$'32762:\tfrom 10.9.9.0/25 blackhole\n32765:\tfrom 10.9.9.9 blackhole\n'
K3S_MODE="true"
SECURE_MODE="false"
DOCKER_TARGET_IP="10.42.1.7"
cleanup_k3s_policy_rules() { return 0; }
cleanup_k3s_dns_protection() { return 0; }
remove_k3s_subnet_quarantine() { return 0; }
cleanup_dataplane
[[ "${RULES}" == *"32762:"$'\t'"from 10.9.9.0/25 blackhole"* ]]
[[ "${RULES}" == *"32765:"$'\t'"from 10.9.9.9 blackhole"* ]]
_verify_dataplane_decommissioned_inner
'''
    )
    assert result.returncode == 0, result.stderr


def test_issue_223_secure_mode_active_bridge_conflict_and_corunning_standard_mode_safety():
    """Issue #223: Secure Mode fails closed on active 10.9.9.0/25 bridge, stays non-destructive for live Standard Mode, and ignores linkdown."""
    result = run_bash(
        r'''
source "$1"

LOG_FILE="${POLICY_TEST_STATE_FILE}.log"
log() { printf '%s %s\n' "$1" "$2" >> "${LOG_FILE}"; }

WG_CFG="${WG_DATA_DIR}/tunnelsats.conf"
printf '[Interface]\nPrivateKey = key-v1\n# VPNPort: 19735\n' > "${WG_CFG}"

K3S_MODE="false"
SECURE_MODE="true"
CLEANUP_CALLED=0
KS_CALLED=0
RULES=""
ROUTES=""
NAT_POSTROUTING=""

cleanup_dataplane() { CLEANUP_CALLED=$((CLEANUP_CALLED + 1)); return 0; }
ensure_reconcile_kill_switch() { KS_CALLED=$((KS_CALLED + 1)); return 0; }
ensure_ipv6_containment() { return 0; }
ipv6_containment_is_synced() { return 0; }
ensure_wg_up() { FORWARDING_PORT="19735"; APPLIED_WG_CFG_SIG="$(compute_wg_config_signature)"; return 0; }
wireguard_handshake_is_fresh() { return 0; }
ensure_policy_routing() { POLICY_CHANGED="0"; return 0; }
ensure_nat_forward_rules() { NAT_CHANGED="0"; return 0; }
remove_reconcile_kill_switch() { return 0; }
record_protected_target() { return 0; }
detect_lightning_container() {
    DOCKER_TARGET_IP="10.21.21.9"
    TARGET_IMPL="lnd"
    TARGET_CONTAINER_NAME="lightning_lnd_1"
    LN_TARGET_PORT="9735"
    return 0
}
get_target_subnet() { printf '10.21.0.0/16\n'; }
fail_closed_policy_prerequisites_are_synced() { return 0; }
rpc_bypass_rules_are_synced_for_source() { return 0; }
reconcile_kill_switch_is_clear() { return 0; }
nat_forward_rules_are_synced() { return 0; }
wg() { return 0; }
ip() {
    if [[ "$*" == "rule show" ]]; then
        printf '%s' "${RULES}"
        return 0
    fi
    if [[ "$*" == "rule show pref "* ]]; then
        local pref="$4"
        printf '%s' "${RULES}" | grep "^${pref}:" || true
        return 0
    fi
    if [[ "$*" =~ ^rule\ add\ from\ ([^[:space:]]+)\ blackhole\ pref\ ([0-9]+)$ ]]; then
        local src="${BASH_REMATCH[1]}"
        local prf="${BASH_REMATCH[2]}"
        RULES+="${prf}:"$'\t'"from ${src} blackhole"$'\n'
        return 0
    fi
    if [[ "$*" == "route show" ]]; then
        printf '%s' "${ROUTES}"
        return 0
    fi
    return 0
}
iptables() {
    if [[ "$*" == "-t nat -S POSTROUTING" ]]; then
        printf '%s' "${NAT_POSTROUTING}"
        return 0
    fi
    if [[ "$*" == "-t nat -S PREROUTING" ]]; then
        printf '%s' "${NAT_PREROUTING:-}"
        return 0
    fi
    if [[ "$*" == "-S FORWARD" ]]; then
        printf '%s\n' \
            '-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment "tunnelsats-forward-in" -j ACCEPT' \
            '-A FORWARD -i tunnelsatsv2 -d 10.21.21.9 -p tcp --dport 9735 -m conntrack --ctstate NEW -m comment --comment "tunnelsats-forward-in" -j ACCEPT' \
            '-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 8080 -m conntrack --ctstate NEW,INVALID -m comment --comment "tunnelsats-rpc-reply-only" -j DROP' \
            '-A FORWARD -s 10.21.21.9 ! -o tunnelsatsv2 -p tcp --sport 10009 -m conntrack --ctstate NEW,INVALID -m comment --comment "tunnelsats-rpc-reply-only" -j DROP'
        return 0
    fi
    return 0
}

# 1. Live co-running Standard Mode daemon -> non-destructive failure (NO cleanup_dataplane, NO kill switch install)
ROUTES=$'10.9.9.0/25 dev br-abc123 proto kernel scope link src 10.9.9.1\n'
RULES=$'32764:\tfrom 10.9.9.0/25 lookup 51820\n32764:\tfrom 10.9.9.9 lookup 51820\n'
NAT_POSTROUTING=$'-A POSTROUTING -s 10.9.9.0/25 -o tunnelsatsv2 -m comment --comment "tunnelsats-masq" -j MASQUERADE\n'
NAT_PREROUTING=""
CLEANUP_CALLED=0
KS_CALLED=0
: > "${LOG_FILE}"
if reconcile_once "periodic"; then
    exit 1
fi
[[ "${CLEANUP_CALLED}" == "0" ]]
[[ "${KS_CALLED}" == "0" ]]
[[ "${RULES_SYNCED}" == "false" ]]
[[ "${LAST_ERROR}" == "SecureMode: Active Standard Mode"* ]]
grep -qF 'ERROR reconcile_failed reason=periodic error=SecureMode: Active Standard Mode' "${LOG_FILE}"
# Stopping Official Secure Mode while Standard Mode is live must also skip destructive teardown
preserve_fail_closed_dataplane
[[ "${CLEANUP_CALLED}" == "0" ]]
[[ "${KS_CALLED}" == "0" ]]

# 1b. Co-running Standard Mode MID-UPDATE (holding temporary pref 32762 blackhole alongside its rules/NAT)
#     MUST STILL be treated as live ownership so Official never wipes shared NAT/FORWARD rules.
RULES=$'32500:\tfrom 10.9.9.0/25 to 10.9.9.0/25 lookup main\n32762:\tfrom 10.9.9.0/25 blackhole\n32762:\tfrom 10.9.9.9 blackhole\n32764:\tfrom 10.9.9.0/25 lookup 51820\n'
NAT_POSTROUTING=$'-A POSTROUTING -s 10.9.9.0/25 -o tunnelsatsv2 -m comment --comment "tunnelsats-masq" -j MASQUERADE\n'
CLEANUP_CALLED=0
KS_CALLED=0
if reconcile_once "periodic"; then
    exit 1
fi
[[ "${CLEANUP_CALLED}" == "0" ]]
[[ "${KS_CALLED}" == "0" ]]
[[ "${LAST_ERROR}" == "SecureMode: Active Standard Mode"* ]]

# 1c. Even if Community only has pref 32500 subnet bypass or 10.9.9.9 DNAT while holding 32762
RULES=$'32762:\tfrom 10.9.9.0/25 blackhole\n'
NAT_POSTROUTING=""
NAT_PREROUTING=$'-A PREROUTING -i tunnelsatsv2 -p tcp --dport 19735 -m comment --comment "tunnelsats-dnat" -j DNAT --to-destination 10.9.9.9:9735\n'
CLEANUP_CALLED=0
KS_CALLED=0
if reconcile_once "periodic"; then
    exit 1
fi
[[ "${CLEANUP_CALLED}" == "0" ]]
[[ "${KS_CALLED}" == "0" ]]
[[ "${LAST_ERROR}" == "SecureMode: Active Standard Mode"* ]]
NAT_PREROUTING=""

# 2. Active-config Secure Mode + active 10.9.9.0/25 bridge WITH 10.9.9.* blackholes -> fail closed
ROUTES=$'10.9.9.0/25 dev br-abc123 proto kernel scope link src 10.9.9.1\n'
RULES=$'32500:\tfrom 10.21.21.9 to 10.21.0.0/16 lookup main\n32764:\tfrom 10.21.21.9 lookup 51820\n32762:\tfrom 10.9.9.0/25 blackhole\n32762:\tfrom 10.9.9.9 blackhole\n'
NAT_POSTROUTING=""
CLEANUP_CALLED=0
if reconcile_once "periodic"; then
    exit 1
fi
[[ "${CLEANUP_CALLED}" -ge 1 ]]
[[ "${RULES_SYNCED}" == "false" ]]
[[ "${LAST_ERROR}" == "SecureMode: Legacy docker-tunnelsats bridge"* ]]

# 3. Active-config Secure Mode + active 10.9.9.0/25 bridge WITHOUT 10.9.9.* blackholes (clearnet leak risk)
#    MUST fail closed AND actively install pref 32762 blackholes on BOTH 10.9.9.0/25 and 10.9.9.9!
RULES=$'32500:\tfrom 10.21.21.9 to 10.21.0.0/16 lookup main\n32764:\tfrom 10.21.21.9 lookup 51820\n'
if reconcile_once "periodic"; then
    exit 1
fi
[[ "${RULES_SYNCED}" == "false" ]]
[[ "${LAST_ERROR}" == "SecureMode: Legacy docker-tunnelsats bridge"* ]]
printf '%s' "${RULES}" | grep -qE '^32762:[[:space:]]+from[[:space:]]+10\.9\.9\.0/25[[:space:]]+blackhole$'
printf '%s' "${RULES}" | grep -qE '^32762:[[:space:]]+from[[:space:]]+10\.9\.9\.9[[:space:]]+blackhole$'

# 4. Steady-state fast path MUST reject active 10.9.9.0/25 bridge route
RULES_SYNCED="true"
LAST_SYNCED_WG_CFG_SIG="$(compute_wg_config_signature)"
FORWARDING_PORT="19735"
DOCKER_TARGET_IP="10.21.21.9"
TARGET_IMPL="lnd"
TARGET_CONTAINER_NAME="lightning_lnd_1"
if ipv4_rules_are_synced; then
    exit 1
fi
if reconcile_steady_state_is_synced; then
    exit 1
fi

# 5. linkdown or absent 10.9.9.0/25 route MUST NOT false-alarm (even with harmless orphaned 10.9.9.* rules)
ROUTES=$'10.9.9.0/25 dev br-abc123 proto kernel scope link src 10.9.9.1 linkdown\n'
RULES=$'32500:\tfrom 10.21.21.9 to 10.21.0.0/16 lookup main\n32764:\tfrom 10.21.21.9 lookup 51820\n32765:\tfrom 10.9.9.9 blackhole\n'
ipv4_rules_are_synced
reconcile_steady_state_is_synced
reconcile_once "periodic"
[[ "${RULES_SYNCED}" == "true" ]]
'''
    )
    assert result.returncode == 0, result.stderr


def test_standard_mode_sweeps_leftover_official_secure_mode_pref_32762_candidates():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
DOCKER_NETWORK_SUBNET="10.9.9.0/25"
DOCKER_TARGET_IP="10.9.9.9"
UMBREL_LND_IP="10.21.21.9"
UMBREL_CLN_IP="10.21.21.96"
TARGET_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.9|10.21.0.0/16|10.21.0.1|0|0")
MANAGED_DOCKER_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.9|10.21.0.0/16|10.21.0.1|0|0")

KS_RULES=""
DEL_CALLS=""
BLOCK_DELETE_SOURCE=""

ip() {
    if [[ "$1 $2 $3 $4" == "rule show pref 32762" ]]; then
        printf '%s' "${KS_RULES}"
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        local src=""
        local i
        local args=("$@")
        for ((i = 0; i < ${#args[@]}; i++)); do
            if [[ "${args[$i]}" == "from" ]]; then
                src="${args[$((i + 1))]}"
                break
            fi
        done
        DEL_CALLS+="${src};"
        if [[ -n "${BLOCK_DELETE_SOURCE}" && "${src}" == "${BLOCK_DELETE_SOURCE}" ]]; then
            return 0
        fi
        local removed_one=false
        local new_rules=""
        local line
        while IFS= read -r line; do
            [ -n "${line}" ] || continue
            if [[ "${removed_one}" == "false" ]] && \
               printf '%s\n' "${line}" | grep -qE "^32762:[[:space:]]+from[[:space:]]+${src//./\\.}(/32)?[[:space:]]+blackhole[[:space:]]*$"; then
                removed_one=true
                continue
            fi
            new_rules+="${line}"$'\n'
        done <<< "${KS_RULES}"
        KS_RULES="${new_rules}"
        return 0
    fi
    return 0
}

# 1. Standard Mode reconcile_kill_switch_is_clear rejects leftover Official Secure Mode pref 32762 on CLN and LND IPs
KS_RULES=$'32762:\tfrom 10.21.21.96 blackhole\n'
if reconcile_kill_switch_is_clear; then exit 1; fi

KS_RULES=$'32762:\tfrom 10.21.21.96/32 blackhole\n'
if reconcile_kill_switch_is_clear; then exit 1; fi

# Symmetric check when active node is CLN (10.21.21.96) and leftover rule is on LND IP (10.21.21.9)
TARGET_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.96|10.21.0.0/16|10.21.0.1|0|0")
MANAGED_DOCKER_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.96|10.21.0.0/16|10.21.0.1|0|0")
KS_RULES=$'32762:\tfrom 10.21.21.9 blackhole\n'
if reconcile_kill_switch_is_clear; then exit 1; fi

# 2. Standard Mode remove_reconcile_kill_switch sweeps leftover 10.21.21.96 (including duplicates) when LND is active
TARGET_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.9|10.21.0.0/16|10.21.0.1|0|0")
MANAGED_DOCKER_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.9|10.21.0.0/16|10.21.0.1|0|0")
KS_RULES=$'32762:\tfrom 10.9.9.0/25 blackhole\n32762:\tfrom 10.9.9.9 blackhole\n32762:\tfrom 10.21.21.9 blackhole\n32762:\tfrom 10.21.21.96 blackhole\n32762:\tfrom 10.21.21.96 blackhole\n'
DEL_CALLS=""
remove_reconcile_kill_switch
[[ -z "${KS_RULES}" ]]
reconcile_kill_switch_is_clear

# 3. Happy path with no leftover candidate rules does NOT issue redundant ip rule del calls for 10.21.21.96
KS_RULES=$'32762:\tfrom 10.9.9.0/25 blackhole\n32762:\tfrom 10.9.9.9 blackhole\n32762:\tfrom 10.21.21.9 blackhole\n'
DEL_CALLS=""
remove_reconcile_kill_switch
[[ -z "${KS_RULES}" ]]
[[ "${DEL_CALLS}" != *"10.21.21.96"* ]]

# 4. Symmetric sweep: CLN active, leftover Official LND IP (10.21.21.9) swept cleanly
TARGET_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.96|10.21.0.0/16|10.21.0.1|0|0")
MANAGED_DOCKER_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.96|10.21.0.0/16|10.21.0.1|0|0")
KS_RULES=$'32762:\tfrom 10.9.9.0/25 blackhole\n32762:\tfrom 10.9.9.9 blackhole\n32762:\tfrom 10.21.21.96 blackhole\n32762:\tfrom 10.21.21.9 blackhole\n'
remove_reconcile_kill_switch
[[ -z "${KS_RULES}" ]]
reconcile_kill_switch_is_clear

# 5. Fail-closed if leftover candidate deletion fails
TARGET_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.9|10.21.0.0/16|10.21.0.1|0|0")
MANAGED_DOCKER_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.9|10.21.0.0/16|10.21.0.1|0|0")
KS_RULES=$'32762:\tfrom 10.21.21.96 blackhole\n'
BLOCK_DELETE_SOURCE="10.21.21.96"
if remove_reconcile_kill_switch; then exit 1; fi
[[ "${LAST_ERROR}" == *"10.21.21.96"* ]]
BLOCK_DELETE_SOURCE=""

# 6. Secure Mode still preserves inactive candidate pref 32762 (no regression)
SECURE_MODE="true"
DOCKER_TARGET_IP="10.21.21.9"
KS_RULES=$'32762:\tfrom 10.21.21.9 blackhole\n32762:\tfrom 10.21.21.96 blackhole\n'
remove_reconcile_kill_switch
printf '%s' "${KS_RULES}" | grep -qE '^32762:[[:space:]]+from[[:space:]]+10\.21\.21\.96[[:space:]]+blackhole$'
! printf '%s' "${KS_RULES}" | grep -qE '^32762:[[:space:]]+from[[:space:]]+10\.21\.21\.9[[:space:]]+blackhole$'
reconcile_kill_switch_is_clear
'''
    )
    assert result.returncode == 0, result.stderr


def test_standard_mode_periodic_steady_state_detects_and_sweeps_leftover_official_pref_32762():
    result = run_bash(
        r'''
source "$1"

K3S_MODE="false"
SECURE_MODE="false"
DOCKER_NETWORK_SUBNET="10.9.9.0/25"
DOCKER_TARGET_IP="10.9.9.9"
UMBREL_LND_IP="10.21.21.9"
UMBREL_CLN_IP="10.21.21.96"
TARGET_CONTAINER_ID="lnd-container"
TARGET_CONTAINER_NAME="lightning_lnd_1"
TARGET_IMPL="lnd"
LN_TARGET_PORT="9735"
FORWARDING_PORT="19735"
TARGET_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.9|10.21.0.0/16|10.21.0.1|0|0")
MANAGED_DOCKER_IPV4_ENDPOINTS=("10.9.9.9|10.9.9.0/25|10.9.9.1|1|100" "10.21.21.9|10.21.0.0/16|10.21.0.1|0|0")

cat > "${WG_DATA_DIR}/tunnelsats.conf" <<'EOF'
[Interface]
PrivateKey = test
Address = 10.9.0.2/32
[Peer]
PublicKey = test
Endpoint = 178.156.167.202:51820
EOF

DOCKER_SOCK="${POLICY_TEST_STATE_FILE}.docker.sock"
python3 -c 'import socket, sys; s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1])' "${DOCKER_SOCK}"

KS_RULES=$'32762:\tfrom 10.21.21.96 blackhole\n'
FULL_RECONCILE_RAN=0

docker_api() {
    if [[ "$1 $2" == "GET /networks/docker-tunnelsats" ]]; then
        printf '{"Id":"1234567890abcdef","Containers":{"lnd-container":{"Name":"lightning_lnd_1","IPv4Address":"10.9.9.9/25"}}}\n'
        return 0
    fi
    return 1
}

ip() {
    if [[ "$1 $2 $3 $4" == "rule show pref 32762" ]]; then
        printf '%s' "${KS_RULES}"
        return 0
    fi
    if [[ "$1 $2" == "rule add" ]]; then
        local src=""
        local i
        local args=("$@")
        for ((i = 0; i < ${#args[@]}; i++)); do
            if [[ "${args[$i]}" == "from" ]]; then
                src="${args[$((i + 1))]}"
                break
            fi
        done
        if [[ "$*" == *"blackhole"* && "$*" == *"32762"* ]]; then
            KS_RULES+=$'32762:\tfrom '"${src}"$' blackhole\n'
        fi
        return 0
    fi
    if [[ "$1 $2" == "rule del" ]]; then
        local src=""
        local i
        local args=("$@")
        for ((i = 0; i < ${#args[@]}; i++)); do
            if [[ "${args[$i]}" == "from" ]]; then
                src="${args[$((i + 1))]}"
                break
            fi
        done
        local removed_one=false
        local new_rules=""
        local line
        while IFS= read -r line; do
            [ -n "${line}" ] || continue
            if [[ "${removed_one}" == "false" ]] && \
               printf '%s\n' "${line}" | grep -qE "^32762:[[:space:]]+from[[:space:]]+${src//./\\.}(/32)?[[:space:]]+blackhole[[:space:]]*$"; then
                removed_one=true
                continue
            fi
            new_rules+="${line}"$'\n'
        done <<< "${KS_RULES}"
        KS_RULES="${new_rules}"
        return 0
    fi
    return 0
}

detect_lightning_container() { return 0; }
refresh_docker_target_endpoints() { return 0; }
ensure_docker_network() { return 0; }
ensure_container_attached() { return 0; }
resolve_bridge_name() { BRIDGE_NAME="br-1234567890ab"; return 0; }
ensure_wg_up() { FORWARDING_PORT="19735"; return 0; }
wireguard_handshake_is_fresh() { return 0; }
wg() { return 0; }
ensure_expected_docker_fallback_blackhole() { return 0; }
ensure_policy_routing() { FULL_RECONCILE_RAN=$((FULL_RECONCILE_RAN + 1)); POLICY_CHANGED="0"; return 0; }
ensure_nat_forward_rules() { NAT_CHANGED="0"; return 0; }
ensure_ipv6_containment() { return 0; }
ipv6_containment_is_synced() { return 0; }
fail_closed_policy_prerequisites_are_synced() { return 0; }
nat_rules_are_synced() { return 0; }
ipv4_rules_are_synced() {
    if [ "${ALLOW_RECONCILE_KILL_SWITCH_DURING_SYNC}" != "true" ]; then
        reconcile_kill_switch_is_clear || return 1
    fi
    return 0
}
write_state() { return 0; }
cleanup_dataplane() { return 0; }

# Simulate an already-synced Community daemon that inherits stale 32762 for 10.21.21.96 from Official app
BRIDGE_NAME="br-1234567890ab"
RULES_SYNCED="true"
LAST_SYNCED_WG_CFG_SIG="$(compute_wg_config_signature)"

# Steady-state fast path MUST see the leftover 10.21.21.96 rule and fall back to full reconcile
if reconcile_steady_state_is_synced; then exit 1; fi

reconcile_once "periodic"
[[ "${FULL_RECONCILE_RAN}" -eq 1 ]]
[[ "${RULES_SYNCED}" == "true" ]]
[[ -z "${KS_RULES}" ]]

# Next periodic tick hits steady-state fast path cleanly with zero drift
reconcile_once "periodic"
[[ "${FULL_RECONCILE_RAN}" -eq 1 ]]
[[ "${RULES_SYNCED}" == "true" ]]
'''
    )
    assert result.returncode == 0, result.stderr
