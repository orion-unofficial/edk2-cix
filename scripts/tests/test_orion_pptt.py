#!/usr/bin/env python3
"""Exercise the Orion dynamic PPTT and RAW MPAM installer together."""
import os
from pathlib import Path
import re
import struct
import unittest
import uuid

from reconstruction_common import active_unofficial_source_ref, unofficial_source_ref
from tests.test_firmware_acpi_runtime import ROOT, repo_source, preprocess
from tests.test_firmware_update_safety import PRELUDE, function, run_c

PLAT = 'edk2-platforms/Platform/CIX/Sky1/'
PPTT = 'src/' + PLAT + 'Library/Acpi/CIX/AcpiPpttLibCIX/'
MANAGER = 'src/' + PLAT + 'Drivers/DynamicTableManagerDxe/'
TABLES = PLAT + 'Drivers/AcpiSocTables/'
HEADERS = 'src/edk2/MdePkg/Include/IndustryStandard/'
PCD = 'gCixTokenSpaceGuid.PcdCustomFirmwareFixesEnable'


def between(text, start, end):
    offset = text.index(start)
    return text[offset:text.index(end, offset)]


def selected_ref(version, edk2):
    if os.environ.get('SOURCE_TEST_REF') or os.environ.get('SOURCE_TEST_ROOT'):
        return None
    return (active_unofficial_source_ref(ROOT, version, edk2)
            or unofficial_source_ref(ROOT, version, edk2))


def harness(read, has_mpam):
    """Compile the selected generator, request, ACPI structures, MPAM and DXE call site."""
    acpi63 = read(HEADERS + 'Acpi63.h')
    acpi64 = read(HEADERS + 'Acpi64.h')
    manager = read(MANAGER + 'DynamicTableManagerDxe.c')
    generator = read(PPTT + 'PpttGenerator.c')
    config = read('custom/overlay/' + PLAT + 'Drivers/ConfigurationManagerDxe/ConfigurationManager.c')
    table = fv = ''
    if has_mpam:
        path = 'custom/overlay/' + TABLES
        guid = re.search(r'FILE_GUID\s*=\s*([0-9A-Fa-f-]+)', read(path + 'AcpiMpamTables.inf'))[1]
        expected = ','.join(map(str, uuid.UUID(guid).bytes_le))
        mpam = read(path + 'Mpam.aslc')
        header = read(path + 'MpamCompat.h' if 'MpamCompat.h' in mpam else HEADERS + 'Mpam.h')
        table = header[header.index('/// MPAM Revision'):] + '\n' + re.sub(r'^#include.*$', '', mpam, flags=re.M)
        fv = (f'#if FIXES\nstatic const UINT8 expected_guid[] = {{{expected}}};\n' + FV + '\n#endif\n'
              + between(manager, '#if FixedPcdGetBool (PcdCustomFirmwareFixesEnable)',
                        '/** A helper function to build and install a single'))
    return '\n'.join((
        PRELUDE, STUBS, f'#define HAS_MPAM {int(has_mpam)}',
        '#pragma pack(1)',
        between(acpi63, 'typedef struct {\n  EFI_ACPI_DESCRIPTION_HEADER    Header;\n}'
                ' EFI_ACPI_6_3_PROCESSOR_PROPERTIES_TOPOLOGY_TABLE_HEADER',
                '#define EFI_ACPI_6_3_PPTT_CACHE_SIZE_INVALID'),
        between(acpi64, '#define EFI_ACPI_6_4_PROCESSOR_PROPERTIES_TOPOLOGY_TABLE_REVISION',
                '} EFI_ACPI_6_4_PPTT_STRUCTURE_CACHE;') + '} EFI_ACPI_6_4_PPTT_STRUCTURE_CACHE;',
        '#pragma pack()',
        read(PPTT + 'PpttGenerator.h'),
        table,
        'static CM_STD_OBJ_ACPI_TABLE_INFO request =',
        between(config, '// PPTT Table', '\n  },') + ';',
        between(generator, 'STATIC\nUINT32\nGetClusterValidCoreNum', '/**\n  Register the Generator'),
        fv,
        function(manager, 'BuildAndInstallSingleAcpiTable'), CHECKS))


