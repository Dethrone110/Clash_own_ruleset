import re
import unittest
from pathlib import Path

import yaml

import routing as base
import routing_v2 as v2


class RoutingV2Tests(unittest.TestCase):
    def setUp(self):
        self.configs = v2.build_configs()
        self.mihomo = {
            profile: yaml.safe_load(self.configs[f"mihomo/{profile}.yaml"])
            for profile in ("openclash", "verge-linux", "verge-mac")
        }

    def test_all_client_profiles_share_rules_and_providers(self):
        reference = self.mihomo["openclash"]
        stash = yaml.safe_load(self.configs["stash/stash-rules.stoverride"].replace(" #!replace", ""))
        for name, config in {**self.mihomo, "stash": stash}.items():
            self.assertEqual(len(config["proxy-groups"]), 30, name)
            self.assertEqual(len(config["rule-providers"]), 28, name)
            self.assertEqual(len(config["rules"]), 36, name)
            self.assertEqual(config["rule-providers"], reference["rule-providers"], name)
            self.assertEqual(config["rules"], reference["rules"], name)

    def test_rule_priority_fixes(self):
        rules = self.mihomo["openclash"]["rules"]

        def index(prefix):
            return next(i for i, rule in enumerate(rules) if rule.startswith(prefix))

        self.assertLess(index("RULE-SET,PublicAuth,"), index("RULE-SET,AI,"))
        self.assertLess(index("RULE-SET,US,"), index("RULE-SET,GoogleCN,"))
        self.assertLess(index("RULE-SET,SteamCN,"), index("RULE-SET,ProxyLite,"))
        self.assertLess(index("RULE-SET,GoogleCN,"), index("RULE-SET,ProxyLite,"))

    def test_profile_health_parameters(self):
        us_auto = v2.us_auto_name()

        def auto(config, name):
            return next(group for group in config["proxy-groups"] if group["name"] == name)

        for profile, (us_interval, other_interval) in v2.PROFILE_INTERVALS.items():
            if profile == "stash":
                config = yaml.safe_load(
                    self.configs["stash/stash-rules.stoverride"].replace(" #!replace", "")
                )
            else:
                config = self.mihomo[profile]
            self.assertEqual(auto(config, us_auto)["interval"], us_interval, profile)
            self.assertEqual(auto(config, "🌍 All Auto")["interval"], other_interval, profile)
            self.assertTrue(auto(config, us_auto)["lazy"], profile)
            if profile == "openclash":
                for group in config["proxy-groups"]:
                    if group["type"] == "url-test":
                        self.assertEqual(group["exclude-filter"], v2.EXCLUDE_TELECOM)
            elif profile == "verge-linux":
                self.assertEqual(auto(config, us_auto)["exclude-filter"], v2.EXCLUDE_TELECOM)
                self.assertNotIn("exclude-filter", auto(config, "🇯🇵 JP Auto"))
            else:
                for group in config["proxy-groups"]:
                    if group["type"] == "url-test":
                        self.assertNotIn("exclude-filter", group)

    def test_telecom_filter_only_marks_expected_nodes(self):
        for name in ("US Prestige 电信专用 01", "US Prestige 电信优化 01"):
            self.assertRegex(name, v2.EXCLUDE_TELECOM)
        for name in ("US Prestige 三网直连 01", "US Ultimate 02", "[Hy2] US Extreme HY2 01"):
            self.assertNotRegex(name, v2.EXCLUDE_TELECOM)

    def test_provider_cleanup_and_test_root(self):
        providers = self.mihomo["openclash"]["rule-providers"]
        for name in v2.REMOVED_PROVIDERS:
            self.assertNotIn(name, providers)
        for name in ("Twitter", "Pipi", "PublicAuth"):
            self.assertIn(name, providers)
        for name in v2.OWN_PROVIDERS:
            self.assertTrue(providers[name]["url"].startswith(v2.TEST_ROOT), name)
        self.assertIn(v2.TEST_ROOT + "x.list", providers["Twitter"]["url"])
        self.assertNotIn("SRC-IP-CIDR,192.168.6.218", "\n".join(self.mihomo["openclash"]["rules"]))

    def test_legacy_ini_preserves_us_filter(self):
        ini = self.configs["converter/ACL4SSR_Online_Mini_MultiMode.ini"]
        self.assertIn("`300,,180", ini)
        self.assertIn("(?!.*(?:电信专用|电信优化))", ini)

    def test_stash_override_uses_replace_markers(self):
        text = self.configs["stash/stash-rules.stoverride"]
        for marker in ("proxy-groups: #!replace", "rule-providers: #!replace", "rules: #!replace"):
            self.assertIn(marker, text)

    def test_full_build_acceptance_when_cache_exists(self):
        cache = Path(".routing-work/upstreams")
        if not cache.exists():
            self.skipTest("Run maintenance/routing_v2.py first")
        payloads = base.load_upstreams(cache, offline=True)
        rules, _ = base.build_lists(payloads)
        rules["own_direct"] = base.domain_rules((base.HERE / "manual/own_direct.list").read_text())
        v2.validate_static(rules, self.configs)


if __name__ == "__main__":
    unittest.main()
