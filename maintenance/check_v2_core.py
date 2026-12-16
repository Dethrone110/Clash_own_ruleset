"""Validate the isolated routing-v2 release with an actual Mihomo core."""

import argparse
import concurrent.futures
import copy
import json
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import yaml

import check_core
import core_routes
import routing as base
import routing_v2 as v2


def resolve_sources(config: dict, output: Path) -> dict[str, str]:
    def one(item):
        name, provider = item
        url = provider["url"]
        try:
            if url.startswith(v2.TEST_ROOT):
                local = output / "rules" / url.rsplit("/", 1)[-1]
                return name, local.read_text()
            return name, base.fetch(url)
        except Exception as exc:
            raise RuntimeError(f"Provider {name} failed: {url}: {exc}") from exc

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(one, config["rule-providers"].items()))


def materialize(config: dict, root: Path, sources: dict[str, str]) -> dict:
    config = copy.deepcopy(config)
    for name, provider in config["rule-providers"].items():
        path = root / provider["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sources[name])
        provider.pop("url", None)
        provider.pop("interval", None)
        provider["type"] = "file"
    mixed = check_core.free_port()
    controller = check_core.free_port()
    while controller == mixed:
        controller = check_core.free_port()
    config["mixed-port"] = mixed
    config["allow-lan"] = False
    config["external-controller"] = f"127.0.0.1:{controller}"
    config["secret"] = "routing-v2-offline-test-only"
    config["log-level"] = "error"
    config["dns"] = {"enable": False}
    config["sniffer"] = {"enable": False}
    return config


def synthetic_nodes() -> list[dict]:
    nodes = []
    for code in base.REGIONS:
        for name in (f"{code} Extreme 01", f"{code} Prestige 电信专用 01"):
            nodes.append({
                "name": name,
                "type": "socks5",
                "server": "127.0.0.1",
                "port": 9,
            })
    return nodes


def read_proxies(config: dict, root: Path, filename: str) -> dict:
    with (root / "core.log").open("w") as log:
        proc = subprocess.Popen([CORE, "-d", str(root), "-f", str(root / filename)], stdout=log, stderr=log)
        try:
            url = f"http://{config['external-controller']}/proxies"
            request = urllib.request.Request(url, headers={"Authorization": "Bearer " + config["secret"]})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            required = {group["name"] for group in config["proxy-groups"]}
            for _ in range(150):
                if proc.poll() is not None:
                    raise RuntimeError((root / "core.log").read_text())
                try:
                    with opener.open(request, timeout=1) as response:
                        proxies = json.load(response)["proxies"]
                    if required <= proxies.keys():
                        return proxies
                except (OSError, ValueError, KeyError):
                    pass
                time.sleep(0.1)
            proc.terminate()
            proc.wait(timeout=8)
            log.flush()
            raise TimeoutError("Test core groups did not initialize\n" + (root / "core.log").read_text())
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            log.close()


def verify_profile(profile: str, template: dict, sources: dict[str, str], geo_dir: Path | None) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"routing-v2-{profile}-") as tmp:
        root = Path(tmp)
        if geo_dir:
            for filename in ("GeoSite.dat", "geoip.metadb"):
                shutil.copyfile(geo_dir / filename, root / filename)
        config = materialize(template, root, sources)
        config["proxies"] = synthetic_nodes()
        for group in config["proxy-groups"]:
            if group["type"] == "url-test":
                group["url"] = "http://127.0.0.1:9/check"
        path = root / "config.yaml"
        path.write_text(check_core.dump_config(config))
        result = subprocess.run(
            [CORE, "-t", "-d", str(root), "-f", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode:
            raise RuntimeError(result.stdout + result.stderr)
        proxies = read_proxies(config, root, "config.yaml")
        excluded = v2.PROFILE_EXCLUSION[profile]
        for group in config["proxy-groups"]:
            if group["type"] != "url-test":
                continue
            names = set(proxies[group["name"]]["all"])
            telecom = {name for name in names if re.search(v2.EXCLUDE_TELECOM, name)}
            should_exclude = excluded == "all-auto" or (
                excluded == "us-auto" and group["name"] == v2.us_auto_name()
            )
            if should_exclude and telecom:
                raise AssertionError(f"{profile}/{group['name']} still contains telecom nodes: {sorted(telecom)}")
            if not should_exclude and len(telecom) == 0 and group["name"] != "🌍 All Auto":
                raise AssertionError(f"{profile}/{group['name']} unexpectedly lost telecom nodes")
        if excluded != "none":
            for group in config["proxy-groups"]:
                if group["type"] == "select" and group["name"].endswith(" Nodes"):
                    if not any(re.search(v2.EXCLUDE_TELECOM, name) for name in proxies[group["name"]]["all"]):
                        raise AssertionError(f"{profile}/{group['name']} lost manual telecom nodes")
        return {
            "profile": profile,
            "parser": "passed",
            "groups": len(config["proxy-groups"]),
            "auto_groups": sum(1 for group in config["proxy-groups"] if group["type"] == "url-test"),
        }


def verify_empty_groups(template: dict, sources: dict[str, str], geo_dir: Path | None) -> None:
    with tempfile.TemporaryDirectory(prefix="routing-v2-empty-") as tmp:
        root = Path(tmp)
        if geo_dir:
            for filename in ("GeoSite.dat", "geoip.metadb"):
                shutil.copyfile(geo_dir / filename, root / filename)
        config = materialize(template, root, sources)
        for group in config["proxy-groups"]:
            if group["type"] == "url-test":
                group["url"] = "http://127.0.0.1:9/check"
        path = root / "config.yaml"
        path.write_text(check_core.dump_config(config))
        proxies = read_proxies(config, root, "config.yaml")
        for code in base.REGIONS:
            auto = proxies[base.region_name(code, "Auto")]
            if auto["now"] != "REJECT":
                raise AssertionError(f"Empty auto group selected {auto['now']}")


def verify_full_routes(template: dict, sources: dict[str, str], geo_dir: Path | None) -> None:
    with tempfile.TemporaryDirectory(prefix="routing-v2-routes-") as tmp:
        root = Path(tmp)
        if not geo_dir:
            raise RuntimeError("--geo-dir is required for full route verification")
        for filename in ("GeoSite.dat", "geoip.metadb"):
            shutil.copyfile(geo_dir / filename, root / filename)
        config = materialize(template, root, sources)
        path = root / "original-policies.yaml"
        path.write_text(check_core.dump_config(config))
        result = subprocess.run(
            [CORE, "-t", "-d", str(root), "-f", str(path)],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.returncode:
            raise RuntimeError(result.stdout + result.stderr)
        combined = json.loads((base.HERE / "acceptance.json").read_text())
        combined.update(json.loads((base.HERE / "acceptance_v2_extra.json").read_text()))
        with tempfile.TemporaryDirectory(prefix="routing-v2-cases-") as cases_dir:
            cases_root = Path(cases_dir)
            (cases_root / "acceptance.json").write_text(json.dumps(combined, ensure_ascii=False))
            original_here = base.HERE
            base.HERE = cases_root
            try:
                core_routes.check(CORE, root, config, check_core.dump_config)
            finally:
                base.HERE = original_here


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--core", required=True)
    parser.add_argument("--output", type=Path, default=Path("build-test"))
    parser.add_argument("--geo-dir", type=Path)
    args = parser.parse_args()
    global CORE
    CORE = args.core

    profile_results = []
    openclash_template = yaml.safe_load((args.output / "mihomo/openclash.yaml").read_text())
    openclash_sources = resolve_sources(openclash_template, args.output)
    for profile in ("openclash", "verge-linux", "verge-mac"):
        template = yaml.safe_load((args.output / "mihomo" / f"{profile}.yaml").read_text())
        sources = openclash_sources
        profile_results.append(verify_profile(profile, template, sources, args.geo_dir))
        if profile == "openclash":
            verify_empty_groups(template, sources, args.geo_dir)

    stash_template = yaml.safe_load(
        (args.output / "stash/stash-rules.stoverride").read_text().replace(" #!replace", "")
    )
    runtime = json.loads((base.HERE / "runtime.json").read_text())
    runtime.update({
        "proxies": [],
        "proxy-groups": stash_template["proxy-groups"],
        "rule-providers": stash_template["rule-providers"],
        "rules": stash_template["rules"],
    })
    stash_result = verify_profile("stash", runtime, openclash_sources, args.geo_dir)

    verify_full_routes(openclash_template, openclash_sources, args.geo_dir)
    print(json.dumps({
        "profiles": [*profile_results, stash_result],
        "full_routes": "passed",
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
