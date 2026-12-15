"""Sky1 PCI resource contracts for the normalized iasl -db disassembly."""
import re
import struct
from dataclasses import dataclass


# CPU address, exclusive end, first bus, last generic bus, last Cadence bus.
ROOTS = (
    (0x60000000, 0x80000000, 0xc0, 0xff, 0xff),
    (0x50000000, 0x60000000, 0x90, 0xaf, 0xaf),
    (0x40000000, 0x50000000, 0x60, 0x7f, 0x8f),
    (0x38000000, 0x40000000, 0x30, 0x4f, 0x5f),
    (0x30000000, 0x38000000, 0x00, 0x1f, 0x2f),
)
MIB = 1 << 20
HIGH_SIZE = 1 << 34
BUFFER = r'Buffer\((\d+)\)\{([0-9,]+)\}'


@dataclass(frozen=True, order=True)
class Window:
    kind: str
    pci: int
    cpu: int
    length: int


def resource_buffer(body):
    """Read only the returned _CRS. A nested child's buffer cannot satisfy it."""
    patterns = (r'Name\(_CRS,' + BUFFER + r'\)',
                r'Method\(_CRS,0,Serialized\)\{Return\(' + BUFFER + r'\)\}',
                r'Method\(_CRS,0,Serialized\)\{Name\(RBUF,' + BUFFER + r'\)Return\(RBUF\)\}')
    matches = [m for pattern in patterns for m in re.findall(pattern, body.split('Device(')[0])]
    if len(matches) != 1:
        raise ValueError('missing, dynamic or duplicate _CRS')
    length, values = matches[0]
    raw = bytes(map(int, values.rstrip(',').split(',')))
    if len(raw) != int(length):
        raise ValueError('resource buffer length')
    return raw


def decode(raw):
    windows, fixed = [], []
    while raw != b'\x79\0':
        if len(raw) < 3:
            raise ValueError('missing resource end tag')
        tag, length = struct.unpack_from('<BH', raw)
        data, raw = raw[3:3 + length], raw[3 + length:]
        if len(data) != length:
            raise ValueError('short resource')
        if tag == 0x86 and length == 9 and data[0] == 1:
            fixed.append(struct.unpack_from('<II', data, 1))
        elif tag in (0x89, 0x8c, 0x91):  # Interrupt, GPIO and pin configuration
            continue
        elif tag in (0x88, 0x87, 0x8a):
            fmt = '<BBB5' + {0x88: 'H', 0x87: 'I', 0x8a: 'Q'}[tag]
            if length != struct.calcsize(fmt):
                raise ValueError('unexpected address descriptor size')
            kind, general, flags, gran, lo, hi, tra, size = struct.unpack(fmt, data)
            name = {(0x88, 2, 0): 'bus', (0x87, 1, 3): 'io',
                    (0x87, 0, 3): 'mem32', (0x8a, 0, 3): 'mem64'}.get((tag, kind, flags))
            if not name or general != 12 or gran or not size or lo + size - 1 != hi:
                raise ValueError('producer type, bounds, flags or length')
            windows.append(Window(name, lo, lo + tra, size))
        else:
            raise ValueError(f'unexpected root resource {tag:#x}')
    return sorted(windows), fixed


def expected(index, model):
    base, end, first, last, prc_last = ROOTS[index]
    high = (6 - index) * HIGH_SIZE
    if model == 'cadence':
        last = prc_last
        if index == 0:
            end = 0x70000000  # Inherited PRC0 policy. No corresponding generic limit.
    result = [Window('bus', first, first, last - first + 1),
              Window('mem64', high, high, HIGH_SIZE)]
    if model in ('cadence', 'translated'):
        cpu = base + MIB
        result.append(Window('io', cpu if model == 'cadence' else 0, cpu, MIB))
        base += 2 * MIB
    elif model != 'memory':
        raise ValueError('unknown PCI model')
    return sorted(result + [Window('mem32', base, base, end - base)])


def check_resources(body, index, model):
    actual, fixed = decode(resource_buffer(body))
    wanted = expected(index, model)
    if actual != wanted:
        raise ValueError(f'{model} windows {actual}, expected {wanted}')
    base, _, first, _, last = ROOTS[index]
    if model == 'cadence':
        ecam = 0x20000000 + first * MIB
        if (len(fixed) != 4 or fixed[2:] != [(ecam, (64 if index == 0 else 48) * MIB), (base, MIB)]
                or re.findall(r'"bus-range",Package\(2\)\{(\d+),(\d+)\}', body) != [(str(first), str(last))]):
            raise ValueError('Cadence ECAM, message region or bus-range')
    elif fixed:
        raise ValueError('unexpected fixed memory on generic root')


def status(body, index, alternate):
    """Recognise the complete predicates used by the supported AML producers."""
    link = f'If(GETV({13 + index})){{Return(15)}}'
    modes = {'Return(0)': 'off', link + 'Else{Return(0)}': 'link',
             'If(1){If((PCDM==' + str(int(alternate)) + ')){' + link + '}}Else' + link + 'Return(0)': 'pcdm'}
    for expression, mode in modes.items():
        if ('Method(_STA,0,Serialized){' + expression + '}') in body.split('Device(')[0]:
            return mode
    raise ValueError('unrecognised _STA or wrong link selector')


def active(modes, links, pcdm, *, sky1_mcfg=True):
    """40070 suppresses all PRCs when any generic root is usable on this MCFG."""
    result = {name for name, mode in modes.items()
              if mode != 'off' and links & (1 << int(name[-1]))
              and (mode == 'link' or pcdm == int(name.startswith('PRC')))}
    generic = {name for name in result if name.startswith('PCI')}
    return generic if sky1_mcfg and generic else result


def check_roots(text, device, board, family, native, translated):
    modes = {}
    if native and re.findall(r'Name \(PCDM, (\d+)\)', text) != ['0']:
        raise ValueError('missing or unexpected PCDM default')
    for alt, prefix, hid in ((False, 'PCI', 'PNP0A08'), (True, 'PRC', 'CIXH2020')):
        for index, (_, _, bus, _, _) in enumerate(ROOTS):
            name = prefix + str(index)
            body = device(text, name)
            identity = [f'Name(_HID,"{hid}")', 'Name(_SEG,0)', f'Name(_BBN,{bus})', f'Name(_UID,{index})']
            if not all(field in body for field in identity):
                raise ValueError(f'{name}: incorrect root identity')
            try:
                modes[name] = status(body, index, alt)
                check_resources(body, index, 'cadence' if alt else 'translated' if translated else 'memory')
            except ValueError as exc:
                raise ValueError(f'{name}: {exc}') from exc
            want = 'pcdm' if native else 'link' if not alt or (board, family) == ('o6n', '1.2') else 'off'
            if modes[name] != want:
                raise ValueError(f'{name}: unexpected _STA policy')
    for pcdm in (0, 1):
        prefix = 'PRC' if native and pcdm else 'PCI'
        for mask in range(32):
            wanted = {prefix + str(i) for i in range(5) if mask & (1 << i)}
            if active(modes, mask, pcdm) != wanted:
                raise ValueError(f'PCI root selection PCDM={pcdm} links={mask:#x}')
