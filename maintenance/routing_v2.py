"""Build an isolated routing-v2 test release without touching production branches."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import yaml

import routing as base

REPO = "Dethrone110/Clash_own_ruleset"
DIST_BRANCH = "test/routing-v2-dist"
TEST_ROOT = f"https://raw.githubusercontent.com/{REPO}/{DIST_BRANCH}/rules/"
EXCLUDE_TELECOM = "(电信专用|电信优化)"
OWN_PROVIDERS = {
    "MobilePush",
    "ChinaAI",
    "AI",
    "US",
    "ganggangLocal",
    "Pipi",
    "Twitter",
    "PublicAuth",
    "WhatsApp",
    "Signal",
    "OwnDirect",
}
PROFILE_INTERVALS = {
    "openclash": (300, 3600),
    "verge-linux": (300, 600),
    "verge-mac": (600, 1800),
    "stash": (900, 3600),
}
PROFILE_EXCLUSION = {
    "openclash": "all-auto",
    "verge-linux": "us-auto",
    "verge-mac": "none",
    "stash": "none",
}
REMOVED_PROVIDERS = {
    "OpenAI",
    "Gemini",
    "PipiAccount",
    "Crypto",
    "Web3",
    "Hijacking",
    "pipiLocal",
}


def us_auto_name() -> str:
    return base.region_name("US", "Auto")


def profile_groups(profile: str) -> list[dict]:
    if profile not in PROFILE_INTERVALS:
        raise ValueError(f"Unknown profile: {profile}")
    us_interval, other_interval = PROFILE_INTERVALS[profile]
    exclusion = PROFILE_EXCLUSION[profile]
    result = copy.deepcopy(base.groups())
    for group in result:
        if group["type"] != "url-test":
            continue
        group["interval"] = us_interval if group["name"] == us_auto_name() else other_interval
        group["lazy"] = True
        if exclusion == "all-auto" or (exclusion == "us-auto" and group["name"] == us_auto_name()):
            group["exclude-filter"] = EXCLUDE_TELECOM
        else:
            group.pop("exclude-filter", None)
    return result


def providers(public_root: str = TEST_ROOT) -> dict:
    result = copy.deepcopy(base.providers())
    for data in result.values():
        url = data.get("url", "")
        if url.startswith(base.ROOT):
            data["url"] = public_root + url[len(base.ROOT):]
    return result


def routing_rules() -> list[str]:
    rules = list(base.routing_rules())
    selected = {}
    for prefix in (
        "RULE-SET,PublicAuth,",
        "RULE-SET,SteamCN,",
        "RULE-SET,GoogleCN,",
    ):
        matches = [rule for rule in rules if rule.startswith(prefix)]
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one rule for {prefix}, got {matches}")
        selected[prefix] = matches[0]
        rules.remove(matches[0])

    ai_index = next(i for i, rule in enumerate(rules) if rule.startswith("RULE-SET,AI,"))
    rules.insert(ai_index, selected["RULE-SET,PublicAuth,"])

    proxy_lite_index = next(i for i, rule in enumerate(rules) if rule.startswith("RULE-SET,ProxyLite,"))
    rules[proxy_lite_index:proxy_lite_index] = [
        selected["RULE-SET,SteamCN,"],
        selected["RULE-SET,GoogleCN,"],
    ]
    return rules


def render_mihomo(config: dict) -> str:
    header = "# Generated for isolated routing-v2 testing. Do not use as a production template.\n"
    return header + yaml.safe_dump(config, allow_unicode=True, sort_keys=False)


def render_stash(config: dict) -> str:
    stash = {
        "name": "Clash own ruleset v2 test",
        "desc": "Isolated routing-v2 test override",
        "mode": "rule",
        "profile": {"store-selected": True},
        "proxy-groups": config["proxy-groups"],
        "rule-providers": config["rule-providers"],
        "rules": config["rules"],
    }
    override = yaml.safe_dump(stash, allow_unicode=True, sort_keys=False)
    return (
        override
        .replace("proxy-groups:\n", "proxy-groups: #!replace\n", 1)
        .replace("rule-providers:\n", "rule-providers: #!replace\n", 1)
        .replace("rules:\n", "rules: #!replace\n", 1)
    )


def ini_filter(group: dict) -> str:
    pattern = group.get("filter", "")
    excluded = group.get("exclude-filter")
    if not excluded or not pattern:
        return pattern
    if not pattern.startswith("(?i)^"):
        raise ValueError(f"Unexpected filter prefix for {group['name']}")
    return f"(?i)^(?!.*(?:{excluded.removeprefix('(').removesuffix(')')}))" + pattern[len("(?i)^"):]


def render_ini(config: dict, profile: str) -> str:
    lines = [
        "[custom]",
        f"; Generated isolated Subconverter template for {profile}. Prefer the native Mihomo profile.",
    ]
    for rule in config["rules"]:
        parts = rule.split(",")
        if parts[0] == "RULE-SET":
            lines.append(f"ruleset={parts[2]},{config['rule-providers'][parts[1]]['url']}")
        elif parts[0] == "MATCH":
            lines.append(f"ruleset={parts[1]},[]FINAL")
        else:
            position = 2
            lines.append(f"ruleset={parts[position]},[]" + ",".join(parts[:position] + parts[position + 1:]))
    for group in config["proxy-groups"]:
        options = ["[]" + proxy for proxy in group["proxies"]]
        if group.get("include-all"):
            options.append(ini_filter(group))
        entry = "custom_proxy_group=" + "`".join([group["name"], group["type"], *options])
        if group["type"] == "url-test":
            entry += f"`{group['url']}`{group['interval']},,{group['tolerance']}"
        lines.append(entry)
    lines += ["enable_rule_generator=true", "overwrite_original_rules=true", ""]
    return "\n".join(lines)


def build_configs(public_root: str = TEST_ROOT) -> dict[str, str]:
    runtime = json.loads((base.HERE / "runtime.json").read_text())
    shared_providers = providers(public_root)
    shared_rules = routing_rules()
    result = {}
    for profile in PROFILE_INTERVALS:
        config = copy.deepcopy(runtime)
        config.update({
            "proxies": [],
            "proxy-groups": profile_groups(profile),
            "rule-providers": copy.deepcopy(shared_providers),
            "rules": list(shared_rules),
        })
        if profile == "stash":
            result["stash/stash-rules.stoverride"] = render_stash(config)
        else:
            result[f"mihomo/{profile}.yaml"] = render_mihomo(config)
    linux = yaml.safe_load(result["mihomo/verge-linux.yaml"])
    result["converter/ACL4SSR_Online_Mini_MultiMode.ini"] = render_ini(linux, "verge-linux")
    return result


def _assert_acyclic(template: dict) -> None:
    names = {group["name"] for group in template["proxy-groups"]}
    edges = {
        group["name"]: [proxy for proxy in group["proxies"] if proxy in names]
        for group in template["proxy-groups"]
    }

    def visit(name: str, trail: list[str]) -> None:
        if name in trail:
            raise ValueError("Policy group cycle: " + " -> ".join([*trail, name]))
        for child in edges[name]:
            visit(child, [*trail, name])

    for name in names:
        visit(name, [])


def _assert_order(rules: list[str]) -> None:
    def index(prefix: str) -> int:
        return next(i for i, rule in enumerate(rules) if rule.startswith(prefix))

    if not index("RULE-SET,PublicAuth,") < index("RULE-SET,AI,"):
        raise ValueError("PublicAuth must precede AI")
    if not index("RULE-SET,US,") < index("RULE-SET,GoogleCN,"):
        raise ValueError("US must precede GoogleCN to preserve Google US routing")
    if not index("RULE-SET,SteamCN,") < index("RULE-SET,ProxyLite,"):
        raise ValueError("SteamCN must precede ProxyLite")
    if not index("RULE-SET,GoogleCN,") < index("RULE-SET,ProxyLite,"):
        raise ValueError("GoogleCN must precede ProxyLite")


def validate_static(rule_lists: dict[str, list[str]], configs: dict[str, str], public_root: str = TEST_ROOT) -> None:
    parsed_mihomo = {}
    shared_rules = None
    shared_providers = None
    for profile in ("openclash", "verge-linux", "verge-mac"):
        template = yaml.safe_load(configs[f"mihomo/{profile}.yaml"])
        parsed_mihomo[profile] = template
        groups = template["proxy-groups"]
        names = {group["name"] for group in groups}
        if len(names) != len(groups) or len(groups) != 30:
            raise ValueError(f"Unexpected proxy-group model for {profile}")
        _assert_acyclic(template)
        if len(template["rule-providers"]) != 28:
            raise ValueError(f"Unexpected provider count for {profile}")
        if len(template["rules"]) != 36:
            raise ValueError(f"Unexpected rule count for {profile}")
        if shared_rules is None:
            shared_rules = template["rules"]
            shared_providers = template["rule-providers"]
        elif template["rules"] != shared_rules or template["rule-providers"] != shared_providers:
            raise ValueError(f"Rules or providers differ for {profile}")

        _assert_order(template["rules"])
        for group in groups:
            if group["type"] != "url-test":
                continue
            expected_us, expected_other = PROFILE_INTERVALS[profile]
            expected_interval = expected_us if group["name"] == us_auto_name() else expected_other
            if group["interval"] != expected_interval or group["lazy"] is not True:
                raise ValueError(f"Unexpected health settings for {profile}/{group['name']}")
            expected_exclusion = PROFILE_EXCLUSION[profile]
            should_exclude = expected_exclusion == "all-auto" or (
                expected_exclusion == "us-auto" and group["name"] == us_auto_name()
            )
            if should_exclude and group.get("exclude-filter") != EXCLUDE_TELECOM:
                raise ValueError(f"Missing telecom exclusion for {profile}/{group['name']}")
            if not should_exclude and "exclude-filter" in group:
                raise ValueError(f"Unexpected telecom exclusion for {profile}/{group['name']}")
        for group in groups:
            if not all(proxy in names | {"REJECT", "DIRECT"} for proxy in group["proxies"]):
                raise ValueError(f"Unknown proxy in {profile}/{group['name']}")
        for rule in template["rules"]:
            if rule.startswith("RULE-SET,"):
                _, provider, policy = rule.split(",")
                if provider not in template["rule-providers"] or policy not in names | {"DIRECT", "REJECT"}:
                    raise ValueError(f"Broken rule in {profile}: {rule}")
        if any(name in template["rule-providers"] for name in REMOVED_PROVIDERS):
            raise ValueError(f"Removed provider present in {profile}")
        for name in OWN_PROVIDERS:
            url = template["rule-providers"][name]["url"]
            if not url.startswith(public_root):
                raise ValueError(f"Own provider does not point to isolated release: {name} -> {url}")

    stash_text = configs["stash/stash-rules.stoverride"]
    if "rules: #!replace" not in stash_text or "proxy-groups: #!replace" not in stash_text:
        raise ValueError("Stash override markers are missing")
    stash = yaml.safe_load(stash_text.replace(" #!replace", ""))
    stash_groups = stash["proxy-groups"]
    if len(stash_groups) != 30 or len(stash["rule-providers"]) != 28 or len(stash["rules"]) != 36:
        raise ValueError("Unexpected Stash model counts")
    _assert_order(stash["rules"])
    for group in stash_groups:
        if group["type"] == "url-test":
            expected = PROFILE_INTERVALS["stash"][0 if group["name"] == us_auto_name() else 1]
            if group["interval"] != expected or group["lazy"] is not True or "exclude-filter" in group:
                raise ValueError(f"Unexpected Stash health settings for {group['name']}")

    ini = configs["converter/ACL4SSR_Online_Mini_MultiMode.ini"]
    if "`300,,180" not in ini or "(?!.*(?:电信专用|电信优化))" not in ini:
        raise ValueError("Legacy converter template lost US health settings")

    expected = json.loads((base.HERE / "acceptance.json").read_text())
    local = {
        "AI": "ai",
        "US": "us",
        "ChinaAI": "china_ai",
        "MobilePush": "mobile_push",
        "Pipi": "pipi",
        "Twitter": "x",
        "PublicAuth": "public_auth",
        "ganggangLocal": "ganggang",
        "OwnDirect": "own_direct",
        "WhatsApp": "whatsapp",
        "Signal": "signal",
    }
    combined = {**rule_lists, "own_direct": base.domain_rules((base.HERE / "manual/own_direct.list").read_text())}
    for host, policy in expected.items():
        matched = None
        for rule in shared_rules:
            parts = rule.split(",")
            if parts[0] in ("DOMAIN", "DOMAIN-SUFFIX") and base.matches(host, ",".join(parts[:2])):
                matched = parts[2]
                break
            if parts[0] == "RULE-SET" and parts[1] in local:
                if any(base.matches(host, item) for item in combined[local[parts[1]]]):
                    matched = parts[2]
                    break
        if matched != policy:
            raise ValueError(f"First-match regression for {host}: {matched}, expected {policy}")


def build_release(
    output: Path,
    cache: Path,
    offline: bool = False,
    public_root: str = TEST_ROOT,
) -> dict:
    payloads = base.load_upstreams(cache, offline=offline)
    rules, report = base.build_lists(payloads)
    own_path = base.HERE / "manual/own_direct.list"
    rules["own_direct"] = sorted(base.domain_rules(own_path.read_text()))
    report["outputs"]["own_direct"] = {
        "rules": len(rules["own_direct"]),
        "sha256": hashlib.sha256("\n".join(rules["own_direct"]).encode()).hexdigest(),
    }
    configs = build_configs(public_root)
    validate_static(rules, configs, public_root)

    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="routing-v2-", dir=output.parent))
    for directory in ("rules", "stash", "mihomo", "converter"):
        (staging / directory).mkdir()
    for name, entries in sorted(rules.items()):
        header = f"# Generated {name} rules for isolated routing-v2 testing. Edit maintenance/manual/{name}.list on test/routing-v2.\n"
        (staging / "rules" / f"{name}.list").write_text(header + "\n".join(entries) + "\n")
    (staging / "rules/own_direct.list").write_text(own_path.read_text())
    for relative, text in configs.items():
        destination = staging / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text)
    (staging / "README.md").write_text(
        "# Isolated routing-v2 test release\n\n"
        "Generated from branch `test/routing-v2` for validation only.\n"
        "Do not use these files in production until a separate publication decision is made.\n"
    )
    manifest = {
        "release": "routing-v2-test",
        "source_branch": "test/routing-v2",
        "source_commit": os.environ.get("GITHUB_SHA"),
        "public_root": public_root,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "profiles": {
            name: {
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "bytes": len(text.encode()),
            }
            for name, text in sorted(configs.items())
        },
        "rules": report,
    }
    (staging / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    backup = output.with_name(output.name + ".previous-build")
    if backup.exists():
        raise RuntimeError(f"Unresolved previous build backup: {backup}")
    if output.exists():
        output.rename(backup)
    try:
        staging.rename(output)
    except OSError:
        if backup.exists():
            backup.rename(output)
        raise
    if backup.exists():
        shutil.rmtree(backup)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("build-test"))
    parser.add_argument("--cache", type=Path, default=Path(".routing-work/upstreams"))
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--public-root", default=TEST_ROOT)
    args = parser.parse_args()
    manifest = build_release(args.output, args.cache, offline=args.offline, public_root=args.public_root)
    print(json.dumps({
        "release": manifest["release"],
        "checked_at": manifest["checked_at"],
        "profiles": len(manifest["profiles"]),
        "rules": len(manifest["rules"]["outputs"]),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
