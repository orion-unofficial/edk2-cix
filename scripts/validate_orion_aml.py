#!/usr/bin/env python3
"""Audit the actual EDK2 Trim outputs and the AML emitted for the same build."""

import argparse
from collections import Counter, defaultdict
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from acpica import verify


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(cwd, *cmd):
    p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=60, text=True, errors="replace")
    if p.returncode or re.search(r"AE_[A-Z_]+|ACPI (?:Error|Warning)|Firmware Error|unresolved external", p.stdout, re.I):
        raise ValueError(f"{cmd}: {p.stdout}")
    return p.stdout


# 4089 considers only direct references within a single compilation unit.
# These exact typed exports include cross-table calls, names in _DSD strings,
# CIX clock/reset/graph and EC interfaces, DXE fixups and debugger entrypoints.
# Keep this list independent of line numbers and never accept by code alone.
EXPORTS = r"""
Integer GNVL -
Integer MXID I2C0 I2C1 I2C2 I2C3 I2C4 I2C5 I2C6 I2C7
Method AMTX -
Method CKSB ERTC
Method CLKC CCLK
Method CLKD CCLK
Method DPRG -
Method GCLK CCLK
Method GFPW HWMN
Method PEFG PMMX
Method PEGA PMMX
Method PEGM PMMX
Method PRSG PMMX
Method PRSS PMMX
Method PWON PRC0
Method RDGP EC0
Method READ ERTC
Method REPR VPU0.CRE0 VPU0.CRE1 VPU0.CRE2 VPU0.CRE3
Method RMTX -
Method SCLK CCLK
Method SFAT HWMN
Method SFFD EC0
Method SFMT HWMN
Method SFPF HWMN
Method SFPW HWMN
Method SPFA -
Method SPFM -
Method SPFP -
Method SPRG -
Method SSTP TZB0 TZB1 TZGT TZM0 TZM1
Method STAT ERTC
Method STOP ERTC
Method SWIT TZB0 TZB1 TZGT TZM0 TZM1
Method UDBG -
Method WRGP EC0
Mutex RTMX ERTC
Package CLKA ADSS.ACLK
Package CLKT ADSS.ACLK CCLK COM0 COM1 COM2 COM3 DMA1 DP00 DP01 DP02 DP03 DP04 DPU0 DPU1 DPU2 DPU3 DPU4 GPI0 GPI1 GPI2 GPI3 GPI4 GPI5 GPI6 GPU HUB0 HUB1 HUB2 HUB3 I2C0 I2C0.IIS0 I2C1 I2C1.IIS1 I2C2 I2C3 I2C4 I2C5 I2C6 I2C7 I2S0 I2S1 I2S2 I2S3 I2S4 I2S5 I2S6 I2S7 I2S8 I2S9 I3C0 I3C1 ISPM MAC0 MAC1 PCP0 PCP1 PCP2 PRC0 PRC1 PRC2 PRC3 PRC4 PWM0 PWM1 SNDC SPI0 SPI1 SUB0 SUB1 SUB2 SUB3 SUB4 SUB5 TMR0 U3P4 UCP0 UCP1 UCP2 UCP3 VIHW VPU0 XSPI
Package DLKL DMA1 DP02 DPBL DSP EDP0 HDA HUB0.CUB0 HUB1.CUB1 HUB2.CUB2 HUB3.CUB3 I2S0 I2S1 I2S2 I2S3 I2S4 I2S5 I2S6 I2S7 I2S8 I2S9 PRC0 PRC1 PRC2 PRC3 PRC4 REST SUB0.CUB0 SUB1.CUB1 SUB2.CUB2 SUB3.CUB3 SUB4.CUB4 SUB5.CUB5
Package EP00 DP00 DP01 DP02 DP03 DP04 DPU0 DPU1 DPU2 DPU3 DPU4 I2C1.PD10 I2C1.PD11 I2C5.PD10 SUB0.CUB0 SUB2.CUB2 UCP0 UCP2 VDP0 VDP1 VDP2 VDP3 VDP4 VDP5 VDP6 VDP7 VDP8 VDP9
Package EP01 DP00 DP01 DP02 DP03 DP04 I2C1.PD10 I2C1.PD11 I2C5.PD10 UCP0 UCP2
Package EP02 I2C1.PD10 I2C1.PD11 I2C5.PD10
Package EP10 DPU0 DPU1 DPU2 DPU3 DPU4
Package GPIN GPI0 GPI1 GPI2 GPI3 GPI4 GPI5
Package GPIO GPI0 GPI1 GPI2 GPI3 GPI4 GPI5
Package IIOR GPU
Package IRQL REST
Package LED0 LEDS
Package LED1 LEDS
Package LED2 LEDS
Package PIP0 DPU0 DPU1 DPU2 DPU3 DPU4
Package PIP1 DPU0 DPU1 DPU2 DPU3 DPU4
Package PRT0 DP00 DP01 DP02 DP03 DP04 DPU0 DPU1 DPU2 DPU3 DPU4 I2C1.PD10 I2C1.PD11 I2C5.PD10 SUB0.CUB0 SUB2.CUB2 UCP0 UCP2 VDP0 VDP1 VDP2 VDP3 VDP4 VDP5 VDP6 VDP7 VDP8 VDP9
Package PRT1 DP00 DP01 DP02 DP03 DP04 DPU0 DPU1 DPU2 DPU3 DPU4 I2C1.PD10 I2C1.PD11 I2C5.PD10
Package PRT2 I2C1.PD10 I2C1.PD11 I2C5.PD10
Package PWRM GPU
Package RGS0 VBP0 VBR0
Package RSNL HUB0 HUB0.CUB0 HUB1 HUB1.CUB1 HUB2 HUB2.CUB2 HUB3 HUB3.CUB3 PRC0 PRC1 PRC2 PRC3 PRC4 SUB0 SUB0.CUB0 SUB1 SUB1.CUB1 SUB2 SUB2.CUB2 SUB3 SUB3.CUB3 SUB4 SUB4.CUB4 SUB5 SUB5.CUB5
Package RSTL ADSS.ACLK DMA0 DMA1 DP00 DP01 DP02 DP03 DP04 DPU0 DPU1 DPU2 DPU3 DPU4 DSP GPI0 GPI1 GPI2 GPI3 GPU HDA HUB0 HUB1 HUB2 HUB3 I2C0 I2C2 I2S0 I2S1 I2S2 I2S3 I2S4 I2S5 I2S6 I2S7 I2S8 I2S9 ISPM MAC0 PRC0 PRC1 PRC2 PRC3 PRC4 PWM0 PWM1 REST SPI0 SPI1 SUB0 SUB1 SUB2 SUB3 SUB4 SUB5 TMR0 U2P0 U2P1 U2P2 U2P3 U2P4 U2P5 U2P6 U2P7 U2P8 U2P9 U3P4 UCP0 UCP1 UCP2 UCP3 VIHW VPU0 XSPI
Package RSVL REST
Package UC00 I2C1.PD10 I2C1.PD11 I2C5.PD10
"""
EXPORTED = {(r"\_SB." + ("" if parent == "-" else parent + ".") + name, kind)
            for kind, name, *parents in (row.split() for row in EXPORTS.strip().splitlines())
            for parent in parents}
