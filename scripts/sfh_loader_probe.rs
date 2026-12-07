// SPDX-License-Identifier: BSD-2-Clause-Patent
//! This binary is compiled beside the pinned sky1emu modules, which supply
//! the SE and SFH CPU and device models. No vendor routine is replaced.
#![allow(dead_code)]

mod arm;
mod cov;
mod elf;
mod se;
mod sfh;
mod util;
mod xtensa;

use arm::Arm;
use se::soc::{SkySoc, SFH_SOC, SOC_KEY, SRAM, SRAM_SIZE};

const FIXTURE_SP: u32 = 0x2006f000;
const RETURN_SENTINEL: u32 = 0x2007c000;
const SE_HEAP_INIT: u32 = 0x20014b20;
const SFH_RESET_N: u32 = 0x56000308;
const NO_IMAGE: u32 = 0x930a;

fn load(flash: &[u8], code: &[u8], loader: u32) -> Result<(Arm<SkySoc>, u32), String> {
    // Match the QSPI path and life-cycle setting of the reviewed model. The
    // pre-call fixture supplies SRAM and ROM state, without running Boot ROM.
    let mut soc = SkySoc::new(flash, 4, Default::default(), false);
    soc.t.on = true;
    let mut cpu = Arm::new(soc);
    cpu.add_ram(SRAM, SRAM_SIZE);
    cpu.write_bytes(SRAM, code);
    cpu.bus.clone().reset_state(&mut cpu.mem);
    cpu.reset(SRAM);
    cpu.scs_reads = false;
    cpu.deliver = false;
    cpu.call(SE_HEAP_INIT, &[], FIXTURE_SP, RETURN_SENTINEL, 100_000)
        .map_err(|stop| format!("vendor SE heap init stopped at {stop:?}"))?;
    let result = cpu
        .call(loader, &[], FIXTURE_SP, RETURN_SENTINEL, 10_000_000)
        .map_err(|stop| format!("vendor SFH loader stopped at {stop:?}"))?;
    Ok((cpu, result))
}

fn probe(flash_path: &str, code_path: &str, payload_path: &str, row: usize, loader: u32) {
    let mut flash = std::fs::read(flash_path).expect("open validated flash snapshot");
    let code = std::fs::read(code_path).expect("open admitted vendor SE image");
    let payload = std::fs::read(payload_path).expect("open validated SFH payload");
    let (cpu, result) = load(&flash, &code, loader).expect("vendor loader must return");
    assert_eq!(result, 0, "vendor loader must return success");
    let actual = cpu.mem.key_bytes(SOC_KEY | SFH_SOC, payload.len() as u32);
    assert!(actual == payload, "vendor loader did not copy exact packaged SFH extent");
    let reset_writes: Vec<_> = cpu
        .writes
        .iter()
        .filter(|write| write.addr == SFH_RESET_N)
        .map(|write| write.value)
        .collect();
    assert_eq!(reset_writes, [0, 1], "vendor loader must hold then release SFH reset");
    assert_eq!(sfh::test::starts(&actual), "handshake 0xaabb; idle");

    // Hide the validated entry by type without altering the flash extent,
    // other descriptors, vendor code or CPU/device models.
    assert_eq!(flash[row..row + 4], 8_u32.to_le_bytes());
    flash[row..row + 4].copy_from_slice(&136_u32.to_le_bytes());
    let (cpu, result) = load(&flash, &code, loader).expect("missing-SFH case must return");
    assert_eq!(result, NO_IMAGE);
    assert!(!cpu.writes.iter().any(|write| write.addr == SFH_RESET_N && write.value == 1));
}

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [flash, code, payload, row, loader] = args.as_slice() else {
        panic!("SFH loader probe needs flash, SE, SFH, row offset and loader address");
    };
    probe(flash, code, payload, row.parse().unwrap(), loader.parse().unwrap());
}
