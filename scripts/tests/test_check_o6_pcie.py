"""Offline full-boot and PCI snapshot checks. No board or private capture required."""
from copy import deepcopy
import json
import unittest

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

    def test_only_observed_activity(self):
        self.assertEqual(self.check(), ["0000:01:00.0", "0000:91:00.0", "0000:c1:00.0"])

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
