import pytest

from node_stats_exporter.model import Settings, build_snapshot, parse_flag, parse_vpn_peers, parse_yanic_time

from .helpers import GATEWAY_MAC, batadv, make_node, raw

NODE_MAC = "aa:aa:aa:aa:aa:01"


def gateway_node():
    return make_node("020000000001", GATEWAY_MAC, gateway=None)


def test_yanic_document_with_nulls_is_processed():
    snapshot = build_snapshot(raw(make_node("aaaaaaaaaa01", NODE_MAC), gateway_node()), Settings())
    domain = snapshot.domains["dom1"]
    assert snapshot.nodes_failed == 0
    assert domain.nodes_all == 2
    assert domain.nodes_online == 2
    assert domain.clients["total"] == 6
    assert domain.firmware_release["5.0.0"] == 2
    assert domain.autoupdater_branch["stable"] == 2
    assert domain.hardware_model["TP-Link TL-WR841N/ND v9"] == 2
    assert domain.batadv_version["2023.3"] == 2
    assert domain.gateway_nodes["020000000001"] == 1
    assert domain.gateway_clients["020000000001"] == 3
    assert domain.nodes_with_uplink == 1
    assert domain.nodes_with_contact == 0  # owner is null


def test_online_state_comes_from_yanic_not_from_lastseen():
    # lastseen/timezones are irrelevant: Yanic's own online flag decides.
    offline = make_node("aaaaaaaaaa02", "aa:aa:aa:aa:aa:02", online=False)
    snapshot = build_snapshot(raw(make_node("aaaaaaaaaa01", NODE_MAC), offline), Settings())
    domain = snapshot.domains["dom1"]
    assert domain.nodes_all == 2
    assert domain.nodes_online == 1
    assert "aaaaaaaaaa02" not in snapshot.nodes


def test_updated_at_keeps_timezone_offset():
    assert parse_yanic_time("2026-12-16T10:00:00+0100").timestamp() == \
        parse_yanic_time("2026-12-16T09:00:00+0000").timestamp()
    snapshot = build_snapshot(raw(updated_at="2026-12-16T10:00:00+0100"), Settings())
    assert snapshot.updated_at == 1797411600.0


def test_gateway_tq_is_collected():
    node = make_node("aaaaaaaaaa01", NODE_MAC, neighbours=batadv(NODE_MAC, {GATEWAY_MAC: 200}))
    snapshot = build_snapshot(raw(node, gateway_node()), Settings())
    tq = snapshot.domains["dom1"].sums["gateway_uplink_tq"]
    assert (tq.sum, tq.count) == (200, 1)


def test_nexthop_tq_and_mesh_only():
    hop_mac = "bb:bb:bb:bb:bb:01"
    node = make_node("aaaaaaaaaa01", NODE_MAC, nexthop=hop_mac,
                     neighbours=batadv(NODE_MAC, {hop_mac: 150}))
    snapshot = build_snapshot(raw(node, make_node("bbbbbbbbbb01", hop_mac)), Settings())
    domain = snapshot.domains["dom1"]
    assert domain.nodes_mesh_only == 1
    assert (domain.sums["gateway_nexthop_tq"].sum, domain.sums["gateway_nexthop_tq"].count) == (150, 1)


@pytest.mark.parametrize("value,expected", [
    (True, True), ("true", True), ("True", True), ("1", True), (1, True),
    (False, False), ("false", False), ("0", False), ("yes", False), (None, False), ({}, False), (2, False),
])
def test_parse_flag(value, expected):
    assert parse_flag(value) is expected


def test_advanced_stats_opt_in_via_custom_fields():
    opted_in = make_node("aaaaaaaaaa01", NODE_MAC, advanced="true",
                         neighbours=batadv(NODE_MAC, {GATEWAY_MAC: 200, "ff:ff:ff:ff:ff:ff": 10}))
    not_opted_in = make_node("aaaaaaaaaa02", "aa:aa:aa:aa:aa:02", advanced="false")
    snapshot = build_snapshot(raw(opted_in, not_opted_in, gateway_node()), Settings())

    node = snapshot.nodes["aaaaaaaaaa01"]
    assert node.advanced
    assert node.memory["total"] == 60000
    assert node.traffic == {"tx": {"bytes": 10, "packets": 1}, "rx": {"bytes": 20, "packets": 2},
                            "forward": {"bytes": 30}}
    assert [(l.interface, l.neighbour, l.tq, l.role) for l in node.links] == \
        [("wireless_1", "020000000001", 200, "gateway")]
    assert node.unknown_neighbours == {"wireless_1": 1}

    other = snapshot.nodes["aaaaaaaaaa02"]
    assert not other.advanced
    assert other.clients["total"] == 3  # client counts are exported for every online node
    assert other.memory == {} and other.traffic == {}