UUIDS = {"36deaa79-c5dd-447c-95e6-b3859589291a", "b1cc44ae-b9af-4aaa-8bc1-54c49b24d5ad",
         "418e2da4-7089-4ddb-aaca-a7e2377dbece"}
REGIONS = {r"\_SB.GETV.GPNV", r"\_SB.DMRP.PDRG", r"\_SB.TGSP.HMEM", r"\_SB.RLSP.HMEM"}
CPU_PACKAGES = {"CPB0", "CPB1", "CPM0", "CPM1"}
DOMAINS = {f"D00{i:X}" for i in range(12)}
TABLES = ("Dsdt", "Ssdt", "RamDisk")


def compile_table(directory, iasl, source):
    name = source.stem
    text = source.read_text()
    log = run(directory, iasl, "-vi", "-w3", "-vo", "-lx", "-p", name, source.name)
    summary = re.findall(r"^Compilation successful\. (\d+) Errors, (\d+) Warnings, (\d+) Remarks, "
                         r"(\d+) Optimizations", log, re.M)
    require(len(summary) == 1, f"{name}: missing compilation summary")
    xrf = (directory / (name + ".xrf")).read_text("latin-1")
    objects = defaultdict(set)
    for line, path, kind in re.findall(r"^\[ *(\d+)\] +(\\\S+) +(\w+) Declaration", xrf, re.M):
        objects[int(line)].add((path, kind))
    lines = text.splitlines()
    # The only empty nested packages in the service list are positional
    # OS/secure resource dependencies. Bound them to this one object.
    tree = re.search(r"Name \(SVCS, Package.*?\n +Method \(_DSM,", text, re.S)
    warnings = Counter()
    counts = Counter()
    for row in log.splitlines():
        match = re.fullmatch(r".+\((\d+)\) : (\w+) +(\d+) - (.*)", row)
        if not match:
            continue
        number, level, code, message = match.groups()
        counts[level] += 1
        n = int(number)
        if level == "optimize" and code in ("1015", "1039", "1075", "1121"):
            # Constant folding, integer encoding and namepath shortening.
            continue
        if level == "warning" and code == "4089":
            warnings[n] += 1
            continue
        # The disassembler cannot reproduce ASL __EXPECT__ annotations.
        if level == "remark" and source.name == "Dsdt.dsl":
            loc = lines[n - 1].strip()
            if code == "2173" and any(path in REGIONS and kind == "Region" for path, kind in objects[n]):
                continue
            if code == "2184" and any(f'ToUUID ("{uuid}")' in loc for uuid in UUIDS):
                continue
            if code == "2095" and "Package (0x00){}" in loc:
                if any(path in (r"\_SB.CCLK.CLKT", r"\_SB.REST.RSTL", r"\_SB.REST.IRQL",
                                r"\_SB.REST.DLKL") for path, _ in objects[n]):
                    continue
                if tree and tree.start() < len("\n".join(lines[:n])) < tree.end():
                    continue
        raise ValueError(f"unexpected diagnostic {row}")
    require([int(x) for x in summary[0]] == [counts[k] for k in ("error", "warning", "remark", "optimize")],
            f"{name}: diagnostic count mismatch {summary} {counts}")
    allowed = EXPORTED
    if source.name == "Cpu.dsl":
        allowed = {(r"\_SB." + key, "Package") for key in CPU_PACKAGES | {"CPL0", "CPUL"}}
        allowed.update((r"\_SB.PMMX." + key, "Integer") for key in DOMAINS)
    for n, count in warnings.items():
        # A graph macro may generate several named packages on one line.
        require(len(objects[n]) == count and objects[n] <= allowed,
                f"{source}:{n}: unreviewed 4089 {objects[n] - allowed} ({count} warnings)")
    declarations = {}
    for path, kind, argc in re.findall(r"^\[ *\d+\] +(\\\S+) +(\w+) Declaration(?: \((\d+) args?\))?", xrf, re.M):
        declarations[path] = (kind, int(argc or 0))
    return (directory / (name + ".aml")).read_bytes(), declarations, counts


