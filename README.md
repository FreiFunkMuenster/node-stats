# node-stats

Prometheus exporter for Freifunk node statistics. It reads a
[Yanic](https://codeberg.org/FreifunkBremen/yanic) `raw.json` (output type `raw`) from a file or
an http(s) URL and serves aggregated statistics per domain and per node on `/metrics`.

## Requirements

- Python 3.8 or newer
- `prometheus_client` (see `requirements.txt`)

## Usage

```text
pip install -r requirements.txt
python -m node_stats_exporter --source /var/lib/yanic/raw.json --config ./config.json
python -m node_stats_exporter --source ./raw.json --once   # print metrics once and exit
```

| Option | Environment variable | Default |
|---|---|---|
| `-s`, `--source` | `NODE_STATS_SOURCE` | `./raw.json` (path or http(s) URL) |
| `-c`, `--config` | `NODE_STATS_CONFIG` | `./config.json` if it exists |
| `--listen-address` | `NODE_STATS_LISTEN_ADDRESS` | `::` |
| `-p`, `--port` | `NODE_STATS_PORT` | `9859` |
| `--cache-seconds` | `NODE_STATS_CACHE_SECONDS` | `30` (reuse a loaded raw.json this long) |
| `--timeout` | `NODE_STATS_TIMEOUT` | `10` (HTTP timeout) |
| `--log-level` | `NODE_STATS_LOG_LEVEL` | `INFO` |
| `--once` | | print the metrics once and exit |

A container image can be built with the `Dockerfile` (`NODE_STATS_SOURCE` defaults to
`/data/raw.json` there). A systemd unit is in `contrib/node-stats-exporter.service`.

The exporter does not authenticate requests. Restrict access to the port to your Prometheus
server, e.g. with a firewall or by setting `--listen-address`.

## Configuration

`config.json`:

```json
{
	"infrastructure_prefixes": ["02caffee", "deadbeef", "f2beef"],
	"adv_node_stats": ["nodeID1", "nodeID2"]
}
```

- `infrastructure_prefixes`: node IDs starting with one of these prefixes are infrastructure
  (gateways, servers). Yanic drops `nodeinfo.node_type`, so this is the way to mark them.
  Default: `["02caffee", "deadbeef"]`.
- `adv_node_stats`: node IDs that get advanced statistics without opting in themselves. This
  list is legacy and is not extended anymore: nodes enable advanced statistics themselves with
  firmware 4.0.3 or newer, see
  [Erweiterte Statistiken aktivieren](https://wiki.freifunk-muensterland.de/display/FREIF/Erweiterte+Statistiken+aktivieren).

### Advanced statistics opt-in

Advanced statistics (load, memory, traffic, mesh links, VPN) are exported for nodes listed in
`adv_node_stats` and for nodes with `custom_fields.advanced-stats` set to `true`, `"true"` or
`"1"`. Yanic drops the `nodeinfo.advanced-stats` field sent by the firmware, so it has to be
configured as a custom field in Yanic. Client counts are exported for every online node.

## Metrics

All metrics start with `freifunk_`.

- Per domain: nodes (known, online, infrastructure, with location/contact, uplink/mesh only,
  VPN connected), clients by type, nodes by firmware release/base, autoupdater branch, model and
  batman-adv version, nodes and clients per selected gateway, mesh VPN peers.
- Averages are exported as `_sum` and `_count`, e.g.
  `freifunk_domain_uptime_seconds_sum / freifunk_domain_uptime_seconds_count`.
- `freifunk_node_info{node_id, hostname, domain, model, firmware_release, infrastructure}` (always 1)
  for every online node, to show hostnames in Grafana or filter by model / firmware.
- `freifunk_node_clients{node_id, domain, type}` for every online node. The type `wifi` is not
  exported per node because it always equals `wifi24 + wifi5`.
- Advanced statistics per node: uptime, load, memory, rootfs usage, processes, traffic counters
  (`freifunk_node_traffic_bytes_total`, use `rate()`), batman-adv links with TQ, TQ to the
  selected gateway and mesh VPN connections.
- Infrastructure nodes are exported even while offline (`freifunk_infrastructure_node_online`,
  `freifunk_infrastructure_node_lastseen_timestamp_seconds`) and get the advanced statistics
  without opt-in while online.
- `freifunk_domain_gateway_nodes` / `_clients` carry the gateway's batman-adv MAC (`gateway`) and
  its node ID (`gateway_node_id`, empty if unknown), matching `neighbour_node_id` in link metrics.
- Exporter health: `freifunk_exporter_source_up`, `freifunk_source_updated_timestamp_seconds`,
  `freifunk_exporter_source_nodes{result}` and `freifunk_exporter_source_load_duration_seconds`.

Notes on the data:

- Online/offline is taken from Yanic's `online` field (Yanic option `nodes.offline_after`).
- `loadavg`, `idletime` and `rootfs_usage` missing from Yanic's output count as 0, because Yanic
  omits zero values.
- A node that cannot be processed is skipped and counted as
  `freifunk_exporter_source_nodes{result="failed"}`; the log names it.

## Dashboards and alerts

- `contrib/grafana/freifunk-overview.json`: network overview (domains, firmware, models,
  gateways, VPN, infrastructure). `contrib/grafana/freifunk-node.json`: a single node, selectable
  by hostname. Import them in Grafana (Dashboards → New → Import) and choose the Prometheus
  data source.
- `contrib/prometheus/alerts.yml`: alerting rules (exporter/Yanic down or stale, infrastructure
  node offline, gateway without nodes, large drops of online nodes). Add it to `rule_files` and
  adjust the job name in `FreifunkExporterDown`.

## Development

```text
pip install -r requirements-dev.txt
python -m pytest
```
