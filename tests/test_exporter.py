import json

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.parser import text_string_to_metric_families

from node_stats_exporter.__main__ import main
from node_stats_exporter.collector import NodeStatsCollector
from node_stats_exporter.model import Settings
from node_stats_exporter.source import SnapshotCache

from .helpers import GATEWAY_MAC, batadv, make_node, raw

NODE_MAC = "aa:aa:aa:aa:aa:01"


def scrape(tmp_path, document, settings=Settings()):
    path = tmp_path / "raw.json"
    path.write_text(json.dumps(document))
    registry = CollectorRegistry()
    registry.register(NodeStatsCollector(SnapshotCache(str(path), settings, ttl=0)))
    text = generate_latest(registry).decode()
    samples = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            samples[(sample.name, tuple(sorted(sample.labels.items())))] = sample.value
    return text, samples


def test_metrics_output(tmp_path):
    hostile = "Evil\nnode.injected 1 0"
    node = make_node("aaaaaaaaaa01", NODE_MAC, advanced="true",
                     neighbours=batadv(NODE_MAC, {GATEWAY_MAC: 200}))
    node["nodeinfo"]["hardware"]["model"] = hostile
    text, samples = scrape(tmp_path, raw(node, make_node("020000000001", GATEWAY_MAC, gateway=None)))

    assert samples[("freifunk_exporter_source_up", ())] == 1
    assert samples[("freifunk_domain_nodes_online", (("domain", "dom1"),))] == 2
    assert samples[("freifunk_domain_clients", (("domain", "dom1"), ("type", "total")))] == 6
    assert samples[("freifunk_domain_gateway_uplink_tq_sum", (("domain", "dom1"),))] == 200
    assert samples[("freifunk_domain_gateway_uplink_tq_count", (("domain", "dom1"),))] == 1
    assert samples[("freifunk_node_clients",
                    (("domain", "dom1"), ("node_id", "020000000001"), ("type", "total")))] == 3
    assert samples[("freifunk_node_memory_bytes", (("node_id", "aaaaaaaaaa01"), ("type", "total")))] == 60000 * 1024
    assert samples[("freifunk_node_traffic_bytes_total", (("kind", "rx"), ("node_id", "aaaaaaaaaa01")))] == 20
    assert samples[("freifunk_node_gateway_link_tq",
                    (("neighbour_node_id", "020000000001"), ("node_id", "aaaaaaaaaa01"), ("role", "gateway")))] == 200
    assert samples[("freifunk_source_updated_timestamp_seconds", ())] == 1797411600.0

    # node-controlled strings are escaped, they cannot inject metric lines
    assert ("freifunk_domain_nodes_by_model", (("domain", "dom1"), ("model", hostile))) in samples
    assert "\nnode.injected" not in text
    # the gateway node did not opt in: no advanced metrics for it
    assert not any(name == "freifunk_node_memory_bytes" and ("node_id", "020000000001") in labels
                   for name, labels in samples)


def test_gateway_node_id_label(tmp_path):
    gateway_vm = make_node("f2beef000001", GATEWAY_MAC, gateway=None)
    _, samples = scrape(tmp_path, raw(make_node("aaaaaaaaaa01", NODE_MAC), gateway_vm))
    labels = (("domain", "dom1"), ("gateway", "020000000001"), ("gateway_node_id", "f2beef000001"))
    assert samples[("freifunk_domain_gateway_nodes", labels)] == 1
    assert samples[("freifunk_domain_gateway_clients", labels)] == 3


