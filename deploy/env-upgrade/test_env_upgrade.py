#!/usr/bin/env python3
"""``cwq_env_upgrade.py`` 的判定逻辑单元测试。

**只测纯函数**（分类、版本比较）—— 那些函数不碰 apt、不碰磁盘，
所以在任何机器上都能跑，判定规则改了这里就得改。

跑法::

    python3 -m unittest discover -s deploy/env-upgrade -p 'test_*.py'
    # 或
    python3 deploy/env-upgrade/test_env_upgrade.py
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cwq_env_upgrade import (  # noqa: E402
    Candidate,
    _UPGRADE_LINE,
    classify,
    deb_version_in_filename,
    in_reboot_window,
    judge_cve_fix,
    numeric_prefix,
    parse_candidate_suite,
    parse_changelog_entry,
    same_major,
    same_major_minor,
    split_version,
)


class TestParseAptOutput(unittest.TestCase):
    """解析 apt 输出的两个函数 —— 判定的输入就靠它们，错一行就全错。"""

    def test_inst_line(self):
        # 真实取样（生产机 apt-get -s upgrade 的输出格式）
        line = "Inst nginx [1.31.9-1~trixie] (1.31.8-1~trixie nginx:13.0/stable [amd64])"
        m = _UPGRADE_LINE.match(line)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "nginx")
        self.assertEqual(m.group(2), "1.31.9-1~trixie")
        self.assertEqual(m.group(3), "1.31.8-1~trixie")

    def test_candidate_suite_nginx(self):
        out = (
            "nginx:\n"
            "  Installed: 1.31.9-1~trixie\n"
            "  Candidate: 1.31.9-1~trixie\n"
            "  Version table:\n"
            " *** 1.31.9-1~trixie 500\n"
            "        500 https://nginx.org/packages/mainline/debian trixie/nginx amd64 Packages\n"
            "        100 /var/lib/dpkg/status\n"
        )
        self.assertEqual(parse_candidate_suite(out), "trixie/nginx")

    def test_candidate_suite_security(self):
        out = (
            "libc6:\n"
            "  Installed: 2.41-12\n"
            "  Candidate: 2.41-12+deb13u4\n"
            "  Version table:\n"
            " *** 2.41-12+deb13u4 500\n"
            "        500 http://mirrors.example/debian-security/ trixie-security/main amd64 Packages\n"
        )
        self.assertEqual(parse_candidate_suite(out), "trixie-security/main")

    def test_candidate_suite_unknown_package(self):
        self.assertEqual(parse_candidate_suite("N: Unable to locate package nope\n"), "")


def c(installed: str, candidate: str, suite: str, name: str = "pkg") -> Candidate:
    return Candidate(name=name, installed=installed, candidate=candidate, suite=suite)


class TestSplitVersion(unittest.TestCase):
    def test_debian_point_release(self):
        self.assertEqual(split_version("2.41-12+deb13u4"), ("2.41", "12+deb13u4"))

    def test_epoch_is_stripped(self):
        self.assertEqual(split_version("1:10.0p1-7+deb13u4"), ("10.0p1", "7+deb13u4"))

    def test_nginx_org(self):
        self.assertEqual(split_version("1.31.9-1~trixie"), ("1.31.9", "1~trixie"))

    def test_pgdg(self):
        self.assertEqual(split_version("16.16-1.pgdg13+1"), ("16.16", "1.pgdg13+1"))

    def test_no_revision(self):
        self.assertEqual(split_version("1.2.3"), ("1.2.3", ""))


class TestNumeric(unittest.TestCase):
    def test_prefix(self):
        self.assertEqual(numeric_prefix("1.31.9"), [1, 31])
        self.assertEqual(numeric_prefix("16.16"), [16, 16])
        self.assertEqual(numeric_prefix("10.0p1"), [10, 0])

    def test_same_major_minor(self):
        self.assertTrue(same_major_minor("1.31.9", "1.31.10"))
        self.assertFalse(same_major_minor("1.31.9", "1.32.0"))

    def test_same_major(self):
        self.assertTrue(same_major("16.15", "16.16"))
        self.assertFalse(same_major("16.16", "17.0"))


class TestClassify(unittest.TestCase):
    def test_security_origin_is_auto(self):
        r = classify(c("1.0-1", "1.0-2", "trixie-security/main"))
        self.assertEqual(r.verdict, "auto")
        self.assertIn("安全源", r.reason)

    def test_point_release_is_auto(self):
        # 这一条最要紧：glibc / systemd / openssh 的安全修复走的是
        # 「点版本 + 主源」这条路，只按 security 源判定会漏掉它们。
        for installed, candidate in (
            ("2.41-12", "2.41-12+deb13u4"),
            ("257.9-1~deb13u1", "257.13-1~deb13u1"),
            ("1:10.0p1-7+deb13u2", "1:10.0p1-7+deb13u4"),
            ("3.13.5-2", "3.13.5-2+deb13u5"),
        ):
            r = classify(c(installed, candidate, "trixie/main"))
            self.assertEqual(r.verdict, "auto", f"{installed} → {candidate}")
            self.assertIn("点版本", r.reason)

    def test_point_release_does_not_match_pgdg(self):
        # pgdg 的修订号长这样：1.pgdg13+1 —— 不能被当成 Debian 点版本。
        r = classify(c("16.15-1.pgdg13+2", "16.16-1.pgdg13+1", "trixie-pgdg/main"))
        self.assertEqual(r.verdict, "auto")
        self.assertIn("PostgreSQL", r.reason)

    def test_nginx_same_minor_patch_is_auto(self):
        r = classify(c("1.31.9-1~trixie", "1.31.10-1~trixie", "trixie/nginx"))
        self.assertEqual(r.verdict, "auto")
        self.assertIn("补丁级", r.reason)

    def test_nginx_minor_bump_is_report_only(self):
        r = classify(c("1.31.9-1~trixie", "1.32.0-1~trixie", "trixie/nginx"))
        self.assertEqual(r.verdict, "report")
        self.assertIn("功能升级", r.reason)

    def test_postgres_major_bump_is_report_only(self):
        r = classify(c("16.16-1.pgdg13+1", "17.0-1.pgdg13+1", "trixie-pgdg/main"))
        self.assertEqual(r.verdict, "report")

    def test_same_upstream_new_revision_is_auto(self):
        r = classify(c("1.2.3-1", "1.2.3-2", "trixie/main"))
        self.assertEqual(r.verdict, "auto")
        self.assertIn("上游版本未变", r.reason)

    def test_kernel_metapackage_is_auto(self):
        r = classify(c("6.12.117-1", "6.12.120-1", "trixie/main", name="linux-image-amd64"))
        self.assertEqual(r.verdict, "auto")
        self.assertIn("内核", r.reason)

    def test_blocklist_is_skipped(self):
        r = classify(c("1.26.3-3+deb13u10", "1.26.3-4+deb13u11", "trixie/main",
                       name="nginx-common"))
        self.assertEqual(r.verdict, "skip")


#: 一段真实格式的 changelog（Debian 的写法：条目之间以「 -- 」开头分界）。
CHANGELOG = """\
openssl (3.5.7-1~deb13u4) trixie-security; urgency=high
  * CVE-2026-9256 ("Fix remote heap overflow in TLS session handling")
  * CVE-2026-35189 ("Reject malformed X.509 GENERAL_NAME")
 -- Debian OpenSSL Maintainers <pkg-openssl-devel@lists.alioth.debian.org>  Wed, 11 Nov 2026 10:56:30 +0000

