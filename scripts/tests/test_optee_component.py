#!/usr/bin/env python3
"""Exercise the maintained CIX OP-TEE C code with mocked hardware, in Linux.

Run in the buildbox: python3 scripts/tests/test_optee_component.py --source OPTEE_DIR.
These tests compile the actual HOB implementation and extract complete service
functions from the selected tree; they do not simulate a hardware boot.
"""

import argparse
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest


SOURCE = None
TFA_SOURCE = None


def function(path, name, root=None):
    text = ((root or SOURCE) / path).read_text()
    # Definitions in these files start at column zero and end with a bare }.
    import re
    match = re.search(r"^[^\n;{}]*\b" + name + r"\([^;{}]*?\)\s*\{\n.*?^\}",
                      text, re.M | re.S)
    if not match:
        raise AssertionError(f"function missing: {path}:{name}")
    # Restrict the initial line rather than retaining preceding file contents.
    value = match.group()
    start = value.rfind('\n', 0, value.index(name)) + 1
    return value[start:]


@unittest.skipUnless(SOURCE, 'pass --source to test the selected OP-TEE component')
class ComponentTests(unittest.TestCase):
    def test_stmm_debug_message_is_bounded_and_read_only(self):
        code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
struct thread_svc_regs { uintptr_t x4, x5; int status; };
#define SVC_REGS_A4(r) ((r)->x4)
#define SVC_REGS_A5(r) ((r)->x5)
#define STMM_RET_SUCCESS 0
#define STMM_RET_INVALID_PARAM (-2)
#define STMM_RET_NO_MEM (-5)
#define SMALL_PAGE_SIZE 4096U
static char logged[SMALL_PAGE_SIZE + 2];
static bool deny_access;
static size_t copy_count;
static int copy_from_user_private(void *dst, const void *src, size_t len) {
    copy_count++;
    if (deny_access)
        return 1;
    memcpy(dst, src, len);
    return 0;
}
#define DMSG_RAW(fmt, value) strcpy(logged, value)
static void service_compose_direct_resp(struct thread_svc_regs *r, int status) {
    r->status = status;
}
''' + function('core/arch/arm/kernel/stmm_sp.c', 'stmm_handle_debug_message_service') + r'''
int main(void) {
    const char terminated[] = "valid\r\n";
    struct thread_svc_regs regs = { (uintptr_t)terminated, sizeof(terminated), -2 };
    stmm_handle_debug_message_service(&regs);
    assert(regs.status == 0 && strcmp(logged, "valid") == 0);
    const char unterminated[] = { 'a' };
    regs.x4 = (uintptr_t)unterminated;
    regs.x5 = sizeof(unterminated);
    stmm_handle_debug_message_service(&regs);
    assert(regs.status == 0 && strcmp(logged, "a") == 0);
    deny_access = true;
    stmm_handle_debug_message_service(&regs);
    assert(regs.status == -2 && strcmp(logged, "a") == 0);
    regs.x5 = 0;
    stmm_handle_debug_message_service(&regs);
    assert(regs.status == -2 && copy_count == 3);
    regs.x5 = UINTPTR_MAX;
    stmm_handle_debug_message_service(&regs);
    assert(regs.status == -2 && copy_count == 3);
    char full[SMALL_PAGE_SIZE + 1];
    memset(full, 'x', sizeof(full));
    full[sizeof(full) - 1] = '\0';
    regs.x4 = (uintptr_t)full;
    regs.x5 = sizeof(full);
    deny_access = false;
    stmm_handle_debug_message_service(&regs);
    assert(regs.status == 0 && strlen(logged) == SMALL_PAGE_SIZE && copy_count == 4);
    return 0;
}
'''
        self.compile_run(code)

    def test_nor_transport_failure_does_not_resume_vendor_driver(self):
        code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
struct thread_svc_regs { unsigned long x0,x1,x2,x3,x4,x5,x6,x7; };
struct thread_smc_args { unsigned long a0,a1,a2,a3,a4; };
typedef uint64_t paddr_t;
typedef uintptr_t vaddr_t;
struct user_mode_ctx { int unused; };
struct stmm_ctx { struct { bool panicked; } ta_ctx; struct user_mode_ctx uctx; };
struct ts_session { struct stmm_ctx *ctx; };
static struct stmm_ctx partition;
static struct ts_session current = { .ctx = &partition };
static struct ts_session *ts_get_current_session(void) { return &current; }
#define to_stmm_ctx(ctx) (ctx)
#define SVC_REGS_A0(r) ((r)->x0)
#define SVC_REGS_A1(r) ((r)->x1)
#define SVC_REGS_A2(r) ((r)->x2)
#define SVC_REGS_A3(r) ((r)->x3)
#define SVC_REGS_A4(r) ((r)->x4)
#define SVC_REGS_A5(r) ((r)->x5)
#define SVC_REGS_A6(r) ((r)->x6)
#define SVC_REGS_A7(r) ((r)->x7)
#define SHIFT_U32(x,n) ((uint32_t)(x) << (n))
#define __FFA_MSG_SEND_DIRECT_RESP 0xc4000070U
#define FFA_PARAM_MBZ 0
#define GENMASK_64(h,l) ((UINT64_MAX >> (63-(h))) & (UINT64_MAX << (l)))
#define STMM_RET_SUCCESS 0
#define STMM_RET_INVALID_PARAM (-2)
#define TEE_ERROR_STORAGE_NOT_AVAILABLE 0xf0100003U
#define TEE_MEMORY_ACCESS_SECURE 4
#define TEE_MEMORY_ACCESS_READ 1
#define TEE_MEMORY_ACCESS_WRITE 2
#define SMALL_PAGE_SIZE 4096U
#define ROUNDDOWN(x,n) ((x) & ~((uint64_t)(n)-1))
#define DMSG_RAW(...) ((void)0)
#define EMSG(...) ((void)0)
static unsigned long smc_status;
static unsigned calls, saved, checked, access_flags;
static bool bad_access, split;
static uintptr_t base_pa = 0x80500ff8;
static int __attribute__((unused)) vm_check_access_rights(
    struct user_mode_ctx *ctx, uint32_t flags, vaddr_t va, size_t len)
{
    assert(ctx == &partition.uctx && va == 0x40000ff8 && len == 16);
    access_flags = flags;
    checked++;
    return bad_access;
}
static int __attribute__((unused)) vm_va2pa(
    struct user_mode_ctx *ctx, void *va, paddr_t *pa)
{
    assert(ctx == &partition.uctx);
    if ((uintptr_t)va == 0x40000ff8)
        *pa = base_pa;
    else {
        assert((uintptr_t)va == 0x40001000);
        *pa = base_pa + 8 + (split ? 4096 : 0);
    }
    return 0;
}
static uintptr_t __attribute__((unused)) virt_to_phys(void *va)
{
    assert((uintptr_t)va == 0x40000ff8);
    return base_pa;
}
static void thread_smccc(struct thread_smc_args *a)
{
    assert(a->a0 == 0xc200000bU);
    assert(a->a1 == 0x38800000000002ULL);
    assert(a->a3 == 1);
    assert(a->a4 == ((a->a2 >> 32) ? 0x1080500ff8ULL : 0));
    calls++;
    a->a0 = smc_status;
}
static void save_sp_ctx(struct stmm_ctx *ctx, struct thread_svc_regs *r)
{
    assert(ctx == &partition && r);
    saved++;
}
static const unsigned mem_mgr_id=3, ffa_storage_id=4, ffa_debug_message_id=100, ffa_nor_flash_id=101;
static void stmm_handle_mem_mgr_service(struct thread_svc_regs *r) {(void)r;}
static void stmm_handle_storage_service(struct thread_svc_regs *r) {(void)r;}
static void stmm_handle_debug_message_service(struct thread_svc_regs *r) {(void)r;}
static void spm_eret_error(int n,struct thread_svc_regs *r) {(void)n;(void)r;}
'''
        path = 'core/arch/arm/kernel/stmm_sp.c'
        for line in (SOURCE / path).read_text().splitlines():
            if line.startswith(('#define CIX_SIP_NOR_STORAGE', '#define CIX_NOR_DATA_')):
                code += line + '\n'
        for name in ('return_from_sp_helper', 'service_compose_direct_resp',
                     'stmm_nor_buffer_pa', 'stmm_handle_nor_flash_service',
                     'spm_handle_direct_req'):
            if name != 'stmm_nor_buffer_pa' or '#define CIX_NOR_DATA_IN' in code:
                code += function(path, name) + '\n'
        code += r'''
static void dispatch(unsigned dir, unsigned len, bool success, bool forwarded)
{
    struct thread_svc_regs regs = {
        .x1 = (1U << 16) | 101, .x2 = 0x38800000000002ULL,
        .x3 = ((uint64_t)dir << 32) | 3, .x4 = 1,
        .x5 = ((uint64_t)len << 32) | (len ? 0x40000ff8U : 0),
    };
    calls = saved = checked = 0;
    partition.ta_ctx.panicked = false;
    assert(spm_handle_direct_req(&regs) == success);
    assert(calls == (unsigned)forwarded && !saved);
    assert(partition.ta_ctx.panicked == !success);
    if (success) {
        assert(regs.x0 == __FFA_MSG_SEND_DIRECT_RESP);
        assert(regs.x1 == ((101U << 16) | 1) && !regs.x3 && !regs.x4 && !regs.x5);
    } else {
        assert(!regs.x0 && regs.x1 == 1 && regs.x2 == TEE_ERROR_STORAGE_NOT_AVAILABLE);
    }
}
int main(void)
{
    dispatch(2, 16, true, true);
    assert(checked == 1 && access_flags == (TEE_MEMORY_ACCESS_SECURE | TEE_MEMORY_ACCESS_READ));
    dispatch(1, 16, true, true);
    assert(checked == 1 && access_flags == (TEE_MEMORY_ACCESS_SECURE | TEE_MEMORY_ACCESS_WRITE));
    dispatch(0, 0, true, true);
    assert(!checked);
    const unsigned long failures[] = {1, (unsigned long)-1, (unsigned long)-5};
    for (unsigned i = 0; i < sizeof(failures)/sizeof(*failures); i++) {
        smc_status = failures[i];
        dispatch(2, 16, false, true);
    }
    smc_status = 0;
    dispatch(0, 16, false, false);
    bad_access = true;
    dispatch(1, 16, false, false);
    bad_access = false;
    split = true;
    dispatch(2, 16, false, false);
    split = false;
    base_pa = 0;
    dispatch(2, 16, false, false);
    base_pa = 0xfffffff8;
    dispatch(2, 16, false, false);
    base_pa = 0x100000000ULL;
    dispatch(2, 16, false, false);
    return 0;
}
'''
        self.compile_run(code, flags=('-Wno-parentheses',))

    def test_normal_nor_rejects_unreliable_or_overlapping_geometry(self):
        path = 'core/drivers/spi-nor/spi_nor.c'
        code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#define BIT64(x) (UINT64_C(1) << (x))
