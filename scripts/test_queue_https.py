"""Disposable TLS termination test for the queue's actual Uvicorn entry point."""
from __future__ import annotations

import base64
import argparse
import http.client
import io
import json
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
MAX_REQUEST = 2 * 1024 * 1024
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/mWQAAAAASUVORK5CYII=')


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True, timeout=40).strip()


class Proxy(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    upstream = 0
    host = ''
    max_request = MAX_REQUEST

    drop_schedule = False
    dropped_schedule = threading.Event()
    break_upload = False
    interrupted_upload = threading.Event()
    drop_intake = False
    blocked_intake_lookups = 0
    lost_intake = None
    conditional_read = threading.Event()
    last_upload_length = 0

    def handle(self):
        with suppress(ConnectionError, ssl.SSLEOFError):
            super().handle()

    def relay(self):
        cls = type(self)
        length = int(self.headers.get('Content-Length', '0'))
        if length > cls.max_request:
            self.close_connection = True
            # Discard a bounded near-limit request so closing the TLS connection
            # after the error response cannot reset a browser still sending bytes.
            if length <= cls.max_request + 16 * 1024:
                self.connection.settimeout(5)
                remaining = length
                while remaining:
                    block = self.rfile.read(min(remaining, 16 * 1024))
                    if not block:
                        return
                    remaining -= len(block)
            self.send_response(413)
            self.send_header('Content-Length', '0')
            self.send_header('Connection', 'close')
            self.end_headers()
            return
        headers = {key: value for key, value in self.headers.items()
                   if not key.lower().startswith('x-forwarded-') and key.lower() not in ('host','connection','forwarded')}
        intake = self.command == 'POST' and self.path.endswith('/batches')
        if intake:
            cls.last_upload_length = length
        if (self.path.endswith('/operations') and self.headers.get('X-Operation-Kind') == 'intake'
                and cls.blocked_intake_lookups):
            cls.blocked_intake_lookups -= 1
            self.send_response(503)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        break_upload = intake and cls.break_upload
        cls.break_upload = cls.break_upload and not break_upload
        conn = http.client.HTTPConnection('127.0.0.1', self.upstream, timeout=20)

        def chunks():
            remaining = length
            while remaining:
                block = self.rfile.read(min(remaining, 16 * 1024))
                if not block:
                    raise ConnectionError('Client closed the upload')
                remaining -= len(block)
                yield block
                if break_upload:
                    cls.interrupted_upload.set()
                    raise ConnectionError('Fixture disconnected after a partial upload')

        try:
            conn.request(self.command, self.path, body=chunks() if length else None, headers=headers | {
                'Host': self.host, 'X-Forwarded-Host': self.host, 'X-Forwarded-Proto': 'https',
            })
            response = conn.getresponse()
            if response.status == 304 and self.headers.get('If-None-Match'):
                cls.conditional_read.set()
            drop_schedule = cls.drop_schedule and self.command == 'POST' and self.path.endswith('/schedule')
            if response.status == 202 and (drop_schedule or (intake and cls.drop_intake)):
                if drop_schedule:
                    cls.drop_schedule = False
                    cls.dropped_schedule.set()
                else:
                    cls.drop_intake = False
                    cls.lost_intake = json.loads(response.read())['batch']
                    cls.blocked_intake_lookups = 4
                # The upstream accepted the request. Only its response is lost at the proxy.
                self.send_response(502)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in ('connection','transfer-encoding','server','date'):
                    self.send_header(key, value)
            if response.getheader('Content-Length') is None and response.status != 304:
                self.send_header('Content-Length','0')
            self.end_headers()
            while block := response.read(65536):
                self.wfile.write(block)
        except (OSError, http.client.HTTPException):
            self.close_connection = True
        finally:
            conn.close()

    do_GET = do_POST = do_DELETE = relay

    def log_message(self, *_args):
        pass


def persistent_tmpfs(image, token, stack, sizes):
    flags = []
    for role, size in sizes:
        name = f'{token}-{role.lower()}'
        docker('volume', 'create', '--driver', 'local', '--opt', 'type=tmpfs', '--opt', 'device=tmpfs',
               '--opt', f'o=size={size}m,nr_inodes=384,uid=568,gid=568,mode=0700', name)
        stack.callback(docker, 'volume', 'rm', name)
        flags += ['--mount', f'type=volume,src={name},dst=/queue-{role.lower()},volume-nocopy']
    keeper = token + '-mounts'
    docker('run', '--detach', '--name', keeper, '--pull=never', '--network=none', '--read-only',
           '--cap-drop=ALL', '--security-opt=no-new-privileges', *flags, image, '/bin/sleep', '600')
    stack.callback(docker, 'rm', '-f', keeper)
    return flags


def exercise(image: str, mount_source=False, browser=None, *, workload=None,
             disk_mounts=None, sizes=(('CONTROL', 96), ('DATA', 96), ('WORKSPACE', 16)),
             request_mb=2, upload_mb=1, memory='768m', extra_env=None):
    temp = tempfile.TemporaryDirectory(prefix='cat-queue-https-')
    root = Path(temp.name)
    token = f'cat-queue-https-{uuid.uuid4().hex[:12]}'
    key, cert = root / 'key.pem', root / 'cert.pem'
    subprocess.run(['openssl','req','-x509','-nodes','-newkey','rsa:2048','-days','1',
                    '-subj','/CN=queue.example.test','-addext','subjectAltName=IP:127.0.0.1,DNS:queue.example.test',
                    '-keyout',str(key),'-out',str(cert)], check=True, capture_output=True, timeout=20)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
    Proxy.max_request = request_mb * 1024 * 1024
    proxy_host = f'queue.example.test:{server.server_port}'
    origin = f'https://{proxy_host}'
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert,key)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = None
    mounts = ExitStack()
    try:
        docker('network','create',token)
        gateway = docker('network','inspect','--format={{(index .IPAM.Config 0).Gateway}}',token)
        command = ['run','--detach','--name',token,'--pull=never','--network',token,
                   '--publish','127.0.0.1::8080','--read-only','--cap-drop=ALL','--pids-limit=64',
                   '--security-opt=no-new-privileges',f'--memory={memory}']
        if disk_mounts:
            for role, path in disk_mounts.items():
                command += ['--mount', f'type=bind,src={path},dst=/queue-{role.lower()}']
        elif browser:
            command.extend(persistent_tmpfs(image, token, mounts, sizes))
        for role, size in sizes:
            path = '/queue-' + role.lower()
            if not browser and not disk_mounts:
                command += ['--tmpfs', f'{path}:size={size}m,nr_inodes=384,uid=568,gid=568,mode=0700']
            command += ['--env', f'QUEUE_{role}_DIR={path}', '--env', f'QUEUE_{role}_LIMIT_MB={size}']
        command += ['--env', 'QUEUE_WORKSPACE_INODES=512', '--env',
                    f'QUEUE_MODE={"disk" if disk_mounts else "tmpfs"}',
                    '--env', f'QUEUE_ORIGIN={origin}', '--env', f'QUEUE_TRUSTED_PROXIES={gateway}',
                    '--env', 'QUEUE_LISTEN_HOST=0.0.0.0', '--env', f'MAX_REQUEST_MB={request_mb}',
                    '--env', f'MAX_UPLOAD_MB={upload_mb}']
        for key, value in (extra_env or {}).items():
            command += ['--env', f'{key}={value}']
        if mount_source:
            command += ['--mount', f'type=bind,src={ROOT / "app"},dst=/app/app,readonly']

        def start(initialize):
            bootstrap = ['--env', 'QUEUE_INITIALIZE=1'] if initialize else []
            docker(*command, *bootstrap, image, 'python', '-m', 'app.queue_entry')
            Proxy.upstream = int(docker('port', token, '8080/tcp').rsplit(':', 1)[1])

        start(True)
        Proxy.host = proxy_host
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        client_tls = ssl.create_default_context(cafile=str(cert))
        mutating = {'Origin': origin, 'X-Queue-Request':'1'}
        def connect():
            return http.client.HTTPSConnection('127.0.0.1', server.server_port, context=client_tls, timeout=30)

        def call(method,path,headers=None,body=None):
            conn = connect()
            try:
                conn.request(method,path,body=body,headers={'Host':proxy_host} | (headers or {}))
                response = conn.getresponse()
                return response.status,dict(response.getheaders()),response.read()
            finally:
                conn.close()

        def healthy():
            for _ in range(80):
                try:
                    if call('GET', '/health')[0] == 200:
                        return
                except (OSError, http.client.HTTPException):
                    pass
                time.sleep(0.15)
            raise RuntimeError('Queue HTTPS fixture did not become healthy')

        def restart():
            docker('stop', '-t', '18', token)
            assert docker('inspect', '--format={{.State.ExitCode}}', token) in {'0', '143'}
            docker('rm', token)
            start(False)
            healthy()

        healthy()
        if workload:
            workload(token, proxy_host, mutating, connect, call, restart)
            return
        if browser:
            from queue_browser_fixture import exercise_browser
            exercise_browser(image, origin, restart, Proxy, browser)
            return
        code,headers,data = call('POST','/api/queue/sessions',mutating)
        assert code == 201,(code,data)
        owner = json.loads(data)['owner']
        cookie = headers['set-cookie'].split(';',1)[0]
        assert 'Secure' in headers['set-cookie']
        base = f'/api/queue/owners/{owner}'
        payload = (b'--test\r\nContent-Disposition: form-data; name="files"; filename="photo.png"\r\n\r\n'
                   + PNG + b'\r\n--test--\r\n')
        auth = {'Cookie':cookie}
        code,_,data = call('POST',base+'/batches',mutating | auth | {'Content-Type':'multipart/form-data; boundary=test',
                           'Idempotency-Key':uuid.uuid4().hex,'X-File-Count':'1'},payload)
        assert code == 202,data
        batch_path = base+'/batches/'+json.loads(data)['batch']
        def wait_state(target,state):
            for _ in range(120):
                code,_,data = call('GET',target,auth)
                assert code==200,data
                dto = json.loads(data)
                if 'jobs' in dto:
                    dto = dto['jobs'][0]
                if dto['state']==state:
                    return dto
                assert dto['state'] not in ('failed','cancelled'),dto
                time.sleep(0.04)
            raise RuntimeError(f'Queue did not reach {state}')
        job = base+'/jobs/'+wait_state(batch_path,'ready')['id']
        assert call('POST',batch_path+'/schedule',mutating | auth | {
            'Content-Type':'application/json', 'Idempotency-Key':uuid.uuid4().hex},
            json.dumps({job.rsplit('/', 1)[-1]: {'edge': 'png.to.qoi', 'options': {'strip_metadata': True}}}).encode())[0] == 202
        wait_state(job,'completed')
        code,headers,data = call('GET',job+'/result',auth)
        assert code == 200 and headers['cache-control'] == 'no-store'
        with Image.open(io.BytesIO(data)) as decoded, Image.open(io.BytesIO(PNG)) as source:
            assert decoded.format == 'QOI' and decoded.size == source.size
            assert decoded.convert('RGBA').tobytes() == source.convert('RGBA').tobytes()
        assert call('GET',job+'/result')[0] == 404
        print('PASS real HTTPS reverse proxy, cookie ownership and retained attachment stream')
    except BaseException:
        with suppress(RuntimeError, subprocess.SubprocessError):
            print(docker('inspect', '--format', '{{json .State}}', token), file=sys.stderr)
        with suppress(RuntimeError, subprocess.SubprocessError):
            print(docker('logs', token), file=sys.stderr)
        raise
    finally:
        if thread is not None:
            server.shutdown()
            thread.join(timeout=2)
        server.server_close()
        subprocess.run(['docker','rm','-f',token],capture_output=True,timeout=30)
        subprocess.run(['docker','network','rm',token],capture_output=True,timeout=30)
        mounts.close()
        temp.cleanup()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image')
    parser.add_argument('--mount-current-source', action='store_true')
    parser.add_argument('--browser', nargs='?', const='chromium', choices=('chromium', 'firefox', 'webkit'))
    args = parser.parse_args()
    exercise(args.image, args.mount_current_source, args.browser)