openssl (3.5.7-1~deb13u3) trixie-security; urgency=medium
  * CVE-2026-84782 ("Old fix that is still in the older entry")
 -- Debian OpenSSL Maintainers <pkg-openssl-devel@lists.alioth.debian.org>  Tue, 01 Sep 2026 09:00:00 +0000
"""


class TestDebFilename(unittest.TestCase):
    """apt 存 deb 文件名时会把 epoch 的冒号写成 ``%3a`` —— 两种写法都得认。"""

    def test_plain_version(self):
        self.assertTrue(
            deb_version_in_filename("nginx", "1.31.9-1~trixie", "nginx_1.31.9-1~trixie_amd64.deb")
        )

    def test_epoch_is_escaped(self):
        self.assertTrue(
            deb_version_in_filename(
                "openssh", "1:10.0p1-7+deb13u4", "openssh_1%3a10.0p1-7+deb13u4_amd64.deb"
            )
        )

    def test_other_version_is_not_matched(self):
        self.assertFalse(
            deb_version_in_filename("nginx", "1.31.10-1~trixie", "nginx_1.31.9-1~trixie_amd64.deb")
        )

    def test_other_package_is_not_matched(self):
        self.assertFalse(
            deb_version_in_filename("nginx", "1.31.9-1~trixie", "nginx-common_1.31.9-1_amd64.deb")
        )


class TestChangelogEntry(unittest.TestCase):
    """只取**候选版本**那一条 —— 拿旧版本条目里的 CVE 就算判错了。"""

    def test_picks_candidate_version_entry(self):
        urgency, cves = parse_changelog_entry(CHANGELOG, "3.5.7-1~deb13u4")
        self.assertEqual(urgency, "high")
        self.assertEqual(cves, ["CVE-2026-35189", "CVE-2026-9256"])

    def test_older_entry_has_its_own_cves(self):
        urgency, cves = parse_changelog_entry(CHANGELOG, "3.5.7-1~deb13u3")
        self.assertEqual(urgency, "medium")
        self.assertEqual(cves, ["CVE-2026-84782"])

    def test_unknown_version_yields_nothing(self):
        self.assertEqual(parse_changelog_entry(CHANGELOG, "9.9.9-1"), ("", []))


class TestJudgeCveFix(unittest.TestCase):
    """「重大漏洞」的判定 —— 用户授权直接装的那条线。"""

    def test_high_urgency_alone_is_major(self):
        major, note = judge_cve_fix("high", [], {})
        self.assertTrue(major)
        self.assertIn("urgency=high", note)

    def test_cvss_above_threshold_is_major(self):
        major, note = judge_cve_fix("medium", ["CVE-2026-9256"], {"CVE-2026-9256": 8.1})
        self.assertTrue(major)
        self.assertIn("CVSS 8.1", note)

    def test_cvss_below_threshold_is_not_major(self):
        major, note = judge_cve_fix("medium", ["CVE-2026-1111"], {"CVE-2026-1111": 4.3})
        self.assertFalse(major)
        self.assertIn("非重大", note)

    def test_unknown_severity_is_not_major(self):
        # 严重度查不到 → 保守：只报不改。
        major, note = judge_cve_fix("low", ["CVE-2026-2222"], {"CVE-2026-2222": None})
        self.assertFalse(major)
        self.assertIn("没查到", note)

    def test_no_cve_is_not_major(self):
        # 一次普通功能升级 —— changelog 里根本没提 CVE。
        major, note = judge_cve_fix("low", [], {})
        self.assertFalse(major)
        self.assertEqual(note, "")

    def test_high_urgency_with_cves_is_major(self):
        major, note = judge_cve_fix("critical", ["CVE-2026-3333"], {})
        self.assertTrue(major)
        self.assertIn("CVE-2026-3333", note)


class TestRebootWindow(unittest.TestCase):
    """「凌晨可以重启」的窗口边界 —— 白天重启生产机是事故，不是维护。"""

    def test_small_hours_are_allowed(self):
        for hour in (0, 1, 2, 3, 4):
            self.assertTrue(in_reboot_window(hour), f"{hour} 点")

    def test_business_hours_are_not_allowed(self):
        # 5 点也不许：5 点决策再排 180 秒，实际重启会滑到早上六点。
        for hour in (5, 6, 9, 12, 18, 23):
            self.assertFalse(in_reboot_window(hour), f"{hour} 点")


if __name__ == "__main__":
    unittest.main(verbosity=2)