#define CFG_NOR_FS_OFFSET 0x600000
#define NOR_JEDEC_OFFSET 0x100000
#define ERASE_SECTION_SIZE 0x1000
#define ORION_BOOT_FLASH_SIZE 0x800000
#define W25R64JW 0x17
#define W25R128JW 0x18
static uint32_t nor_fs_offset, nor_fs_size;
static int failure;
static uint8_t density;
static int spi_nor_read_jedec(uint8_t *id) {
    id[2] = density;
    return failure;
}
''' + function(path, 'spi_nor_set_offset_by_jedec') + '\n' + function(path, 'spi_nor_fs_contains') + r'''
int main(void) {
    density = W25R64JW;
    assert(!spi_nor_set_offset_by_jedec());
    density = W25R128JW;
    failure = -1;
    assert(!spi_nor_set_offset_by_jedec());
    failure = 0;
    density = 255;
    assert(!spi_nor_set_offset_by_jedec());
    density = W25R128JW;
    assert(spi_nor_set_offset_by_jedec());
    assert(nor_fs_offset == 0x800000 && nor_fs_size == 0x800000);
    assert(spi_nor_fs_contains(0x7ff000, 0x1000));
    assert(!spi_nor_fs_contains(0x7ff000, 0x1001));
    assert(!spi_nor_fs_contains(0, 0));
    assert(!spi_nor_fs_contains(UINT32_MAX, 1));
    return 0;
}
'''
        self.compile_run(code)

    def test_trbe_admission_tracks_a520_revision(self):
        if TFA_SOURCE is None:
            self.skipTest('pass --tfa-source to test the TRBE component')
        path = 'lib/extensions/trbe/trbe.c'
        code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#define MIDR_VAR_MASK 0xfU
#define MIDR_VAR_SHIFT 20U
#define MIDR_REV_MASK 0xfU
#define CORTEX_HAYES_MIDR 0x410fd800U
#define MDCR_NSTB_EL1 UINT64_C(3)
#define MDCR_NSTB(bits) ((bits) << 24)
#define MDCR_NSTBE (UINT64_C(1) << 26)
static bool supported = true;
static uint64_t mdcr;
static uint32_t midr;
static bool trbe_supported(void) { return supported; }
static uint32_t read_midr(void) { return midr; }
static uint64_t read_mdcr_el3(void) { return mdcr; }
static void write_mdcr_el3(uint64_t value) { mdcr = value; }
''' + function(path, 'trbe_erratum_2938996_applies', TFA_SOURCE) + '\n' + function(path, 'trbe_enable', TFA_SOURCE) + r'''
int main(void) {
    uint64_t trace_mask = MDCR_NSTB(MDCR_NSTB_EL1) | MDCR_NSTBE;
    const uint64_t unrelated = UINT64_C(1) << 32;
    for (unsigned revision = 0; revision < 3; revision++) {
        midr = CORTEX_HAYES_MIDR | revision;
        mdcr = unrelated | trace_mask;
        trbe_enable();
        assert(mdcr == (unrelated | (revision < 2 ? 0 : trace_mask)));
    }
    midr = CORTEX_HAYES_MIDR | (1U << MIDR_VAR_SHIFT);
    mdcr = unrelated;
    trbe_enable();
    assert(mdcr == (unrelated | MDCR_NSTB(MDCR_NSTB_EL1)));
    midr = 0x410fd810U;
    mdcr = unrelated;
    trbe_enable();
    assert(mdcr == (unrelated | MDCR_NSTB(MDCR_NSTB_EL1)));
    supported = false;
    mdcr = unrelated;
    trbe_enable();
    assert(mdcr == unrelated);
    return 0;
}
'''
        self.compile_run(code)

    def test_cix_nor_sip_admits_only_effective_non_secure_ram(self):
        if TFA_SOURCE is None:
            self.skipTest('pass --tfa-source to test the SiP component')
        code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
typedef uint64_t u_register_t;
#define SKY1_NS_DRAM1_BASE UINT64_C(0x82500000)
#define PAGE_SIZE 0x1000U
#define PAGE_SIZE_MASK (PAGE_SIZE - 1)
#define MT_MEMORY 2U
#define MT_NS 16U
#define MT_RW 8U
#define MT_TYPE(attr) ((attr) & 7U)
#define MT_PAS(attr) ((attr) & 16U)
#define is_caller_secure(flags) ((flags) == 0U)
#define is_caller_non_secure(flags) ((flags) == 1U)
static unsigned checks;
static uintptr_t rejected;
static uint32_t attributes;
static int xlat_get_mem_attributes(uintptr_t page, uint32_t *attr) {
    checks++;
    if (page == rejected && attributes == 0)
        return -1;
    *attr = page == rejected ? attributes : MT_NS | MT_MEMORY | MT_RW;
    return 0;
}
''' + function('plat/cix/common/cix_sip_svc.c', 'cix_nor_buffer_allowed', TFA_SOURCE) + r'''
static uint64_t transfer(uint32_t address, uint32_t length) {
    return ((uint64_t)length << 32) | address;
}
int main(void) {
    uint32_t base = SKY1_NS_DRAM1_BASE;
    assert(cix_nor_buffer_allowed(0, transfer(0x80500000, 4)));
    assert(cix_nor_buffer_allowed(1, transfer(0, 0)) && checks == 0);
    assert(!cix_nor_buffer_allowed(3, transfer(base, 0)));
    assert(!cix_nor_buffer_allowed(1, transfer(base - 4, 4)));
    assert(!cix_nor_buffer_allowed(1, transfer(UINT32_MAX - 3, 5)));
    assert(!cix_nor_buffer_allowed(1, transfer(base, 0x1000001)) && checks == 0);
    assert(cix_nor_buffer_allowed(1, transfer(base + 0xfff, 2)) && checks == 2);
    rejected = base + 0x1000;
    assert(!cix_nor_buffer_allowed(1, transfer(base + 0xfff, 2)));
    attributes = MT_MEMORY | MT_RW;
    assert(!cix_nor_buffer_allowed(1, transfer(base + 0xfff, 2)));
    attributes = MT_NS | MT_RW;
    assert(!cix_nor_buffer_allowed(1, transfer(base + 0xfff, 2)));
    attributes = MT_NS | MT_MEMORY;
    assert(!cix_nor_buffer_allowed(1, transfer(base + 0xfff, 2)));
    return 0;
}
'''
        self.compile_run(code)

    def test_cix_xspi_does_not_modify_the_caller_transfer(self):
        if TFA_SOURCE is None:
            self.skipTest('pass --tfa-source to test the xSPI component')
        path = 'drivers/cadence/xspi/xspi.c'
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#define SZ_2M 0x200000U
struct spi_mem_op {
    struct { uint64_t val; } addr;
    struct { uint32_t nbytes; void *buf; } data;
};
static struct spi_mem_op chunks[4];
static int calls, fail_at;
static int is_cross_regional(uint64_t addr, unsigned int len, uint8_t *section) {
    uint64_t next = (addr / SZ_2M + 1) * SZ_2M;
    *section = next / SZ_2M;
    return addr + len > next;
}
static int __cdns_xspi_mem_op_execute(struct spi_mem_op *op) {
    chunks[calls++] = *op;
    return calls == fail_at ? -5 : 0;
}
''' + function(path, 'cdns_xspi_mem_op_execute', TFA_SOURCE) + r'''
int main(void) {
    uint32_t length = SZ_2M + 10;
    uint8_t *buf = malloc(length);
    assert(buf);
    struct spi_mem_op transfer = { .addr = {SZ_2M - 4}, .data = {length, buf} };
    assert(cdns_xspi_mem_op_execute(&transfer) == 0);
    assert(calls == 3);
    assert(chunks[0].data.nbytes == 4);
    assert(chunks[1].addr.val == SZ_2M && chunks[1].data.buf == buf + 4);
    assert(chunks[1].data.nbytes == SZ_2M);
    assert(chunks[2].addr.val == 2 * SZ_2M && chunks[2].data.buf == buf + SZ_2M + 4);
    assert(chunks[2].data.nbytes == 6);
    assert(transfer.addr.val == SZ_2M - 4 && transfer.data.nbytes == length && transfer.data.buf == buf);
    calls = 0;
    fail_at = 2;
    assert(cdns_xspi_mem_op_execute(&transfer) == -5 && calls == 2);
    assert(transfer.addr.val == SZ_2M - 4 && transfer.data.nbytes == length && transfer.data.buf == buf);
    free(buf);
    return 0;
}
'''
        self.compile_run(code)

    def test_cix_controller_rejects_failed_and_partial_transactions(self):
        if TFA_SOURCE is None:
            self.skipTest('pass --tfa-source to test the xSPI component')
        path = 'drivers/cadence/xspi/xspi.c'
        code = r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <drivers/spi_mem.h>
