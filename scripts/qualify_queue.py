"""Measure the retained queue on disposable, bounded native Linux ext4 mounts."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import statistics
import subprocess
import threading
import time
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.qualify_scratch import formats
from scripts.test_queue_https import docker, exercise

MIB = 2**20
GIB = 2**30
STATS = """
import json, os, sqlite3
from pathlib import Path
roots = {name: Path('/queue-' + name) for name in ('control', 'data', 'workspace')}
db_path = roots['control'] / 'queue.sqlite'
with sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=2) as db:
    charges = db.execute('SELECT kind,count(*),sum(charge) FROM storage_entries GROUP BY kind').fetchall()
    receipts = db.execute('SELECT count(*) FROM mutations').fetchone()[0]
    jobs = dict(db.execute('SELECT state,count(*) FROM jobs GROUP BY state'))
fs = {}
for name, path in roots.items():
    item = os.statvfs(path)
    fs[name] = {'blocks_used': item.f_blocks - item.f_bfree, 'block_bytes': item.f_frsize,
                'inodes_used': item.f_files - item.f_ffree}
cg = Path('/sys/fs/cgroup')
cpu = dict(line.split() for line in (cg / 'cpu.stat').read_text().splitlines())
journal = db_path.with_suffix('.sqlite-journal')
try:
    journal_bytes = journal.stat().st_size
except FileNotFoundError:
    journal_bytes = 0
print(json.dumps({'cpu_usec': int(cpu['usage_usec']), 'memory_bytes': int((cg / 'memory.current').read_text()),
                  'memory_peak_bytes': int((cg / 'memory.peak').read_text()),
                  'sqlite_bytes': db_path.stat().st_size, 'journal_bytes': journal_bytes,
                  'filesystems': fs, 'charges': charges, 'jobs': jobs, 'receipts': receipts}))