def test_advanced_stats_via_config_list():
    settings = Settings.from_config({"adv_node_stats": ["AAAAAAAAAA01", "Ein Satz statt einer ID"]})
    snapshot = build_snapshot(raw(make_node("aaaaaaaaaa01", NODE_MAC)), settings)
    assert snapshot.nodes["aaaaaaaaaa01"].advanced


def test_infrastructure_nodes_not_counted_online_but_advanced_possible():
    infra = make_node("deadbeef0001", "de:ad:be:ef:00:01", advanced=True)
    snapshot = build_snapshot(raw(infra), Settings())
    domain = snapshot.domains["dom1"]
    assert domain.nodes_all == 1
    assert domain.nodes_online == 0
    assert domain.clients == {}
    node = snapshot.nodes["deadbeef0001"]
    assert node.advanced and node.clients == {}


def test_infrastructure_prefixes_from_config():
    settings = Settings.from_config({"infrastructure_prefixes": ["02caffee", "deadbeef", "f2beef"]})
    gateway_vm = make_node("f2beef000102", "f2:be:ef:00:01:02", clients_total=0)
    snapshot = build_snapshot(raw(gateway_vm, make_node("aaaaaaaaaa01", NODE_MAC)), settings)
    domain = snapshot.domains["dom1"]
    assert domain.nodes_all == 2
    assert domain.nodes_online == 1
    assert domain.hardware_model["TP-Link TL-WR841N/ND v9"] == 1
    assert domain.nodes_infrastructure_online == 1
    gateway = snapshot.nodes["f2beef000102"]
    assert gateway.infrastructure and gateway.detailed and not gateway.advanced
    assert gateway.clients == {}
    assert gateway.loadavg == 0.25 and gateway.memory["total"] == 60000


def test_offline_infrastructure_is_kept_for_alerting():
    settings = Settings.from_config({"infrastructure_prefixes": ["f2beef"]})
    gateway_vm = make_node("f2beef000102", "f2:be:ef:00:01:02", online=False)
    offline_node = make_node("aaaaaaaaaa01", NODE_MAC, online=False, advanced=True)
    snapshot = build_snapshot(raw(gateway_vm, offline_node), settings)
    gateway = snapshot.nodes["f2beef000102"]
    assert not gateway.online and not gateway.detailed
    assert gateway.lastseen == 1797411600.0
    assert gateway.memory == {}
    assert "aaaaaaaaaa01" not in snapshot.nodes
    assert snapshot.domains["dom1"].nodes_infrastructure_online == 0


def test_node_info_fields():
    snapshot = build_snapshot(raw(make_node("aaaaaaaaaa01", NODE_MAC)), Settings())
    node = snapshot.nodes["aaaaaaaaaa01"]
    assert (node.hostname, node.model, node.firmware_release) == \
        ("aaaaaaaaaa01", "TP-Link TL-WR841N/ND v9", "5.0.0")


MESH_VPN = {"groups": {"backbone": {
    "peers": {"gw_a": {"established": 1242298.65}, "gw_b": None, "gw_c": {"established": "x"}},
    "groups": {"inner": {"peers": {"gw_x": {"established": 5}}, "groups": None}},
}}}


def test_parse_vpn_peers():
    assert [(p.group, p.peer, p.established) for p in parse_vpn_peers(MESH_VPN)] == \
        [("backbone", "gw_a", 1242298.65), ("backbone/inner", "gw_x", 5)]
    assert parse_vpn_peers(None) == []
    assert parse_vpn_peers({"groups": {"g": {"peers": None, "groups": "nonsense"}}}) == []


def test_parse_vpn_peers_depth_limit():
    deep = {"peers": {"p": {"established": 1}}}
    for _ in range(50):
        deep = {"peers": None, "groups": {"g": deep}}
    assert parse_vpn_peers({"groups": {"g": deep}}) == []


def test_vpn_aggregation():
    connected = make_node("aaaaaaaaaa01", NODE_MAC, advanced=True)
    connected["statistics"]["mesh_vpn"] = MESH_VPN
    mesh_only = make_node("aaaaaaaaaa02", "aa:aa:aa:aa:aa:02")
    mesh_only["statistics"]["mesh_vpn"] = {"groups": {"backbone": {"peers": {"gw_a": None}, "groups": None}}}
    snapshot = build_snapshot(raw(connected, mesh_only), Settings())
    domain = snapshot.domains["dom1"]
    assert domain.nodes_vpn_connected == 1
    assert dict(domain.vpn_peer_nodes) == {("backbone", "gw_a"): 1, ("backbone/inner", "gw_x"): 1}
    assert [p.peer for p in snapshot.nodes["aaaaaaaaaa01"].vpn_peers] == ["gw_a", "gw_x"]
    assert snapshot.nodes["aaaaaaaaaa02"].vpn_peers == []  # not opted in