STUBS = r'''
enum {OK,FAIL_PPTT,MISSING,TRUNCATED,WRONG_CACHE,WRONG_MSC,FAIL_MPAM};
static int fault;
static unsigned installed,reads;
#define CONST const
#define SIGNATURE_32(a,b,c,d) ((a)|((b)<<8)|((c)<<16)|((d)<<24))
#define ASSERT assert
#define ZeroMem(p,n) memset(p,0,n)
#define FixedPcdGetBool(name) _PCD_VALUE_##name
#define _PCD_VALUE_PcdCustomFirmwareFixesEnable FIXES
#define EFI_COMPROMISED_DATA 0x8000000000000021ULL
#define EFI_ACPI_RESERVED_BYTE 0
#define SIZE_32KB 32768
#define SIZE_64KB 65536
#define SIZE_512KB 524288
#define SIZE_1MB 1048576
#define CM_NULL_TOKEN 0
#define EFI_ACPI_OEM_TABLE_ID 1
#define EFI_ACPI_OEM_REVISION 1
#define EFI_ACPI_CREATOR_ID 1
#define EFI_ACPI_CREATOR_REVISION 1
#define CREATE_STD_ACPI_TABLE_GEN_ID(x) x
#define EStdAcpiTableIdPptt 7
#define DUMP_ACPI_TABLE_HEADER(h)
#define EFI_ACPI_6_3_PROCESSOR_PROPERTIES_TOPOLOGY_TABLE_STRUCTURE_SIGNATURE 0x54545050
#define EFI_ACPI_6_4_PROCESSOR_PROPERTIES_TOPOLOGY_TABLE_STRUCTURE_SIGNATURE 0x54545050
#define EFI_ACPI_MEMORY_SYSTEM_RESOURCE_PARTITIONING_AND_MONITORING_TABLE_SIGNATURE 0x4d41504d
#define ARM_ACPI_HEADER(sig,type,rev) {sig,sizeof(type),rev,{0}}
#pragma pack(1)
typedef struct { UINT32 Signature,Length; UINT8 Revision,other[27]; } EFI_ACPI_DESCRIPTION_HEADER;
#pragma pack()
typedef struct { UINT32 Coreid,Uid,Enable; } CIX_CPU_CORE;
typedef struct { UINT32 CoreNumber,Uid; CIX_CPU_CORE *Core; } CIX_CLUSTER_TOPO;
typedef struct { UINT32 ClusterNumber; CIX_CLUSTER_TOPO *ClusterTopo; } CM_CIX_CPU_TOPO_INFO;
typedef struct { UINT32 AcpiTableSignature,AcpiTableRevision,TableGeneratorId;
                 void *table; UINT32 oem,revision; } CM_STD_OBJ_ACPI_TABLE_INFO;
typedef int EDKII_CONFIGURATION_MANAGER_PROTOCOL, EDKII_DYNAMIC_TABLE_FACTORY_PROTOCOL;
typedef struct gen ACPI_TABLE_GENERATOR;
typedef EFI_STATUS (*build_fn)(const ACPI_TABLE_GENERATOR *,const CM_STD_OBJ_ACPI_TABLE_INFO *,
                               const EDKII_CONFIGURATION_MANAGER_PROTOCOL *,EFI_ACPI_DESCRIPTION_HEADER **);
struct gen {
    UINT32 GeneratorID; const wchar_t *desc; UINT32 AcpiTableSignature,AcpiTableRevision,
    MinAcpiTableRevision,creator,revision; build_fn BuildAcpiTable,FreeTableResources;
    void *build_ex,*free_ex;
};
typedef struct protocol {
    EFI_STATUS (*InstallAcpiTable)(struct protocol *,void *,UINTN,UINTN *);
} EFI_ACPI_TABLE_PROTOCOL;
static CIX_CPU_CORE cores[]={{10,0,1},{11,1,1},{0,2,1},{1,3,1},{2,4,1},{3,5,1},
                             {4,6,1},{5,7,1},{6,8,1},{7,9,1},{8,10,1},{9,11,1}};
static CIX_CLUSTER_TOPO clusters[]={{2,1,cores},{4,2,cores+2},{2,3,cores+6},{2,4,cores+8},{2,5,cores+10}};
static CM_CIX_CPU_TOPO_INFO topology={ARRAY_SIZE(clusters),clusters};
static EFI_STATUS GetECixObjCpuTopoInfo(const int *cfg,int token,CM_CIX_CPU_TOPO_INFO **top,UINT32 *count) {
    *top=&topology; *count=1; return EFI_SUCCESS;
}
static EFI_STATUS AddAcpiHeader(const int *cfg,const ACPI_TABLE_GENERATOR *gen,
        EFI_ACPI_DESCRIPTION_HEADER *h,const CM_STD_OBJ_ACPI_TABLE_INFO *info,UINT32 size) {
    h->Signature=info->AcpiTableSignature; h->Length=size; h->Revision=info->AcpiTableRevision;
    return EFI_SUCCESS;
}
'''

