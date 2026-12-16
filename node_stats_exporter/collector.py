"""Prometheus collector exposing the aggregated node statistics.

Metrics are rebuilt on every scrape, so values for gateways, firmware versions
or nodes that disappeared simply vanish instead of sticking around.
"""

from __future__ import annotations

from typing import Iterator

from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric

from .source import SnapshotCache

PREFIX = "freifunk"

# memory values from respondd are in KiB
KIB = 1024


class NodeStatsCollector:
    def __init__(self, cache: SnapshotCache):
        self.cache = cache

    def describe(self):
        # Avoid an expensive collect() when the collector is registered.
        return []

    def collect(self) -> Iterator[Metric]:
        result = self.cache.get()

        yield _gauge("exporter_source_up", "1 if the last load of the raw.json succeeded.",
                     value=1 if result.success else 0)
        yield _gauge("exporter_source_load_duration_seconds",
                     "Time spent loading and aggregating the raw.json.", value=result.duration)
        snapshot = result.snapshot
        if snapshot is None:
            return

        if snapshot.updated_at is not None:
            yield _gauge("source_updated_timestamp_seconds",
                         "Generation time of the raw.json as written by Yanic (updated_at).",
                         value=snapshot.updated_at)
        nodes = GaugeMetricFamily(f"{PREFIX}_exporter_source_nodes",
                                  "Nodes in the raw.json by processing result.", labels=["result"])
        nodes.add_metric(["processed"], snapshot.nodes_seen - snapshot.nodes_skipped - snapshot.nodes_failed)
        nodes.add_metric(["skipped_no_nodeinfo"], snapshot.nodes_skipped)
        nodes.add_metric(["failed"], snapshot.nodes_failed)
        yield nodes

        yield from _domain_metrics(snapshot)
        yield from _node_metrics(snapshot)


def _gauge(name: str, documentation: str, value: float) -> GaugeMetricFamily:
    return GaugeMetricFamily(f"{PREFIX}_{name}", documentation, value=value)


