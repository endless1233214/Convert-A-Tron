"""Playwright end-to-end checks against the exact candidate and disposable TLS proxy."""
from __future__ import annotations

import io
import re
import secrets
import subprocess
import time
import uuid
import wave

from PIL import Image
from playwright.sync_api import expect, sync_playwright


def image_file(name, fmt, color):
    data = io.BytesIO()
    Image.new('RGB', (40, 32), color).save(data, format=fmt)
    return {'name': name, 'mimeType': 'application/octet-stream', 'buffer': data.getvalue()}


def audio_file(name='tone.wav'):
    data = io.BytesIO()
    with wave.open(data, 'wb') as wav:
        wav.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        wav.writeframes(bytes(16000))
    return {'name': name, 'mimeType': 'audio/wav', 'buffer': data.getvalue()}


def long_video(image):
    data = subprocess.check_output([
        'docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--entrypoint', 'ffmpeg', image,
        '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=blue:size=1280x720:rate=60',
        '-t', '36', '-threads', '2', '-c:v', 'libx264', '-preset', 'ultrafast', '-f', 'matroska', 'pipe:1',
    ], timeout=90)
    assert 0 < len(data) < 1024 * 1024
    return {'name': 'progress.mkv', 'mimeType': 'video/x-matroska', 'buffer': data}


