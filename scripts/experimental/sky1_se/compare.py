#!/usr/bin/env python3
"""Exercise both reviewed four-channel profiles in the isolated Sky1 SE lab."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

if __package__:
    from . import qualify as se
else:
    import qualify as se

from build.validate_bootloader1 import extract_bl1
from diagnostics.inspect_ddr_config import flash_report
from experimental.sky1_se.snapshot import check_emulation

CIX = "3af7c5e9da2fbad2cc79edba164b9b41a892d57e465fed9894e3568506254d76"
CDCB = {"1.2.4": 0x3f8000, "1.3.3": 0x400000}
SECURE = (
    "as signed", "BL2 altered", "BL2's last byte altered", "BL2's padding altered", "BL2's signature altered",
    "CSU_PM altered", "CSU_PM's header altered", "CSU_PM's signature altered", "header altered (an image's length)",
    "header's signature altered", "header's digest of BL2 altered", "header's copy in SRAM altered, flash good",
    "OEM key hash in the fuses wrong", "CIX key hash in the fuses wrong", "OEM key in the header altered",
    "CIX key in the header altered", "life cycle 5, secure-boot fuse set", "life cycle 6, secure-boot fuse set",
    "life cycle 5, BL2 altered", "life cycle 3 (field return), BL2 altered",
)


def read(addr, caller, old, new):
    return f"reads of {addr:#x}: CIX {old} ({caller} {old}) | open {new} ({caller} {new})"


def boot_deltas(cfg, o6n, inline, secure):
    """Exact additional reads and flash effects, including the CIX header-buffer fault."""
    reads = [(0x3cc, 8, 10), *((i, 2, 3) for i in range(0x3d0, 0x3ec, 4)),
             (0x40c, 2, 3), (0x410, 4, 7), (0x580, 1, 2), (0x598, 5, 8)]
    boot, debug = [], []
    if o6n and secure:
        prefix = "900100 900200 900300 900400 900500 900600 900700 900800 900900 901200 901300 901500 " \
                 "901600 901800 901900 901a00 901600 901600 900d00 902300 902000 901c00 901d00 902100 ..."
        boot.append(f"register 0xa0020f00: CIX {prefix} (44) | open {prefix} (60)")
        debug.extend(["register 0xa0020f00: CIX  | open 902200 90ff00",
                      "read of 0xa0020018: CIX not read | open read by drv_pc_trace"])
    if inline:
        boot.extend(read(base + offset, "SmnRegRead32", old, new)
                    for base in range(0x4c010000, 0x4c090000, 0x20000) for offset, old, new in reads)
    if o6n and secure:
        boot.append(read(0xa0020018, "drv_pc_trace", 44, 60))
    if secure:
        boot.extend([read(0xb0030004, "plat_get_core_freq", 265 + o6n, 190),
                     read(0xb004015e, "memcpy", 31 + o6n, 29)])
        if o6n:
            boot.append("event 0: CIX error postcode 0x9180 (line bits left out) | open SE to PM, handshake: 0x0")
    else:
        boot.append(read(0xb0030004, "plat_get_core_freq", 337 if o6n else 264, 189))
    boot.append(f"flash {cfg+1:#x} ({1 if secure else 5} bytes): CIX 00 | open ff" if o6n
                else f"flash {cfg+0x15a:#x} (4 bytes): CIX c9 | open ee")
    return {"DDR: boot": boot, "DDR: debug service": debug, "DDR: idle": []}


def check_services(phases, flash, later):
    """Check packet data as well as the address and direction of every extra operation."""
    def take(name):
        return phases.pop(name)

    # service_idle_entry samples the divider for the watchdog. No repair write or answer changes.
    if take("TEE 82000006 memory repair group 20") != [
            "read of 0xb0030004: CIX not read | open read by plat_get_core_freq"]:
        raise ValueError("unexpected repair behaviour")
    for chan, base in (("REE", 0xa0050000), ("TEE", 0xa0070000)):
        def answer(name, request, reply, before=(), after=()):
            name = f"{chan} {name}"
            lines = take(name)
            original = lines[-1].removeprefix(f"answer to {name}: CIX ").split(" | open ")[0]
            if not re.fullmatch(request, original):
                raise ValueError(f"{name}: unexpected CIX reply {original}")
            values, result = original.split(), reply.split()
            registers = []
            for i in range(max(len(values), len(result))):
                old = values[i] if i < len(values) else ""
                new = result[i] if i < len(result) else ""
                if old != new:
                    registers.append(f"register {base+i*4:#x}: CIX {old} | open {new}")
            expected = [*before, *registers, *after, f"answer to {name}: CIX {original} | open {reply}"]
            if lines != expected:
                raise ValueError(f"{name}: unexpected mailbox differences {lines}")

        if later:
            answer("8200000c hash, too few parameters", r"30 8200000c 0 20( [0-9a-f]{1,8}){8}",
                   "c 8200000c fffffffd")
        # Rejected MTE writes change the length inherited by unregistered calls.
        # Verify those replies are zero-filled, including uninitialised CIX headers.
        answer("82000020 MTE, operation unknown", "9 82000020 0", "c 82000020 fffffffe")
        for fid in (0x82000000, 0x82000003, 0x82000004, 0x82000008, 0x82000009, 0x8200000a,
                    0x8200000b, 0x8200000d, 0x8200001c, 0x8200001f, 0x82000021, 0x82000099,
                    0, 0xffffffff, 0x2000001, 0xc2000001):
            answer(f"{fid:08x} not a function", f"9 {fid:x} 0", f"c {fid:x} 0")
        for size in (0, 4):
            answer(f"message of size {size}", r"9 [0-9a-f]{1,8} 0", "c 0 0")
        for suffix in ("CRC right", "no parameters"):
            if take(f"{chan} 8200001a burn the OEM key hash, {suffix}") != [flash]:
                raise ValueError("unexpected fuse behaviour")
        for op in ("on", "off"):
            name = f"82000020 MTE {op}, stored"
            lines = phases[f"{chan} {name}"]
            expected = re.sub(r"\((\d+) bytes", lambda m: f"({int(m[1])+int(op == 'on')} bytes", flash)
            if lines.pop() != expected:
                raise ValueError("unexpected MTE flash difference")
            # Only CIX switched ownership, issued erase/program and polled the device.
            before = [f"register {x:#x}: CIX 0 80 | open " for x in range(0x560070f0, 0x56007108, 4)]
            after = lines[8:-1]
            addrs = [0xe0044000 + x for x in (0, 4, 12, 20, 24, 28, 32)]
            if len(after) != 14 or not all(
                    line.startswith(f"register {addr:#x}: CIX ") and line.endswith(" | open ")
                    for addr, line in zip(addrs, after)):
                raise ValueError("unexpected storage writes")
            readers = ("0x560070f0..0x56007104 (6 addresses): CIX read by hal_stor_qspi_user_switch",
                       "0xb0030004: CIX read by plat_get_core_freq", "0xb00300e0: CIX read by plat_get_info",
                       "0xb0040155: CIX read by memcpy", "0xe0044000: CIX read by __drv_qspi_flash_read1",
                       "0xe0044004: CIX read by drv_qspi_flash_read", "0xe004401c: CIX read by __drv_qspi_flash_read1")
            if after[7:] != [f"read of {item} | open not read" for item in readers]:
                raise ValueError("unexpected storage reads")
            answer(name, "8 82000020", "c 82000020 fffffffe", before, after)

    for n, sensor in enumerate(("sensor hub stays off", "sensor hub started", "sensor hub stopped",
                                "sensor hub started again", "the PM says nothing"), 1):
        phase = f"suspend {n} ({sensor}): "
        if n > 1 and take(phase + "RAM log on"):
            raise ValueError("unexpected log changes")
        for what in ("to sleep", "wake and resume"):
            if take(phase + what) != [flash]:
                raise ValueError(f"unexpected {what} differences")


def expected_categories(suite, later):
    # The emulator also classifies differences internally. Preserve each
    # reason and its count, even when the unclassified delta stays identical.
    counts = {"CIX's DDR driver reads registers back": 16,
              "after DRAM training CIX's firmware writes": 13,
              "the open firmware has its own driver for the crypto engine":
                  {"service": 26, "secure": 102, "life": 6}[suite]}
    if suite == "secure":
        counts["CIX's image starts a CSU_PM that fails its checks under secure boot"] = 3059 if later else 3063
    if suite == "service":
        counts.update({"CIX's firmware waits for the AP to take a message": 33,
                       "CIX's fuse_addr_handler": 124 if later else 128,
                       "CIX's fuse_id_handler adds address and length": 2,
                       "CIX's fuse_id_handler sets neither the status nor the length": 27,
                       "CIX's plat_send_wakeup_src": 8,
                       "secret eFuse fields": 58,
                       "the hash service only reads DRAM": 72,
                       "the request to burn the OEM root key hash into the eFuse is refused": 22})
        if not later:
            counts["CIX's mailbox handler"] = 6
    return counts


def check_trace(status, output, version, o6n, inline, suite):
    """Raw nonzero exit is required. Reject missing, extra and contradictory differences."""
    phases, flagged = {}, set()
    later = version == "1.3.3"
    pending = expected_categories(suite, later)
    expected, kinds = sum(pending.values()), len(pending)
    summary = None
    n = 0
    for line in output.splitlines():
        if line.startswith(("ok   ", "DIFF ")):
            match = re.fullmatch(r"(?:ok   |DIFF )(.+): (.+) \(\d+ writes to .+\)", line)
            if not match or match[1] in phases or summary is not None:
                raise ValueError(f"invalid phase {line}")
            name = match[1]
            state = "asleep (WFI)" if name.endswith(": to sleep") else "running"
            if name.startswith("secure boot, ") and name not in (
                    "secure boot, as signed: boot", "secure boot, header's copy in SRAM altered, flash good: boot"):
                state = "system reset, reason 0x547"
            if match[2] != state:
                raise ValueError(f"{name} ended in {match[2]}")
            phases[name] = []
            if line.startswith("DIFF "):
                flagged.add(name)
        elif line.startswith("     ") and phases and summary is None:
            phases[name].append(line[5:])
            n += 1
        elif summary is None:
            summary = line
        elif category := re.fullmatch(r"  (\d+) x (.+)", line):
            reason, = [key for key in pending if category[2].startswith(key)]
            if int(category[1]) != pending.pop(reason):
                raise ValueError(f"unexpected count for {reason}")
        else:
            raise ValueError(line)
    if (status != 1 or summary != f"{n} differences, {expected} expected in {kinds} kinds" or
            pending or
            flagged != {key for key, lines in phases.items() if lines}):
        raise ValueError(f"unexpected result {status}, {summary}, counted {n}")
    boot = boot_deltas(CDCB[version], o6n, inline, suite != "service")
    for name, delta in boot.items():
        if phases.pop(name, None) != delta:
            raise ValueError(f"unexpected {name} difference")
    if suite == "service":
        check_services(phases, boot["DDR: boot"][-1], later)
    elif suite == "secure":
        for case in SECURE:
            if phases.pop(f"secure boot, {case}: boot", None) != []:
                raise ValueError(f"unexpected secure result for {case}")
    if phases:
        raise ValueError(f"unexpected phases {list(phases)}")


def check_reader(digest, boot, cdob, first, second, *, source=None):
    """Run the freestanding consumer on the same replies as the Python decoder."""
    here = Path(__file__).resolve().parent
    with TemporaryDirectory() as directory:
        exe = Path(directory) / "reader"
        flags = ["-DORION_TEST_RAM"]
        if source:
            # The original ISR and type definitions have no platform dependencies
            # beyond the real client header and the lab shims in TestAp.c.
            driver = (source / "driver/mailbox.c").read_bytes()
            header = (source / "include/mailbox.h").read_bytes()
            if (sha256(driver).hexdigest() != "2e9b2ab3f7f8cfccb0314bd53999e6154ddb19e6dc39ee320953279bb9382549"
                    or sha256(header).hexdigest() != "19ae8ce228eab5688be53d98b426915978fd816398a35e3d290f261940744aba"):
                raise ValueError("unreviewed SE mailbox implementation")
            start = driver.index(b"#define MBOX_TX_TRIGGER")
            end = driver.index(b"\n}", driver.index(b"static void cix_mbox_isr(")) + 2
            (exe.parent / "isr.inc").write_bytes(driver[start:end] + b"\n")
            (exe.parent / "mailbox.h").write_bytes(header)
            flags += ["-DORION_ISR", "-I", exe.parent]
        subprocess.run(["cc", *flags, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-UNDEBUG",
                        here / "OrionSnapshot.c", here / "TestSnapshot.c",
                        here / "OrionAp.c", here / "TestAp.c", "-o", exe], check=True)
        subprocess.run([exe], input=digest + boot + cdob + first + second, timeout=10, check=True)


def simulate(lab, cix, flash, bl1_dir, policy):
    """Overlay a previously qualified signed BL1 in a disposable simulator input."""
    if sha256(cix.read_bytes()).hexdigest() != CIX:
        raise ValueError("unexpected CIX debug reference")
    elf = lab / f"out{policy}/se_fw.elf"
    data = flash.read_bytes()
    stock = extract_bl1(data, flash.name)
    version, = [v for v, (_, digest, _) in se.REFERENCES.items() if sha256(stock).hexdigest() == digest]
    entries = flash_report(data)["flash"]["entries"]
    board = data[CDCB[version]]
    if (board not in (1, 255) or entries[1]["offset"] != 0x188000 or
            entries[3]["offset"] != CDCB[version]):
        raise ValueError("unrecognised CDCB or BL1 layout")
    with TemporaryDirectory() as directory:
        raw, image = Path(directory) / "se.bin", Path(directory) / "model.bin"
        subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", elf, raw], check=True)
        payload = raw.read_bytes()
        tag, digest = se.POLICIES[policy]
        se.check_se(payload, digest)
        trial = (bl1_dir / (version + ".bl1")).read_bytes()
        se.check_delta(stock, trial, payload, se.REFERENCES[version][2])
        # No trust transfer from an earlier signing run to arbitrary files on disk.
        for start, end, key in ((0, se.HEADER_SIG, 1), (se.SE_START, se.SE_SIG, 2)):
            signature = Path(directory) / "signature"
            signature.write_bytes(trial[end+4:end+4+se.SIG_SIZE])
            anchor = se.ROOT / f"config/bootloader1-keys/key-{key}.pem"
            se.openssl(*se.PSS, "-verify", anchor, "-signature", signature, data=trial[start:end])
        image.write_bytes(data[:0x188000] + trial + data[0x188000+len(stock):])
        command = [lab / "emu/target/release/sky1emu", "se-test", elf, image, "--cix", cix]
        # No feature override on these cold boots. Test the compiled policy itself.
        output = subprocess.check_output([*command, "--orion-policy"], text=True, timeout=600)
        samples = re.findall(r"^snapshot=([0-9a-f]{248})$", output, re.M)
        if len(samples) != 2 or any(s[56:88] != tag for s in samples) or f"ok policy={policy} " not in output:
            raise ValueError("invalid mailbox identity or policy")
        check_emulation(payload, output, reader=lambda *args: check_reader(*args, source=lab / "firmware/se"))
        print(output, end="", flush=True)
        if policy:
            subprocess.run([*command, "--orion-prime"], check=True, timeout=600)
        # Align the CIX oracle with the compiled policy for the differential only.
        command += ["--ddr"] + (["--ddr-feature", "IEcc=1"] if policy else [])
        for suite, flags in (("service", ["--suspend", "--services"]),
                             ("life", ["--keys", "--life-cycle", "7" if policy else "5"]),
                             ("secure", ["--keys", "--life-cycle", "5" if policy else "7", "--secure"])):
            result = subprocess.run([*command, *flags], text=True, stdout=subprocess.PIPE, timeout=600)
            try:
                check_trace(result.returncode, result.stdout, version, board == 1, policy, suite)
            except (ValueError, KeyError, IndexError):
                print(result.stdout)
                raise
            print(f"{flash.name} policy={policy} {suite}: checked", flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("cix", type=Path)
    parser.add_argument("--policy", type=int, required=True, choices=(0, 1))
    parser.add_argument("--bl1-dir", type=Path, required=True, help="private directory from qualify.py")
    parser.add_argument("flash", type=Path, nargs="+", help="retained SPI input for simulation only")
    args = parser.parse_args()
    for image in args.flash:
        simulate(args.lab.resolve(), args.cix.resolve(), image.resolve(), args.bl1_dir, args.policy)