"""


def run(*args):
    subprocess.run(args, check=True, timeout=45)


def provision(stack, root, sizes):
    admin = [] if os.geteuid() == 0 else ['sudo', '-n']
    mounts = {}
    for role, size in sizes:
        path = root / role.lower()
        path.mkdir()
        disk = path.with_suffix('.ext4')
        with disk.open('xb') as stream:
            stream.truncate(size * MIB)
        run('mkfs.ext4', '-q', '-F', '-m', '0', '-N', '384', str(disk))
        run(*admin, 'mount', '-o', 'loop,nosuid,nodev,noexec', str(disk), str(path))
        stack.callback(run, *admin, 'umount', str(path))
        run(*admin, 'rmdir', str(path / 'lost+found'))
        run(*admin, 'chown', '568:568', str(path))
        run(*admin, 'chmod', '0700', str(path))
        mounts[role] = path
    return mounts


def wait_for(read, accept, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = read()
        if accept(value):
            return value
        time.sleep(0.12)
    raise AssertionError(f'Queue did not reach the expected state: {value}')


class Owner:
    def __init__(self, host, mutating, connect, call):
        status, headers, body = call('POST', '/api/queue/sessions', mutating)
        assert status == 201, body
        self.base = '/api/queue/owners/' + json.loads(body)['owner']
        self.auth = {'Cookie': headers['set-cookie'].split(';', 1)[0]}
        self.mutating = mutating
        self.connect = connect
        self.call = call
        self.host = host

    def mutation(self):
        return self.auth | self.mutating | {'Idempotency-Key': uuid.uuid4().hex}

    def upload(self, files, *, expected=202, delay=0):
        boundary = uuid.uuid4().hex
        closing = f'--{boundary}--\r\n'.encode()
        parts = [(f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n\r\n'.encode(), data)
                 for name, data in files]
        total = len(closing) + sum(len(header) + (data.stat().st_size if isinstance(data, Path) else len(data)) + 2
                                   for header, data in parts)

        def payload():
            for header, data in parts:
                yield header
                if isinstance(data, Path):
                    with data.open('rb') as source:
                        while chunk := source.read(4 * MIB):
                            yield chunk
                            time.sleep(delay)
                else:
                    yield data
                yield b'\r\n'
            yield closing

        headers = self.mutation() | {'Content-Type': f'multipart/form-data; boundary={boundary}',
                                     'Content-Length': str(total), 'X-File-Count': str(len(parts))}
        status, _, data = self.call('POST', self.base + '/batches', headers, payload())
        assert status == expected, (status, data)
        if status == 202:
            return self.base + '/batches/' + json.loads(data)['batch']

    def batch(self, path):
        status, _, body = self.call('GET', path, self.auth)
        assert status == 200, (status, body)
        return json.loads(body)['jobs']

    def state(self, path, expected, seconds=90):
        def accept(jobs):
            assert all(job['state'] not in ('failed', 'expired') for job in jobs), jobs
            return jobs and all(job['state'] == expected for job in jobs)
        return wait_for(lambda: self.batch(path), accept, seconds)

    def schedule(self, batch, edges):
        headers = self.mutation() | {'Content-Type': 'application/json'}
        status, _, body = self.call('POST', batch + '/schedule', headers, json.dumps(edges).encode())
        assert status == 202, (status, body)

    def release(self, method, path, expected=204):
        status, _, body = self.call(method, path, self.mutation())
        assert status == expected, (status, body)

    def result(self, job, *, output=None, interrupt=0, delay=0):
        path = self.base + f'/jobs/{job}/result'
        digest = hashlib.sha256()
        size = 0
        conn = self.connect()
        with ExitStack() as stack:
            stack.callback(conn.close)
            out = stack.enter_context(output.open('xb')) if output else None
            conn.request('GET', path, headers={'Host': self.host} | self.auth)
            response = conn.getresponse()
            assert response.status == 200, (response.status, response.read())
            assert 'attachment' in response.getheader('Content-Disposition')
            while block := response.read(MIB):
                digest.update(block)
                size += len(block)
                if out:
                    out.write(block)
                if interrupt and size >= interrupt:
                    assert size < int(response.getheader('Content-Length'))
                    return size, digest.hexdigest()
                if delay:
                    time.sleep(delay)
            assert size == int(response.getheader('Content-Length')) and size > 0
        return size, digest.hexdigest()

    def delete(self, job):
        self.release('DELETE', self.base + f'/jobs/{job}/result')


def sample(container):
    return json.loads(docker('exec', container, 'python', '-c', STATS))


def fingerprint(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def large_fixture(image, root):
    source = root / 'large.flac'
    raw_hash = hashlib.sha256()
    command = ['docker', 'run', '--rm', '--pull=never', '--network=none', '--read-only',
               '--cap-drop=ALL', '--security-opt=no-new-privileges',
               '--user', f'{os.geteuid()}:{os.getegid()}',
               '--mount', f'type=bind,src={root},dst=/fixture', '--entrypoint', 'ffmpeg', '-i', image,
               '-nostdin', '-v', 'error', '-f', 's16le', '-ar', '48000', '-ac', '2', '-i', 'pipe:0',
               '-threads', '2', '-compression_level', '0', '/fixture/large.flac']
    rng = random.Random(45)
    with subprocess.Popen(command, stdin=subprocess.PIPE) as generator:
        for _ in range(520):
            data = rng.randbytes(4 * MIB)
            generator.stdin.write(data)
            raw_hash.update(data)
        generator.stdin.close()
        assert generator.wait(timeout=180) == 0
    assert source.stat().st_size > 2 * GIB
    return source, raw_hash.hexdigest()


def stored(container, job, kind):
    sql = ('import json,sqlite3,sys; '
           'db=sqlite3.connect("file:/queue-control/queue.sqlite?mode=ro",uri=True); '
           'print(json.dumps(db.execute("SELECT bytes,digest FROM storage_entries WHERE job=? AND kind=?",sys.argv[1:]).fetchone()))')
    return json.loads(docker('exec', container, 'python', '-c', sql, job, kind))


def large_workload(container, host, mutating, connect, call, restart, source, raw_hash):
    owner = Owner(host, mutating, connect, call)
    input_size, input_hash = source.stat().st_size, fingerprint(source)
    baseline = sample(container)
    start = time.monotonic()
    batch = owner.upload([(source.name, source)], delay=0.035)
    upload_seconds = time.monotonic() - start
    ready, = owner.state(batch, 'ready', 180)
    assert ready['identification']['format'] == 'flac' and ready['identification']['characteristics']['has_audio']
    job = ready['id']
    assert stored(container, job, 'input') == [input_size, input_hash]
    start = time.monotonic()
    owner.schedule(batch, {job: 'flac.to.wav'})
    owner.state(batch, 'completed', 600)
    conversion_seconds = time.monotonic() - start
    interrupted_bytes, _ = owner.result(job, interrupt=16 * MIB)
    output = source.with_suffix('.wav')
    start = time.monotonic()
    output_size, output_hash = owner.result(job, output=output, delay=0.006)
    download_seconds = time.monotonic() - start
    assert output_size > 2 * GIB and output_hash == fingerprint(output)
    assert stored(container, job, 'result') == [output_size, output_hash]
    checksum = hashlib.sha256()
    with wave.open(str(output)) as pcm:
        assert (pcm.getnchannels(), pcm.getsampwidth(), pcm.getframerate()) == (2, 2, 48000)
        frames = pcm.getnframes()
        while block := pcm.readframes(MIB):
            checksum.update(block)
    assert frames * 4 == 520 * 4 * MIB and checksum.hexdigest() == raw_hash
    retained = sample(container)
    start = time.monotonic()
    restart()
    restart_seconds = time.monotonic() - start
    assert owner.result(job) == (output_size, output_hash)
    owner.delete(job)
    wait_for(lambda: sample(container), lambda value: not value['charges'])

    batch = owner.upload([(source.name, source)])
    ready, = owner.state(batch, 'ready', 180)
    owner.schedule(batch, {ready['id']: 'flac.to.wav'})
    wait_for(lambda: owner.batch(batch), lambda jobs: jobs[0]['state'] == 'running')
    start = time.monotonic()
    owner.release('POST', batch + '/cancel', expected=202)
    owner.state(batch, 'cancelled')
    final = wait_for(lambda: sample(container), lambda value: not value['charges'])
    cancel_cleanup_seconds = time.monotonic() - start
    return {'mode': 'large', 'input_format': 'flac', 'input_bytes': input_size, 'input_sha256': input_hash,
            'output_format': 'wav', 'output_bytes': output_size, 'output_sha256': output_hash,
            'decoded_pcm_sha256': raw_hash, 'pcm_frames': frames, 'channels': 2, 'sample_rate': 48000,
            'upload_seconds': upload_seconds, 'conversion_seconds': conversion_seconds,
            'download_seconds': download_seconds, 'interrupted_download_bytes': interrupted_bytes,
            'restart_seconds': restart_seconds, 'cancel_cleanup_seconds': cancel_cleanup_seconds,
            'baseline': baseline, 'retained': retained, 'final': final}


def endurance(container, host, mutating, connect, call, restart, duration):
    owners = [Owner(host, mutating, connect, call) for _ in range(6)]
    fixtures = [item for item in formats(container) if item[0] in ('bmp', 'mkv', 'odt')]
    assert len(fixtures) == 3
    samples, health_ms, stop = [], [], threading.Event()
    start = time.monotonic()
    completed, downloaded = 0, 0
    retained = []

    def health():
        count = 0
        while not stop.is_set():
            before = time.monotonic()
            status, _, _ = call('GET', '/health')
            assert status == 200, status
            health_ms.append((time.monotonic() - before) * 1000)
            if count % 5 == 0:
                samples.append(sample(container))
            count += 1
            stop.wait(2)

    def convert(owner, selected):
        batch = owner.upload([(f'{source}.{source}', data) for source, data, _, _ in selected])
        jobs = owner.state(batch, 'ready')
        owner.schedule(batch, {job['id']: f'{source}.to.{target}'
                               for job, (source, _, target, _) in zip(jobs, selected, strict=True)})
        return [(owner, job['id']) for job in owner.state(batch, 'completed')]

    with ThreadPoolExecutor(max_workers=3) as pool:
        watcher = pool.submit(health)
        try:
            round_number = 0
            next_round = start
            while time.monotonic() - start < duration:
                if watcher.done():
                    watcher.result()
                if time.monotonic() >= next_round:
                    pair = round_number % 3 * 2
                    work = [pool.submit(convert, owners[pair], fixtures[:2]),
                            pool.submit(convert, owners[pair + 1], fixtures[1:])]
                    for owner, job, expected in retained:
                        assert owner.result(job) == expected
                        downloaded += expected[0]
                        owner.delete(job)
                    retained = []
                    for future in work:
                        for owner, job in future.result():
                            evidence = owner.result(job)
                            assert list(evidence) == stored(container, job, 'result')
                            downloaded += evidence[0]
                            retained.append((owner, job, evidence))
                            completed += 1
                    samples.append(sample(container))
                    round_number += 1
                    # Keep terminal records inside both default owner and global ceilings.
                    next_round += 150
                time.sleep(min(2, max(0, duration - (time.monotonic() - start))))
        finally:
            stop.set()
        watcher.result()
    elapsed = time.monotonic() - start
    samples.append(sample(container))
    before = time.monotonic()
    restart()
    recovery_seconds = time.monotonic() - before
    for owner, job, expected in retained:
        assert owner.result(job) == expected
        downloaded += expected[0]
        owner.delete(job)
    final = wait_for(lambda: sample(container), lambda value: not value['charges'])
    return {'mode': 'endurance', 'duration_seconds': elapsed, 'conversions': completed,
            'downloads_bytes': downloaded, 'owners': len(owners), 'remaining_charges': final['charges'],
            'recovery_seconds': recovery_seconds, 'health_samples': len(health_ms),
            'health_p50_ms': statistics.median(health_ms),
            'health_p95_ms': sorted(health_ms)[int(0.95 * (len(health_ms) - 1))],
            'health_max_ms': max(health_ms), 'samples': samples, 'final': final}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image')
    parser.add_argument('scenario', choices=('large', 'endurance'))
    parser.add_argument('--seconds', type=int, default=1800)
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error('--seconds must be positive')
    large = args.scenario == 'large'
    sizes = (('CONTROL', 96), ('DATA', 16384 if large else 512), ('WORKSPACE', 8192 if large else 128))
    with TemporaryDirectory(prefix='cat-queue-workload-') as location, ExitStack() as stack:
        root = Path(location)
        if large and shutil.disk_usage(root).free < 12 * GIB:
            raise RuntimeError('Large queue qualification requires at least 12 GiB of disposable host space')
        mounts = provision(stack, root, sizes)
        report = {}
        if large:
            fixtures = root / 'fixtures'
            fixtures.mkdir()
            source, raw_hash = large_fixture(args.image, fixtures)

        def workload(container, host, mutating, connect, call, restart):
            common = (container, host, mutating, connect, call, restart)
            metrics = large_workload(*common, source, raw_hash) if large else endurance(*common, args.seconds)
            report.update(metrics, architecture=os.uname().machine, mount_mib=dict(sizes),
                          image=docker('image', 'inspect', '--format', '{{.Id}}', args.image))

        exercise(args.image, workload=workload, disk_mounts=mounts, sizes=sizes,
                 request_mb=2200 if large else 24, upload_mb=2190 if large else 20,
                 memory='3g' if large else '768m',
                 extra_env={'MAX_OUTPUT_MB': 2200 if large else 24, 'UPLOAD_TIMEOUT_SECONDS': 360,
                            'QUEUE_WORKSPACE_INODES': 4096 if large else 512,
                            'CONVERSION_TIMEOUT_SECONDS': 600 if large else 180})
        print(json.dumps(report, sort_keys=True), flush=True)


if __name__ == '__main__':
    main()