def _domain_metrics(snapshot) -> Iterator[Metric]:
    domains = sorted(snapshot.domains.items())

    simple = {
        "nodes": ("nodes_all", "Known nodes (online and offline, incl. infrastructure)."),
        "nodes_online": ("nodes_online", "Online nodes, excluding infrastructure."),
        "nodes_with_location": ("nodes_with_location", "Online nodes that publish a location."),
        "nodes_with_contact": ("nodes_with_contact", "Online nodes that publish owner contact."),
        "nodes_with_uplink": ("nodes_with_uplink", "Online nodes whose gateway is their next hop."),
        "nodes_mesh_only": ("nodes_mesh_only", "Online nodes reaching their gateway via other nodes."),
        "nodes_autoupdater_enabled": ("autoupdater_enabled", "Online nodes with enabled autoupdater."),
        "nodes_infrastructure_online": ("nodes_infrastructure_online",
                                        "Online infrastructure nodes (gateways, servers)."),
        "nodes_vpn_connected": ("nodes_vpn_connected", "Online nodes with at least one established mesh VPN peer."),
    }
    for metric, (attr, doc) in simple.items():
        family = GaugeMetricFamily(f"{PREFIX}_domain_{metric}", doc, labels=["domain"])
        for name, domain in domains:
            family.add_metric([name], getattr(domain, attr))
        yield family

    by_label = {
        "clients": ("clients", "type", "Clients on online nodes by type (wifi, wifi24, total, ...)."),
        "nodes_by_firmware_release": ("firmware_release", "release", "Online nodes by firmware release."),
        "nodes_by_firmware_base": ("firmware_base", "base", "Online nodes by firmware base."),
        "nodes_by_autoupdater_branch": ("autoupdater_branch", "branch",
                                        "Online nodes with enabled autoupdater by branch."),
        "nodes_by_model": ("hardware_model", "model", "Online nodes by hardware model."),
        "nodes_by_batadv_version": ("batadv_version", "version", "Online nodes by batman-adv version."),
    }
    for metric, (attr, label, doc) in by_label.items():
        family = GaugeMetricFamily(f"{PREFIX}_domain_{metric}", doc, labels=["domain", label])
        for name, domain in domains:
            for key, value in sorted(getattr(domain, attr).items()):
                family.add_metric([name, key], value)
        yield family

    vpn = GaugeMetricFamily(f"{PREFIX}_domain_vpn_peer_nodes",
                            "Online nodes with an established mesh VPN connection to the peer.",
                            labels=["domain", "group", "peer"])
    for name, domain in domains:
        for (group, peer), value in sorted(domain.vpn_peer_nodes.items()):
            vpn.add_metric([name, group, peer], value)
    yield vpn

    gateway_doc = (" gateway = batman-adv MAC without colons, gateway_node_id = node ID of that gateway "
                   "(empty if unknown).")
    for attr, doc in (("gateway_nodes", "Online nodes by selected gateway."),
                      ("gateway_clients", "Clients behind nodes by selected gateway.")):
        family = GaugeMetricFamily(f"{PREFIX}_domain_{attr}", doc + gateway_doc,
                                   labels=["domain", "gateway", "gateway_node_id"])
        for name, domain in domains:
            for key, value in sorted(getattr(domain, attr).items()):
                family.add_metric([name, key, snapshot.gateway_node_ids.get(key, "")], value)
        yield family

    # Sums and counts instead of averages: avg = sum / count in PromQL.
    averaged = {
        "uptime_seconds": ("uptime", "Uptime of online nodes"),
        "idletime_seconds": ("idletime", "Idle time of online nodes"),
        "loadavg": ("loadavg", "Load average of online nodes"),
        "gateway_uplink_tq": ("gateway_uplink_tq", "TQ to the selected gateway (direct neighbours only)"),
        "gateway_nexthop_tq": ("gateway_nexthop_tq", "TQ to the gateway next hop"),
    }
    for metric, (key, doc) in averaged.items():
        total = GaugeMetricFamily(f"{PREFIX}_domain_{metric}_sum", f"{doc}, summed.", labels=["domain"])
        count = GaugeMetricFamily(f"{PREFIX}_domain_{metric}_count", f"{doc}, number of values.",
                                  labels=["domain"])
        for name, domain in domains:
            value = domain.sums.get(key)
            total.add_metric([name], value.sum if value else 0)
            count.add_metric([name], value.count if value else 0)
        yield total
        yield count