#define ERROR(...) ((void)0)
#define VERBOSE(...) ((void)0)
#define BIT(n) (1U << (n))
#define FIELD_GET(mask, value) (((value) & (mask)) >> __builtin_ctz(mask))
#define SZ_2M (2U * 1024 * 1024)
struct cdns_xspi_dev { void *in_buffer, *out_buffer; };
enum { CDNS_XSPI_SDMA_DIR_READ, CDNS_XSPI_SDMA_DIR_WRITE };
'''
        for line in (TFA_SOURCE / path).read_text().splitlines():
            if line.startswith(('#define CDNS_XSPI_AXI_WIDTH_BYTES', '#define CDNS_XSPI_BASE ',
                                '#define CDNS_XSPI_SDMA ', '#define CDNS_XSPI_SDMA_DIR ',
                                '#define CDNS_XSPI_SDMA_SIZE_REG', '#define CDNS_XSPI_SDMA_TRD_INFO_REG',
                                '#define CDNS_XSPI_CMD_STATUS_')):
                code += line + '\n'
        code += r'''
static uint32_t status, count, direction;
static size_t transferred;
static uint8_t written[8];
static uint32_t mmio_read_32(uintptr_t address)
{
    switch (address - CDNS_XSPI_BASE) {
    case CDNS_XSPI_CMD_STATUS_REG: return status;
    case CDNS_XSPI_SDMA_SIZE_REG: return count;
    case CDNS_XSPI_SDMA_TRD_INFO_REG: return direction;
    default: assert(false); return 0;
    }
}
static void ioread8_rep(uint32_t addr, void *buf, unsigned n)
{
    assert(addr == CDNS_XSPI_SDMA);
    memset(buf, 0x5a, n);
    transferred += n;
}
static void ioread32_rep(uint32_t addr, void *buf, unsigned n)
{
    ioread8_rep(addr, buf, n * 4);
}
static void iowrite8_rep(uint32_t addr, const void *buf, unsigned n)
{
    assert(addr == CDNS_XSPI_SDMA && n <= sizeof(written));
    memcpy(written, buf, n);
    transferred += n;
}
static unsigned requests, probes, fail_request;
static uint8_t *start;
static bool failed_probe;
static int __cdns_xspi_mem_op_execute(struct spi_mem_op *op)
{
    if (op->cmd.opcode == 0x9f) {
        probes++;
        if (failed_probe)
            return -EIO;
        ((uint8_t *)op->data.buf)[2] = 23;
        return 0;
    }
    const uint32_t offsets[] = {0, 1, SZ_2M + 1};
    assert(requests < 3);
    assert(op->addr.val == SZ_2M - 1 + offsets[requests]);
    assert(op->data.buf == start + offsets[requests]);
    assert(op->data.nbytes == (requests == 1 ? SZ_2M : 1));
    return ++requests == fail_request ? -EPROTO : 0;
}
'''
        for name in ('cdns_xspi_check_command_status', 'cdns_xspi_sdma_handle',
                     'cdns_xspi_read_flash_size', 'is_cross_regional', 'cdns_xspi_mem_op_execute'):
            code += function(path, name, TFA_SOURCE) + '\n'
        code += r'''
int main(void)
{
    status = CDNS_XSPI_CMD_STATUS_COMPLETED;
    assert(!cdns_xspi_check_command_status());
    status |= CDNS_XSPI_CMD_STATUS_FAILED;
    assert(cdns_xspi_check_command_status() == -EIO);
    status |= CDNS_XSPI_CMD_STATUS_DQS_ERROR;
    assert(cdns_xspi_check_command_status() == -EIO);
    status = 0;
    assert(cdns_xspi_check_command_status() == -EIO);

    uint8_t buf[8] = {0};
    struct cdns_xspi_dev dev = { .in_buffer=buf, .out_buffer=buf };
    struct spi_mem_op io = { .data={ .dir=SPI_MEM_DATA_IN, .nbytes=5 } };
    count = 4;
    assert(cdns_xspi_sdma_handle(&dev, &io) == -EPROTO && !transferred);
    count = 6;
    assert(cdns_xspi_sdma_handle(&dev, &io) == -EPROTO && !transferred);
    count = 5;
    direction = CDNS_XSPI_SDMA_DIR;
    assert(cdns_xspi_sdma_handle(&dev, &io) == -EPROTO && !transferred);
    direction = 0;
    assert(!cdns_xspi_sdma_handle(&dev, &io) && transferred == 5);
    assert(buf[0] == 0x5a && buf[4] == 0x5a && !buf[5]);
    io.data.dir = SPI_MEM_DATA_OUT;
    direction = CDNS_XSPI_SDMA_DIR;
    assert(!cdns_xspi_sdma_handle(&dev, &io) && transferred == 10);
    assert(!memcmp(buf, written, 5));

    start = malloc(SZ_2M + 2);
    assert(start);
    const struct spi_mem_op crossing = { .addr={ .val=SZ_2M-1 },
        .data={ .dir=SPI_MEM_DATA_IN, .nbytes=SZ_2M+2, .buf=start } };
    struct spi_mem_op op = crossing;
    failed_probe = true;
    assert(cdns_xspi_mem_op_execute(&op) == -EIO && probes == 1 && !requests);
    failed_probe = false;
    for (fail_request = 1; fail_request <= 3; ++fail_request) {
        requests = 0;
        op = crossing;
        assert(cdns_xspi_mem_op_execute(&op) == -EPROTO && requests == fail_request);
    }
    op = crossing;
    requests = 0;
    assert(!cdns_xspi_mem_op_execute(&op) && requests == 3 && probes == 2);
    free(start);
    return 0;
}
'''
        self.compile_run(code, flags=('-I', str(TFA_SOURCE / 'include')))

    def test_vm_transition_cleans_data_before_invalidating_instructions(self):
        code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <sys/queue.h>
typedef unsigned TEE_Result;
typedef uintptr_t vaddr_t;
#define TEE_SUCCESS 0
#define TEE_ERROR_BAD_PARAMETERS 1
#define TEE_MATTR_UW 1u
#define TEE_MATTR_PW 2u
#define TEE_MATTR_URX 4u
#define TEE_MATTR_PROT_MASK 7u
enum { DCACHE_AREA_CLEAN, ICACHE_INVALIDATE };
struct vm_region {
    vaddr_t va;
    size_t size;
    unsigned attr;
    void *mobj;
    TAILQ_ENTRY(vm_region) link;
};
struct user_mode_ctx { void *ts_ctx; };
static struct { void *ctx; } tsd;
static struct vm_region region = { .va=4096, .size=4096 };
static struct user_mode_ctx user = { .ts_ctx=&region };
static unsigned next, rejected;
#define thread_get_tsd() (&tsd)
static TEE_Result split_vm_range(struct user_mode_ctx *ctx, vaddr_t va,
                                 size_t len, void *unused, struct vm_region **r)
{
    assert(ctx == &user && va == region.va && len == region.size && !unused);
    *r = &region;
    return rejected;
}
static bool mobj_is_paged(void *obj) { assert(!obj); return false; }
static bool tee_pager_set_um_region_attr(struct user_mode_ctx *ctx, vaddr_t addr,
                                        size_t size, unsigned prot)
{ (void)ctx; (void)addr; (void)size; (void)prot; assert(false); return false; }
static void panic(void) { assert(false); }
static void vm_set_ctx(void *ctx)
{
    assert(ctx == user.ts_ctx && region.attr == TEE_MATTR_URX && next++ == 0);
}
static void cache_op_inner(int op, void *addr, size_t size)
{
    if (op == DCACHE_AREA_CLEAN)
        assert(next++ == 1 && (uintptr_t)addr == region.va && size == region.size);
    else
        assert(op == ICACHE_INVALIDATE && next++ == 2 && !addr && !size);
}
static void merge_vm_range(struct user_mode_ctx *ctx, vaddr_t addr, size_t size)
{ assert(ctx == &user && addr == region.va && size == region.size && next++ == 3); }
'''
        code += function('core/mm/vm.c', 'vm_set_prot') + '\n'
        code += r'''
int main(void)
{
    tsd.ctx = user.ts_ctx;
    region.attr = TEE_MATTR_PW;
    rejected = 2;
    assert(vm_set_prot(&user, region.va, region.size, TEE_MATTR_URX) == 2);
    assert(region.attr == TEE_MATTR_PW && !next);
    rejected = 0;
    assert(!vm_set_prot(&user, region.va, region.size, TEE_MATTR_URX));
    assert(next == 4);
    return 0;
}
'''
        self.compile_run(code)

    def test_stmm_communication_wire_values_checked_before_dispatch(self):
        code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <optee_msg.h>