def externals(data):
    """Read only iASL's leading If (Zero) { External ... } wrapper."""
    if data[36] != 0xA0:
        return {}, data[36:]
    require(data[37] >> 4 == 4 and data[39] == 0, "unexpected External wrapper")
    end = 37 + (data[37] & 15) + 16 * data[38]
    require(end < len(data), "External package length")
    block = data[40:end]
    names = {}
    while block:
        match = re.match(rb"\x15(\\?)(?:\.(.{8})|/\x03(.{12})|(.{4}))(..)", block, re.S)
        require(match, f"unexpected External at {block[:20]!r}")
        name = match[1] + (match[2] or match[3] or match[4])
        require(name not in names, f"duplicate External {name}")
        names[name] = match[5]
        block = block[match.end():]
    return names, data[end:]


def check_header(data, label, board, version):
    sig, oem, table, revision = {
        "Dsdt": (b"DSDT", b"CIXTEK", b"SKY1EDK2", 1),
        "Ssdt": (b"SSDT", b"RADXA\0", ("ORION" + board).encode().ljust(8, b"\0"), 1),
        "RamDisk": (b"SSDT", b"INTEL ", b"RamDisk ", 0x1000),
    }[label]
    require(len(data) > 36 and data[:4] == sig and data[4:8] == len(data).to_bytes(4, "little")
            and data[8] == 2 and sum(data) % 256 == 0 and data[10:24] == oem + table
            and data[24:32] == revision.to_bytes(4, "little") + b"INTL"
            and data[32:36] == bytes.fromhex(version)[::-1], f"{label}: invalid ACPI header/checksum")


