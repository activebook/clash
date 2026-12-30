#!/usr/bin/env python3
"""Refresh ghproxy.json and replace broken ghfast.top rule-set mirrors."""

import json
import urllib.request
from pathlib import Path


SOURCE_URL = (
    "https://gh-proxy.com/"
    "https://raw.githubusercontent.com/ssrsub/ssr/master/singbox.json"
)
OLD_PREFIX = "https://ghfast.top/"
NEW_PREFIX = "https://gh-proxy.com/"
DEST = Path(__file__).with_name("ghproxy.json")


def main() -> None:
    request = urllib.request.Request(
        SOURCE_URL,
        headers={"User-Agent": "activebook-clash-ghproxy-sync/1.0"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        config = json.load(response)

    if not isinstance(config, dict):
        raise ValueError("upstream response is not a JSON object")

    route = config.get("route")
    rule_sets = route.get("rule_set") if isinstance(route, dict) else None
    if not isinstance(rule_sets, list) or not rule_sets:
        raise ValueError("upstream config has no route.rule_set list")

    rewrites = 0
    for rule_set in rule_sets:
        if not isinstance(rule_set, dict):
            continue
        url = rule_set.get("url")
        if isinstance(url, str) and url.startswith(OLD_PREFIX):
            rule_set["url"] = NEW_PREFIX + url[len(OLD_PREFIX):]
            rewrites += 1

    if not rewrites:
        raise ValueError("no ghfast.top rule-set URLs found; refusing an unexpected update")

    payload = (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode()
    DEST.write_bytes(payload)
    print(f"Rewrote {rewrites} rule-set URL(s) and wrote {DEST.name}")


if __name__ == "__main__":
    main()
