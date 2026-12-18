"""Identify and extract the actual DXE handoff functions carried by a lift."""

from ctypes import CDLL, CFUNCTYPE, c_int, c_uint64
from hashlib import sha256
from pathlib import Path
from subprocess import run

NOTIFY = CFUNCTYPE(c_uint64, c_int)


# Hash the complete functions with LF endings. Unrelated changes elsewhere
# in Page.c or DxeMain.c do not establish or invalidate event support.
EXIT = {
    "e72aebf010ad494b262e1804249246557735b90c641d6fb61d328676bb5ea238": "final-only",
    "e6d9957cfe119bb5859ccc94740c50cf847ffd6c10cc840364bb83f27d6db762": "every-attempt",
    "7541cf964f3a6056cdadfa00e50e545d194b94ae0e5dfadc1ee72391eb9707ee": "first-attempt",
}
FUNCTIONS = {
    "CoreNotifyEvent": ("Event/Event.c", "VOID", {
        "8cc8704cb0bad2b6517990b6f9843ddbc803705d0b8c14f8a44f346becf4ef46"}),
    "CoreNotifySignalList": ("Event/Event.c", "VOID", {
        "56f182fc93d88a8f05a63517122471446a854d9df43eafe81bfb5b06854fbbee"}),
    "CoreDispatchEventNotifies": ("Event/Event.c", "VOID", {
        "cc0b44bcbc353e114da5ac5cec7e4b85d1e9666d50912e74a4527b6a7bc00698",
        "160b1bc492070a3041dc0db6c1a59a28e192e43bdd04068c07c4df5179797967"}),
    "CoreRestoreTpl": ("Event/Tpl.c", "VOID", {
        "29b24ea271623745a81e06398edea0ba454f88d6366b32ff9aa87c42a3c9da6a"}),
    "CoreCreateEventInternal": ("Event/Event.c", "EFI_STATUS", {
        "0c41836d113a3ffdac491b22a7b2f808957c62c6d954bbba141a0660d7b44e77",
        "dd271960ed1c2792f1c043a4dbad6a85f54e8166136725022fa67ef97c9613e0",
        "a5a5e049ed04e8a6a35a968b5ae69709e90dde911e1355f374a217816e4387c4"}),
    "CoreTerminateMemoryMap": ("Mem/Page.c", "EFI_STATUS", {
        "c9b3c74f5b28e9dcaddba8e90ccdb860ec6d5291d507c41475681ff9ce5af798",
        "739e223533a399bbd308ca905e4927bdeccf77c61c6a41fe5c98916e035b0f64",
        "f853354abd85d1ffd8bc10c35656a8a5f4cfd618950f6b201c90d03dbfb72297"}),
    "CoreExitBootServices": ("DxeMain/DxeMain.c", "EFI_STATUS", EXIT),
}
FILES = sorted({"DxeMain.inf", *(row[0] for row in FUNCTIONS.values())})


def extract(read):
    sources = {p: read(p).decode().replace("\r\n", "\n") for p in FILES}
    event = sources["Event/Event.c"]
    start = event.index("UINT32  mEventTable[] = {")
    output = [event[start:event.index("\n};", start) + 3]]
    if sha256(output[0].encode()).hexdigest() != "66e82ee8134d492577301ed99d628a3fcbdd809e2502a79bf73b91bdba8fe9f3":
        raise ValueError("unreviewed event type table")
    inf = sources["DxeMain.inf"]
    digests = {}
    for name, (source, kind, approved) in FUNCTIONS.items():
        text = sources[source]
        marker = f"\n{name} (\n"
        if text.count(marker) != 1 or source not in inf.split():
            raise ValueError(f"missing or ambiguous DXE source for {name}")
        begin = text.index(marker)
        body = text[begin:text.index("\n}", begin) + 2]
        digest = sha256(body.encode()).hexdigest()
        if digest not in approved:
            raise ValueError(f"unreviewed {name} implementation {digest}")
        digests[name] = digest
        output.append(f"static {kind}{body}\n")
    policy = EXIT[digests["CoreExitBootServices"]]
    if policy == "first-attempt" and "static BOOLEAN  mExitBootServicesCalled = FALSE;" not in sources["DxeMain/DxeMain.c"]:
        raise ValueError("unreviewed before-exit guard")
    if policy != "final-only" and "gEfiEventBeforeExitBootServicesGuid" not in inf.split():
        raise ValueError("before-exit GUID absent from DXE build")
    return policy, "\n".join(output)


def compile_exit(header, tmp):
    (tmp / 'CoreFunctions.h').write_text(header, encoding='ascii')
    lib = tmp / 'core.so'
    run(['cc', '-std=c11', '-shared', '-fPIC', '-Werror', '-I', tmp,
         Path(__file__).with_name('TestExit.c'), '-o', lib], check=True)
    attempt = CDLL(str(lib)).Attempt
    attempt.argtypes = [c_uint64, NOTIFY, c_int]
    attempt.restype = c_uint64
    return attempt