def check_namespace(tables, declarations):
    # The topology SSDT is generated in DXE. These are its DSDT-facing
    # symbols only. The CPPC and topology tests exercise the C producers.
    cpu = {r"\_SB." + key: ("Package", 0) for key in CPU_PACKAGES}
    if r"\_SB.PMMX.PEGM" in declarations["Dsdt"]:
        cpu.update({r"\_SB.PMMX." + key: ("Integer", 0) for key in DOMAINS})
    pending = set(cpu)
    types = {1: "Integer", 4: "Package", 6: "Device", 8: "Method"}
    for name, data in tables.items():
        for raw, (kind, args) in externals(data)[0].items():
            require(raw.startswith(b"\\_SB_"), f"unexpected external {raw}")
            path = "\\" + ".".join(raw[i:i+4].decode().rstrip("_") for i in range(1, len(raw), 4))
            peers = [objects[path] for other, objects in declarations.items() if name != other and path in objects]
            if path in cpu:
                pending.discard(path)
                peers.append(cpu[path])
            require(kind in types and peers == [(types[kind], args)],
                    f"{name}: unresolved or incompatible {path} ({kind}, {args}) vs {peers}")
    require(not pending, f"missing CPU imports {pending}")
    for field in (b"\x08GNVA\x0c\xff\xff\xff\xff", b"\x08GNVL\x0b\x55\xaa"):
        require(tables["Dsdt"].count(field) == 1, f"missing or ambiguous DXE target {field!r}")


def check_delta(name, original, regenerated):
    if original == regenerated:
        return "identical"
    old, body = externals(original)
    new, result = externals(regenerated)
    # iASL sorts externals and infers additional root names for optimized
    # one-segment references to the dynamically generated CPU SSDT.
    added = {}
    if name == "Dsdt":
        for path in old:
            if path[:1] == b"\\" and path[-4:].decode() in CPU_PACKAGES | DOMAINS:
                added[b"\\" + path[-4:]] = b"\x01\x00"
    require(new == old or (added and new == {**old, **added}), f"{name}: External declarations changed")
    note = f"External ordering, {len(new)-len(old)} inferred CPU references"
    if body != result:
        # 1.2 DTPM SpiSerialBus is printed as SpiSerialBusV2. Check the
        # complete descriptor, then prove this is the only byte difference.
        spi = bytes.fromhex("8e 1c 00 01 00 02 02 00 00 01 09 00 20 a1 07 00 08 00 00 00 00") + b"\\_SB.SPI0\0"
        require(name == "Dsdt" and body.count(spi) == 1 and b"DTPM" in body
                and result == body.replace(spi, spi[:3] + b"\x02" + spi[4:]), f"{name}: AML body changed")
        note += ", DTPM SPI revision 1 to 2"
    return note


def disassemble(folder, iasl, names):
    output = {}
    for name in names:
        # -da retains namespace state across targets. Start a fresh ACPICA
        # process for each target, always supplying all other tables.
        peers = [p + ".aml" for p in names if p != name]
        run(folder, iasl, "-e", *peers, "-d", name + ".aml")
        output[name] = (folder / (name + ".dsl")).read_bytes()
    return output


def execution(folder, tool, names):
    command = "execute _SB.C2DK 25;execute _SB.TREE._STA"
    command += ";execute _SB.C000.C001.CPU0._STA"
    expected = [2982, 15, 15]
    if "RamDisk" in names:
        command += ";execute _SB.NVDR._STA"
        expected.append(15)
    log = run(folder, tool, "-di", "-dt", "-b", command, *(n + ".aml" for n in names))
    require(f"{len(names)} ACPI AML tables successfully acquired and loaded" in log and
            [int(x, 16) for x in re.findall(r"\[Integer\] = (\w+)", log)] == expected, log)