def exercise_browser(image, origin, restart, proxy, engine):
    media = long_video(image)
    with sync_playwright() as playwright:
        launch = {'args': ['--no-proxy-server', '--host-resolver-rules=MAP queue.example.test 127.0.0.1']}
        browser = getattr(playwright, engine).launch(**(launch if engine == 'chromium' else {}))
        context = browser.new_context(ignore_https_errors=True, accept_downloads=True)
        page = context.new_page()
        javascript_errors = []
        page.on('pageerror', lambda error: javascript_errors.append(str(error)))
        page.set_default_timeout(12000)
        page.goto(origin)
        expect(page.get_by_role('heading', name='Add files')).to_be_visible()
        expect(page.locator('#batch-submit')).to_be_disabled()

        def upload(files):
            page.locator('#batch-files').set_input_files(files)
            expect(page.locator('#batch-submit')).to_be_enabled()
            with page.expect_response(lambda response: response.request.method == 'POST'
                                      and response.url.endswith('/batches')) as response:
                page.get_by_role('button', name='Upload and identify').click()
            assert response.value.status == 202, response.value.text()
            return response.value.url + '/' + response.value.json()['batch']

        def row(name, tab=page):
            return tab.locator('.batch-job').filter(has=tab.get_by_role('heading', name=name, exact=True))

        def state(name, label, tab=page, timeout=18000):
            expect(row(name, tab).locator('.batch-state')).to_have_text(label, timeout=timeout)

        def download(name, prefix):
            with page.expect_download() as event:
                page.get_by_role('link', name=f'Download result for {name}').click()
            with event.value.path().open('rb') as stream:
                assert stream.read(len(prefix)) == prefix
            return event.value.url

        page.evaluate("""() => {
            window.measuredUpload = false;
            new MutationObserver(() => {
                window.measuredUpload ||= document.querySelector('#upload-progress').hasAttribute('value');
            }).observe(document.querySelector('#upload-progress'), {attributes: true});
        }""")
        batch_url = upload([image_file('first.png', 'PNG', 'green'), image_file('second.bmp', 'BMP', 'blue'),
                            audio_file(), {'name': 'unknown.bin', 'mimeType': 'text/plain', 'buffer': b'opaque data'}])
        assert proxy.last_upload_length > 16000
        assert page.evaluate('window.measuredUpload')
        for name in ['first.png', 'second.bmp', 'tone.wav']:
            state(name, 'Choose an output')
        state('unknown.bin', 'Failed')
        expect(row('unknown.bin')).to_contain_text('could not be identified')
        expect(row('first.png')).to_contain_text('40 × 32')
        expect(row('tone.wav')).to_contain_text('pcm_s16le')

        # Another tab has the same authorized history. A different browser context cannot reuse a public selector.
        proxy.conditional_read.clear()
        tab = context.new_page()
        tab.goto(origin)
        state('first.png', 'Choose an output', tab)
        tab.bring_to_front()
        assert proxy.conditional_read.wait(35), 'No conditional batch poll reached the HTTPS upstream'
        page.bring_to_front()
        anonymous = browser.new_context(ignore_https_errors=True)
        outsider = anonymous.new_page()
        outsider.goto(origin)
        assert outsider.evaluate('(url) => fetch(url).then(response => response.status)', batch_url) == 404

        shared = page.get_by_label('Shared output')
        shared.select_option('jpg')
        expect(page.locator('#shared-note')).to_contain_text('2 of 3')
        page.get_by_role('button', name='Apply to compatible files').click()
        expect(row('first.png').get_by_role('combobox')).to_have_value('png.to.jpg')
        expect(row('second.bmp').get_by_role('combobox')).to_have_value('bmp.to.jpg')
        expect(row('first.png')).to_contain_text('Alpha is composited over white by default')
        expect(row('tone.wav').get_by_role('combobox')).to_have_value('')
        row('second.bmp').get_by_role('combobox').select_option('bmp.to.png')
        row('first.png').get_by_label('Quality (1–100)').fill('82')
        row('first.png').get_by_label('Background color (hex)').fill('#203040')
        row('second.bmp').get_by_label('Remove metadata').check()
        expect(row('second.bmp').get_by_label('Quality (1–100)')).to_have_count(0)

        proxy.drop_schedule = True
        sent = []
        page.on('request', lambda req: sent.append(req.url) if req.url.endswith('/schedule') else None)
        observed = []
        def record(response):
            name = response.url.rsplit('/', 1)[-1]
            if name in {'schedule', 'operations'}:
                observed.append((name, response.status))
        page.on('response', record)
        page.get_by_role('button', name='Convert selected files').click()
        expect(page.locator('#batch-feedback')).to_have_text('Selected files queued.')
        assert proxy.dropped_schedule.is_set() and sent == [batch_url + '/schedule'], observed
        assert ('schedule', 502) in observed and ('operations', 200) in observed, observed
        state('first.png', 'Ready to download')
        state('second.bmp', 'Ready to download')
        state('first.png', 'Ready to download', tab)
        page.get_by_role('button', name='Cancel pending files').click()
        state('tone.wav', 'Cancelled')
        state('first.png', 'Ready to download')
        native_url = download('first.png', b'\xff\xd8\xff')
        download('second.bmp', b'\x89PNG\r\n')
        assert outsider.evaluate('(url) => fetch(url).then(response => response.status)', native_url) == 404
        page.reload()
        state('first.png', 'Ready to download')
        expect(row('first.png')).to_contain_text('Download available until')
        expect(row('first.png')).to_contain_text('Quality 82')
        expect(row('first.png')).to_contain_text('Background #203040')
        expect(row('second.bmp')).to_contain_text('Remove metadata')
        page.get_by_role('button', name='Delete result first.png').click()
        expect(page.get_by_role('link', name='Download result for first.png')).to_have_count(0)
        expect(page.locator('.batch-state').get_by_text('Result deleted', exact=True)).to_be_visible()
        assert page.evaluate('(url) => fetch(url).then(response => response.status)', native_url) == 404

        # Browser-native multipart framing is forwarded unchanged. The per-file cap is enforced by
        # the application below the proxy's aggregate cap, and the proxy rejects over-limit requests.
        status_for_size = """async ([url, bytes]) => {
            const body = new FormData();
            body.append('files', new File([new Uint8Array(bytes)], 'oversized.bin'));
            const response = await fetch(url, {method: 'POST', body, headers: {
                'X-Queue-Request': '1', 'X-File-Count': '1', 'Idempotency-Key': crypto.randomUUID()
            }});
            return [response.status, (await response.text()).includes('limit')];
        }"""
        intake = batch_url.rsplit('/', 1)[0]
        assert page.evaluate(status_for_size, [intake, 1024 * 1024 + 1])[0] == 413
        assert proxy.last_upload_length > 1024 * 1024
        assert page.evaluate(status_for_size, [intake, 2 * 1024 * 1024 + 1]) == [413, False]
        # Keep the fault active until the browser settles the upload. A browser
        # can retry the same request on a new connection after the partial write.
        proxy.interrupted_upload.clear()
        proxy.break_upload = True
        try:
            page.locator('#batch-files').set_input_files({
                'name': 'interrupted-upload.bin', 'mimeType': 'application/octet-stream', 'buffer': bytes(512 * 1024),
            })
            page.get_by_role('button', name='Upload and identify').click()
            assert proxy.interrupted_upload.wait(10)
            expect(page.locator('#batch-feedback')).to_contain_text(
                re.compile('upload was interrupted|upload could not be confirmed', re.I)
            )
            expect(page.locator('#batch-history')).not_to_contain_text('interrupted-upload.bin')
        finally:
            proxy.break_upload = False

        proxy.drop_intake = True
        intake_posts = []
        page.on('request', lambda req: intake_posts.append(req.url)
                if req.method == 'POST' and req.url.endswith('/batches') else None)
        page.locator('#batch-files').set_input_files([image_file('ack.png', 'PNG', 'green')])
        page.get_by_role('button', name='Upload and identify').click()
        expect(page.locator('#batch-feedback')).to_contain_text('could not be confirmed')
        assert proxy.lost_intake
        page.get_by_role('button', name='Upload and identify').click()
        state('ack.png', 'Choose an output')
        assert len(intake_posts) == 1
        expect(page.locator(f'[data-batch="{proxy.lost_intake}"]')).to_have_count(1)
        page.get_by_role('button', name='Cancel file ack.png').click()
        state('ack.png', 'Cancelled')

        gif = io.BytesIO()
        tiff = io.BytesIO()
        first = Image.new('RGB', (40, 32), 'red')
        second = Image.new('RGB', (40, 32), 'blue')
        first.save(gif, 'GIF', save_all=True, append_images=[second], duration=[40, 80], loop=1)
        first.save(tiff, 'TIFF', save_all=True, append_images=[second])
        upload([
            {'name': 'animation.gif', 'mimeType': 'image/gif', 'buffer': gif.getvalue()},
            {'name': 'pages.tiff', 'mimeType': 'image/tiff', 'buffer': tiff.getvalue()},
        ])
        state('animation.gif', 'Choose an output')
        state('pages.tiff', 'Choose an output')
        animation = row('animation.gif')
        animation.get_by_label('Output for animation.gif').select_option('gif.to.webp')
        animation.get_by_label('Frame', exact=True).select_option('1')
        animation.get_by_label('Preserve all frames').check()
        expect(animation.get_by_label('Frame', exact=True)).to_be_hidden()
        animation.get_by_label('Quality (1–100)').fill('85')
        animation.get_by_label('Lossless encoding').check()
        expect(animation.get_by_label('Quality (1–100)')).to_be_hidden()
        pages = row('pages.tiff')
        pages.get_by_label('Output for pages.tiff').select_option('tiff.to.tiff')
        pages.get_by_label('Page', exact=True).select_option('1')
        page.get_by_role('button', name='Convert selected files').click()
        state('animation.gif', 'Ready to download')
        state('pages.tiff', 'Ready to download')
        expect(animation).to_contain_text('Accepted settings')
        expect(animation).to_contain_text('Lossless')
        expect(animation).to_contain_text('Preserve frames')
        expect(animation).not_to_contain_text('Quality 85')
        expect(pages).to_contain_text('Page 2')

        # Drive a real conversion through graceful teardown and recover its interrupted attempt on the same store.
        upload([media])
        state('progress.mkv', 'Choose an output')
        row('progress.mkv').get_by_role('combobox').select_option('mkv.to.webm')
        page.get_by_role('button', name='Convert selected files').click()
        expect(row('progress.mkv')).to_contain_text('s of output media processed', timeout=30000)
        assert row('progress.mkv').locator('progress').get_attribute('value') is None
        restart()
        page.reload()
        state('progress.mkv', 'Interrupted')
        page.get_by_role('button', name='Retry once progress.mkv').click()
        expect(page.get_by_role('button', name='Retry once progress.mkv')).to_have_count(0)
        expect(row('progress.mkv')).to_contain_text('s of output media processed', timeout=30000)
        page.get_by_role('button', name='Cancel file progress.mkv').click()
        state('progress.mkv', 'Cancelled')
        expect(row('progress.mkv').get_by_role('link')).to_have_count(0)

        # Four stale HTTP-only cookies previously blocked enrollment indefinitely.
        def wait_for_session_cookies(expected_names):
            deadline = time.monotonic() + 5
            while True:
                cookies = anonymous.cookies(origin)
                if {cookie['name'] for cookie in cookies} == expected_names and len(cookies) == len(expected_names):
                    return cookies
                if time.monotonic() >= deadline:
                    raise AssertionError(f'Expected {len(expected_names)} session cookies, found {len(cookies)}')
                outsider.wait_for_timeout(50)

        anonymous.add_cookies([
            {'name': '__Host-catq-' + uuid.uuid4().hex, 'value': secrets.token_urlsafe(32), 'url': origin + '/',
             'httpOnly': True, 'sameSite': 'Strict', 'secure': True}
            for _ in range(4)
        ])
        with outsider.expect_response(lambda response: response.request.method == 'GET'
                                      and response.url.endswith('/api/queue/sessions')) as pruned:
            outsider.reload()
        assert pruned.value.ok and pruned.value.json()['owners'] == []
        expect(outsider.locator('#history-empty')).to_be_visible()
        wait_for_session_cookies(set())
        drop = outsider.evaluate_handle("""() => {
            const data = new DataTransfer();
            data.items.add(new File(['unknown'], 'dropped.bin'));
            return data;
        }""")
        outsider.locator('#batch-upload').dispatch_event('drop', {'dataTransfer': drop})
        expect(outsider.locator('#batch-staged')).to_contain_text('dropped.bin')
        with outsider.expect_response(lambda response: response.request.method == 'POST'
                                      and response.url.endswith('/api/queue/sessions')) as enrolled:
            outsider.get_by_role('button', name='Upload and identify').click()
        assert enrolled.value.status == 201
        state('dropped.bin', 'Failed', outsider)
        cookie, = wait_for_session_cookies({'__Host-catq-' + enrolled.value.json()['owner']})
        assert cookie['httpOnly'] and cookie['secure']
        assert outsider.evaluate('localStorage.length + sessionStorage.length') == 0
        outsider.set_viewport_size({'width': 390, 'height': 840})
        assert outsider.evaluate('document.documentElement.scrollWidth <= innerWidth')
        # Give the additional media check its own owner after the mixed-batch quota assertions.
        page = browser.new_context(ignore_https_errors=True, accept_downloads=True).new_page()
        page.on('pageerror', lambda error: javascript_errors.append(str(error)))
        page.goto(origin)
        upload([audio_file('opus-source.wav')])
        state('opus-source.wav', 'Choose an output', page)
        opus = row('opus-source.wav', page)
        opus.get_by_label('Output for opus-source.wav').select_option('wav.to.ogg')
        opus.get_by_label('Audio codec', exact=True).select_option('opus')
        opus.get_by_label('Audio bitrate (kbps)').select_option('64')
        opus.get_by_label('Audio channels').select_option('2')
        page.get_by_role('button', name='Convert selected files').click()
        state('opus-source.wav', 'Ready to download', page)
        page.reload()
        state('opus-source.wav', 'Ready to download', page)
        expect(opus).to_contain_text('Audio codec Opus')
        expect(opus).to_contain_text('Audio bitrate (kbps) 64')
        expect(opus).to_contain_text('Audio channels 2')
        download('opus-source.wav', b'OggS')

        assert not javascript_errors, javascript_errors
        browser.close()

    print(f'PASS {engine} {browser.version} HTTPS mixed batches, upload framing and limits, interruption, lost '
          'intake and schedule acknowledgements, ownership, reload, progress, cancellation, retry, stale sessions '
          'and native downloads', flush=True)
