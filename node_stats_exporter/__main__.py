"""Command line entry point: ``python -m node_stats_exporter``."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading

from prometheus_client import CollectorRegistry, generate_latest, start_http_server

from . import __version__
from .collector import NodeStatsCollector
from .model import Settings
from .source import SnapshotCache

DEFAULT_CONFIG = "./config.json"


def parse_args(argv=None) -> argparse.Namespace:
    env = os.environ.get
    parser = argparse.ArgumentParser(
        prog="node-stats-exporter",
        description="Prometheus exporter for Freifunk node statistics from a Yanic raw.json. "
                    "Every option can also be set via the NODE_STATS_* environment variable shown.",
    )
    parser.add_argument("-s", "--source", default=env("NODE_STATS_SOURCE", "./raw.json"),
                        help="Path or http(s) URL of the Yanic raw.json. [NODE_STATS_SOURCE] Default: ./raw.json")
    parser.add_argument("-c", "--config", default=env("NODE_STATS_CONFIG"),
                        help="config.json with adv_node_stats / infrastructure_prefixes. [NODE_STATS_CONFIG] "
                             f"Default: {DEFAULT_CONFIG} if it exists")
    parser.add_argument("--listen-address", default=env("NODE_STATS_LISTEN_ADDRESS", "::"),
                        help="[NODE_STATS_LISTEN_ADDRESS] Default: :: (all addresses)")
    parser.add_argument("-p", "--port", type=int, default=int(env("NODE_STATS_PORT", "9859")),
                        help="[NODE_STATS_PORT] Default: 9859")
    parser.add_argument("--cache-seconds", type=float, default=float(env("NODE_STATS_CACHE_SECONDS", "30")),
                        help="Reuse a loaded raw.json for this long. [NODE_STATS_CACHE_SECONDS] Default: 30")
    parser.add_argument("--timeout", type=float, default=float(env("NODE_STATS_TIMEOUT", "10")),
                        help="HTTP timeout when loading the raw.json. [NODE_STATS_TIMEOUT] Default: 10")
    parser.add_argument("--log-level", default=env("NODE_STATS_LOG_LEVEL", "INFO"),
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"], help="[NODE_STATS_LOG_LEVEL] Default: INFO")
    parser.add_argument("--once", action="store_true",
                        help="Print the metrics once to stdout and exit (exit code 1 if loading failed).")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def load_settings(path) -> Settings:
    if path is None:
        if not os.path.exists(DEFAULT_CONFIG):
            return Settings()
        path = DEFAULT_CONFIG
    with open(path, encoding="utf-8") as handle:
        return Settings.from_config(json.load(handle))


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("node_stats_exporter")

    try:
        settings = load_settings(args.config)
    except (OSError, ValueError) as exc:
        log.error("cannot read config: %s", exc)
        return 2

    cache = SnapshotCache(args.source, settings, ttl=args.cache_seconds, timeout=args.timeout)
    registry = CollectorRegistry()
    registry.register(NodeStatsCollector(cache))

    if args.once:
        sys.stdout.write(generate_latest(registry).decode())
        return 0 if cache.get().success else 1

    start_http_server(args.port, addr=args.listen_address, registry=registry)
    log.info("listening on [%s]:%d, source %s", args.listen_address, args.port, args.source)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        while not stop.wait(3600):
            pass
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
