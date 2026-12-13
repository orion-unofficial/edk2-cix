#!/usr/bin/env drgn
"""Read kernel RAM with drgn -k; requires exact vmlinux/module debug info.

For the maintained ARM64 6.18/7.2 SMMUv3 layouts only. No kernel function
calls, memory writes, probes, register access or MMIO reads. Live snapshots
are not atomic: collect on a stable topology, without bind/unbind/hotplug.
"""

import json

import drgn
from drgn import cast
from drgn.helpers.linux.pci import for_each_pci_dev


def aliases(pdev, version):
    # pci_real_dma_dev() returns pdev on these ARM64 baselines.
    result = [(int(pdev.bus.number) << 8) | int(pdev.devfn)]
    if pdev.dma_alias_mask:
        for devfn in range(256):
            if int(pdev.dma_alias_mask[devfn // 64]) & (1 << (devfn % 64)):
                result.append((int(pdev.bus.number) << 8) | devfn)
    bus = pdev.bus
    seen = set()
    while bus.parent:
        if int(bus) in seen:
            raise ValueError("PCI bus cycle or concurrent topology change")
        seen.add(int(bus))
        bridge = bus.self
        if bridge:
            flags = int(bridge.dev_flags)
            if flags & (1 << 9):  # PCI_DEV_FLAGS_BRIDGE_XLATE_ROOT
                break
            pcie_type = (int(bridge.pcie_flags_reg) >> 4) & 15
            if bridge.pcie_cap:
                if pcie_type in (4, 5, 6):  # root/upstream/downstream ports
                    pass
                elif pcie_type == 7:
                    if version == "6.18" or not flags & (1 << 14):
                        result.append(int(bridge.subordinate.number) << 8)
                elif pcie_type == 8:
                    result.append((int(bridge.bus.number) << 8) | int(bridge.devfn))
            elif flags & (1 << 5):  # PCI_DEV_FLAG_PCIE_BRIDGE_ALIAS
                result.append(int(bridge.subordinate.number) << 8)
            else:
                result.append((int(bridge.bus.number) << 8) | int(bridge.devfn))
        bus = bus.parent
    return result  # Preserve duplicates: these are diagnostically significant.


def snapshot(prog):
    release = prog["init_uts_ns"].name.release.string_().decode()
    machine = prog["init_uts_ns"].name.machine.string_().decode()
    version = ".".join(release.split(".")[:2])
    if machine != "aarch64" or release.split("-")[0] not in ("6.18.60", "6.18.61", "6.18.62", "7.2.15"):
        raise ValueError("this reader is restricted to the audited ARM64 6.18/7.2 layouts")
    # Refuse absent debug layouts before interpreting any driver-private RAM.
    required = ("struct pci_dev", "struct dev_iommu", "struct iommu_fwspec",
                "struct arm_smmu_master", "struct arm_smmu_stream",
                "struct arm_smmu_device", "struct arm_smmu_ste")
    for typename in required:
        prog.type(typename)
    members = {
        "struct pci_dev": ("bus", "devfn", "dma_alias_mask", "dev_flags", "pcie_flags_reg", "pcie_cap", "subordinate", "dev"),
        "struct dev_iommu": ("fwspec", "iommu_dev", "priv"),
        "struct iommu_fwspec": ("num_ids", "ids", "flags"),
        "struct arm_smmu_master": ("smmu", "streams", "num_streams", "ats_enabled", "ste_ats_enabled"),
        "struct arm_smmu_device": ("dev", "sid_bits", "features", "options", "strtab_cfg"),
        "struct arm_smmu_stream": ("id",), "struct arm_smmu_ste": ("data",),
    }
    for typename, fields in members.items():
        for field in fields:
            prog.type(typename).member(field)
    if "--probe" in __import__("sys").argv:
        return dict(probe=True, release=release, machine=machine,
                    drgn_version=drgn.__version__, types=list(required),
                    status="types available; no device-private state read")
    records = []
    for pdev in for_each_pci_dev(prog):
        rec = dict(bdf=pdev.dev.kobj.name.string_().decode(), snapshot_consistent=False)
        records.append(rec)
        try:
            rec["calculated_dma_aliases"] = aliases(pdev, version)
            rec["dev_flags"] = int(pdev.dev_flags)
            if not pdev.dev.iommu:
                rec["iommu"] = None
                continue
            iommu = pdev.dev.iommu
            if not iommu.fwspec:
                rec["fwspec"] = None
                continue
            spec = iommu.fwspec
            if int(spec.num_ids) > 65536:
                raise ValueError("implausible fwspec size; incompatible layout or changing state")
            rec["fwspec_ids"] = [int(spec.ids[i]) for i in range(int(spec.num_ids))]
            rec["fwspec_flags"] = int(spec.flags)
            # Do not interpret another IOMMU driver's private state as SMMUv3.
            if not iommu.iommu_dev:
                rec["unavailable"] = "IOMMU device pointer absent"
                continue
            ops = iommu.iommu_dev.ops
            symbol = prog.symbol(ops).name
            rec["iommu_ops"] = symbol
            if symbol != "arm_smmu_ops" or not iommu.priv:
                continue
            master = cast("struct arm_smmu_master *", iommu.priv)
            rec["smmu"] = master.smmu.dev.kobj.name.string_().decode()
            if int(master.num_streams) > 65536:
                raise ValueError("implausible master stream count")
            rec["master_streams"] = [int(master.streams[i].id)
                                     for i in range(int(master.num_streams))]
            rec["ats_enabled"] = bool(master.ats_enabled)
            rec["ste_ats_enabled"] = bool(master.ste_ats_enabled)
            smmu = master.smmu
            rec["smmu_sid_bits"] = int(smmu.sid_bits)
            rec["smmu_features"] = int(smmu.features)
            rec["smmu_options"] = int(smmu.options)
            rec["stes"] = []
            for sid in rec["master_streams"]:
                cfg = smmu.strtab_cfg
                if int(smmu.features) & 1:  # ARM_SMMU_FEAT_2_LVL_STRTAB
                    if sid >> 8 >= int(cfg.l2.num_l1_ents):
                        raise ValueError("SID outside allocated stream table")
                    level2 = cfg.l2.l2ptrs[sid >> 8]
                    if not level2:
                        raise ValueError("SID has no allocated level-2 stream table")
                    ste = level2.stes[sid & 255]
                else:
                    if sid >= int(cfg.linear.num_ents):
                        raise ValueError("SID outside linear stream table")
                    ste = cfg.linear.table[sid]
                words = [int(ste.data[i]) for i in range(8)]
                rec["stes"].append(dict(
                    sid=sid, valid=bool(words[0] & 1), config=(words[0] >> 1) & 7,
                    eats=(words[1] >> 28) & 3, raw=[f"0x{w:016x}" for w in words],
                ))
            if (int(iommu.fwspec) != int(spec) or
                    int(spec.num_ids) != len(rec["fwspec_ids"]) or
                    [int(spec.ids[i]) for i in range(int(spec.num_ids))] != rec["fwspec_ids"] or
                    int(master.num_streams) != len(rec["master_streams"]) or
                    [int(master.streams[i].id) for i in range(int(master.num_streams))] != rec["master_streams"]):
                raise ValueError("kernel state changed during snapshot; discard device record")
            rec["snapshot_consistent"] = True
        except Exception as exc:
            rec["unavailable"] = str(exc)
            rec["snapshot_consistent"] = False
    return dict(release=release, machine=machine, devices=records,
                note="Read-only non-atomic RAM snapshot; calculated aliases follow audited source. "
                     "fwspec_ids/master_streams are observed kernel state, not hardware wire SIDs.")


if __name__ == "__main__":
    # prog is supplied by drgn. Missing/mismatched debug types remain explicit errors.
    print(json.dumps(snapshot(prog), indent=2, sort_keys=True))  # noqa: F821
