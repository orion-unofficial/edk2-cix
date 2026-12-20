"""Offline full-boot and PCI snapshot checks. No board or private capture required."""
from base64 import b64encode
from copy import deepcopy
from contextlib import redirect_stderr
from io import StringIO
import json
import unittest
from unittest.mock import patch

from diagnostics import check_o6_pcie as pci


class PopulatedO6(unittest.TestCase):
    def setUp(self):
        self.previous, current = (str(pci.UUID(int=i)) for i in (1, 2))
        self.release = "7.3.9-cix-o6-acpi-fw1.2-arm64-64k"
        self.image = "f" * 64
        aml = {name + ".aml": str(i) * 64 for i, name in enumerate(("DSDT", "IORT", "PPTT", "ORIONO6"))}
        checks = dict.fromkeys(pci.BOOT_CHECKS, True)
        checks.update({"loaded_" + name: True for name in aml})
        self.boot = dict(boot_id=current, release=self.release, image_sha256=self.image, checks=checks,
                         embedded_aml=aml, hifi5_ownership={"admitted": True})
        d = self.start = dict(boot_id=current, release=self.release, captured_at_utc="2026-01-01T09:00:00+00:00",
                              firmware=dict(board_name="Radxa Orion O6", bios_version="1.2.4"),
                              acpi_roots={}, acpi_sha256={k: dict(sha256=v) for k, v in aml.items()},
                              errors=[], events=[], devices=[])
        log, cfg, links = [], [], []
        for i, (vendor, dev, driver, bars) in enumerate(pci.ENDPOINTS):
            base, end, bus, last, _ = pci.ROOTS[i]
            high = (6 - i) << 34
            for rng in (f"bus {bus:02x}-{last:02x}", f"mem {base:#x}-{end-1:#x} window",
                        f"mem {high:#x}-{high+(1 << 34)-1:#x} window"):
                log.append(f"pci_bus 0000:{bus:02x}: root bus resource [{rng}]")
            d["acpi_roots"][i] = dict(path=f"\\_SB_.PCI{i}", status="15", physical=[f"pci0000:{bus:02x}"])
            d["acpi_roots"][i+5] = dict(path=f"\\_SB_.PRC{i}", status="0", physical=[])
            for n in (bus, bus + 1):
                bdf = f"0000:{n:02x}:00.0"
                cfg.append(bdf + " device\n\tControl: I/O- Mem+ BusMaster+")
                rec = dict(bdf=bdf, vendor="0x17cd", device="0x0100", driver="pcieport", group_type="DMA",
                           group_members=[bdf], rid_mapping=dict(id=n << 8, target_type=4, smmu_base=0xb010000))
                d["devices"].append(rec)
            bar_data = ["0 0 0"] * 6
            for bar in bars:
                start = base + bar * 65536
                bar_data[bar] = f"{start:#x} {start+65535:#x} 0x40200"
            rec.update(vendor=vendor, device=dev, driver=driver, resource="\n".join(bar_data))
            if i < 2:
                rec["disk_stats"] = {"disk": "1 0 2"}
            else:
                rec["interfaces"] = [str(i)]
                links.append(dict(ifname=str(i), stats64=dict(rx=dict(bytes=10), tx=dict(bytes=20))))
        d["lspci_configuration"] = dict(returncode=0, stdout="\n".join(cfg))
        d["dmesg"] = dict(returncode=0, stdout="\n".join(log))
        d["links"] = dict(returncode=0, stdout=json.dumps(links))
        self.end = deepcopy(d)
        self.end["captured_at_utc"] = "2026-01-01T09:05:00+00:00"
        for i in (1, 3):
            self.end["devices"][i]["disk_stats"]["disk"] = "2 0 4"
        for mode in ("rx", "tx"):
            links[-1]["stats64"][mode]["bytes"] += 20
        self.end["links"]["stdout"] = json.dumps(links)

    def check(self):
        return pci.check(self.boot, self.start, self.end, self.previous, self.release, self.image)

    def test_zero_readback_is_not_disabled(self):
        raw = bytearray(64)
        raw[:6] = bytes.fromhex("cd1700010704")
        raw[14] = 1
        root = "Control: I/O+ Mem+ BusMaster+"
        for offset in (None, 4, 14, 24, 28, 29, 48, 51):
            header = raw.copy()
            if offset:
                header[offset] ^= 1
            args = root, "0000:00:00.0", {"00": [header.hex(), "0x407", "0x0", "0x0", "00000000"]}
            if offset:
                with self.assertRaises(ValueError):
                    pci.zero_window(*args)
            else:
                pci.zero_window(*args)
                with self.assertRaises(ValueError):
                    pci.disabled_bridge(*args[:2])

    def test_only_observed_activity(self):
        self.assertEqual(self.check(), ["0000:01:00.0", "0000:91:00.0", "0000:c1:00.0"])

    def prepare_trial(self):
        self.release = self.boot["release"] = pci.TRIAL_RELEASE
        self.boot["tables"] = {}
        del self.boot["checks"]["config_matches_ci_package"]
        self.boot["kernel_notes_sha256"] = "a" * 64
        overlay = self.boot["embedded_aml"]
        for n in range(14):
            overlay[f"more{n}.aml"] = ""
        for name in overlay:
            data = name.encode()
            overlay[name] = pci.sha256(data).hexdigest()
            self.boot["checks"]["loaded_" + name] = True
            self.boot["tables"][name] = dict(sha256=overlay[name], aml_base64=b64encode(data).decode())
        self.kit = dict(commit=pci.TRIAL_COMMIT, kernel_release=self.release, config_sha256=pci.TRIAL_CONFIG,
                        notes_sha256=self.boot["kernel_notes_sha256"], image_sha256=self.image, embedded=overlay.copy())
        for d in (self.start, self.end):
            d["release"] = self.release
            d["acpi_sha256"] = self.boot["tables"].copy()
            d["lspci_configuration"]["stdout"] = d["lspci_configuration"]["stdout"].replace(
                "BusMaster+", "BusMaster+\n\tCapabilities: [b0] MSI-X: Enable+ Count=1")
            for index, (base, *_) in enumerate(pci.ROOTS):
                cfg = d["lspci_configuration"]
                rid = d["devices"][2 * index]["bdf"]
                cfg["stdout"] = cfg["stdout"].replace(rid + " device", rid + " device\n\tI/O behind bridge: [disabled]")
                d["devices"][2 * index]["resource"] = "\n".join(
                    ["0 0 0"] * 13 + ["0 0xfff 0x20000100", f"{base:x} {base+0xfffff:x} 200"] + ["0 0 0"] * 2)

    def check_trial(self, digest=None):
        raw = json.dumps(getattr(self, "kit", {})).encode()
        return pci.check(self.boot, self.start, self.end, self.previous, self.release, self.image,
                         receipt=raw, digest=digest or pci.sha256(raw).hexdigest())

    def test_trial_is_separate(self):
        with self.assertRaises(ValueError):
            self.check_trial()
        self.prepare_trial()
        with self.assertRaises(ValueError):
            self.check()
        with self.assertRaisesRegex(ValueError, "trial AML"):
            self.check_trial()
        overlay = self.boot["embedded_aml"]
        pin = pci.sha256(json.dumps(overlay, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with patch.object(pci, "TRIAL_DSDT", overlay["DSDT.aml"]), patch.object(pci, "TRIAL_TABLES", pin):
            with self.assertRaisesRegex(ValueError, "receipt digest"):
                self.check_trial()  # A self-consistent but untrusted kit.
            with patch.object(pci, "TRIAL_RECEIPT", pci.sha256(json.dumps(self.kit).encode()).hexdigest()):
                log = StringIO()
                with redirect_stderr(log):
                    self.assertEqual(len(self.check_trial()), 3)
                self.assertIn("0000:c1:00.0 BAR1 assigned 0x60010000-0x6001ffff", log.getvalue())
                with self.assertRaisesRegex(ValueError, "receipt digest"):
                    self.check_trial("0" * 64)
            self.assertTrue(pci.disabled_bridge("Control: I/O+\n I/O behind bridge: 0000f000-00000fff [disabled]", "A"))
            port, endpoint = self.end["devices"][:2]
            cfg = self.end["lspci_configuration"]
            for obj, k, v in (
                    (overlay, "DSDT.aml", "0" * 64), (overlay, "more10.aml", "1" * 64),
                    (self.boot["tables"]["more2.aml"], "aml_base64", "AAAA"),
                    (self.boot["checks"], "loaded_more1.aml", False),
                    (self.kit, "commit", "0" * 40), (self.kit, "config_sha256", "b" * 64),
                    (self.kit, "image_sha256", "1" * 64), (self.kit, "notes_sha256", "d" * 64),
                    (self.kit, "embedded", {}), (self.kit, "kernel_release", self.release + "-other"),
                    (cfg, "stdout", cfg["stdout"].replace("Enable+", "Enable-")),
                    (cfg, "stdout", cfg["stdout"].replace("[disabled]", "1000-1fff [disabled]")),
                    (cfg, "stdout", cfg["stdout"].replace("I/O-", "I/O+")),
                    (endpoint, "resource", "0 ff 101" + endpoint["resource"][5:]),
                    (port, "resource", port["resource"].replace("20000100", "100")),
                    (port, "resource", port["resource"].replace("60000000", "60040000")),
                    (endpoint, "resource", endpoint["resource"].replace("60010000", "60011000")),
                    (endpoint, "resource", endpoint["resource"].replace("60010000", "60030000"))):
                old = obj[k]
                obj[k] = v
                received = pci.sha256(json.dumps(self.kit).encode()).hexdigest()
                with self.subTest(key=k), patch.object(pci, "TRIAL_RECEIPT", received), self.assertRaises(ValueError):
                    self.check_trial()
                obj[k] = old

    def test_rejections(self):
        d = self.end
        for obj, key, bad in (
                (self.boot, "boot_id", self.previous), (self.boot["checks"], "config_matches_ci_package", False),
                (self.boot["hifi5_ownership"], "admitted", False), (d, "boot_id", self.previous),
                (d, "events", [{}]), (d, "links", self.start["links"]),
                (d["acpi_roots"][5], "physical", ["pci0000:c0"]),
                (d["acpi_sha256"]["IORT.aml"], "sha256", "f" * 64),
                (d["lspci_configuration"], "stdout", d["lspci_configuration"]["stdout"].replace("I/O-", "I/O+")),
                (d["dmesg"], "stdout", d["dmesg"]["stdout"].replace("0x60000000", "0x60200000")),
                (d["dmesg"], "stdout", d["dmesg"]["stdout"] + "\npci_bus 0000:c0: root bus resource [io 0-ff]"),
                (d["dmesg"], "stdout", d["dmesg"]["stdout"] + "\narm-smmu-v3: timeout"),
                (d["devices"][1], "disk_stats", {"disk": "1 0 2"}),
                (d["devices"][5], "driver", None), (d["devices"][3], "group_type", "identity"),
                (d["devices"][7], "resource", d["devices"][7]["resource"].replace("0x40200", "0x20040200"))):
            with self.subTest(key=key):
                original = obj[key]
                obj[key] = bad
                with self.assertRaises(ValueError):
                    self.check()
                obj[key] = original
