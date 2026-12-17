"""Rehearse a disposable O6 variable and Secure Boot trial on signed-image inputs.

The session manager fixture is host-compiled. The partition and Security2
driver are the actual packaged AArch64 code. All writes go to synthetic NOR.
No physical interface, production keys, flash writer or bootable output.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ci import qualify_stmm_lifecycle as mm
from ci.stmm_security2 import DB, ImageChecks, key_pair, sign_update


# Already signature- and embedding-checked, source-service O6 controls.
# A new image requires its own verified binding before inclusion here.
IMAGES = {
    'edk2-202611/radxa-1.2.4/unofficial': 'd711769e6bcbde1549816111ece49eb735581ecf4375c4a904f2d6efe7f645ed',
    'edk2-202611/radxa-1.3.3/unofficial': '8582ea1efe6ba701efa8acef895dc6705b3ddae83449ff0b938aff7609199916',
}
FD = '38a2285ffce21aa281524d2719a193e342f982cf2e8f822d1e29748ef47625cc'
OPTEE = 'b4cbc14151695885d190d1dae2aba87c527de697'
MANAGER = '8f28fcb0683ed9fff0486602718935a9bdb80bf667aae0f16176b02779e38d94'


def inputs(bundle):
    record = json.loads((bundle / 'binding.json').read_bytes())
    release = record['release']
    assert record['board'] == 'O6' and record['stmm_selection'] == 'unofficial'
    assert record['stmm_services'] == 'source' and record['components']['op-tee']['commit'] == OPTEE
    image = (bundle / 'cix_flash_all.bin').read_bytes()
    fd = (bundle / 'dedicated.fd').read_bytes()
    assert sha256(image).hexdigest() == record['full_flash_sha256'] == IMAGES[release]
    assert sha256(fd).hexdigest() == record['fd_sha256'] == FD
    return release, fd, image


def variable(name, owner=mm.GLOBAL, attributes=0x27):
    return dict(name=(name + '\0').encode('utf-16le'), owner=owner, attributes=attributes)


def rehearse(root, source, fd, image):
    mm.optee.SOURCE = source.resolve()
    fixture = mm.optee.ComponentTests()
    hob = mm.handoff(fixture)
    code = fixture.normal_session_fixture()
    assert sha256(code.encode()).hexdigest() == MANAGER, 'unexpected OP-TEE session manager fixture'
    library = root / 'manager.so'
    subprocess.run(['cc', '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror',
                    '-fsanitize=undefined', '-fno-sanitize-recover=undefined',
                    '-shared', '-fPIC', '-DEMULATED_PAYLOAD', *fixture.session_flags(),
                    '-x', 'c', '-', '-o', library], input=code, text=True, check=True)

    images = ImageChecks(root, image)

    def signer(name):
        # key_pair uses a fixed certificate filename. Keep signers separate.
        path = root / name
        path.mkdir()
        return key_pair(path, name)

    pk, pk_cert, pk_list = signer('PK')
    old, old_cert, old_list = signer('initial-KEK')
    new, new_cert, new_list = signer('replacement-KEK')
    db = images.db[variable('db')['name']][0]
    dbx = images.db[variable('dbx')['name']][0]
    seed_db = sign_update(root, old, old_cert, 'db', db)
    seed_kek = sign_update(root, pk, pk_cert, 'KEK', old_list)
    enrol = sign_update(root, pk, pk_cert, 'PK', pk_list)
    rotate = sign_update(root, pk, pk_cert, 'KEK', new_list, 1)
    revoke = sign_update(root, new, new_cert, 'dbx', dbx, 2)
    obsolete = sign_update(root, old, old_cert, 'dbx', dbx, 2)
    tampered = revoke[:-1] + bytes([revoke[-1] ^ 1])
    remove = sign_update(root, pk, pk_cert, 'PK', b'', 3)
    secure = variable('SecureBoot', attributes=6)
    enabled = variable('SecureBootEnable', mm.ENABLE_GUID, 3)
    kek = variable('KEK')
    blacklist = variable('dbx', DB)
    first, second = secrets.token_bytes(32), secrets.token_bytes(64)

    def check(client, step):
        # Check both sides of each cold start against the same expected state.
        client.get((None, first, second, second, second, None)[step])
        active = 2 <= step < 5
        client.get(pk_list if active else None, **variable('PK'))
        client.get(new_list if step >= 3 else old_list if step else None, **kek)
        client.get(bytes([not active]), **variable('SetupMode', attributes=6))
        mode = client.get(bytes([active]), **secure)
        client.get(b'\1' if active else None, **enabled)
        if step:
            images.check(client, mm.GLOBAL, secure['name'], mode, revoke=step >= 4)
        else:
            client.get(None, **variable('db', DB))
            client.get(None, **blacklist)

    def reject(client, payload, update, target):
        payload.observe()
        client.set(update, expected=mm.SECURITY_VIOLATION, **target)
        assert not payload.trace, 'rejected update mutated NOR'
        payload.trace = None

    def interrupted_revocations(before, trace):
        # The initial dbx is created in one append to the variable store.
        # Locate the actual VAR_ADDED byte, including any page crossings.
        assert len(trace) > 2 and trace[-1] == (trace[0][0] + 2, b'\x3f')
        for drop in range(1, len(trace) + 1):
            state = before
            for phase in ('ignored', 'retry', 'persisted'):
                instance = root / f'dbx-{drop}-{phase}.so'
                shutil.copyfile(library, instance)
                fault = mm.ProgramFault(fd, hob, state)
                with mm.Sessions(instance, fault) as client:
                    if phase == 'ignored':
                        fault.observe(drop)
                        client.set(revoke, expected=mm.DEVICE_ERROR, **blacklist)
                        assert fault.trace == trace[:drop]
                        check(client, 3)
                    elif phase == 'retry':
                        check(client, 3)
                        reject(client, fault, obsolete, blacklist)
                        reject(client, fault, tampered, blacklist)
                        client.set(revoke, **blacklist)
                        check(client, 4)
                    else:
                        reject(client, fault, revoke, blacklist)
                        check(client, 4)
                state = bytes(fault.nv)

    nv = b'\xff' * (mm.NV_END - mm.NV_START)
    for step, action in enumerate(('seed', 'enrol', 'rotate', 'revoke', 'remove', 'verify')):
        # A different shared object resets all host manager state on each cold start.
        instance = root / f'boot-{step}.so'
        shutil.copyfile(library, instance)
        payload = mm.ProgramFault(fd, hob, nv)
        with mm.Sessions(instance, payload) as client:
            client.serial()
            check(client, step)
            if action == 'seed':
                client.set(first)
                client.set(seed_kek, **kek)
                client.set(seed_db, **variable('db', DB))
            elif action == 'enrol':
                client.set(second)
                client.set(enrol, **variable('PK'))
            elif action == 'rotate':
                client.set(rotate, **kek)
                reject(client, payload, rotate, kek)
            elif action == 'revoke':
                reject(client, payload, seed_kek, kek)
                reject(client, payload, obsolete, blacklist)
                reject(client, payload, tampered, blacklist)
                check(client, step)
                before = bytes(payload.nv)
                payload.observe()
                client.set(revoke, **blacklist)
                trace = payload.trace
                reject(client, payload, revoke, blacklist)
            elif action == 'remove':
                reject(client, payload, revoke, blacklist)
                client.set(remove, **variable('PK'))
                client.set(b'')
            else:
                break
            check(client, step + 1)
        nv = bytes(payload.nv)
    assert images.count == 44
    interrupted_revocations(before, trace)
    assert images.count == 44 + 16 * len(trace)
    return images.count, len(trace)


def main():
    if not __debug__:
        raise SystemExit('Assertions required for trial rehearsal')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help=f'OP-TEE source at {OPTEE}')
    parser.add_argument('--bundle', type=Path, required=True, help='private signed-image binding directory')
    args = parser.parse_args()
    if mm.uc.__version__ != '2.1.4':
        parser.error('use Unicorn 2.1.4 for the rehearsal (host crashes observed on 2.1.1)')
    release, fd, image = inputs(args.bundle)
    with tempfile.TemporaryDirectory() as temp:
        decisions, drops = rehearse(Path(temp), args.source, fd, image)
    print(f'PASS offline {release} SPI {IMAGES[release]}, FD {FD}, manager fixture {MANAGER}, six control boots, '
          f'KEK rotation, revocation, {drops} ignored dbx programs with cold retry and replay rejection, {decisions} Security2 decisions')


if __name__ == '__main__':
    main()
