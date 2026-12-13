"""Automatic, on-demand conversation test with a disposable Chrome window and real Rime."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from test_server import AI, Server, log_records, send


def check_same_window(server):
    cmd = ['/usr/bin/python3', '-B', AI / 'eval/dialogue_probe.py', '--fixture']
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, text=True) as app:
        try:
            for index, expected in [(0, '亮度'), (1, '学习'), (8, None), (9, None)]:
                print(index, file=app.stdin, flush=True)
                time.sleep(1 if not index else 0.4)
                send(server.sock, 'AIPC\tyixia\t一下', reply=False)
                words = send(server.sock, f'AIPP\t{time.monotonic()*1000+500:.0f}\t我想调一下')
                assert words and not words.startswith('ERR')
                if expected:
                    assert words.startswith(expected), (index, words)
        finally:
            app.terminate()


def main():
    driver = Path(os.environ.get('AIPINYIN_EVAL_DIR', AI / 'eval')) / 'rime_keys'
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        rime = root / 'rime'
        shutil.copytree(driver.parent / 'rime_ai', rime, ignore=shutil.ignore_patterns('*.userdb'))
        server = Server('--dialogue-apps', '*')
        questions = ['照片太暗了，你想怎么处理？', '训练时损失震荡，你想怎么处理？']
        try:
            for index, (label, question) in enumerate([('assistant', questions[0]), ('assistant', questions[1]),
                                                       ('user', questions[0])]):
                page = root / 'index.html'
                page.write_text(f'<meta charset=utf-8><article aria-label="{label}">{question}</article>'
                                '<textarea autofocus></textarea>')
                cmd = ['google-chrome', f'--user-data-dir={root / str(index)}', '--no-first-run',
                       '--no-default-browser-check', '--disable-background-networking', '--disable-sync',
                       '--ozone-platform=wayland', '--force-renderer-accessibility', '--app=' + page.as_uri()]
                with subprocess.Popen(cmd, stderr=subprocess.DEVNULL) as browser:
                    try:
                        time.sleep(2)  # let the window acquire focus
                        result = subprocess.run([driver, rime, 'rime_ice'], input='\twoxiangtiaoyixia {space}\n',
                                                env=dict(os.environ, RIME_KEYS_GROUP_DELAY_MS='100', AIPINYIN_SOCKET=server.sock),
                                                text=True, capture_output=True, check=True, timeout=60)
                    finally:
                        browser.terminate()
                assert 'commit=我想调一下\tcands=' in result.stdout
                menu = result.stdout.split('commit=我想调一下\tcands=')[1].split('\t')[0].split('|')
                assert menu[0]
                if index < 2:
                    assert menu[0].startswith(('亮度', '学习')[index]), menu
            check_same_window(server)
        finally:
            server.stop()
            print('Dialogue status', [r.get('dialogue_status') for r in log_records(server.log_dir)
                                      if r['event'] == 'prediction'])
        predictions = [r for r in log_records(server.log_dir) if r['event'] == 'prediction']
        assert [bool(r.get('dialogue')) for r in predictions] == [True, True, False, True, True, False, False]
        assert all(isinstance(r['ctx'], int) and all(isinstance(c, int) for c in r['cands'])
                   for r in predictions if r.get('dialogue'))
        assert all(q not in (server.log_dir / 'decisions.jsonl').read_text() for q in questions)
        print('PASS  automatic dialogue, changed topic, ordinary fallback and length-only logging')


if __name__ == '__main__':
    main()