FV = r'''
#define EFI_SECTION_RAW 0x19
typedef struct { UINT32 a; UINT16 b,c; UINT8 d[8]; } EFI_GUID;
static int IsZeroBuffer(const UINT8 *p,UINTN n) {
    while(n) if(p[--n]) return 0;
    return 1;
}
static EFI_STATUS GetSectionFromFv(const EFI_GUID *guid,int type,int instance,void **buf,UINTN *size) {
    assert(installed==1 && ++reads==1 && type==EFI_SECTION_RAW && instance==0);
    assert(!memcmp(guid,expected_guid,sizeof(*guid)));
    if(fault==MISSING) return EFI_NOT_FOUND;
    *size=fault==TRUNCATED ? 12:544;
    SKY1_MPAM_TABLE *m=*buf=allocate(*size);
    memcpy(*buf,&Mpam,MIN(*size,sizeof(Mpam)));
    if(fault==WRONG_CACHE) m->Resource.Locator.CacheLocator.CacheReference++;
    if(fault==WRONG_MSC) m->Msc.BaseAddress++;
    return EFI_SUCCESS;
}
'''

CHECKS = r'''
typedef EFI_ACPI_6_3_PPTT_STRUCTURE_PROCESSOR Proc;
typedef EFI_ACPI_6_4_PPTT_STRUCTURE_CACHE Cache;
static EFI_ACPI_DESCRIPTION_HEADER *base;
#include <stdio.h>
static unsigned end;
static int capture;
static Cache *cache(UINT32 offset,UINT32 size,UINT32 sets,UINT8 ways,UINT8 type,UINT32 id) {
    assert(offset==end && offset+sizeof(Cache)<=base->Length); end+=sizeof(Cache);
    Cache *c=(Cache *)((UINT8 *)base+offset);
    assert(c->Type==1 && c->Length==28 && c->Attributes.CacheType==type);
    assert(c->Flags.CacheIdValid==!!id && c->CacheId==id && c->Size==size && c->NumberOfSets==sets);
    assert(c->Associativity==ways && c->LineSize==64 && c->Flags.WritePolicyValid==(type!=1));
    return c;
}
static Proc *node(UINT32 *at,UINT32 owner,UINT32 uid,UINT32 n,int leaf) {
    assert(*at+sizeof(Proc)<=base->Length);
    Proc *p=(Proc *)((UINT8 *)base+*at);
    assert(p->Type==0 && p->Length==20+n*4 && p->NumberOfPrivateResources==n);
    assert(p->Parent==owner && p->AcpiProcessorId==uid && p->Flags.NodeIsALeaf==leaf);
    assert(p->Flags.PhysicalPackage==(owner==0) && p->Flags.AcpiProcessorIdValid==(!FIXES||leaf));
    *at+=p->Length;
    return p;
}
static EFI_STATUS install(EFI_ACPI_TABLE_PROTOCOL *proto,void *bytes,UINTN len,UINTN *key) {
    base=bytes;
    assert(len==base->Length);
    if(capture) {
        for(UINTN i=0;i<len;i++) printf("%02x", ((UINT8 *)bytes)[i]);
        putchar('\n');
    }
    if(installed++) {
#if HAS_MPAM
        assert(FIXES && installed==2 && len==132 && !memcmp(bytes,&Mpam,len));
#else
        assert(0);
#endif
        return fault==FAIL_MPAM ? EFI_DEVICE_ERROR:EFI_SUCCESS;
    }
    assert(base->Signature==0x54545050 && base->Revision==2+FIXES);
    if(fault==FAIL_PPTT) return EFI_DEVICE_ERROR;
    UINT32 pos=36;
    Proc *socket=node(&pos,0,0,FIXES,0);
    if(FIXES) {
        end=*(UINT32 *)(socket+1);
        assert(!cache(end,12*SIZE_1MB,16384,12,2,1)->NextLevelOfCache);
    }
    for(UINT32 i=0;i<ARRAY_SIZE(clusters);i++) {
        CIX_CLUSTER_TOPO *cl=&clusters[i];
        UINT32 owner=0;
        for(UINT32 j=0;j<cl->CoreNumber;j++) {
            CIX_CPU_CORE *core=&cl->Core[j];
            if(!core->Enable) continue;
            if(!owner) { owner=pos; node(&pos,36,cl->Uid,0,0); }
            Proc *p=node(&pos,owner,core->Uid,2*FIXES,1);
            if(!FIXES) continue;
            UINT32 *res=(UINT32 *)(p+1), l2=0, size=SIZE_32KB;
            if(core->Coreid>=4) {
                l2=end; size=SIZE_64KB;
                assert(!cache(end,SIZE_512KB,1024,8,2,0)->NextLevelOfCache);
            }
            for(UINT8 type=0;type<2;type++)
                assert(cache(res[type],size,size/256,4,type,0)->NextLevelOfCache==l2);
        }
    }
    assert(FIXES ? (pos==*(UINT32 *)(socket+1) && end==len) : pos==len);
    return EFI_SUCCESS;
}
static void check(EFI_STATUS expected,unsigned count,unsigned fv) {
    EFI_ACPI_TABLE_PROTOCOL proto={install};
    installed=reads=0;
    int cfg=0;
    EFI_STATUS rc=BuildAndInstallSingleAcpiTable(NULL,&cfg,&PpttGenerator,&proto,&request);
    assert(rc==expected && installed==count && reads==fv && !outstanding);
}
int main(void) {
    assert(request.AcpiTableRevision==2+FIXES && PpttGenerator.AcpiTableRevision==2+FIXES &&
           PpttGenerator.MinAcpiTableRevision==2+FIXES);
    for(unsigned mask=1;mask<4096;mask++) {
        for(unsigned cpu=0;cpu<12;cpu++) cores[cpu].Enable=(mask>>cpu)&1;
        capture=FIXES && mask==4095;
        check(EFI_SUCCESS,1+FIXES*HAS_MPAM,FIXES*HAS_MPAM);
        capture=0;
    }
    if(!HAS_MPAM) return 0;
    request.AcpiTableRevision=3-FIXES;
    check(EFI_INVALID_PARAMETER,0,0);
    request.AcpiTableRevision=2+FIXES;
    fail_allocation=allocation_attempts+1;
    check(EFI_OUT_OF_RESOURCES,0,0);
    fault=FAIL_PPTT; check(EFI_DEVICE_ERROR,1,0);
    if(FIXES) {
        fault=MISSING; check(EFI_NOT_FOUND,1,1);
        for(fault=TRUNCATED;fault<=WRONG_MSC;fault++) check(EFI_COMPROMISED_DATA,1,1);
        fault=FAIL_MPAM; check(EFI_DEVICE_ERROR,2,1);
        memset(cores,0,sizeof(cores));
        check(EFI_NOT_FOUND,0,0);
    }
    return 0;
}
'''