def test_info_infrastructure_and_vpn_metrics(tmp_path):
    settings = Settings.from_config({"infrastructure_prefixes": ["f2beef"]})
    node = make_node("aaaaaaaaaa01", NODE_MAC, advanced=True)
    node["statistics"]["mesh_vpn"] = {"groups": {"backbone": {"peers": {"gw_a": {"established": 60}}}}}
    gw_online = make_node("f2beef000001", GATEWAY_MAC, gateway=None)
    gw_offline = make_node("f2beef000002", "02:00:00:00:00:02", gateway=None, online=False)
    _, samples = scrape(tmp_path, raw(node, gw_online, gw_offline), settings)

    assert samples[("freifunk_node_info", (("domain", "dom1"), ("firmware_release", "5.0.0"),
                                           ("hostname", "aaaaaaaaaa01"), ("infrastructure", "false"),
                                           ("model", "TP-Link TL-WR841N/ND v9"), ("node_id", "aaaaaaaaaa01")))] == 1
    assert not any(n == "freifunk_node_info" and ("node_id", "f2beef000002") in l for n, l in samples)

    assert samples[("freifunk_infrastructure_node_online",
                    (("domain", "dom1"), ("hostname", "f2beef000001"), ("node_id", "f2beef000001")))] == 1
    assert samples[("freifunk_infrastructure_node_online",
                    (("domain", "dom1"), ("hostname", "f2beef000002"), ("node_id", "f2beef000002")))] == 0
    assert samples[("freifunk_infrastructure_node_lastseen_timestamp_seconds",
                    (("domain", "dom1"), ("node_id", "f2beef000002")))] == 1797411600.0
    assert samples[("freifunk_domain_nodes_infrastructure_online", (("domain", "dom1"),))] == 1
    # infrastructure gets detailed stats without opt-in, but is not reported as opted in
    assert samples[("freifunk_node_loadavg", (("node_id", "f2beef000001"),))] == 0.25
    assert not any(n == "freifunk_node_advanced_stats_enabled" and ("node_id", "f2beef000001") in l
                   for n, l in samples)

    assert samples[("freifunk_domain_nodes_vpn_connected", (("domain", "dom1"),))] == 1
    assert samples[("freifunk_domain_vpn_peer_nodes",
                    (("domain", "dom1"), ("group", "backbone"), ("peer", "gw_a")))] == 1
    assert samples[("freifunk_node_vpn_peer_established_seconds",
                    (("group", "backbone"), ("node_id", "aaaaaaaaaa01"), ("peer", "gw_a")))] == 60


def test_source_failure_reports_down(tmp_path):
    registry = CollectorRegistry()
    registry.register(NodeStatsCollector(SnapshotCache(str(tmp_path / "missing.json"), Settings())))
    text = generate_latest(registry).decode()
    assert "freifunk_exporter_source_up 0.0" in text
    assert "freifunk_domain_nodes" not in text


def test_not_a_yanic_document(tmp_path):
    _, samples = scrape(tmp_path, {"nodes": {"abc": {}}})  # hopglass/meshviewer style map
    assert samples[("freifunk_exporter_source_up", ())] == 0


def test_cache_reuses_successful_load(tmp_path):
    path = tmp_path / "raw.json"
    path.write_text(json.dumps(raw(make_node("aaaaaaaaaa01", NODE_MAC))))
    now = [0.0]
    cache = SnapshotCache(str(path), Settings(), ttl=30, clock=lambda: now[0])
    first = cache.get()
    path.write_text("broken")
    now[0] = 10
    assert cache.get() is first
    now[0] = 31
    assert not cache.get().success


def test_cli_once(tmp_path, capsys):
    source = tmp_path / "raw.json"
    source.write_text(json.dumps(raw(make_node("aaaaaaaaaa01", NODE_MAC))))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"adv_node_stats": ["aaaaaaaaaa01"], "graphite_target": {}}))
    assert main(["--once", "-s", str(source), "-c", str(config)]) == 0
    out = capsys.readouterr().out
    assert 'freifunk_node_advanced_stats_enabled{domain="dom1",node_id="aaaaaaaaaa01"} 1.0' in out


def test_cli_once_fails_on_bad_source(tmp_path, capsys):
    assert main(["--once", "-s", str(tmp_path / "missing.json"), "-c", str(tmp_path / "none.json")]) == 2
    assert main(["--once", "-s", str(tmp_path / "missing.json")]) == 1