def _node_metrics(snapshot) -> Iterator[Metric]:
    nodes = sorted(snapshot.nodes.values(), key=lambda n: n.node_id)
    online = [n for n in nodes if n.online]
    # opted-in nodes and infrastructure; called "advanced" below for brevity
    advanced = [n for n in nodes if n.detailed]

    info = GaugeMetricFamily(f"{PREFIX}_node_info", "Static information about online nodes (always 1).",
                             labels=["node_id", "hostname", "domain", "model", "firmware_release", "infrastructure"])
    for node in online:
        info.add_metric([node.node_id, node.hostname, node.domain, node.model, node.firmware_release,
                         "true" if node.infrastructure else "false"], 1)
    yield info

    clients = GaugeMetricFamily(f"{PREFIX}_node_clients", "Clients per online node by type (without 'wifi' = wifi24 + wifi5).",
                                labels=["node_id", "domain", "type"])
    for node in nodes:
        for client_type, value in sorted(node.clients.items()):
            clients.add_metric([node.node_id, node.domain, client_type], value)
    yield clients

    # ---- infrastructure (online and offline, for alerting) ----
    infrastructure = [n for n in nodes if n.infrastructure]
    infra_online = GaugeMetricFamily(f"{PREFIX}_infrastructure_node_online",
                                     "1 if the infrastructure node (gateway, server) is online in Yanic, else 0.",
                                     labels=["node_id", "hostname", "domain"])
    infra_lastseen = GaugeMetricFamily(f"{PREFIX}_infrastructure_node_lastseen_timestamp_seconds",
                                       "When Yanic last received data from the infrastructure node.",
                                       labels=["node_id", "domain"])
    for node in infrastructure:
        infra_online.add_metric([node.node_id, node.hostname, node.domain], 1 if node.online else 0)
        if node.lastseen is not None:
            infra_lastseen.add_metric([node.node_id, node.domain], node.lastseen)
    yield infra_online
    yield infra_lastseen

    # ---- detailed statistics (advanced opt-in or infrastructure) ----
    enabled = GaugeMetricFamily(f"{PREFIX}_node_advanced_stats_enabled",
                                "1 for online nodes that opted in to advanced statistics.",
                                labels=["node_id", "domain"])
    for node in online:
        if node.advanced:
            enabled.add_metric([node.node_id, node.domain], 1)
    yield enabled

    vpn = GaugeMetricFamily(f"{PREFIX}_node_vpn_peer_established_seconds",
                            "Seconds since the mesh VPN connection to the peer was established.",
                            labels=["node_id", "group", "peer"])
    for node in advanced:
        for peer in node.vpn_peers:
            vpn.add_metric([node.node_id, peer.group, peer.peer], peer.established)
    yield vpn

    scalars = {
        "rootfs_usage_ratio": ("rootfs_usage", "Root filesystem usage (0-1)."),
        "uptime_seconds": ("uptime", "Node uptime."),
        "idletime_seconds": ("idletime", "Node idle time."),
        "loadavg": ("loadavg", "Node load average."),
    }
    for metric, (attr, doc) in scalars.items():
        family = GaugeMetricFamily(f"{PREFIX}_node_{metric}", doc, labels=["node_id"])
        for node in advanced:
            value = getattr(node, attr)
            if value is not None:
                family.add_metric([node.node_id], value)
        yield family

    memory = GaugeMetricFamily(f"{PREFIX}_node_memory_bytes", "Node memory by type (total, free, ...).",
                               labels=["node_id", "type"])
    processes = GaugeMetricFamily(f"{PREFIX}_node_processes", "Node processes by state.",
                                  labels=["node_id", "state"])
    for node in advanced:
        for key, value in sorted(node.memory.items()):
            memory.add_metric([node.node_id, key], value * KIB)
        for key, value in sorted(node.processes.items()):
            processes.add_metric([node.node_id, key], value)
    yield memory
    yield processes

    traffic = {
        field: CounterMetricFamily(f"{PREFIX}_node_traffic_{field}",
                                   f"Node traffic {field} by kind (rx, tx, forward, mgmt_rx, mgmt_tx).",
                                   labels=["node_id", "kind"])
        for field in ("bytes", "packets", "dropped")
    }
    for node in advanced:
        for kind, values in sorted(node.traffic.items()):
            for field, value in values.items():
                traffic[field].add_metric([node.node_id, kind], value)
    yield from traffic.values()

    link_labels = ["node_id", "interface", "neighbour_node_id"]
    tq = GaugeMetricFamily(f"{PREFIX}_node_link_tq", "batman-adv TQ to a known neighbour.", labels=link_labels)
    lastseen = GaugeMetricFamily(f"{PREFIX}_node_link_lastseen_seconds",
                                 "Seconds since batman-adv last saw the neighbour.", labels=link_labels)
    gateway_tq = GaugeMetricFamily(f"{PREFIX}_node_gateway_link_tq",
                                   "batman-adv TQ to the selected gateway / gateway next hop.",
                                   labels=["node_id", "role", "neighbour_node_id"])
    unknown = GaugeMetricFamily(f"{PREFIX}_node_link_unknown_neighbours",
                                "batman-adv neighbours that cannot be mapped to a known node.",
                                labels=["node_id", "interface"])
    for node in advanced:
        for link in node.links:
            labels = [node.node_id, link.interface, link.neighbour]
            if link.tq is not None:
                tq.add_metric(labels, link.tq)
                if link.role:
                    gateway_tq.add_metric([node.node_id, link.role, link.neighbour], link.tq)
            if link.lastseen is not None:
                lastseen.add_metric(labels, link.lastseen)
        for interface, count in sorted(node.unknown_neighbours.items()):
            unknown.add_metric([node.node_id, interface], count)
    yield tq
    yield lastseen
    yield gateway_tq
    yield unknown
