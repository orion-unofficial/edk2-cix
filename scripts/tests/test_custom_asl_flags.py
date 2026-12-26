#!/usr/bin/env python3
"""Exercise the actual custom ASL flag recipe with both firmware-fix states."""

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest

from reconstruction_common import (ref_manifest_records, unofficial_firmware_refs, show_file,
                                   unofficial_line_policies, unofficial_source_policy)
from integration.source_porting import git_blob_bytes_batch

ROOT = Path(__file__).resolve().parents[2]
HEADER = 'custom/overlay/edk2-platforms/Platform/CIX/Sky1/Include/AcpiGraph.h'
SOC_TABLES = 'custom/overlay/edk2-platforms/Platform/CIX/Sky1/Drivers/AcpiSocTables/'
BOARD_CONFIG = 'custom/overlay/edk2-platforms/Platform/Radxa/Orion/{board}/Drivers/LinuxAcpiConfig.h'


class CustomAslFlagsTests(unittest.TestCase):
    def asl_source_inputs(self, paths):
        _, lines = unofficial_line_policies(unofficial_source_policy(ROOT))
        active = {item['current_ref'] for item in lines.values()}
        records = ref_manifest_records(ROOT, 'refs-unofficial.json')
        refs = [row for row in records
                if row['type'] == 'unofficial-release-checkpoint' or row['ref'] in active]
        self.assertEqual({row['ref'] for row in refs if row['type'] == 'unofficial-line-tip'}, active)
        self.assertGreaterEqual(len(refs), 160 + len(active))
        # Exercise each distinct set of producer inputs once, including historical headers.
        requests = ''.join(f"{row['object_id']}:{path}\n" for row in refs for path in paths)
        ids = subprocess.run(['git', '-C', str(ROOT), 'cat-file', '--batch-check=%(objectname)'],
                             text=True, input=requests, capture_output=True, check=True).stdout.splitlines()
        self.assertEqual(len(ids), len(refs) * len(paths))
        blobs = git_blob_bytes_batch(ROOT, ids)
        inputs = {tuple(ids[i:i + len(paths)]): row['ref']
                  for i, row in zip(range(0, len(ids), len(paths)), refs, strict=True)}
        for objects, ref in inputs.items():
            yield ref, tuple(blobs[obj] for obj in objects)

    def test_compiled_audio_clock_tuple(self):
        from ci.compare_orion_acpi import audio_clocks
        good = 'Package(3){9,"axiclk",DMA1}'
        audio_clocks('Name(CLKA,Package(1){' + good + '})')
        for bad in (good.replace('9,', '239,'), good.replace('DMA1', 'DMA0'),
                    good.replace('axiclk', ''), good + ',' + good):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'DMA1 AUDSS'):
                audio_clocks('Name(CLKA,Package(1){' + bad + '})')

    def test_dma_supplier_domains(self):
        inc = 'src/edk2-platforms/Silicon/CIX/Sky1/Include/Protocol/'
        paths = (SOC_TABLES + 'Dsdt-Dma.asl', SOC_TABLES + 'Dsdt-Audss.asl',
                 inc + 'ClockId.h', inc + 'sky1-audss.h')
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'Protocol').mkdir()
            for ref, (dma, audio, scmi, audss) in self.asl_source_inputs(paths):
                Path(tmp, 'Protocol/sky1-audss.h').write_bytes(audss)
                for fixes in (True, False):
                    with self.subTest(ref=ref, fixes=fixes):
                        flags = ['-DENABLE_FIRMWARE_FIXES'] if fixes else []
                        cmd = ['cc', '-E', '-P', '-x', 'c', '-I', tmp, *flags, '-']
                        d, a = [re.sub(rb'\s+', b'', subprocess.check_output(cmd, input=scmi + b'\n' + src))
                                for src in (dma, audio)]
                        self.assertIn(rb'Name(CLKT,Package(){Package(){239,"",\_SB.DMA0},})', d)
                        name = b'axiclk' if fixes else b''
                        self.assertEqual(a.count(b'Package(){9,"' + name + rb'",\_SB.DMA1}'), 1)
                        for key in (b'dma-channels', b'dma-requests'):
                            self.assertEqual(d.count(key), 0 if fixes else 2)
                        self.assertEqual(b'arm,ram-map' in d, not fixes)
                        self.assertEqual(b'Name(_DMA,' in d, fixes)
                        self.assertIn(b'arm,reg-map', d)
                        self.assertIn(rb'"arm,remote-ctrl",\_SB.ACRU', d)

    @unittest.skipUnless(shutil.which('iasl') and shutil.which('acpiexec'), 'requires ACPICA iasl and acpiexec')
    def test_linlon_presence_masks(self):
        paths = (SOC_TABLES + 'Dsdt-Dpu.asl', HEADER,
                 'src/edk2-platforms/Platform/CIX/Sky1/Include/AcpiRamVariable.h')
        head = """DefinitionBlock ("", "DSDT", 2, "CIXTEK", "LINLON", 1) {
        Scope (_SB) {
          Name (MASK, Zero)
          Method (GETV, 1) { Return ((MASK >> (Arg0 - 0x23)) & One) }
        """
        with tempfile.TemporaryDirectory() as tmp:
            for ref, (dpu, graph, nvs) in self.asl_source_inputs(paths):
                Path(tmp, 'AcpiGraph.h').write_bytes(graph)
                offsets = re.findall(rb'(?m)^#define ARV_DPU_0\d_SUPPORT_OFFSET.*', nvs)
                self.assertEqual(len(offsets), 5, ref)
                text = subprocess.check_output(['cc', '-E', '-P', '-x', 'c', '-I', tmp,
                                                '-DENABLE_FIRMWARE_FIXES', '-'],
                                               input=b'\n'.join(offsets + [dpu])).decode()
                parts = re.split(r'(?m)^Device \((\w+)\)', text)
                devices = dict(zip(parts[1::2], parts[2::2], strict=True))
                body = 'Device (LNCL)' + devices['LNCL']
                self.assertIn(','.join(rf'\\_SB.DPU{i}' for i in range(5)), body)
                for i in range(5):
                    status = devices[f'DPU{i}'].split('Name (_CCA')[0]
                    body += f'Device (DPU{i})' + status + '}\n'
                Path(tmp, 'lncl.asl').write_text(head + body + '\n}}\n')
                subprocess.run(['iasl', '-we', 'lncl.asl'], cwd=tmp, stdout=subprocess.PIPE, check=True)
                commands, expected = [], []
                for mask in range(32):
                    commands += [f'set N _SB.MASK 0x{mask:X}', 'execute _SB.LNCL._STA']
                    commands.extend(f'execute _SB.DPU{i}._STA' for i in range(5))
                    expected += [11 if mask else 0] + [15 if mask & (1 << i) else 0 for i in range(5)]
                out = subprocess.check_output(['acpiexec', '-di', '-dt', 'lncl.aml'], cwd=tmp,
                                              input='\n'.join(commands + ['quit', '']), text=True,
                                              stderr=subprocess.STDOUT, timeout=20)
                self.assertEqual([int(v, 16) for v in re.findall(r'\[Integer\] = (\w+)', out)], expected, ref)

    def thermal_sources(self):
        silicon = 'src/edk2-platforms/Silicon/CIX/Sky1/Include/'
        boards = ('O6', 'O6N')
        paths = (SOC_TABLES + 'Dsdt.asl', SOC_TABLES + 'Dsdt-Thermal.asl',
                 silicon + 'MemoryMap.h', silicon + 'AcpiScmi.h',
                 *(BOARD_CONFIG.format(board=board) for board in boards))
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'Include').mkdir()
            for ref, (parent, table, memory, scmi, *configs) in self.asl_source_inputs(paths):
                self.assertRegex(parent, rb'(?s)#include "LinuxAcpiConfig.h".*include\("Dsdt-Thermal.asl"\)')
                Path(tmp, 'Include/AcpiScmi.h').write_bytes(scmi)
                for board, config in zip(boards, configs, strict=True):
                    for fixes in (False, True):
                        flags = ['-DENABLE_FIRMWARE_FIXES=1'] if fixes else []
                        asl = subprocess.check_output(['cc', '-E', '-P', '-x', 'c', '-I', tmp, *flags, '-'],
                                                      input=b'\n'.join((memory, config, table)))
                        yield ref, board, fixes, asl.decode()

    def test_thermal_sensor_ownership(self):
        for ref, board, fixes, asl in self.thermal_sources():
            with self.subTest(ref=ref, board=board, fixes=fixes):
                expected = dict(TZB0=11, TZB1=9, TZM0=10, TZM1=8, TZGT=13)
                if fixes:
                    expected.update(TZVP=0, TZGB=1, TZGP=2, TZBR=3, TZD0=4, TZD1=5, TZCI=6, TZNP=7, TZTR=12)
                    if board == 'O6':
                        expected.update(TZN0=14, TZN1=15)
                parts = re.split(r'ThermalZone\s*\((\w+)\)', asl)
                self.assertCountEqual(parts[1::2], expected.keys())
                for zone, body in zip(parts[1::2], parts[2::2]):
                    self.assertEqual(re.findall(r'\\_SB\.PMMX\.SENG\((\d+),\s*0\)', body),
                                     [str(expected[zone])], zone)
                    self.assertRegex(body, r'Return\s*\((Ones|0xFFFFFFFFFFFFFFFF)\)')
                    if zone in ('TZN0', 'TZN1'):
                        self.assertIn('Local1 = 3', body)
                        self.assertIn('While ((Local0 == Zero) && (Local1 > Zero))', body)
                        self.assertIn('Local1--', body)
                        self.assertIn('If (Local0 == Zero) { Return (Ones) }', body)

    @unittest.skipUnless(shutil.which('iasl') and shutil.which('acpiexec'), 'requires ACPICA iasl and acpiexec')
    def test_thermal_aml_readings(self):
        # Compile the actual producers. Model only the dependencies of this
        # isolated scope, including SENG's four-byte transport error response.
        head = """DefinitionBlock ("", "DSDT", 2, "CIXTEK", "THERMAL", 1) {
        Scope (_SB) {
          Device (GPU) { Name (_HID, "CIXH5000") }
          Device (PMMX) {
            Name (_HID, "TEST0001")
            Method (SFMD, 1) { Return (Arg0) }
            Name (CNT0, Zero)
            Name (ERR0, Zero)
            Name (ZRCT, Zero)
            Method (SENG, 2, Serialized) {
              CNT0++
              If (Arg1 || Arg0 > 15) { Return (Buffer (4) {2}) }
              If (CNT0 <= ZRCT) { Return (Buffer (12) {}) }
              If (ERR0) { Return (Buffer (4) {11}) }
              Return (Buffer (12) {0,0,0,0,25})
            }
          }
        """
        seen = set()
        with tempfile.TemporaryDirectory() as tmp:
            for ref, board, fixes, asl in self.thermal_sources():
                if not fixes or asl in seen:
                    continue
                seen.add(asl)
                with self.subTest(ref=ref, board=board):
                    Path(tmp, 'test.asl').write_text(head + asl + '\n}}\n')
                    compiled = subprocess.run(['iasl', '-we', 'test.asl'], cwd=tmp,
                                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                    self.assertEqual(compiled.returncode, 0, compiled.stdout)
                    commands, expected = [], []
                    failed = (1 << 64) - 1
                    for zone in re.findall(r'ThermalZone\s*\((\w+)\)', asl):
                        cases = [(0, 0, 2982, 1), (0, 1, failed, 1)]
                        if zone in ('TZN0', 'TZN1'):
                            cases += [(3, 0, 2982, 4), (4, 0, failed, 4), (1, 1, failed, 2)]
                        else:
                            cases.append((1, 0, 2732, 1))
                        for zeros, error, result, count in cases:
                            commands += ['set N _SB.PMMX.CNT0 0', f'set N _SB.PMMX.ZRCT {zeros}',
                                         f'set N _SB.PMMX.ERR0 {error}', f'execute _SB.{zone}._TMP',
                                         'execute _SB.PMMX.CNT0']
                            expected.extend((result, count))
                    output = subprocess.check_output(['acpiexec', '-di', '-dt', 'test.aml'], cwd=tmp,
                                                     input='\n'.join(commands + ['quit', '']), text=True,
                                                     stderr=subprocess.STDOUT, timeout=20)
                    self.assertNotRegex(output, 'ACPI Error|ACPI Warning|failed with status')
                    self.assertEqual([int(x, 16) for x in re.findall(r'\[Integer\] = ([0-9A-Fa-f]+)', output)],
                                     expected)
        self.assertTrue(seen)

    def test_gpu_coherency_follows_firmware_fixes(self):
        paths = (SOC_TABLES + 'Dsdt.asl', SOC_TABLES + 'Dsdt-GPU.asl')
        for ref, (parent, table) in self.asl_source_inputs(paths):
            self.assertEqual(parent.count(b'include("Dsdt-GPU.asl")'), 1, ref)
            for fixes in (False, True):
                with self.subTest(ref=ref, fixes=fixes):
                    flags = ['-DENABLE_FIRMWARE_FIXES=1'] if fixes else []
                    asl = subprocess.run(['cc', '-E', '-P', '-x', 'c', *flags, '-'],
                                         input=table, capture_output=True, check=True).stdout
                    devices = re.split(rb'(?m)^Device \((\w+)\)', asl)
                    gpu, = [body for body in devices[2::2] if b'"CIXH5000"' in body]
                    self.assertEqual(re.findall(rb'Name \(_CCA,\s*(\d+)\)', gpu),
                                     [b'0' if fixes else b'1'])

    def test_trilin_adapter_resources_and_port_ids(self):
        boards = ('O6', 'O6N')
        paths = (SOC_TABLES + 'Dsdt.asl', SOC_TABLES + 'Dsdt-Dpu.asl',
                 'src/edk2-platforms/Silicon/CIX/Sky1/Include/MemoryMap.h', HEADER,
                 *(BOARD_CONFIG.format(board=board) for board in boards))
        with tempfile.TemporaryDirectory() as tmp:
            for ref, (parent, table, memory, header, *board_configs) in self.asl_source_inputs(paths):
                self.assertRegex(parent, rb'(?s)#include "LinuxAcpiConfig.h".*include\("Dsdt-Dpu.asl"\)')
                Path(tmp, 'AcpiGraph.h').write_bytes(header)
                for board, config in zip(boards, board_configs, strict=True):
                    for fixes in (False, True):
                        with self.subTest(ref=ref, board=board, fixes=fixes):
                            flags = ['-DENABLE_FIRMWARE_FIXES=1'] if fixes else []
                            asl = subprocess.run(['cc', '-E', '-P', '-x', 'c', '-I', tmp, *flags, '-'],
                                                 input=b'\n'.join((memory, config, table)),
                                                 capture_output=True, check=True).stdout.decode()
                            present = fixes or '/1.2.' not in ref
                            self.assertEqual(asl.count('Device (LNCL)'), int(present))
                            self.assertEqual(asl.count('"cix,linlon-dpu-slave"'), 5 if present else 0)
                            self.check_trilin_ports(asl, fixes, panel=board == 'O6' or not fixes)

    def check_trilin_ports(self, asl, fixes, panel):
        def ranges(text):
            return [(int(base, 16), int(size, 16)) for base, size in
                    re.findall(r'Memory32Fixed \(ReadWrite, (0x\w+), (0x\w+)', text)]

        devices = re.split(r'(?m)^Device \((\w+)\)', asl)
        ports = [(name, body) for name, body in zip(devices[1::2], devices[2::2])
                 if name.startswith('DP0')]
        self.assertEqual([name for name, _ in ports], [f'DP0{i}' for i in range(5)])
        if panel:
            self.assertIn('Name (_HID, "CIXH5040")', asl)
            self.assertIn('Name (_HID, "CIXH5041")', asl)
            self.assertRegex(ports[2][1], r'"edp-panel",\s*\\_SB\.EDP0\b')
        else:
            self.assertNotRegex(asl, r'\b(?:EDP0|DPBL|CIXH5040|CIXH5041)\b')
            self.assertNotIn('"edp-panel"', asl)
        self.assertEqual(asl.count('"cfg_adapter_port"'), 5 if fixes else 0)
        windows = ranges(asl)
        for i, (_, body) in enumerate(ports):
            self.assertIn(f'Name (_UID, 0x{i})', body)
            props = body.split('Name (_DSD,', 1)[1].split('ToUUID("dbb8e3e6-', 1)[0]
            self.assertIn('ToUUID("daffd814-6eba-4d8c-8a91-bc9bbf4aa301")', props)
            self.assertEqual(re.findall(r'"cfg_adapter_port",\s*(\d+)\s*}', props),
                             [str(i)] if fixes else [])
            if fixes:
                self.assertEqual('"edp-panel"' in props, panel and i == 2)
            # Trilin takes the fourth memory resource, after DP, DSC and PHY.
            resources = ranges(body)
            self.assertEqual(len(resources), 4)
            base, length = resources[3]
            self.assertEqual(base, 0x14050000 + i * 0x70000)
            self.assertEqual(length, 0x400 if fixes else (0x320 if i == 2 else 0x304))
            if fixes:
                self.assertGreaterEqual(length, (0x320 if i == 2 else 0x304) + 4)
            overlaps = [(start, size) for start, size in windows
                        if start < base + length and start + size > base]
            self.assertEqual(overlaps, [(base, length)])

    def test_scmi_domain_argument_count_belongs_to_the_dvfs_provider(self):
        records = ref_manifest_records(ROOT, 'refs-unofficial.json')
        refs = [row['ref'] for row in records if row['type'] in (
            'unofficial-release-checkpoint', 'unofficial-line-tip')]
        self.assertTrue(refs)
        path = '/edk2-platforms/Platform/CIX/Sky1/Drivers/AcpiSocTables/Dsdt-ScmiMailbox.asl'
        key = b'"#power-domain-cells"'
        for ref in refs:
            with self.subTest(ref=ref):
                asl = show_file(ROOT, ref, 'custom/overlay' + path)
                provider = asl.split(b'Device (DVFS) {', 1)[1].split(b'Device (CLKS) {', 1)[0]
                self.assertIn(b'Name (_HID, "CIXHA008")', provider)
                self.assertIn(b'Package () { "reg", 0x13 }', provider)
                self.assertIn(b'Package () { "#power-domain-cells", 1 }', provider)
                self.assertEqual(asl.count(key), 1)
                self.assertNotIn(key, show_file(ROOT, ref, 'src' + path))

    def test_cadence_stream_context_is_scoped_to_generic_sky1_usb(self):
        records = ref_manifest_records(ROOT, 'refs-unofficial.json')
        path = '/edk2-platforms/Platform/CIX/Sky1/Drivers/AcpiSocTables/Dsdt-USB.asl'
        property_name = b'"cdns,stream-context-quirk"'
        overlays = set()
        for row in records:
            if row['type'] == 'unofficial-release-checkpoint':
                ref = row['ref']
                overlays.add(show_file(ROOT, ref, 'custom/overlay' + path))
                self.assertNotIn(property_name, show_file(ROOT, ref, 'src' + path))
        self.assertTrue(overlays)
        for overlay in overlays:
            for fixes in (False, True):
                flags = ['-DENABLE_FIRMWARE_FIXES'] if fixes else []
                asl = subprocess.run(['cc', '-E', '-P', '-x', 'c', *flags, '-'],
                                     input=overlay, capture_output=True, check=True).stdout
                devices = re.split(rb'(?m)^Device \( *(\w+) *\)', asl)
                self.assertEqual([name for name, body in zip(devices[1::2], devices[2::2])
                                  if property_name in body],
                                 [f'XHC{i}'.encode() for i in range(6)] if fixes else [])
                self.assertEqual(asl.count(property_name), 6 if fixes else 0)

    @unittest.skipUnless(os.environ.get('KERNEL_ACPI_PROFILE_ROOT'),
                         'no kernel ACPI source snapshot selected')
    def test_kernel_profile_contracts_match_native_scope(self):
        root = Path(os.environ['KERNEL_ACPI_PROFILE_ROOT'])
        profile_paths = ['o6/1.2', 'o6/1.3', 'o6n/1.2', 'o6n/1.3']
        replacements = sorted(str(p.parent.parent.relative_to(root))
                              for p in root.glob('*/*/dsdt/DSDT.asl'))
        self.assertEqual(replacements, profile_paths)
        for profile in profile_paths:
            with self.subTest(profile=profile):
                dsdt = (root / profile / 'dsdt/DSDT.asl').read_text()
                self.assertIn('Name (SCMS, One)', dsdt)
                provider, clock = dsdt.split('Device (DVFS)', 1)[1].split('Device (CLKS)', 1)
                self.assertIn('"CIXHA008"', provider)
                self.assertRegex(provider, r'"reg",\s*0x13')
                self.assertRegex(provider, r'"#power-domain-cells",\s*(?:One|0x0*1|1)\b')
                self.assertIn('"CIXHA009"', clock)
                self.assertRegex(clock, r'"reg",\s*0x14')
                self.assertEqual(dsdt.count('"#power-domain-cells"'), 1)
                devices = re.split(r'(?m)^        Device \((\w+)\)', dsdt)
                ports = {k: v for k, v in zip(devices[1::2], devices[2::2]) if k.startswith("DP0")}
                self.assertEqual(set(ports), {f"DP0{i}" for i in range(5)})
                for i in range(5):
                    body = re.sub(r"//[^\n]*", "", ports[f"DP0{i}"])
                    windows = re.findall(r"Memory32Fixed \(ReadWrite,\s*(0x\w+),\s*(0x\w+)", body)
                    self.assertEqual(tuple(int(v, 16) for v in windows[3]), (0x14050000 + i * 0x70000, 0x400))
                    key, = re.findall(r'"cfg_adapter_port",\s*(\w+)', body)
                    self.assertEqual(int({"Zero": "0", "One": "1"}.get(key, key), 0), i)
        quirk = (root / 'shared/shared/ssdt-full/sky1-xhci-stream-context.asl').read_text()
        scopes = re.split(r'(?m)^\s*Scope \(\\_SB\.(XHC\d)\)', quirk)
        self.assertEqual([name for name, body in zip(scopes[1::2], scopes[2::2])
                          if re.search(r'"cdns,stream-context-quirk",\s*One\b', body)],
                         [f'XHC{i}' for i in range(6)])
        self.assertEqual(quirk.count('"cdns,stream-context-quirk"'), 6)

    def test_edp_brightness_keeps_the_full_fix_enabled_range(self):
        records = ref_manifest_records(ROOT, 'refs-unofficial.json')
        path = 'custom/overlay/edk2-platforms/Platform/CIX/Sky1/Drivers/AcpiSocTables/Dsdt-Dpu.asl'
        tables = set()
        for row in records:
            if row['type'] == 'unofficial-release-checkpoint':
                asl = show_file(ROOT, row['ref'], path)
                (levels,) = re.findall(rb'"brightness-levels",\s*Package\s*\(\)\s*\{([^}]+)\}', asl)
                tables.add(levels)
        self.assertTrue(tables)
        for table in tables:
            for flags, count in [([], 255), (['-DENABLE_FIRMWARE_FIXES'], 256)]:
                compiled = subprocess.run(['cc', '-E', '-P', '-x', 'c', *flags, '-'],
                                          input=table, capture_output=True, check=True)
                levels = [int(n) for n in compiled.stdout.split(b',')]
                self.assertEqual(levels, list(range(count)))

    def test_graph_header_and_fix_gate_follow_effective_source_recipe(self):
        candidates = os.environ.get('SOURCE_ASL_CANDIDATES')
        refs = ([row['new'] for row in json.loads(Path(candidates).read_text())]
                if candidates else unofficial_firmware_refs(ROOT))
        with tempfile.TemporaryDirectory(prefix='custom-asl-flags-') as temporary:
            root = Path(temporary)
            header = root / HEADER
            header.parent.mkdir(parents=True)
            validator = root / 'layout.py'
            validator.write_text('print(1)\n')
            for ref in refs:
                source = show_file(ROOT, ref, 'src/Makefile').decode()
                start = source.index('\tif [[ "$(ARTEFACT_MODE)" == "custom" ]]; then \\\n\t\tlto_flag=')
                end = source.index('\tif [[ "$${#tool_def_overrides[@]}"', start)
                recipe = source[start:end]
                header.write_bytes(show_file(ROOT, ref, HEADER))
                tag = re.search(r'build\s+-a\s+AARCH64\s+-t\s+(\w+)', source).group(1)
                for mode in ('custom', 'upstream'):
                    for fixes in ('TRUE', 'FALSE'):
                        with self.subTest(ref=ref, mode=mode, fixes=fixes):
                            values = dict(ARTEFACT_MODE=mode, ENABLE_FIRMWARE_FIXES_NORMALIZED=fixes,
                                          ENABLE_CORE_ORDER_NORMALIZED='cix', V='0',
                                          CUSTOM_OVERLAY_ROOT=str(root / 'custom/overlay'),
                                          FIRMWARE_CHAIN_VALIDATOR=str(validator), REPO_ROOT=str(root),
                                          WORKSPACE=str(root), ARCHCC_FLAGS='', PLATFORM_FLAGS='',
                                          DEBUG_ALLOW_LARGE_IMAGE='0')
                            # Let Make expand its own functions, including the
                            # consent default, rather than approximating them
                            # with a regex that only understands $(NAME).
                            probe = root / 'recipe.mk'
                            probe.write_text(
                                'SHELL := bash\n.ONESHELL:\n.SHELLFLAGS := -eu -c\n'
                                + ''.join(f'{key} := {value}\n' for key, value in values.items())
                                + '.PHONY: check\ncheck:\n\t@tool_def_overrides=(); \\\n'
                                + recipe + '\tprintf "%s\\n" "$${tool_def_overrides[@]}"\n'
                            )
                            run = subprocess.run(['make', '--no-print-directory', '-f', str(probe)],
                                                 text=True, capture_output=True)
                            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                            flags = dict(line.strip().split(' = ', 1) for line in run.stdout.splitlines() if line.strip())
                            flags = {key.strip(): value for key, value in flags.items()}
                            if mode == 'upstream':
                                self.assertEqual(flags, {})
                                continue
                            debug = flags[f'DEBUG_{tag}_AARCH64_ASLPP_FLAGS']
                            release = flags[f'RELEASE_{tag}_AARCH64_ASLPP_FLAGS']
                            self.assertEqual(debug, release)
                            options = shlex.split(release.replace('DEF(GCC_ASLPP_FLAGS)', ''))
                            text = '#include <AcpiGraph.h>\n' + r'CIX_GRAPH_REMOTE3(\_SB.I2C1.PD10, "port@0", "endpoint@0", EP02)' + '\n'
                            result = subprocess.run(['cc', '-E', '-P', '-x', 'c', '-', *options],
                                                    input=text, text=True, capture_output=True)
                            self.assertEqual(result.returncode, 0, result.stderr)
                            if fixes == 'TRUE':
                                self.assertEqual(json.loads(result.stdout.strip()), r'\_SB.I2C1.PD10.EP02')
                            else:
                                self.assertIn(r'Package () { \_SB.I2C1.PD10, "port@0", "endpoint@0" }', result.stdout)
                                self.assertNotIn('-DENABLE_FIRMWARE_FIXES', release)


if __name__ == '__main__':
    unittest.main()
