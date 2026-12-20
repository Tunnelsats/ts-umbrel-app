# Changelog

## [3.3.4]

- Hardened dataplane policy routing and fallback blackhole rules for target node network isolation. Integrated automated version sync guardrails.

## [3.3.7]

- Revert management authentication to restore UI compatibility and fix DNS IP resolution in node announcements

## [3.3.8]

- Secure Mode: Backup WireGuard Config view, native file download, modal UX fixes, and gossip verification via read-only lnd.conf audit

## [3.4.0]

- Secure management API with native Umbrel authentication and optimize browser favicon for high-resolution display

## [3.4.1]

- UI status badge indicator distinguishing config_file vs live_gossip verification source

## [3.4.2]

- Fix ingress reverse proxy authentication on umbrelOS 2.0+ host gateway while preserving full umbrelOS 1.6.x backward compatibility

## [3.4.3]

- Add actionable announcement conflict diagnostics, keep the protected node across app restarts while recovering stale Docker endpoints, and harden k3s routing and fail-closed startup

## [3.4.4]

- Harden container CA trust store by distrusting compromised eMudhra (emSign) root CAs and enforcing system CA bundle validation

## [3.5.0]

- Add NWC auto-renewal engine, 3D server globe, subscription timeline ring, Diagnostics & Logs drawer, and 20% faster test suite

## [3.6.0]

- Add native Umbrel home screen widgets (2x2 Shield Grid and Subscription & Bandwidth Overview) with unified fail-closed status badges

## [3.6.1]

- Arm the fail-closed kill switch only after a WireGuard subscription or TunnelSats node config is present (keeping fresh installs in non-blocking standby), and align Official Umbrel App Store promotion tooling with PR #6433

## [3.6.2]

- Remove obsolete iptables mangle CONNMARK dependency from Official App Store Secure Mode (fixing UmbrelOS 2.0 + Tailscale native nftables compatibility), add bounded Docker API timeouts, per-cycle reconcile watchdog, steady-state periodic verification without pref 32762 flapping, and fail-closed stale-heartbeat and live pref 32762 status detection

## [3.6.3]

- Add non-conflicting TunnelSats (Community) app package (tunnelsats-community, port 9741) for uninterrupted Community App Store push updates alongside the Official Umbrel App Store, add an in-app recovery banner if a Community install accidentally cross-grades to Official Secure Mode, and keep Official Store promotion pinned to id: tunnelsats (port 9739).

## [3.6.4]

- Exempt Lightning REST/gRPC/WebSocket source ports (LND 8080/10009, CLN 2106/2107/2110) via native ip rule with .env RPC_BYPASS_PORTS override so Zeus and remote wallets work over local LAN and Tailscale, harden inbound WireGuard FORWARD rules, and clear target_switch_pending when decommissioned.

## [3.6.5]

- Fix Core Lightning (CLN v26.06+) setup and diagnostics by replacing removed ip-discovery with announce-addr-discovered=false and retiring legacy ip-discovery lines, restrict CLN container lookups strictly to lightningd (excluding app/proxy/tor sidecars), fall back to Umbrel CLN's default port 9735 in Secure Mode when port 9736 is not bound, and make Secure Mode and dashboard modals viewport-bounded and scrollable on laptop and mobile screens.

## [3.6.6]

- Log exact reconciliation failure reasons with actionable Community-to-Official cross-grade hints and back off persistent failures to 30s (keeping instant recovery on config changes), clean up orphaned legacy 10.9.9.* rules during Official Restore Node Networking and surface active docker-tunnelsats bridge conflicts across status and widgets, automatically sweep stale Official pref 32762 candidate rules when switching back to Community Standard Mode, and remove the retired legacy tunnelsats stub alongside frontend security dependency updates.
