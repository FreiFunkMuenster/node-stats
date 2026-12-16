"""Turn a Yanic ``raw.json`` into aggregated statistics.

Yanic serialises missing pointers, maps and slices as ``null`` and node owners
control most strings, so every access here is defensive: a malformed node is
skipped and counted instead of aborting the whole run.
"""

from __future__ import annotations

import datetime
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

log = logging.getLogger(__name__)

DEFAULT_DOMAIN = "default_site"
DEFAULT_INFRASTRUCTURE_PREFIXES = ("02caffee", "deadbeef")
TRAFFIC_KINDS = ("rx", "tx", "forward", "mgmt_rx", "mgmt_tx")
TRAFFIC_FIELDS = ("bytes", "packets", "dropped")
YANIC_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
# Yanic tags these with omitempty, so a value of 0 is missing from the JSON.
ZERO_WHEN_OMITTED = ("loadavg", "idletime", "rootfs_usage")
# Not exported per node: "wifi" is always wifi24 + wifi5 (still exported per domain).
PER_NODE_CLIENT_TYPES_EXCLUDED = frozenset({"wifi"})


# --------------------------------------------------------------------------
# small helpers for untrusted JSON
# --------------------------------------------------------------------------

def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _str(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value else None


def mac_id(mac: str) -> str:
    """``AA:bb:cc:..`` -> ``aabbcc..`` (the node-ID style used in metrics)."""
    return mac.replace(":", "").lower()


def parse_flag(value: Any) -> bool:
    """Strict opt-in parsing: only true, 1, "true" and "1" count as enabled."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1")
    return False


def stat_value(stats: dict, key: str) -> Optional[float]:
    """Numeric statistics value; omitted zero-able values count as 0 if statistics exist."""
    value = _num(stats.get(key))
    if value is None and stats and key in ZERO_WHEN_OMITTED:
        return 0.0
    return value


def parse_yanic_time(value: Any) -> Optional[datetime.datetime]:
    """Parse ``2006-01-02T15:04:05-0700`` keeping the offset (timezone-aware)."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.datetime.strptime(value, YANIC_TIME_FORMAT)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# result data structures
# --------------------------------------------------------------------------

@dataclass
class SumCount:
    """Sum and count, so averages can be computed in PromQL."""

    sum: float = 0.0
    count: int = 0

    def add(self, value: float) -> None:
        self.sum += value
        self.count += 1


def _counter() -> Dict[str, int]:
    return defaultdict(int)


@dataclass
class DomainStats:
    nodes_all: int = 0
    nodes_online: int = 0
    nodes_with_location: int = 0
    nodes_with_contact: int = 0
    nodes_with_uplink: int = 0
    nodes_mesh_only: int = 0
    autoupdater_enabled: int = 0
    clients: Dict[str, int] = field(default_factory=_counter)
    firmware_release: Dict[str, int] = field(default_factory=_counter)
    firmware_base: Dict[str, int] = field(default_factory=_counter)
    autoupdater_branch: Dict[str, int] = field(default_factory=_counter)
    hardware_model: Dict[str, int] = field(default_factory=_counter)
    batadv_version: Dict[str, int] = field(default_factory=_counter)
    gateway_nodes: Dict[str, int] = field(default_factory=_counter)
    gateway_clients: Dict[str, int] = field(default_factory=_counter)
    nodes_infrastructure_online: int = 0
    nodes_vpn_connected: int = 0
    # (vpn group, peer name) -> online nodes with an established connection to that peer
    vpn_peer_nodes: Dict[Tuple[str, str], int] = field(default_factory=_counter)
    # uptime, idletime, loadavg, gateway_uplink_tq, gateway_nexthop_tq
    sums: Dict[str, SumCount] = field(default_factory=lambda: defaultdict(SumCount))


@dataclass
class Link:
    interface: str
    neighbour: str
    tq: Optional[float]
    lastseen: Optional[float]
    role: Optional[str] = None  # "gateway", "gateway_nexthop" or None


@dataclass
class VpnPeer:
    group: str  # nested groups joined with "/"
    peer: str
    established: float  # seconds since the connection was established


@dataclass
class NodeStats:
    node_id: str
    domain: str
    online: bool = True
    infrastructure: bool = False
    advanced: bool = False  # opted in to advanced statistics
    hostname: str = ""
    model: str = ""
    firmware_release: str = ""
    lastseen: Optional[float] = None
    clients: Dict[str, float] = field(default_factory=dict)
    # detailed statistics (advanced opt-in or infrastructure)
    rootfs_usage: Optional[float] = None
    uptime: Optional[float] = None
    idletime: Optional[float] = None
    loadavg: Optional[float] = None
    memory: Dict[str, float] = field(default_factory=dict)
    processes: Dict[str, float] = field(default_factory=dict)
    traffic: Dict[str, Dict[str, float]] = field(default_factory=dict)
    links: List[Link] = field(default_factory=list)
    unknown_neighbours: Dict[str, int] = field(default_factory=dict)
    vpn_peers: List[VpnPeer] = field(default_factory=list)

    @property
    def detailed(self) -> bool:
        """Detailed statistics are exported for opted-in nodes and for infrastructure."""
        return self.online and (self.advanced or self.infrastructure)


@dataclass
class Snapshot:
    domains: Dict[str, DomainStats] = field(default_factory=lambda: defaultdict(DomainStats))
    nodes: Dict[str, NodeStats] = field(default_factory=dict)
    # selected gateway (batman-adv MAC without colons) -> its node ID ("" if not in the raw.json)
    gateway_node_ids: Dict[str, str] = field(default_factory=dict)
    nodes_seen: int = 0
    nodes_skipped: int = 0
    nodes_failed: int = 0
    updated_at: Optional[float] = None


@dataclass
class Settings:
    advanced_node_ids: frozenset = frozenset()
    infrastructure_prefixes: Tuple[str, ...] = DEFAULT_INFRASTRUCTURE_PREFIXES

    @classmethod
    def from_config(cls, config: dict) -> "Settings":
        ids = frozenset(
            node_id.lower()
            for node_id in _list(config.get("adv_node_stats"))
            if isinstance(node_id, str)
        )
        prefixes = config.get("infrastructure_prefixes")
        if prefixes is None:
            prefixes = DEFAULT_INFRASTRUCTURE_PREFIXES
        return cls(
            advanced_node_ids=ids,
            infrastructure_prefixes=tuple(p.lower() for p in _list(prefixes) if isinstance(p, str)),
        )


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------

class InterfaceMap:
    """Maps mesh interface MACs to (node_id, interface label like ``wireless_1``)."""

    def __init__(self, nodes: Iterable[dict]):
        self._map: Dict[str, Tuple[str, str]] = {}
        for node in nodes:
            nodeinfo = _dict(_dict(node).get("nodeinfo"))
            node_id = _str(nodeinfo.get("node_id"))
            if not node_id:
                continue
            mesh = _dict(_dict(nodeinfo.get("network")).get("mesh"))
            for bat in mesh.values():
                for if_type, macs in _dict(_dict(bat).get("interfaces")).items():
                    for index, mac in enumerate(_list(macs), start=1):
                        if isinstance(mac, str):
                            self._map[mac.lower()] = (node_id.lower(), f"{if_type}_{index}")

    def get(self, mac: str) -> Optional[Tuple[str, str]]:
        return self._map.get(mac.lower())


def build_snapshot(raw: dict, settings: Settings) -> Snapshot:
    """Aggregate a parsed Yanic raw.json document."""
    snapshot = Snapshot()
    updated_at = parse_yanic_time(_dict(raw).get("updated_at"))
    if updated_at is not None:
        snapshot.updated_at = updated_at.timestamp()

    nodes = [n for n in _list(_dict(raw).get("nodes")) if isinstance(n, dict)]
    interfaces = InterfaceMap(nodes)

    for node in nodes:
        snapshot.nodes_seen += 1
        node_id = _str(_dict(node.get("nodeinfo")).get("node_id"))
        if not node_id:
            # Yanic knows nodes it only got statistics from; nothing to file them under.
            snapshot.nodes_skipped += 1
            continue
        try:
            _process_node(node_id.lower(), node, snapshot, interfaces, settings)
        except Exception:  # noqa: BLE001 - one bad node must not break the scrape
            snapshot.nodes_failed += 1
            log.warning("Skipping node %s: could not process its data", node_id, exc_info=True)

    return snapshot


def _process_node(node_id: str, node: dict, snapshot: Snapshot,
                  interfaces: InterfaceMap, settings: Settings) -> None:
    nodeinfo = _dict(node.get("nodeinfo"))
    stats = _dict(node.get("statistics"))
    system = _dict(nodeinfo.get("system"))
    domain_name = _str(system.get("domain_code")) or _str(system.get("site_code")) or DEFAULT_DOMAIN

    is_infrastructure = (
        parse_flag(_dict(nodeinfo.get("node_type")).get("is_infrastructure"))
        or node_id.startswith(settings.infrastructure_prefixes)
    )
    # Yanic decides about online/offline itself (config: nodes.offline_after).
    online = node.get("online") is True

    # Build into fresh objects first so a failure does not leave half-counted data.
    domain = DomainStats()
    domain.nodes_all = 1
    lastseen = parse_yanic_time(node.get("lastseen"))
    node_stats = NodeStats(
        node_id=node_id,
        domain=domain_name,
        online=online,
        infrastructure=is_infrastructure,
        hostname=_str(nodeinfo.get("hostname")) or "",
        model=_str(_dict(nodeinfo.get("hardware")).get("model")) or "",
        firmware_release=_str(_dict(_dict(nodeinfo.get("software")).get("firmware")).get("release")) or "",
        lastseen=lastseen.timestamp() if lastseen else None,
    )
    gateway_node_ids: Dict[str, str] = {}
    # Infrastructure is always exported (also offline, for alerting); other nodes only while online.
    emit_node = is_infrastructure

    if online:
        gateway = _str(stats.get("gateway"))
        nexthop = _str(stats.get("gateway_nexthop"))
        gateway_id = mac_id(gateway) if gateway else None
        nexthop_id = mac_id(nexthop) if nexthop else None
        batadv = _dict(_dict(node.get("neighbours")).get("batadv"))
        vpn_peers = parse_vpn_peers(stats.get("mesh_vpn"))

        if is_infrastructure:
            domain.nodes_infrastructure_online = 1
        else:
            emit_node = True
            _aggregate_domain(domain, node_stats, nodeinfo, stats, batadv, gateway_id, nexthop_id)
            if gateway_id:
                gateway_node = interfaces.get(gateway)
                gateway_node_ids[gateway_id] = gateway_node[0] if gateway_node else ""
            if vpn_peers:
                domain.nodes_vpn_connected = 1
                for peer in vpn_peers:
                    domain.vpn_peer_nodes[(peer.group, peer.peer)] += 1

        node_stats.advanced = _is_advanced(node_id, node, settings)
        if node_stats.detailed:
            _collect_advanced(node_stats, stats, batadv, interfaces, gateway_id, nexthop_id)
            node_stats.vpn_peers = vpn_peers

    _merge_domain(snapshot.domains[domain_name], domain)
    snapshot.gateway_node_ids.update(gateway_node_ids)
    if emit_node:
        snapshot.nodes[node_id] = node_stats


def _aggregate_domain(domain: DomainStats, node_stats: NodeStats, nodeinfo: dict, stats: dict,
                      batadv: dict, gateway_id: Optional[str], nexthop_id: Optional[str]) -> None:
    domain.nodes_online = 1

    model = _str(_dict(nodeinfo.get("hardware")).get("model"))
    if model:
        domain.hardware_model[model] += 1
    if nodeinfo.get("location"):
        domain.nodes_with_location = 1
    if _str(_dict(nodeinfo.get("owner")).get("contact")):
        domain.nodes_with_contact = 1

    for key in ("uptime", "idletime", "loadavg"):
        value = stat_value(stats, key)
        if value is not None:
            domain.sums[key].add(value)

    # TQ towards the selected gateway / next hop as seen in the batman neighbour table.
    # (The Graphite script compared against the gateway before reading it, so this was always empty.)
    for iface in batadv.values():
        for neighbour_mac, link in _dict(_dict(iface).get("neighbours")).items():
            tq = _num(_dict(link).get("tq"))
            if tq is None:
                continue
            neighbour_id = mac_id(neighbour_mac)
            if neighbour_id == gateway_id:
                domain.sums["gateway_uplink_tq"].add(tq)
            elif neighbour_id == nexthop_id:
                domain.sums["gateway_nexthop_tq"].add(tq)

    clients = stats.get("clients")
    if isinstance(clients, dict):
        for client_type, count in clients.items():
            count = _num(count)
            if count is not None:
                domain.clients[client_type] += count
                if client_type not in PER_NODE_CLIENT_TYPES_EXCLUDED:
                    node_stats.clients[client_type] = count
    elif _num(clients) is not None:
        domain.clients["total"] += clients
        node_stats.clients["total"] = clients

    if gateway_id:
        if nexthop_id:
            if gateway_id == nexthop_id:
                domain.nodes_with_uplink = 1
            else:
                domain.nodes_mesh_only = 1
        domain.gateway_nodes[gateway_id] += 1
        domain.gateway_clients[gateway_id] += node_stats.clients.get("total", 0)

    software = _dict(nodeinfo.get("software"))
    firmware = _dict(software.get("firmware"))
    if _str(firmware.get("release")):
        domain.firmware_release[firmware["release"]] += 1
    if _str(firmware.get("base")):
        domain.firmware_base[firmware["base"]] += 1
    batman = _dict(software.get("batman-adv"))
    if _str(batman.get("version")):
        domain.batadv_version[batman["version"]] += 1
    autoupdater = _dict(software.get("autoupdater"))
    if autoupdater.get("enabled") is True:
        domain.autoupdater_enabled = 1
        if _str(autoupdater.get("branch")):
            domain.autoupdater_branch[autoupdater["branch"]] += 1


def _is_advanced(node_id: str, node: dict, settings: Settings) -> bool:
    if node_id in settings.advanced_node_ids:
        return True
    # Yanic drops unknown nodeinfo fields, so with Yanic the flag only arrives via custom_fields.
    # The nodeinfo path is kept for completeness (e.g. hand-made test data).
    if parse_flag(_dict(_dict(node.get("nodeinfo")).get("advanced-stats")).get("store-stats")):
        return True
    return parse_flag(_dict(node.get("custom_fields")).get("advanced-stats"))


def _collect_advanced(node_stats: NodeStats, stats: dict, batadv: dict, interfaces: InterfaceMap,
                      gateway_id: Optional[str], nexthop_id: Optional[str]) -> None:
    for key in ("rootfs_usage", "uptime", "idletime", "loadavg"):
        setattr(node_stats, key, stat_value(stats, key))

    for key, value in _dict(stats.get("memory")).items():
        value = _num(value)
        if value is not None:
            node_stats.memory[key] = value
    for key, value in _dict(stats.get("processes")).items():
        value = _num(value)
        if value is not None:
            node_stats.processes[key] = value

    traffic = _dict(stats.get("traffic"))
    for kind in TRAFFIC_KINDS:
        values = _dict(traffic.get(kind))
        fields = {f: _num(values.get(f)) for f in TRAFFIC_FIELDS}
        fields = {f: v for f, v in fields.items() if v is not None}
        if fields:
            node_stats.traffic[kind] = fields

    for iface_mac, iface in batadv.items():
        own = interfaces.get(iface_mac)
        if own is None:
            continue
        interface_label = own[1]
        unknown = 0
        for neighbour_mac, link in _dict(_dict(iface).get("neighbours")).items():
            neighbour = interfaces.get(neighbour_mac)
            if neighbour is None:
                unknown += 1
                continue
            neighbour_id = mac_id(neighbour_mac)
            role = None
            if neighbour_id == gateway_id:
                role = "gateway"
            elif neighbour_id == nexthop_id:
                role = "gateway_nexthop"
            link = _dict(link)
            node_stats.links.append(Link(
                interface=interface_label,
                neighbour=neighbour[0],
                tq=_num(link.get("tq")),
                lastseen=_num(link.get("lastseen")),
                role=role,
            ))
        node_stats.unknown_neighbours[interface_label] = unknown


MAX_VPN_GROUP_DEPTH = 8


def parse_vpn_peers(mesh_vpn: Any) -> List[VpnPeer]:
    """Established peers from ``statistics.mesh_vpn`` (fastd/wireguard groups, possibly nested).

    Peers that are not connected are ``null`` in respondd and are left out.
    """
    peers: List[VpnPeer] = []

    def walk(groups: Any, path: str, depth: int) -> None:
        if depth > MAX_VPN_GROUP_DEPTH:
            return
        for name, group in _dict(groups).items():
            group_path = f"{path}/{name}" if path else name
            group = _dict(group)
            for peer, link in _dict(group.get("peers")).items():
                established = _num(_dict(link).get("established"))
                if established is not None:
                    peers.append(VpnPeer(group_path, peer, established))
            walk(group.get("groups"), group_path, depth + 1)

    walk(_dict(mesh_vpn).get("groups"), "", 0)
    return peers


def _merge_domain(target: DomainStats, source: DomainStats) -> None:
    for name in ("nodes_all", "nodes_online", "nodes_with_location", "nodes_with_contact",
                 "nodes_with_uplink", "nodes_mesh_only", "autoupdater_enabled",
                 "nodes_infrastructure_online", "nodes_vpn_connected"):
        setattr(target, name, getattr(target, name) + getattr(source, name))
    for name in ("clients", "firmware_release", "firmware_base", "autoupdater_branch",
                 "hardware_model", "batadv_version", "gateway_nodes", "gateway_clients",
                 "vpn_peer_nodes"):
        target_map = getattr(target, name)
        for key, value in getattr(source, name).items():
            target_map[key] += value
    for key, value in source.sums.items():
        target.sums[key].sum += value.sum
        target.sums[key].count += value.count