def test_values_omitted_by_yanic_count_as_zero():
    node = make_node("aaaaaaaaaa01", NODE_MAC, advanced=True)
    for key in ("loadavg", "idletime", "rootfs_usage"):
        del node["statistics"][key]  # Yanic: omitempty drops 0.0
    other = make_node("aaaaaaaaaa02", "aa:aa:aa:aa:aa:02")
    snapshot = build_snapshot(raw(node, other), Settings())
    load = snapshot.domains["dom1"].sums["loadavg"]
    assert (load.sum, load.count) == (0.25, 2)
    stats = snapshot.nodes["aaaaaaaaaa01"]
    assert (stats.loadavg, stats.idletime, stats.rootfs_usage) == (0.0, 0.0, 0.0)
    assert stats.uptime == 1000.0


def test_missing_statistics_do_not_become_zero():
    node = make_node("aaaaaaaaaa01", NODE_MAC, advanced=True)
    node["statistics"] = None
    snapshot = build_snapshot(raw(node), Settings())
    assert snapshot.domains["dom1"].sums.get("loadavg") is None
    assert snapshot.nodes["aaaaaaaaaa01"].loadavg is None


def test_per_node_clients_without_wifi_sum():
    snapshot = build_snapshot(raw(make_node("aaaaaaaaaa01", NODE_MAC)), Settings())
    assert set(snapshot.nodes["aaaaaaaaaa01"].clients) == {"total", "wifi24", "wifi5", "owe", "owe24", "owe5"}
    assert snapshot.domains["dom1"].clients["wifi"] == 3


def test_gateway_mac_is_mapped_to_node_id():
    gateway_vm = make_node("f2beef000001", GATEWAY_MAC, gateway=None)
    unknown_gw = make_node("aaaaaaaaaa02", "aa:aa:aa:aa:aa:02", gateway="02:ca:ff:ee:99:99")
    snapshot = build_snapshot(raw(make_node("aaaaaaaaaa01", NODE_MAC), unknown_gw, gateway_vm), Settings())
    assert snapshot.gateway_node_ids == {"020000000001": "f2beef000001", "02caffee9999": ""}


def test_domain_fallbacks():
    node = make_node("aaaaaaaaaa01", NODE_MAC)
    node["nodeinfo"]["system"] = {"site_code": "ffms"}
    other = make_node("aaaaaaaaaa02", "aa:aa:aa:aa:aa:02")
    other["nodeinfo"]["system"] = {}
    snapshot = build_snapshot(raw(node, other), Settings())
    assert set(snapshot.domains) == {"ffms", "default_site"}


def test_node_without_nodeinfo_is_skipped():
    node = make_node("aaaaaaaaaa01", NODE_MAC)
    node["nodeinfo"] = None
    snapshot = build_snapshot(raw(node), Settings())
    assert snapshot.nodes_skipped == 1
    assert snapshot.domains == {}


def test_null_statistics_and_neighbours():
    node = make_node("aaaaaaaaaa01", NODE_MAC, advanced=True)
    node["statistics"] = None
    node["neighbours"] = None
    snapshot = build_snapshot(raw(node), Settings())
    assert snapshot.nodes_failed == 0
    assert snapshot.domains["dom1"].nodes_online == 1


def test_broken_node_does_not_affect_others(monkeypatch):
    import node_stats_exporter.model as model

    original = model._aggregate_domain

    def explode(domain, node_stats, *args):
        if node_stats.node_id == "aaaaaaaaaa02":
            domain.nodes_online = 1  # partial update must be discarded
            raise RuntimeError("boom")
        return original(domain, node_stats, *args)

    monkeypatch.setattr(model, "_aggregate_domain", explode)
    snapshot = build_snapshot(raw(make_node("aaaaaaaaaa01", NODE_MAC),
                                  make_node("aaaaaaaaaa02", "aa:aa:aa:aa:aa:02")), Settings())
    assert snapshot.nodes_failed == 1
    assert snapshot.domains["dom1"].nodes_all == 1
    assert snapshot.domains["dom1"].nodes_online == 1


def test_wrong_types_from_nodes_are_ignored():
    node = make_node("aaaaaaaaaa01", NODE_MAC, advanced=True)
    node["statistics"]["clients"] = {"total": "lots", "wifi24": 2}
    node["statistics"]["memory"] = "much"
    node["statistics"]["traffic"] = {"rx": {"bytes": "x"}}
    node["nodeinfo"]["hardware"] = None
    node["nodeinfo"]["software"]["firmware"] = {"release": ["5.0.0"]}
    snapshot = build_snapshot(raw(node), Settings())
    assert snapshot.nodes_failed == 0
    assert snapshot.nodes["aaaaaaaaaa01"].clients == {"wifi24": 2}
    assert snapshot.domains["dom1"].firmware_release == {}