#include <pta_stmm.h>
#define CFG_WITH_STMM_SP
#define READ_ONCE(value) (value)
#define TEE_NUM_PARAMS 4
#define TEE_PARAM_TYPE_NONE 0
#define TEE_PARAM_TYPE_VALUE_INPUT 1
#define TEE_PARAM_TYPE_MEMREF_INPUT 5
#define TEE_PARAM_TYPES(a,b,c,d) ((a) | ((b) << 4) | ((c) << 8) | ((d) << 12))
#define TEE_SUCCESS 0U
#define TEE_ERROR_BAD_PARAMETERS 0xffff0006U
#define TEE_ERROR_EXCESS_DATA 0xffff0004U
#define TEE_ORIGIN_TEE 3U
#define TEE_TIMEOUT_INFINITE UINT32_MAX
#define NSAPP_IDENTITY NULL
typedef uint32_t TEE_Result, TEE_ErrorOrigin;
'''
        header = (SOURCE / 'core/include/kernel/tee_ta_manager.h').read_text()
        start = header.index('struct param_val {')
        end = header.index('struct user_ta_ctx;', start)
        code += 'struct mobj;\n' + header[start:end]
        code += r'''
struct ts_ctx { bool is_stmm; };
struct tee_ta_session { struct { struct ts_ctx *ctx; } ts_sess; };
static struct ts_ctx ctx = { .is_stmm = true };
static struct tee_ta_session session = { .ts_sess = { &ctx } };
static int tee_open_sessions;
static unsigned references, invocations, copybacks;
static uint32_t expected_pa, expected_length;
static void bm_timestamp(void) {}
static bool __attribute__((unused)) is_stmm_ctx(struct ts_ctx *c)
{ return c && c->is_stmm; }
static TEE_Result set_tmem_param(const struct optee_msg_param_tmem *p,
                                uint64_t attr, struct param_mem *mem)
{ (void)p; (void)attr; (void)mem; abort(); }
static struct tee_ta_session *tee_ta_get_session(uint32_t id, bool exclusive, int *list)
{
    assert(id == 1 && exclusive && list == &tee_open_sessions && !references++);
    return &session;
}
static void tee_ta_put_session(struct tee_ta_session *s)
{ assert(s == &session && references-- == 1); }
static TEE_Result tee_ta_invoke_command(TEE_ErrorOrigin *origin, struct tee_ta_session *s,
                                        const void *id, uint32_t timeout, uint32_t cmd,
                                        struct tee_ta_param *p)
{
    assert(*origin == TEE_ORIGIN_TEE && s == &session && !id);
    assert(timeout == TEE_TIMEOUT_INFINITE && cmd == PTA_STMM_CMD_COMMUNICATE);
    assert(p->u[0].val.a == expected_pa && p->u[0].val.b == expected_length);
    invocations++;
    return TEE_SUCCESS;
}
static void copy_out_param(struct tee_ta_param *p, uint32_t n,
                           struct optee_msg_param *params, uint64_t *attrs)
{ assert(p && n == 2 && params && attrs && !references); copybacks++; }
static void cleanup_shm_refs(const uint64_t *attrs, struct tee_ta_param *p, uint32_t n)
{ assert(attrs && p && n == 2 && !references); }
'''
        for name in ('copy_in_params', 'entry_invoke_command'):
            code += function('core/tee/entry_std.c', name) + '\n'
        code += r'''
int main(void)
{
    struct optee_msg_arg *arg = calloc(1, OPTEE_MSG_GET_ARG_SIZE(2));
    assert(arg);
    arg->func = PTA_STMM_CMD_COMMUNICATE;
    arg->session = 1;
    arg->params[0].attr = OPTEE_MSG_ATTR_TYPE_VALUE_INOUT;
    arg->params[1].attr = OPTEE_MSG_ATTR_TYPE_VALUE_OUTPUT;
    arg->params[0].u.value.a = expected_pa = 0x100000;
    arg->params[0].u.value.b = expected_length = 0x14000;
    entry_invoke_command(arg, 2);
    assert(arg->ret == TEE_SUCCESS && invocations == 1 && copybacks == 1);

    arg->params[0].u.value.b |= UINT64_C(1) << 32;
    entry_invoke_command(arg, 2);
    assert(arg->ret == TEE_ERROR_EXCESS_DATA && arg->ret_origin == TEE_ORIGIN_TEE);
    assert(invocations == 1 && copybacks == 1 && !references);

    arg->params[0].u.value.b = expected_length;
    arg->params[0].u.value.a |= UINT64_C(1) << 32;
    entry_invoke_command(arg, 2);
    assert(arg->ret == TEE_ERROR_BAD_PARAMETERS && invocations == 1 && copybacks == 1);

    ctx.is_stmm = false;
    arg->params[0].u.value.b |= UINT64_C(1) << 32;
    entry_invoke_command(arg, 2);
    assert(arg->ret == TEE_SUCCESS && invocations == 2 && copybacks == 2 && !references);
    free(arg);
    return 0;
}
'''
        self.compile_run(code, headers={'compiler.h': '', 'types_ext.h': '', 'util.h': UTIL},
                         flags=('-I', str(SOURCE / 'core/include'),
                                '-isystem', str(SOURCE / 'core/arch/arm/include')))

    def session_fixture(self, *, normal=False):
        manager = (SOURCE / 'core/kernel/tee_ta_manager.c').read_text()
        retained = 'static void release_ta_ctx(' in manager
        if normal:
            self.assertTrue(retained, 'normal lifecycle requires the maintained session manager')
        if retained:
            stmm = (SOURCE / 'core/arch/arm/kernel/stmm_sp.c').read_text()
            self.assertIn('.release_state = stmm_release_state,', stmm)
        code = '#define RETAINED_CONTEXT 1\n' if retained else ''
        if normal:
            code += '#define NORMAL_SESSION 1\n'
        code += r'''
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/queue.h>
typedef uint32_t TEE_Result, TEE_UUID, TEE_ErrorOrigin;
typedef uintptr_t vaddr_t;
typedef unsigned TEE_Identity;
#define ARM64
#define __maybe_unused __attribute__((unused))
#ifndef __unused
#define __unused __attribute__((unused))
#endif
#define TEE_SUCCESS 0
#define TEE_ERROR_TARGET_DEAD 1
#define TEE_ERROR_BAD_PARAMETERS 2
#define TEE_ERROR_EXCESS_DATA 3
#define TEE_ERROR_ITEM_NOT_FOUND 4
#define TEE_ERROR_OUT_OF_MEMORY 5
#define TEE_ERROR_BUSY 6
#define TEE_ORIGIN_TEE 7
#define TEE_ERROR_SHORT_BUFFER 9
#include <pta_stmm.h>
#define TEE_ERROR_BAD_STATE 10
#define TEE_ERROR_OVERFLOW 11
#define __FFA_MSG_SEND_DIRECT_REQ 0xc400006fU
#define FFA_PARAM_MBZ 0
#define TEE_PARAM_TYPE_NONE 0
#define TEE_PARAM_TYPE_VALUE_INPUT 1
#define TEE_PARAM_TYPE_VALUE_OUTPUT 2
#define TEE_PARAM_TYPE_VALUE_INOUT 3
#define TEE_PARAM_TYPES(a,b,c,d) ((a) | ((b) << 4) | ((c) << 8) | ((d) << 12))
#define TA_FLAG_SINGLE_INSTANCE 1
#define TA_FLAG_MULTI_SESSION 2
#define TA_FLAG_INSTANCE_KEEP_ALIVE 4
#define MEM_AREA_RAM_NSEC 1
#ifdef EMULATED_PAYLOAD
/* Match the simulated FF-A handoff, including authenticated updates. */
#define CLIENT_SIZE (20 * 4096)
void (*enter_payload)(uint64_t *regs, unsigned char *shared);
#else
#define CLIENT_SIZE 16
#endif
#define EMSG(...) ((void)0)
#define DMSG(...) ((void)0)
struct ts_ctx;
struct ts_session { struct ts_ctx *ctx; int handle_svc; };
struct ts_ops {
    TEE_Result (*enter_open_session)(struct ts_session *);
    TEE_Result (*enter_invoke_cmd)(struct ts_session *, uint32_t);
    void (*release_state)(struct ts_ctx *);
    void (*enter_close_session)(struct ts_session *);
    void (*destroy)(struct ts_ctx *);
    int handle_svc;
};
struct ts_ctx { const struct ts_ops *ops; TEE_UUID uuid; };
struct tee_ta_ctx {
    struct ts_ctx ts_ctx;
    int flags, busy_cv;
    unsigned ref_count, panic_code;
    bool panicked, is_releasing;
    TAILQ_ENTRY(tee_ta_ctx) link;
};
struct tee_ta_param {
    uint32_t types;
    union { struct { uint32_t a,b; } val; } u[4];
};
struct tee_ta_session {
    struct ts_session ts_sess;
    struct tee_ta_param *param;
    uint32_t id, ref_count;
    TEE_Identity clnt_id;
    int lock_thread, lock_cv, refc_cv;
    bool active, cancel_mask;
    unsigned err_origin;
    TAILQ_ENTRY(tee_ta_session) link;
};
TAILQ_HEAD(tee_ta_session_head, tee_ta_session);
struct user_ta_ctx { struct { bool is_initializing; } uctx; struct tee_ta_session_head open_sessions; };
struct user_mode_ctx { struct ts_ctx *ts_ctx; struct { unsigned asid; } vm_info; };
struct stmm_ctx {
    struct tee_ta_ctx ta_ctx;
    struct user_mode_ctx uctx;
    struct { uint64_t x[8]; } regs;
    bool is_initializing;
    vaddr_t ns_comm_buf_addr;
    unsigned ns_comm_buf_size;
    unsigned char shared[CLIENT_SIZE];
};
#define to_ta_session(s) ((struct tee_ta_session *)(s))
#define ts_to_ta_ctx(s) ((struct tee_ta_ctx *)(s))
#define to_stmm_ctx(s) ((struct stmm_ctx *)(s))
static struct user_ta_ctx *to_user_ta_ctx(struct ts_ctx *ctx)
{ (void)ctx; assert(false); return NULL; }
static TAILQ_HEAD(contexts, tee_ta_ctx) tee_ctxes = TAILQ_HEAD_INITIALIZER(tee_ctxes);
static struct tee_ta_session_head sessions = TAILQ_HEAD_INITIALIZER(sessions);
static int tee_ta_mutex, tee_ta_init_cv;
static const TEE_UUID stmm_uuid = 42;
static const unsigned stmm_pta_id = 2, stmm_id = 1;
static const struct ts_ops stmm_sp_ops;
static struct ts_session *current;
static unsigned loads, destroys, enters, translations;
static bool transport_fault, busy;
static unsigned char client[CLIENT_SIZE];
static size_t client_size = sizeof(client);
static void mutex_lock(int *m) { assert(m == &tee_ta_mutex && !(*m)++); }
static void mutex_unlock(int *m) { assert(m == &tee_ta_mutex && (*m)-- == 1); }
static void condvar_init(int *v) { *v = 0; }
static void condvar_destroy(int *v) { assert(!*v); }
static void condvar_wait(int *cv, int *m) { (void)cv; (void)m; assert(false); }
static void pgt_flush_ctx(struct ts_ctx *ctx) { assert(ctx); }