class OrionPpttTests(unittest.TestCase):
    def cache_map(self, table):
        """Compare by CPU membership and geometry, independent of PPTT offsets."""
        self.assertEqual(table[:4], b'PPTT')
        self.assertEqual(struct.unpack_from('<IB', table, 4), (len(table), 3))
        nodes, caches = {}, {}
        offset = 36
        while offset < len(table):
            self.assertGreaterEqual(len(table) - offset, 8)
            kind, length, reserved, flags = struct.unpack_from('<BBHI', table, offset)
            self.assertEqual(reserved, 0)
            self.assertLessEqual(offset + length, len(table))
            if kind == 0:
                self.assertGreaterEqual(length, 20)
                parent, uid, count = struct.unpack_from('<III', table, offset + 8)
                self.assertEqual(length, 20 + 4 * count)
                refs = struct.unpack_from(f'<{count}I', table, offset + 20)
                nodes[offset] = flags, parent, uid, refs
            else:
                self.assertEqual((kind, length), (1, 28))
                nxt, size, sets, ways, attr, line, cid = struct.unpack_from('<IIIBBHI', table, offset + 8)
                if (attr >> 2) & 3 == 1:
                    self.assertFalse(flags & (1 << 5), f'Instruction cache at {offset:#x} declares a write policy')
                caches[offset] = nxt, (flags, size, sets, ways, attr, line, cid)
            offset += length
        self.assertEqual(offset, len(table))
        socket, = [pos for pos, (flags, parent, _, _) in nodes.items() if flags & 1 and not parent]
        groups = {}
        users = {pos: set() for pos in caches}
        for flags, parent, uid, refs in nodes.values():
            if not flags & 8:
                continue
            self.assertEqual(flags & 7, 2)  # Valid processor ID, no SMT or package flag.
            self.assertIn(parent, nodes)
            self.assertEqual(nodes[parent][1], socket)
            groups.setdefault(parent, []).append(uid)
            self.assertEqual(len(refs), 2)
            # Firmware attaches the DSU to the socket. The kernel links both
            # private chains to the same DSU instead. Walk both representations.
            for ref in refs:
                path = []
                for start in (ref, *nodes[parent][3], *nodes[socket][3]):
                    pos = start
                    while pos:
                        self.assertIn(pos, caches)
                        self.assertNotIn(pos, path)
                        path.append(pos)
                        users[pos].add((uid, len(path)))
                        pos = caches[pos][0]
                self.assertTrue(path)
                self.assertEqual(caches[path[-1]][1][-1], 1)
        self.assertEqual(sorted(uid for group in groups.values() for uid in group), list(range(12)))
        self.assertEqual(len(nodes), 1 + len(groups) + 12)
        self.assertTrue(all(users.values()))
        return (sorted(sorted(group) for group in groups.values()),
                sorted((sorted(users[pos]), attrs) for pos, (_, attrs) in caches.items()))

    def compare_kernel_tables(self, native, mpam):
        def load(path, signature, revision):
            data = Path(path).read_bytes()
            self.assertEqual(data[:4], signature)
            self.assertEqual(struct.unpack_from('<IB', data, 4), (len(data), revision))
            self.assertEqual(sum(data) % 256, 0, path)
            return data

        pptt_path = os.environ.get('KERNEL_ACPI_PPTT')
        mpam_path = os.environ.get('KERNEL_ACPI_MPAM')
        if mpam_path:
            self.assertTrue(pptt_path, 'Compare MPAM with its paired PPTT')
            self.assertEqual(load(mpam_path, b'MPAM', 2)[36:], mpam[36:])
        if pptt_path:
            self.assertEqual(self.cache_map(load(pptt_path, b'PPTT', 3)), native)

    def test_native_cpu_tables(self):
        if os.environ.get('KERNEL_ACPI_PPTT') or os.environ.get('KERNEL_ACPI_MPAM'):
            self.assertTrue(selected_ref('1.2.4', 'edk2-stable202611'),
                            'Unset SOURCE_TEST_REF and SOURCE_TEST_ROOT for the paired firmware comparison')
        reference = reference_mpam = None
        for version, edk2 in (('1.2.4', '202611'), ('1.3.3', '202611'),
                              ('1.2.4', '202208'), ('1.3.3', '202208'), ('1.2.1', '202611')):
            ref = selected_ref(version, 'edk2-stable' + edk2)
            with self.subTest(ref=ref):
                def read(path):
                    return repo_source(path, ref=ref)

                dsc = read('custom/overlay/' + PLAT + 'Sky1Common.dsc.inc')
                fdf = read('custom/overlay/' + PLAT + 'Sky1Common.fdf.inc')
                has_mpam = 'AcpiMpamTables.inf' in dsc
                if ref:
                    self.assertEqual(has_mpam, version != '1.2.1')
                self.assertEqual('AcpiMpamTables.inf' in fdf, has_mpam)
                infs = [PPTT + 'AcpiPpttLibCIX.inf']
                if has_mpam:
                    for content in (dsc, fdf):
                        self.assertRegex(content, r'!if \$\(ENABLE_FIRMWARE_FIXES\) == TRUE\s+'
                                         r'[^\n]*AcpiMpamTables\.inf\s+!endif')
                    infs.append(MANAGER + 'DynamicTableManagerDxe.inf')
                self.assertIn('AcpiPpttLibCIX/AcpiPpttLibCIX.inf', dsc)
                for inf in infs:
                    self.assertIn(PCD, read(inf).split('[FixedPcd]')[1])
                body = harness(read, has_mpam)
                for fixes in (0, 1):
                    with self.subTest(fixes=fixes):
                        output = run_c(self, f'#define FIXES {fixes}\n' + body)
                        if fixes:
                            pptt, *other = map(bytes.fromhex, output.splitlines())
                            topology = self.cache_map(pptt)
                            if reference is None:
                                reference = topology
                            self.assertEqual(topology, reference)
                            if has_mpam:
                                mpam, = other
                                # The sole cache resource's locator must name the shared PPTT Cache ID.
                                self.assertEqual(struct.unpack_from('<Q', mpam, 116)[0], 1)
                                if reference_mpam is None:
                                    reference_mpam = mpam[36:]
                                self.assertEqual(mpam[36:], reference_mpam)
                                if version == '1.2.4' and edk2 == '202611':
                                    self.compare_kernel_tables(topology, mpam)
                            else:
                                self.assertEqual(other, [])
            if not ref:
                break

    def test_spi_tpm_selection(self):
        def read(path):
            return repo_source(path, ref=ref)

        ref = selected_ref('1.2.4', 'edk2-stable202611')
        dsdt = read('custom/overlay/' + TABLES + 'Dsdt.asl')
        if not ref and 'Dsdt-Dtpm.asl' not in dsdt:
            return
        dsc = read('custom/overlay/' + PLAT + 'Sky1Common.dsc.inc')
        self.assertIn('gCixPlatformTokenSpaceGuid.PcdDTPMSupport|$(DTPM_SUPPORT)', dsc)
        for overlay in ('overlay', 'overlay-experimental-uefi-settings'):
            inf = read(f'custom/{overlay}/' + TABLES + 'AcpiSocTables.inf')
            self.assertIn('gCixPlatformTokenSpaceGuid.PcdDTPMSupport', inf.split('[FixedPcd]')[1])
        self.assertIn('MSFT0101', read('custom/overlay/' + TABLES + 'Dsdt-Dtpm.asl'))
        for fixes in (0, 1):
            for dtpm in (0, 1):
                defines = ('#define FixedPcdGetBool(name) _PCD_VALUE_##name\n'
                           f'#define _PCD_VALUE_PcdCustomFirmwareFixesEnable {fixes}\n'
                           f'#define _PCD_VALUE_PcdDTPMSupport {dtpm}\n')
                self.assertEqual('Dsdt-Dtpm.asl' in preprocess(defines + dsdt, fixes),
                                 not fixes or bool(dtpm))


if __name__ == '__main__':
    unittest.main()
