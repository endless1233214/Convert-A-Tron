"""Guest-side checks for hard power loss on a disposable Linux VM."""
import asyncio
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.queue_api import open_parts, seal_parts
from app.queue_runner import QueueRunner
from app.queue_storage import sync_json, verify_input
from app.queue_store import QueueError, QueueStore
from app.supervision import require_container_foreground
from queue_fixture import DATA, approve, crash_pixels, credentials, key, require_refused, scope

CASE = Path('/queue-other/vm.json')
JOURNAL = DATA.control / 'queue.sqlite-journal'


async def wait_for(store, owner, proof, job, wanted):
    async with asyncio.timeout(50):
        while True:
            state = (await store.call(store.job, owner, proof, job))['state']
            if state == wanted:
                return
            assert state not in ('cancelled', 'expired', 'failed'), state
            await asyncio.sleep(0.04)


async def crash(phase):
    store = QueueStore(DATA)
    await store.call(store.open, True)
    runner = QueueRunner(store)
    runner_task = asyncio.create_task(runner.run())
    armed = threading.Event()
    owner, proof = await store.call(credentials, store)

    def long_input():
        movie = subprocess.check_output(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                                         'color=blue:size=1280x720:rate=60:d=36', '-threads', '2',
                                         '-c:v', 'libx264', '-preset', 'ultrafast', '-f', 'matroska', 'pipe:1'],
                                        timeout=40)
        operation = store.reserve(owner, proof, scope(owner), key(), 1, len(movie) + 4096)['id']
        parts = open_parts(store, operation, 1)
        parts[0].write(movie)
        batch = store.accept(owner, proof, operation, seal_parts(store, operation, parts, ['second.mkv']))
        return store.batch(owner, proof, batch)['jobs'][0]['id']

    def case(first, second, edge):
        with store.transaction():
            store.db.execute('CREATE TABLE vm_journal (value BLOB)')
            store.db.executemany('INSERT INTO vm_journal VALUES (zeroblob(12000))', [()] * 128)
        records = store.db.execute("""SELECT job,kind,object_key,bytes,digest FROM storage_entries
            WHERE job=? OR job=? ORDER BY job,kind""", (first, second)).fetchall()
        assert {row['kind'] for row in records} == {'input', 'result'}
        sync_json(CASE, {'owner': owner, 'proof': proof.hex(), 'first': first, 'second': second, 'edge': edge,
                         'records': [dict(row) for row in records], 'boot_id': boot_id()})

    def power_window(point):
        if point != phase or not armed.is_set():
            return
        db = sqlite3.connect(DATA.control / 'queue.sqlite', isolation_level=None)
        db.execute('PRAGMA synchronous=EXTRA')
        db.execute('PRAGMA cache_size=8')
        db.execute('BEGIN IMMEDIATE')
        db.execute("UPDATE jobs SET name='uncommitted' WHERE id=?", (second,))
        db.execute('UPDATE vm_journal SET value=randomblob(12000)')
        with JOURNAL.open('rb') as stream:
            assert stream.read(8) == bytes.fromhex('d9d505f920a163d7')
        print(f'VM POWER CUT READY {phase}', flush=True)
        # The hypervisor, outside the guest, must terminate here.
        time.sleep(90)
        raise AssertionError('Hypervisor did not power off the disposable guest')

    try:
        first = await store.call(crash_pixels, store, owner, proof)
        runner.notify()
        await wait_for(store, owner, proof, first, 'ready')
        await store.call(store.schedule, owner, proof, first, 'png.to.jpg')
        runner.notify()
        await wait_for(store, owner, proof, first, 'completed')
        if phase == 'attempt_launched':
            second = await store.call(long_input)
            edge = 'mkv.to.webm'
        else:
            second = await store.call(crash_pixels, store, owner, proof)
            edge = 'png.to.jpg'
        runner.notify()
        await wait_for(store, owner, proof, second, 'ready')
        await store.call(case, first, second, edge)
        await store.call(store.schedule, owner, proof, second, edge)
        store.fault = power_window
        armed.set()
        runner.notify()
        await runner_task
    finally:
        runner.stopping = True
        runner.notify()
        await runner_task


