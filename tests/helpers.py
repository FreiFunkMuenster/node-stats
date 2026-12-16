"""Builders for Yanic raw.json test data (shape of output/raw/raw.go, NodeList version 1.0.0)."""

import copy

GATEWAY_MAC = "02:00:00:00:00:01"


def make_node(node_id, mac, *, online=True, domain="dom1", gateway=GATEWAY_MAC, nexthop=None,
              neighbours=None, advanced=None, clients_total=3):
    """A node as Yanic writes it, including the nulls Yanic emits for missing data."""
    node = {
        "firstseen": "2026-12-01T10:00:00+0100",
        "lastseen": "2026-12-16T10:00:00+0100",
        "online": online,
        "nodeinfo": {
            "node_id": node_id,
            "network": {"mac": mac, "addresses": None, "mesh": {"bat0": {"interfaces": {"wireless": [mac]}}},
                        "mesh_interfaces": None},
            "owner": None,
            "system": {"domain_code": domain},
            "hostname": node_id,
            "hardware": {"nproc": 1, "model": "TP-Link TL-WR841N/ND v9"},
            "software": {
                "autoupdater": {"enabled": True, "branch": "stable"},
                "batman-adv": {"version": "2023.3", "compat": 15},
                "firmware": {"base": "gluon-v2023.2", "release": "5.0.0"},
                "status-page": {"api": 1},
            },
            "vpn": False,
        },
        "statistics": {
            "node_id": node_id,
            "clients": {"wifi": clients_total, "wifi24": clients_total, "wifi5": 0,
                        "owe": 0, "owe24": 0, "owe5": 0, "total": clients_total},
            "rootfs_usage": 0.5,
            "loadavg": 0.25,
            "memory": {"cached": 1000, "total": 60000, "buffers": 100, "free": 20000, "available": 30000},
            "uptime": 1000.0,
            "idletime": 800.0,
            "processes": {"total": 40, "running": 1},
            "traffic": {"tx": {"bytes": 10, "packets": 1}, "rx": {"bytes": 20, "packets": 2},
                        "forward": {"bytes": 30}, "mgmt_tx": None, "mgmt_rx": None},
            "dhcp": None,
        },
        "neighbours": {"batadv": neighbours, "babel": None, "lldp": None, "node_id": node_id},
        "custom_fields": None if advanced is None else {"advanced-stats": advanced},
    }
    stats = node["statistics"]
    if gateway:
        stats["gateway"] = gateway
        stats["gateway_nexthop"] = nexthop or gateway
    return node


def batadv(own_mac, links):
    """links: {neighbour_mac: tq}"""
    return {own_mac: {"neighbours": {mac: {"lastseen": 1.5, "tq": tq} for mac, tq in links.items()}}}


def raw(*nodes, updated_at="2026-12-16T10:00:00+0100"):
    return {"version": "1.0.0", "updated_at": updated_at, "nodes": [copy.deepcopy(n) for n in nodes]}