def generate_cpu(work, fixes):
    """Run the selected CIX generator and serializer with a 12-core CM fixture."""
    repo = Path(__file__).resolve().parents[1]
    pkg = Path("src/edk2")
    mde = pkg / "MdePkg"
    dynamic = pkg / "DynamicTablesPkg"
    sky = Path("edk2-platforms/Platform/CIX/Sky1")
    silicon = Path("src/edk2-platforms/Silicon/CIX/Sky1")
    vendor = "src" / sky
    overlay = "custom/overlay" / sky
    libs = overlay / "Library/Acpi/CIX"
    generator = libs / "AcpiSsdtCpuTopologyLibCIX"
    aml = libs / "AmlLib"
    includes = (mde / "Include", mde / "Include/AArch64", pkg / "MdeModulePkg/Include",
                dynamic, dynamic / "Include", vendor, vendor / "Include", vendor / "Include/Library",
                vendor / "Library", silicon, silicon / "Include", generator, overlay / "Include", aml)
    cc = ["gcc", *("-I" + str(p) for p in includes), "-fshort-wchar", "-include", "Uefi.h",
          "-DMDEPKG_NDEBUG", "-D_PCD_GET_MODE_32_PcdMaximumLinkedListLength=0",
          "-D_PCD_GET_MODE_BOOL_PcdVerifyNodeInList=0", f"-D_PCD_VALUE_PcdCustomFirmwareFixesEnable={int(fixes)}",
          "-ffunction-sections", "-fdata-sections", "-fno-strict-aliasing", "-O1", "-Werror=implicit-function-declaration"]
    obj = work / "serializer.o"
    exe = work / "generator"
    run(repo, *cc, "-DAML_HANDLE", "-r", "-o", obj, *sorted((repo / aml).rglob("*.c")))
    run(repo, *cc, "-Wl,--gc-sections", "-o", exe, "scripts/orion_cpu_fixture.c",
        mde / "Library/BaseLib/LinkedList.c", dynamic / "Library/Common/AcpiHelperLib/AcpiHelper.c",
        dynamic / "Library/Common/TableHelperLib/TableHelper.c", generator / "SsdtCpuTopologyGenerator.c", obj)
    for cppc in (False, True):
        cmd = [exe, "cppc"] if cppc else [exe]
        data = subprocess.check_output(cmd, cwd=work, timeout=10)
        require(data == subprocess.check_output(cmd, cwd=work, timeout=10), "CPU generator drift")
        check_cpu_header(data, b"CIX \x01\0\0\0")
        yield cppc, data


def check_cpu_header(data, creator):
    require(data[:4] == b"SSDT" and len(data) > 36 and int.from_bytes(data[4:8], "little") == len(data)
            and data[8] == 2 and sum(data) % 256 == 0 and data[10:28] == b"CIXTEKSKY1EDK2\x01\x01\x00\x01"
            and data[28:36] == creator, "invalid generated CPU SSDT")


def check_cpu_aml(original, regenerated, fixes, version):
    check_cpu_header(regenerated, b"INTL" + bytes.fromhex(version)[::-1])
    # CIX emits no External opcodes. iASL infers these exact declarations
    # from the DSDT. The entire CIX AML body must be present unchanged.
    imports = b"".join(b"\x15\\._SB_" + name + b"\x04\0" for name in (b"LPIB", b"LPIL"))
    if fixes:
        imports += b"\x15\\._SB_PMMX\x06\0"
    wrapper = bytes((0xA0, 2 + len(imports), 0)) + imports
    require(regenerated[36:] == wrapper + original[36:], "changed CPU SSDT body or imports")