def boot_id():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def ledger(store):
    return [tuple(row) for row in store.db.execute(
        'SELECT job,kind,object_key,bytes,digest,charge FROM storage_entries ORDER BY job,kind')]


async def recover(phase):
    start = time.monotonic()
    case = json.loads(CASE.read_bytes())
    owner, proof = case['owner'], bytes.fromhex(case['proof'])
    first, second = case['first'], case['second']
    assert boot_id() != case['boot_id']
    with JOURNAL.open('rb') as stream:
        assert stream.read(8) == bytes.fromhex('d9d505f920a163d7')
    require_refused()
    if phase == 'output_directory_synced':
        assert len(list((DATA.data / 'results').iterdir())) == 2
    approve()
    store = QueueStore(DATA)
    await store.call(store.open, False, True)
    recovered_seconds = time.monotonic() - start

    def check():
        assert store.db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert store.db.execute(
            'SELECT count(*) FROM vm_journal WHERE value=zeroblob(12000)').fetchone()[0] == 128
        assert not (DATA.control / 'recover.json').exists()
        assert not JOURNAL.exists()
        assert store.job(owner, proof, first)['state'] == 'completed'
        job = store.job(owner, proof, second)
        assert job['state'] == 'interrupted' and job['name'] != 'uncommitted'
        assert not store.db.execute('SELECT 1 FROM attempts WHERE ended IS NULL').fetchone()
        assert len(list((DATA.data / 'results').iterdir())) == 1
        assert not list((DATA.workspace).glob('[0-9a-f]*'))
        rows = ledger(store)
        assert {row[1] for row in rows} == {'input', 'result'}
        assert len(rows) == len(case['records'])
        for record in case['records']:
            root = 'results' if record['kind'] == 'result' else 'objects'
            verify_input(DATA.data / root / record['object_key'], record['bytes'], record['digest'])
        return rows

    original = await store.call(check)
    await store.call(store.close)
    store = QueueStore(DATA)
    await store.call(store.open)
    assert await store.call(check) == original
    runner = QueueRunner(store)
    task = asyncio.create_task(runner.run())
    try:
        await store.call(store.schedule, owner, proof, second, '', True)
        try:
            await store.call(store.schedule, owner, proof, second, '', True)
        except QueueError as exc:
            assert exc.status == 409
        else:
            raise AssertionError('Repeated recovery retry enqueued a duplicate')
        runner.notify()
        await wait_for(store, owner, proof, second, 'completed')
    finally:
        runner.stopping = True
        runner.notify()
        await task

    def clean():
        record = store.db.execute("SELECT * FROM attempts WHERE job=? AND kind='convert' ORDER BY number",
                                  (second,)).fetchall()
        assert len(record) == 2 and all(row['ended'] is not None for row in record)
        assert len({row['generation'] for row in record}) == 2
        result = store.acquire_pin(owner, proof, second)
        path = DATA.data / 'results' / result['object_key']
        verify_input(path, result['bytes'], result['digest'])
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        store.release_pin(result['token'])
        for job in (first, second):
            store.delete_result(owner, proof, job)
        assert not ledger(store)
        return digest

    checksum = await store.call(clean)
    await store.call(store.close)
    second_open = QueueStore(DATA)
    second_open.open()
    assert not ledger(second_open)
    second_open.close()
    print(json.dumps({'phase': phase, 'recovery_seconds': recovered_seconds, 'retry_sha256': checksum,
                      'rollback_rows': 128, 'remaining_charges': 0, 'kernel': os.uname().release}), flush=True)


if __name__ == '__main__':
    operation, checkpoint = sys.argv[1:]
    require_container_foreground()
    asyncio.run((crash if operation == 'crash' else recover)(checkpoint))