#ifndef RETAINED_CONTEXT
static void nsec_sessions_list_head(struct tee_ta_session_head **head) { *head = &sessions; }
#endif
static bool is_user_ta_ctx(struct ts_ctx *ctx) { assert(ctx); return false; }
static struct tee_ta_ctx *tee_ta_context_find(const TEE_UUID *uuid)
{
    struct tee_ta_ctx *ctx;
    TAILQ_FOREACH(ctx, &tee_ctxes, link)
        if (ctx->ts_ctx.uuid == *uuid)
            return ctx;
    return NULL;
}
static int check_client(struct tee_ta_session *s, const TEE_Identity *id)
{ assert(s && id); return 0; }
static bool check_params(struct tee_ta_session *s, struct tee_ta_param *p)
{ assert(s && p); return true; }
static void tee_ta_set_busy(struct tee_ta_ctx *ctx) { assert(ctx && !busy); busy = true; }
static void tee_ta_clear_busy(struct tee_ta_ctx *ctx) { assert(ctx && busy); busy = false; }
static void set_invoke_timeout(struct tee_ta_session *s, uint32_t time)
{ assert(s && time == (s->param ? 0 : UINT32_MAX)); }
static int vm_info_init(struct user_mode_ctx *ctx) { assert(ctx->ts_ctx); ctx->vm_info.asid = 1; return 0; }
static void vm_set_ctx(struct ts_ctx *ctx) { assert(!ctx && !current); }
static void tee_pager_rem_um_regions(struct user_mode_ctx *uctx) { assert(uctx->ts_ctx); }
static void vm_info_final(struct user_mode_ctx *uctx) { assert(uctx->ts_ctx && uctx->vm_info.asid); uctx->vm_info.asid = 0; destroys++; }
static void ts_push_current_session(struct ts_session *s) { assert(!current); current = s; }
static void ts_pop_current_session(void) { assert(current); current = NULL; }
static void *phys_to_virt(uint64_t pa, int type, size_t len)
{
    assert(!current && type == MEM_AREA_RAM_NSEC && len == client_size);
    translations++;
    return pa == 123 ? client : NULL;
}
static TEE_Result load_stmm(struct stmm_ctx *ctx, struct tee_ta_param *param)
{
    assert(ctx->is_initializing && current->ctx == &ctx->ta_ctx.ts_ctx && param);
    assert(!ctx->ta_ctx.panicked && !ctx->regs.x[0]);
    for (unsigned i=0; i<sizeof(ctx->shared); ++i)
        assert(!ctx->shared[i]);
    ctx->ns_comm_buf_addr = (vaddr_t)ctx->shared;
    ctx->ns_comm_buf_size = sizeof(ctx->shared);
    loads++;
    return TEE_SUCCESS;
}
#ifdef RETAINED_CONTEXT
#define THREAD_EXCP_ALL 0xf
#define CNTKCTL_PL0PCTEN 1
#define TEE_TIMEOUT_INFINITE UINT32_MAX
#define panic() abort()
static unsigned thread_mask_exceptions(unsigned mask) { return mask; }
static void thread_unmask_exceptions(unsigned mask) { (void)mask; }
static uint64_t read_cntkctl(void) { return 0; }
static void write_cntkctl(uint64_t v) { (void)v; }
static void abort_print_current_ts(void) {}
static void thread_user_clear_vfp(struct user_mode_ctx *ctx) { assert(ctx); }
static void memzero_explicit(void *p, size_t n) { memset(p, 0, n); }
static bool tee_ta_try_set_busy(struct tee_ta_ctx *ctx)
{ tee_ta_set_busy(ctx); return true; }
#ifdef NORMAL_SESSION
#define THREAD_ID_INVALID (-1)
static int thread_get_id(void) { return 1; }
static void condvar_signal(int *cv) { assert(cv); }
static void condvar_broadcast(int *cv) { assert(cv); }
#define tee_ta_init_pseudo_ta_session(uuid, s) (abort(), TEE_ERROR_ITEM_NOT_FOUND)
#define tee_ta_init_user_ta_session(uuid, s) (abort(), TEE_ERROR_ITEM_NOT_FOUND)
#else
static void destroy_session(struct tee_ta_session *s, struct tee_ta_session_head *h)
{ TAILQ_REMOVE(h, s, link); }
#endif
static void __thread_enter_user_mode(void *regs, uint32_t *panicked, uint32_t *code)
{
    struct stmm_ctx *ctx = to_stmm_ctx(current->ctx);
    assert(regs == &ctx->regs);
#else
static TEE_Result stmm_enter_user_mode(struct stmm_ctx *ctx)
{
#endif
    enters++;
    assert(current->ctx == &ctx->ta_ctx.ts_ctx && busy);
    assert(ctx->regs.x[0] == __FFA_MSG_SEND_DIRECT_REQ && ctx->regs.x[1] == 0x20001);
    assert(ctx->regs.x[3] == ctx->ns_comm_buf_addr && ctx->regs.x[4] == client_size);
    assert(!memcmp(ctx->shared, client, client_size));
#ifdef EMULATED_PAYLOAD
    assert(enter_payload);
    enter_payload(ctx->regs.x, ctx->shared);
    return;
#endif
    if (transport_fault) {
        memset(ctx->shared, 0xde, sizeof(ctx->shared));
#ifdef RETAINED_CONTEXT
        *panicked = 1;
        *code = 0x117;
        return;
#else
        ctx->ta_ctx.panicked = true;
        return TEE_ERROR_TARGET_DEAD;
#endif
    }
    for (unsigned i = 0; i < client_size; i++)
        ctx->shared[i] ^= 0xa5;
    ctx->regs.x[4] = 17;
#ifndef RETAINED_CONTEXT
    return TEE_SUCCESS;
#endif
}
'''
        if retained:
            for name in ('stmm_enter_user_mode', 'stmm_release_state'):
                code += function('core/arch/arm/kernel/stmm_sp.c', name) + '\n'
        for name in ('stmm_alloc_ctx', 'stmm_init_session', 'stmm_enter_invoke_cmd', 'stmm_ctx_destroy'):
            code += function('core/arch/arm/kernel/stmm_sp.c', name) + '\n'
        if normal:
            for name in ('stmm_enter_open_session', 'stmm_enter_close_session'):
                code += function('core/arch/arm/kernel/stmm_sp.c', name) + '\n'
            for name in ('dec_session_ref_count', 'tee_ta_put_session', 'tee_ta_find_session_nolock',
                         'tee_ta_get_session', 'tee_ta_unlink_session', 'destroy_session'):
                code += function('core/kernel/tee_ta_manager.c', name) + '\n'
        cleanup = ('release_ta_ctx', 'close_session') if retained else ('destroy_ta_ctx_from_session',)
        for name in ('destroy_context', *cleanup, 'tee_ta_init_session_with_context',
                     'tee_ta_invoke_command'):
            code += function('core/kernel/tee_ta_manager.c', name) + '\n'
        if normal:
            for name in ('new_session_id', 'tee_ta_init_session', 'tee_ta_open_session',
                         'tee_ta_close_session'):
                code += function('core/kernel/tee_ta_manager.c', name) + '\n'
        code += r'''
static const struct ts_ops stmm_sp_ops = {
    .enter_invoke_cmd=stmm_enter_invoke_cmd, .destroy=stmm_ctx_destroy,
#ifdef NORMAL_SESSION
    .enter_open_session=stmm_enter_open_session, .enter_close_session=stmm_enter_close_session,
#endif
#ifdef RETAINED_CONTEXT
    .release_state=stmm_release_state,
#endif
};
static TEE_Result invoke(struct tee_ta_session *s, struct tee_ta_param *p)
{
    TEE_ErrorOrigin origin = 0;
    TEE_Identity client_id = 0;
    TEE_Result result = tee_ta_invoke_command(&origin, s, &client_id, 0,
                                             PTA_STMM_CMD_COMMUNICATE, p);
    assert(!current && !busy && !tee_ta_mutex);
    if (result == TEE_ERROR_TARGET_DEAD)
        assert(origin == TEE_ORIGIN_TEE);
    return result;
}
'''
        return code

    def session_flags(self):
        return ('-Wno-unused-variable', '-isystem', str(SOURCE / 'core/arch/arm/include'))

    def normal_session_fixture(self):
        return self.session_fixture(normal=True) + r'''
static TEE_Identity owner;
static uint32_t id;
static struct tee_ta_ctx *partition;

void open_partition(void)
{
    TEE_ErrorOrigin origin = 0;
    struct tee_ta_param params = { .types = 0x11 };
    assert(!id && TAILQ_EMPTY(&sessions));
    assert(!tee_ta_open_session(&origin, &id, &sessions, &stmm_uuid, &owner, 0, &params));
    assert(id && loads == 1 && !destroys && !current && !busy && !tee_ta_mutex);
    if (!partition)
        partition = TAILQ_FIRST(&tee_ctxes);
    assert(partition && TAILQ_FIRST(&tee_ctxes) == partition && !TAILQ_NEXT(partition, link));
    assert(partition->ref_count == 1 && !partition->panicked && !partition->is_releasing);
    assert(TAILQ_FIRST(&sessions)->ts_sess.ctx == &partition->ts_ctx);
}

void close_partition(void)
{
    assert(!tee_ta_close_session(id, &sessions, &owner));
    assert(TAILQ_EMPTY(&sessions) && !tee_ta_get_session(id, true, &sessions));
    assert(!destroys && TAILQ_FIRST(&tee_ctxes) == partition && !partition->ref_count);
    assert(!partition->panicked && !partition->is_releasing && !current && !busy && !tee_ta_mutex);
    id = 0;
}

uint32_t communicate(unsigned char *data, unsigned size)
{
    struct tee_ta_session *s = tee_ta_get_session(id, true, &sessions);
    struct tee_ta_param p = { .types=0x23, .u={{.val={123,size}}, {.val={UINT32_MAX,0}}} };
    assert(s && size && size <= sizeof(client));
    client_size = size;
    memcpy(client, data, size);
    unsigned before = enters;
    assert(!invoke(s, &p) && !s->param && enters == before + 1);
    tee_ta_put_session(s);
    memcpy(data, client, size);
    return p.u[1].val.a;
}
'''

    def test_normal_close_reopens_kept_partition_and_communicates(self):
        code = self.normal_session_fixture() + r'''
int main(void)
{
    for (unsigned n = 1; n <= 3; n++) {
        unsigned char data[16];
        memset(data, n, sizeof(data));
        open_partition();
        assert(communicate(data, sizeof(data)) == 17);
        for (unsigned i = 0; i < sizeof(data); i++)
            assert(data[i] == (n ^ 0xa5));
        close_partition();
    }
    assert(loads == 1 && enters == 3 && translations == 3 && !destroys);
    return 0;
}
'''
        self.compile_run(code, flags=self.session_flags())

    def test_communication_abort_destroys_context_and_reopen_loads_clean_state(self):
        code = self.session_fixture() + r'''
int main(void)
{
    struct tee_ta_session old = {0}, fresh = {0};
    struct tee_ta_param p = {.types=0x23, .u={{.val={123,sizeof(client)}}}};
    TAILQ_INSERT_TAIL(&sessions, &old, link);
    assert(!stmm_init_session(&stmm_uuid, &old, &p));
    assert(tee_ta_init_session_with_context(&fresh, &stmm_uuid) == TEE_ERROR_BUSY);
    p.u[0].val.b++;
    assert(invoke(&old, &p) == TEE_ERROR_EXCESS_DATA && !translations && !enters);
    p.u[0].val.b = sizeof(client);
    p.u[0].val.a = 456;
    assert(invoke(&old, &p) == TEE_ERROR_BAD_PARAMETERS && !enters);
    p.u[0].val.a = 123;
    memset(client, 0x79, sizeof(client));
    transport_fault = true;
    assert(invoke(&old, &p) == TEE_ERROR_TARGET_DEAD && enters == 1 && destroys == 1);
    for (unsigned i=0; i<sizeof(client); ++i)
        assert(client[i] == 0x79);
    assert(!p.u[1].val.a && !old.param && TAILQ_EMPTY(&tee_ctxes));
#ifdef RETAINED_CONTEXT
    struct stmm_ctx *dead = to_stmm_ctx(old.ts_sess.ctx);
    assert(dead && dead->ta_ctx.panicked && dead->ta_ctx.panic_code == 0x117);
    assert(!dead->uctx.vm_info.asid && !dead->ns_comm_buf_size && !dead->ns_comm_buf_addr);
    for (unsigned i = 0; i < 8; ++i)
        assert(!dead->regs.x[i]);
#else
    assert(!old.ts_sess.ctx);
#endif
    assert(invoke(&old, &p) == TEE_ERROR_TARGET_DEAD && enters == 1 && destroys == 1);
    assert(tee_ta_init_session_with_context(&fresh, &stmm_uuid) == TEE_ERROR_ITEM_NOT_FOUND);
    TAILQ_INSERT_TAIL(&sessions, &fresh, link);
    assert(!stmm_init_session(&stmm_uuid, &fresh, &p));
    assert(loads == 2 && enters == 1);
    transport_fault = false;
    for (unsigned i = 0; i < sizeof(client); i++)
        client[i] = (unsigned char)i;
    assert(!invoke(&fresh, &p) && enters == 2 && p.u[1].val.a == 17);
    struct tee_ta_param retry = p;
    retry.u[1].val.a = 0;
    assert(invoke(&old, &retry) == TEE_ERROR_TARGET_DEAD && enters == 2 && destroys == 1);
    assert(!retry.u[1].val.a && !old.param && fresh.ts_sess.ctx);
    for (unsigned i=0; i<sizeof(client); ++i)
        assert(client[i] == (i ^ 0xa5));
#ifdef RETAINED_CONTEXT
    assert(old.ts_sess.ctx != fresh.ts_sess.ctx);
    close_session(&old, &sessions);
    assert(destroys == 1 && TAILQ_FIRST(&sessions) == &fresh);
    transport_fault = true;
    assert(invoke(&fresh, &p) == TEE_ERROR_TARGET_DEAD);
    close_session(&fresh, &sessions);
    assert(destroys == 2 && TAILQ_EMPTY(&sessions) && TAILQ_EMPTY(&tee_ctxes));
#else
    destroy_ta_ctx_from_session(&fresh);
    assert(destroys == 2 && !fresh.ts_sess.ctx && TAILQ_EMPTY(&tee_ctxes));
#endif
    return 0;
}
'''
        self.compile_run(code, flags=self.session_flags())

    def compile_run(self, code, sources=(), headers=None, flags=(), stdout=None):
        with tempfile.TemporaryDirectory(prefix='optee-component-') as directory:
            root = Path(directory)
            for name, content in (headers or {}).items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            test = root / 'test.c'
            test.write_text(code)
            exe = root / 'test'
            subprocess.run(['cc', '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror',
                            '-fsanitize=undefined', '-I', str(root), *flags,
                            str(test), *map(str, sources), '-o', str(exe)], check=True)
            return subprocess.run([str(exe)], check=True, stdout=stdout)

    def test_key_results_and_caller_length(self):
        code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <drivers/ipc.h>
#define TEE_ERROR_GENERIC 0xffff0000U
#define TEE_ERROR_BAD_PARAMETERS 0xffff0006U
#define TEE_ERROR_BAD_STATE 0xffff0007U
#define TEE_SUCCESS 0
#define __maybe_unused __attribute__((unused))
#define EMSG(...) ((void)0)
#define EMSG_RAW(...) ((void)0)
#define DHEXDUMP(...) assert(0 && "key contents must never be logged")
#define TEE_KEY_META_SHM_BASE 0
#define MEM_AREA_RAM_SEC 0
static csec_km_meta_t metadata;
static bool mapping_failed;
struct tee_hw_unique_key { uint8_t data[16]; };
static uint32_t se_ta_enc_flag;
static void *phys_to_virt(unsigned base, unsigned type, size_t length) {
    assert(base == TEE_KEY_META_SHM_BASE && type == MEM_AREA_RAM_SEC && length == sizeof(metadata));
    return mapping_failed ? NULL : &metadata;
}
static void memzero_explicit(void *buffer, size_t size) { memset(buffer, 0, size); }
'''
        code += function('core/drivers/ipc.c', 'cix_get_key_info') + '\n'
        code += function('core/arch/arm/plat-cix/main.c', 'tee_otp_get_ta_enc_key') + '\n'
        code += function('core/arch/arm/plat-cix/main.c', 'tee_otp_get_hw_unique_key') + '\n'
        code += function('core/kernel/tee_ta_manager.c', 'boot_ta_type_init')
        code += r'''
int main(void) {
    uint8_t out[64];
    uint32_t len;
    memset(&metadata, 0x73, sizeof(metadata));
    for (unsigned id = 0; id <= KID_MAX; id++) {
        for (unsigned n = 0; n < sizeof(out); n++) {
            memset(out, 0xa5, sizeof(out)); len = 0xffffffff;
            unsigned result = cix_get_key_info(id, n, out, &len);
            int valid = (id == KEY_ID_DEVICE_KEY && n <= KM_DEVICE_KEY_SIZE) ||
                        (id == KEY_ID_MODEL_KEY && n <= KM_MODEL_KEY_SIZE) ||
                        (id == KEY_ID_TA_CONFIG_ENABLE && n == TA_ENC_CONFIG_SIZE);
            assert((result == TEE_SUCCESS) == valid);
            assert(len == (valid ? n : 0));
            for (unsigned k = 0; k < sizeof(out); k++)
                assert(out[k] == (valid && k < n ? 0x73 : 0xa5));
        }
    }
    for (unsigned n = 0; n < sizeof(out); n++) {
        memset(out, 0xa5, sizeof(out));
        unsigned result = tee_otp_get_ta_enc_key(0, out, n);
        assert((result == TEE_SUCCESS) == (n <= KM_MODEL_KEY_SIZE));
        for (unsigned k = n; k < sizeof(out); k++) assert(out[k] == 0xa5);
    }
    assert(tee_otp_get_ta_enc_key(0, out, (size_t)UINT32_MAX + 1) == TEE_ERROR_BAD_PARAMETERS);
    struct tee_hw_unique_key huk;
    assert(tee_otp_get_hw_unique_key(&huk) == 0);
    assert(tee_otp_get_hw_unique_key(NULL) == TEE_ERROR_BAD_PARAMETERS);
    for (unsigned k = 0; k < sizeof(huk.data); k++) assert(huk.data[k] == 0x73);
    assert(boot_ta_type_init() == 0 && se_ta_enc_flag == 0x73737373);
    mapping_failed = true;
    assert(tee_otp_get_hw_unique_key(&huk) == TEE_ERROR_BAD_STATE);
    for (unsigned k = 0; k < sizeof(huk.data); k++) assert(huk.data[k] == 0);
    memset(out, 0xa5, sizeof(out));
    assert(tee_otp_get_ta_enc_key(0, out, KM_MODEL_KEY_SIZE) == TEE_ERROR_BAD_STATE);
    for (unsigned k = 0; k < sizeof(out); k++) assert(out[k] == (k < KM_MODEL_KEY_SIZE ? 0 : 0xa5));
    assert(boot_ta_type_init() == TEE_ERROR_BAD_STATE);
    assert(cix_get_key_info(KEY_ID_DEVICE_KEY, 1, out, NULL) == TEE_ERROR_BAD_PARAMETERS);
    len = 42;
    assert(cix_get_key_info(KEY_ID_DEVICE_KEY, 1, NULL, &len) == TEE_ERROR_BAD_PARAMETERS && len == 0);
    return 0;
}
'''
        self.compile_run(code, headers={'tee_api_types.h': TYPES},
                         flags=('-I', str(SOURCE / 'core/include')))

    def test_entropy_failure_and_short_read(self):
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <setjmp.h>
static jmp_buf failed;
static size_t produced;
static int status;
static int mbedtls_hardware_poll(void *p, unsigned char *b, size_t n, size_t *out) {
    (void)p; memset(b, 0x23, n); *out = produced; return status;
}
#define panic(...) longjmp(failed, 1)
#define abort() longjmp(failed, 1)
'''
        code += function('lib/libmbedtls/mbedtls/library/entropy.c', 'rand')
        code += r'''
int main(void) {
    for (status = 0; status < 2; status++) {
        for (produced = 0; produced <= sizeof(int) + 1; produced++) {
            if (!setjmp(failed)) {
                int value = rand();
                assert(!status && produced == sizeof(int));
                assert(value == 0x23232323);
            } else assert(status || produced != sizeof(int));
        }
    }
    return 0;
}
'''
        # Both the TEE core panic and user-TA abort paths must fail closed.
        self.compile_run(code)
        self.compile_run(code, flags=('-D__KERNEL__',))

    def hob_fixture(self):
        original = (SOURCE / 'core/arch/arm/include/kernel/stmm_sp.h').read_text()
        begin = original.index('struct stmm_flash_nvram_storage_info {')
        flash = original[begin:original.index('\n};', begin) + 3]
        headers = {
            'tee_api_types.h': TYPES,
            'tee_api_defines.h': ERRORS,
            'types_ext.h': '#pragma once\n#include <stdint.h>\ntypedef uintptr_t vaddr_t;\n',
            'trace.h': '#pragma once\n#define EMSG(...) ((void)0)\n',
            'util.h': UTIL,
            'smccc.h': UTIL,
            'kernel/stmm_sp.h': '#pragma once\n#include <tee_api_types.h>\n#include <tee_api_defines.h>\n#include <types_ext.h>\n' + flash,
        }
        return dict(headers=headers,
                    sources=(SOURCE / 'core/lib/libefi/hob.c',
                             SOURCE / 'core/arch/arm/kernel/stmm_hob.c'),
                    flags=('-I', str(SOURCE / 'core/lib/libefi/include'),
                           '-I', str(SOURCE / 'core/arch/arm/kernel'),
                           '-I', str(SOURCE / 'core/arch/arm/include')))

    def test_hob_bounds_and_cix_serialization(self):
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <efi/hob.h>
#include <tee_api_defines.h>
#include <ffa.h>
#include "stmm_hob.h"
static _Alignas(8) unsigned char area[65536];
int main(void) {
    uintptr_t base = (uintptr_t)area;
    struct efi_hob_handoff_info_table *h;
    struct stmm_flash_nvram_storage_info flash = {
        0x0123456789abcdef, 0x1020304050607080, 0xfedcba9876543210,
        0x11223344, 0x55667788, 0x99aabbcc
    };
    struct stmm_ffa_mem mem = {
        .sp_addr=base, .sp_size=sizeof(area), .image_addr=base,
        .image_region_size=4096, .heap_addr=base+4096, .heap_size=4096,
        .sec_buf_addr=base+8192, .sec_buf_size=16384,
        .ns_comm_buf_addr=base+32768, .ns_comm_buf_size=4096
    };
    struct stmm_ffa_init_regs regs = {0};
    memset(area, 0xa5, sizeof(area));
    assert(stmm_ffa_init(&mem, &flash, &regs) == TEE_SUCCESS);
    struct ffa_boot_info_header_1_1 *hdr = (void *)regs.a0;
    assert(hdr->signature == 0xffa && hdr->version == 0x10002);
    assert(hdr->desc_count == 1 && hdr->reserved == 0);
    struct ffa_boot_info_1_1 *desc = (void *)((char *)hdr + hdr->desc_offset);
    assert(desc->type == 1 && desc->flags == 1 && desc->reserved == 0);
    h = (void *)(uintptr_t)desc->contents;
    assert(h->efi_free_memory_top == base+8192+16384);
    unsigned char *cursor = (void *)h;
    unsigned count = 0, cix = 0;
    const unsigned char guid[] = {0xfc,0x67,0x81,0x4c,0x9d,0x5a,0x8e,0x46,
                                  0xa9,0x42,0x86,0x1f,0xb5,0x0a,0xb5,0x39};
    const unsigned char expected[] = {
        0xef,0xcd,0xab,0x89,0x67,0x45,0x23,0x01,
        0x80,0x70,0x60,0x50,0x40,0x30,0x20,0x10,
        0x10,0x32,0x54,0x76,0x98,0xba,0xdc,0xfe,
        0x44,0x33,0x22,0x11,0x88,0x77,0x66,0x55,0xcc,0xbb,0xaa,0x99};
    while (1) {
        struct efi_hob_generic_header *node = (void *)cursor;
        assert(!node->reserved && node->hob_length >= 8 && !(node->hob_length % 8));
        assert(cursor + node->hob_length <= (unsigned char *)h + desc->size);
        if (node->hob_type == EFI_HOB_TYPE_END_OF_HOB_LIST) break;
        if (node->hob_type == EFI_HOB_TYPE_GUID_EXTENSION && !memcmp(cursor+8,guid,16)) {
            assert(node->hob_length == 64);
            assert(!memcmp(cursor+24, expected, sizeof(expected)));
            assert(!memcmp(cursor+60, "\0\0\0\0", 4)); cix++;
        }
        cursor += node->hob_length; count++;
    }
    assert(count == 5 && cix == 1);
    assert(area[8192+16384] == 0xa5);
    h = efi_create_hob_list(base, sizeof(area), base+4096, 64);
    assert(h && h->efi_free_memory_bottom == h->efi_free_memory_top);
    assert(efi_create_fv_hob(h, base, 4096) == TEE_ERROR_OUT_OF_MEMORY);
    assert(!efi_create_hob_list(base, sizeof(area), base+4096, 63));
    assert(!efi_create_hob_list(base, sizeof(area), base+4097, 64));
    assert(!efi_create_hob_list(base, sizeof(area), base+65528, 64));
    assert(!efi_create_hob_list(UINTPTR_MAX-7, 16, UINTPTR_MAX-7, 64));
    assert(!efi_create_hob_list(base, sizeof(area), base+4096, SIZE_MAX));
    h = efi_create_hob_list(base, sizeof(area), base+4096, 128);
    TEE_UUID uuid = {0}; void *data = NULL;
    assert(efi_create_guid_hob(h, &uuid, UINT16_MAX, &data) != TEE_SUCCESS);
    assert(efi_create_guid_hob(h, &uuid, UINT16_MAX-24, &data) != TEE_SUCCESS);
    h->efi_free_memory_top = h->efi_free_memory_bottom-1;
    assert(efi_create_fv_hob(h, base, 4096) == TEE_ERROR_OUT_OF_MEMORY);
    for (unsigned n = 0; n < 128; n++) {
        mem.sec_buf_size = n;
        assert(stmm_ffa_init(&mem, &flash, &regs) != TEE_SUCCESS);
    }
    return 0;
}
'''
        self.compile_run(code, **self.hob_fixture())

    def test_known_legacy_images_reject_modern_boot_abi(self):
        spec = importlib.util.spec_from_file_location('stmm_hex', SOURCE / 'scripts/gen_stmm_hex.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        from unittest.mock import patch
        for digest in module.CIX_LEGACY_IMAGES:
            with patch.object(module.hashlib, 'sha256') as sha:
                sha.return_value.hexdigest.return_value = digest
                module.validate_boot_abi(b'payload', 10)
                with self.assertRaisesRegex(ValueError, 'requires CFG_STMM_FFA_VERSION=10'):
                    module.validate_boot_abi(b'payload', 12)

    def test_modern_memory_permission_calls(self):
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <ffa.h>
#include <tee_api_defines.h>
typedef uintptr_t vaddr_t;
typedef uint32_t TEE_Result;
struct user_mode_ctx { int unused; };
struct thread_svc_regs { uint64_t a[8]; };
#define SVC_REGS_A0(r) ((r)->a[0])
#define SVC_REGS_A1(r) ((r)->a[1])
#define SVC_REGS_A2(r) ((r)->a[2])
#define SVC_REGS_A3(r) ((r)->a[3])
#define SVC_REGS_A4(r) ((r)->a[4])
#define SVC_REGS_A5(r) ((r)->a[5])
#define SVC_REGS_A6(r) ((r)->a[6])
#define SVC_REGS_A7(r) ((r)->a[7])
#define SMALL_PAGE_SIZE 4096U
#define SMALL_PAGE_MASK 4095U
'''
        attrs = (SOURCE / 'core/include/mm/tee_mmu_types.h').read_text()
        for line in attrs.splitlines():
            if line.startswith('#define TEE_MATTR_') and line.split()[1] in {
                    'TEE_MATTR_UR', 'TEE_MATTR_UW', 'TEE_MATTR_UX', 'TEE_MATTR_URW'}:
                code += line + '\n'
        code += r'''
static unsigned calls, saved_prot;
static uint16_t queried_prot;
static int fail_vm;
static TEE_Result vm_get_prot(struct user_mode_ctx *c, vaddr_t va, size_t size, uint16_t *p) {
    (void)c; assert(va && size == SMALL_PAGE_SIZE); calls++; *p=queried_prot; return fail_vm;
}
static TEE_Result vm_set_prot(struct user_mode_ctx *c, vaddr_t va, size_t size, uint32_t p) {
    (void)c; assert(va && size); calls++; saved_prot=p; return fail_vm;
}
'''
        for name in ('spm_eret_error', 'spm_handle_get_mem_attr', 'spm_handle_set_mem_attr'):
            code += function('core/arch/arm/kernel/stmm_sp.c', name) + '\n'
        code += r'''
int main(void) {
    struct user_mode_ctx ctx = {0};
    struct thread_svc_regs r;
    for (unsigned perm=0; perm<16; perm++) {
        r=(struct thread_svc_regs){ .a={0,4096,2,perm} }; calls=0;
        spm_handle_set_mem_attr(&ctx,&r);
        int valid=perm<8 && (perm&3)!=2;
        assert(calls == (unsigned)valid);
        assert(r.a[0] == (valid ? FFA_SUCCESS_32 : FFA_ERROR));
        if (!valid) { assert((int32_t)r.a[2] == FFA_INVALID_PARAMETERS); continue; }
        queried_prot=saved_prot;
        r=(struct thread_svc_regs){ .a={0,4096} };
        spm_handle_get_mem_attr(&ctx,&r);
        assert(r.a[0] == FFA_SUCCESS_32 && r.a[2] == perm);
        assert(!r.a[1] && !r.a[3] && !r.a[7]);
    }
    const uint64_t bad[][3] = {
        {0,1,1},{4097,1,1},{4096,0,1},{4096,1ULL<<32,1},
        {4096,(1ULL<<32)+1,1},{4096,1,(1ULL<<32)+1}
    };
    for (unsigned i=0; i<sizeof(bad)/sizeof(*bad); i++) {
        r=(struct thread_svc_regs){.a={0,bad[i][0],bad[i][1],bad[i][2]}}; calls=0;
        spm_handle_set_mem_attr(&ctx,&r);
        assert(!calls && r.a[0] == FFA_ERROR && (int32_t)r.a[2] == FFA_INVALID_PARAMETERS);
    }
    fail_vm=1;
    r=(struct thread_svc_regs){.a={0,4096,1,1}};
    spm_handle_set_mem_attr(&ctx,&r);
    assert(r.a[0] == FFA_ERROR && (int32_t)r.a[2] == FFA_DENIED);
    r=(struct thread_svc_regs){.a={0,4096}};
    spm_handle_get_mem_attr(&ctx,&r);
    assert(r.a[0] == FFA_ERROR && (int32_t)r.a[2] == FFA_INVALID_PARAMETERS);
    return 0;
}
'''
        self.compile_run(code, headers={'smccc.h': UTIL, 'tee_api_defines.h': ERRORS},
                         flags=('-I', str(SOURCE / 'core/arch/arm/include')))


TYPES = '''#pragma once
#include <stdint.h>
#include <stddef.h>
typedef uint32_t TEE_Result;
typedef struct { uint32_t a; uint16_t b,c; uint8_t d[8]; } TEE_UUID;
'''
ERRORS = '''#pragma once
#define TEE_SUCCESS 0
#define TEE_ERROR_OUT_OF_MEMORY 0xffff000cU
#define TEE_ERROR_BAD_PARAMETERS 0xffff0006U
#define TEE_ERROR_NO_DATA 0xffff000bU
#define TEE_ERROR_GENERIC 0xffff0000U
'''
UTIL = '''#pragma once
#include <stdint.h>
#define U(x) x##U
#define BIT(n) (1U << (n))
#define ROUNDUP(x,a) (((x)+(a)-1)&~((a)-1))
#define ADD_OVERFLOW(a,b,r) __builtin_add_overflow(a,b,r)
#define MUL_OVERFLOW(a,b,r) __builtin_mul_overflow(a,b,r)
#define GENMASK_32(h,l) ((UINT32_MAX >> (31-(h))) & (UINT32_MAX << (l)))
'''


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--tfa-source', type=Path, help='test the selected CIX xSPI sources')
    args, remaining = parser.parse_known_args()
    SOURCE = args.source.resolve()
    TFA_SOURCE = args.tfa_source
    # Discovery skips this suite; explicit invocation selects its source tree.
    ComponentTests.__unittest_skip__ = False
    unittest.main(argv=[__file__, *remaining])