def round_trip(work, iasl, version, board, cppc, fixes, compiled):
    directory = work
    names = (*TABLES, "Cpu")
    acpiexec = iasl.with_name("acpiexec")
    for group in (("Dsdt", "Ssdt", "Cpu"), names):
        execution(directory, acpiexec, group)
    previous = first = None
    for iteration in range(3):
        canonical = disassemble(directory, iasl, names)
        if previous:
            require(previous == canonical, "canonical ASL drift")
            break
        folder = work / f"round{iteration}"
        folder.mkdir()
        for name, text in canonical.items():
            source = folder / (name + ".dsl")
            source.write_bytes(text)
            data, xrf, _ = compile_table(folder, iasl, source)
            if name == "Cpu":
                check_cpu_aml(compiled[name], data, fixes, version)
                require(text.count(b"Name (_CPC,") == 12 * cppc, "unexpected CPPC population")
                require(text.count(b"Device (CPU") == 12, "missing CPU device")
                require({path for path in xrf if path.startswith(r"\_SB.PMMX.D")} ==
                        ({r"\_SB.PMMX." + n for n in DOMAINS} if fixes else set()), "invalid SCMI domains")
            else:
                check_header(data, name, board, version)
                note = check_delta(name, compiled[name], data)
                if iteration == 0 and not cppc:
                    print(f"[acpi] {name} round trip: {note}")
            if iteration:
                require(data == (directory / (name + ".aml")).read_bytes(), f"{name}: canonical AML drift")
                # CIX generated the original CPU table. Header fields are
                # validated before comparing the disassembler's comments.
                fields = b"Length |Checksum "
                if name == "Cpu":
                    fields += b"|Compiler ID |Compiler Version"
                    # The added External wrapper annotates exactly these
                    # existing _LPI operands. check_cpu_aml verified all bytes.
                    for obj in (br"Return (\_SB.LPIB)", br"Return (\_SB.LPIL)"):
                        text = text.replace(obj + b" /* External reference */", obj)
                pattern = rb"(?m)^ \*     (?:" + fields + rb") +(?:0x[0-9a-fA-F]+(?: \(\d+\))?|\".{4}\")$"
                require(re.sub(pattern, b"", text) == re.sub(pattern, b"", first[name]),
                        f"{name}: disassembled ASL changed")
        if iteration == 0:
            first = canonical
            execution(folder, acpiexec, names)
        else:
            previous = canonical
        directory = folder
    print(f"[acpi] CPU SSDT CPPC={cppc} {hashlib.sha256(compiled['Cpu']).hexdigest()}")


def validate(sources, board, iasl, version, fixes):
    acpiexec = iasl.with_name("acpiexec")
    for tool in (iasl, acpiexec):
        verify(tool, version)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        compiled = {}
        declarations = {}
        for iteration in range(2):
            directory = work / str(iteration)
            directory.mkdir()
            for name, path in sources.items():
                source = directory / (name + ".asl")
                source.write_bytes(path.read_bytes())
                data, xrf, counts = compile_table(directory, iasl, source)
                check_header(data, name, board, version)
                require(data == path.with_suffix(".aml").read_bytes(), f"{name}: production AML mismatch")
                if iteration:
                    require(data == compiled[name], f"{name}: nondeterministic compilation")
                else:
                    declarations[name] = xrf
                    compiled[name] = data
                    print(f"[acpi] {name} {hashlib.sha256(data).hexdigest()} "
                          f"{counts['warning']} exported objects (4089), {counts['optimize']} optimizations")
        check_namespace(compiled, declarations)
        for cppc, data in generate_cpu(work, fixes):
            compiled["Cpu"] = data
            group = work / str(cppc)
            group.mkdir()
            for name, body in compiled.items():
                (group / (name + ".aml")).write_bytes(body)
            round_trip(group, iasl, version, board, cppc, fixes, compiled)


def inventory(build_dir):
    inputs = {}
    for path in (build_dir / "AARCH64").rglob("*.aml"):
        # The experimental INF includes the common DSDT by package path.
        nested = "OUTPUT/Platform/CIX/Sky1/Drivers/AcpiSocTables/Dsdt.aml"
        require(path.stem in TABLES and path.stem not in inputs and
                (path.parent.name == "OUTPUT" or path.as_posix().endswith("/" + nested)),
                f"unexpected AML producer {path}")
        inputs[path.stem] = path.with_suffix(".iiii")
    require(set(inputs) == set(TABLES), f"incomplete AML inventory {list(inputs)}")
    return inputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iasl", type=Path, required=True)
    parser.add_argument("--identity", required=True)
    parser.add_argument("--board", choices=("O6", "O6N"), required=True)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--fixes", choices=("TRUE", "FALSE"), required=True)
    args = parser.parse_args()
    validate(inventory(args.build_dir), args.board, args.iasl.resolve(),
             args.identity.split(":")[0], args.fixes == "TRUE")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"[acpi] {error}")
