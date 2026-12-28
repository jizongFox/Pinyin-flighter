"""Wayland AT-SPI experiment. Inspect only the synthetic child process we launch."""

import argparse
from contextlib import ExitStack
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import socket
import sys
import tempfile
import time

import gi

gi.require_version('Atspi', '2.0')
from gi.repository import Atspi, GLib
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
from dialogue import snapshot as read_dialogue


CASES = [('照片太暗了，你想怎么处理？', '我想调一下'),
         ('训练时损失震荡，你想怎么处理？', '我想调一下'),
         ('你觉得联想还是纠错更需要改进？', '我想先改'),
         ('你觉得标题还是正文更需要改进？', '我想先改'),
         ('电影票买好了，你去哪儿？', '我打算去'),
         ('医生预约好了，你去哪儿？', '我打算去')]
TARGETS = [('亮度', '曝光'), ('学习率',), ('联想', '纠错'), ('标题', '正文'), ('电影院',), ('医院',)]


def fixture():
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk
    loop = GLib.MainLoop()
    win = Gtk.Window(title='Pinyin context test')
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    win.set_child(box)
    peer = Gtk.TextView(editable=False, focusable=False)
    editor = Gtk.TextView()
    password = Gtk.PasswordEntry()
    for widget, label in [(peer, 'assistant'), (editor, 'draft'), (password, 'password')]:
        widget.update_property([Gtk.AccessibleProperty.LABEL], [label])
        box.append(widget)
    buf = editor.get_buffer()
    other = Gtk.Window(title='Pinyin separate conversation')
    alternate = Gtk.TextView()
    alternate.update_property([Gtk.AccessibleProperty.LABEL], ['draft'])
    alternate.get_buffer().set_text('另一个窗口')
    other.set_child(alternate)

    def update(index):
        if index < len(CASES):
            question, draft = CASES[index]
            peer.get_buffer().set_text(question)
            buf.set_text(draft + '后文')
            editor.grab_focus()
            buf.place_cursor(buf.get_iter_at_offset(len(draft)))
        elif index == len(CASES):
            buf.delete(buf.get_iter_at_offset(2), buf.get_end_iter())
        elif index == len(CASES) + 1:
            buf.place_cursor(buf.get_start_iter())
        elif index == len(CASES) + 2:
            password.grab_focus()
        else:
            other.present()
            alternate.grab_focus()

    def command(stream, _condition):
        line = stream.readline()
        if not line:
            loop.quit()
            return False
        update(int(line))
        return True

    update(0)
    win.present()
    GLib.io_add_watch(sys.stdin, GLib.PRIORITY_DEFAULT, GLib.IO_IN, command)
    GLib.timeout_add_seconds(30, loop.quit)
    loop.run()


def nodes(parent, depth=0):
    if depth > 20:
        return
    yield parent
    for index in range(parent.get_child_count()):
        child = parent.get_child_at_index(index)
        if child:
            yield from nodes(child, depth + 1)


def snapshot(window):
    # Test the same role and focus checks used by the on-demand reader.
    for node in nodes(window):
        if node.get_state_set().contains(Atspi.StateType.FOCUSED) and node.get_name() == 'draft':
            return read_dialogue(node)


def discover(pid):
    desktop = Atspi.get_desktop(0)
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        if app and app.get_process_id() == pid:
            return app


def terminal_dialogue(text):
    # Test-only format. Do not infer a speaker from arbitrary shell output.
    match = re.search(r'(?:^|\n)上一轮：([^\r\n]{1,64})\r?\n草稿：([^\r\n]{1,32})\Z', text)
    return match.groups() if match else None


def terminal_snapshot(window):
    for node in nodes(window):
        if node.get_role() != Atspi.Role.TERMINAL or not node.get_state_set().contains(Atspi.StateType.FOCUSED):
            continue
        pos = node.get_caret_offset()
        if pos > 0 and not Atspi.Text.get_n_selections(node):
            return terminal_dialogue(Atspi.Text.get_text(node, max(0, pos - 128), pos))


def verify(child, browser, terminal, trigger):
    samples = []
    cases = CASES[:1] if browser or terminal else CASES + [(CASES[-1][0], '我打'), (CASES[-1][0], ''), None, None]
    reader = terminal_snapshot if terminal else snapshot
    for index, expected in enumerate(cases):
        if index:
            print(index, file=child.stdin, flush=True)
        end = time.monotonic() + 6
        while time.monotonic() < end:
            while GLib.MainContext.default().iteration(False):
                pass
            try:
                app = discover(child.pid)
                if app:
                    app.clear_cache()
                    windows = [app.get_child_at_index(i) for i in range(app.get_child_count())]
                    actual = [pair for win in windows if (pair := reader(win)) is not None]
                    if trigger is not None and any(n.get_role() == Atspi.Role.TERMINAL and
                            n.get_state_set().contains(Atspi.StateType.FOCUSED) for n in nodes(app)):
                        # VTE can miss output emitted before the accessibility tree is ready.
                        os.write(trigger, b'go\n')
                        trigger = None
                    if expected is None:
                        focused = [n for n in nodes(app) if n.get_state_set().contains(Atspi.StateType.FOCUSED)]
                        if index == len(CASES) + 2:
                            ready = any(n.get_role() == Atspi.Role.PASSWORD_TEXT for n in focused)
                        else:
                            ready = any(win.get_name() == 'Pinyin separate conversation' and any(
                                n.get_state_set().contains(Atspi.StateType.FOCUSED) for n in nodes(win)) for win in windows)
                        if ready and not actual:
                            break
                    elif actual == [expected]:
                        if index < len(CASES):
                            samples.append(actual[0])
                        break
            except GLib.Error:
                pass
            time.sleep(.08)
        else:
            if app:
                print([(n.get_role_name(), n.get_name() in ('assistant', 'draft'), n.is_text(), n.get_state_set().contains(Atspi.StateType.EDITABLE),
                        n.get_state_set().contains(Atspi.StateType.FOCUSED)) for n in nodes(app)
                       if n.is_text() or n.get_state_set().contains(Atspi.StateType.FOCUSED)][:25])
            raise RuntimeError(f'AT-SPI fixture did not match step {index}, registered={bool(app)}')
    return samples


def check_menu(samples, folder, path, source):
    rime = folder / 'rime'
    shutil.copytree(source / 'rime_ai', rime, ignore=shutil.ignore_patterns('build', '*.userdb'))
    lines = []
    for peer, draft in samples:
        prefix, keys = {'我想调一下': ('我想调', 'yixia'), '我想先改': ('我想先', 'gai'),
                        '我打算去': ('我打算', 'qu')}[draft]
        lines.append(f'对方：{peer} 我：{prefix}\t{keys} {{space}} 1\n')
    env = dict(os.environ, AIPINYIN_SOCKET=path)
    env.setdefault('RIME_KEYS_GROUP_DELAY_MS', '350')  # past predict_guard_ms
    proc = subprocess.run([source / 'rime_keys', rime, 'rime_ice'], input=''.join(lines), text=True,
                          capture_output=True, check=True, timeout=90, env=env)
    blocks = proc.stdout.strip().split('\n\n')
    if len(blocks) != len(samples):
        raise RuntimeError('missing Rime output')
    hits = shown = 0
    for block, targets, (_, draft) in zip(blocks, TARGETS, samples):
        rows = [dict(x.split('=', 1) for x in line.split('\t')[1:]) for line in block.splitlines()]
        menu = rows[1]['cands'].split('|')
        print('Rime', draft, rows[1]['commit'], menu[:3], rows[1]['ms'])
        if not draft.endswith(rows[1]['commit']) or not rows[1]['commit']:
            raise RuntimeError('unexpected commit')
        if not menu[0]:
            continue
        if rows[2]['commit'] != menu[0]:
            raise RuntimeError('first selection mismatch')
        shown += 1
        hits += bool(set(menu[:3]).intersection(targets))
    print('Rime first selections verified', shown, 'of', len(samples), 'top 3 hits', hits)
    return shown == len(samples)


def compare(samples, folder, source):
    """Run the captured fixture pairs through an isolated, text-free service."""
    ai = Path(__file__).resolve().parents[1]
    path = str(folder / 'probe.sock')
    cmd = [ai / '.venv/bin/python', '-B', ai / 'server/aipinyin_server.py', '--socket', path,
           '--log-dir', folder / 'log', '--no-log-text']

    def predict(ctx):
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(3)
            conn.connect(path)
            conn.sendall(f'AIPP\t{time.monotonic()*1000+500:.0f}\t{ctx}\n'.encode())
            line = conn.makefile(encoding='utf-8').readline().strip()
            if not line or line.startswith('ERR'):
                raise RuntimeError('prediction unavailable')
            return line.split('\t')[:3]

    with subprocess.Popen(cmd, env=dict(os.environ, HF_HUB_OFFLINE='1'), stderr=subprocess.DEVNULL) as server:
        try:
            log = folder / 'log/decisions.jsonl'
            end = time.monotonic() + 90
            while server.poll() is None and time.monotonic() < end:
                if log.exists() and 'model loaded' in log.read_text():
                    break
                time.sleep(.2)
            else:
                raise RuntimeError('test model failed to start')
            hits = [0, 0]
            for (peer, draft), targets in zip(samples, TARGETS):
                # The wire format is line-oriented, so use a single-line speaker boundary.
                results = [predict(draft), predict(f'对方：{peer} 我：{draft}')]
                for i, words in enumerate(results):
                    hits[i] += bool(set(words).intersection(targets))
                print('synthetic', draft, *results)
            print('top 3, draft vs dialogue', hits, 'of', len(samples))
            all_shown = not source or check_menu(samples, folder, path, source)
        finally:
            server.terminate()
    records = [json.loads(line) for line in log.read_text().splitlines()]
    predictions = [r for r in records if r['event'] == 'prediction']
    if len(predictions) < len(samples)*2 or not all(isinstance(r['ctx'], int) and all(
            isinstance(c, int) for c in r['cands']) for r in predictions):
        raise RuntimeError('unexpected test log contents')
    print('prediction log contains lengths only')
    if source:
        print('Rime prediction ms, remaining ms', [(r['ms'], r['slack_ms']) for r in predictions[len(samples)*2:]])
    if not all_shown:
        raise RuntimeError('some predictions did not reach the menu')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--browser', action='store_true')
    mode.add_argument('--terminal', action='store_true')
    parser.add_argument('--model', action='store_true')
    parser.add_argument('--rime', type=Path, help='eval directory with rime_keys and rime_ai from setup_rime.sh')
    parser.add_argument('--fixture', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fixture:
        fixture()
        return
    with tempfile.TemporaryDirectory(prefix='ime-probe-') as folder, ExitStack() as stack:
        cmd = [sys.executable, __file__, '--fixture']
        trigger = None
        if args.terminal:
            question, draft = CASES[0]
            fifo = str(Path(folder) / 'ready')
            os.mkfifo(fifo, 0o600)
            trigger = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
            stack.callback(os.close, trigger)
            cmd = ['ptyxis', '--standalone', '--title', 'Pinyin fixture', '--', sys.executable, '-c',
                   'import signal, sys\nsignal.alarm(15)\nopen(sys.argv[1]).readline()\n'
                   'print(sys.argv[2], end="", flush=True)\nsignal.pause()', fifo, f'上一轮：{question}\n草稿：{draft}']
        if args.browser:
            page = Path(folder) / 'index.html'
            question, draft = CASES[0]
            page.write_text(f'<meta charset=utf-8><article aria-label="assistant">{question}</article>'
                            f'<textarea autofocus aria-label="draft">{draft}后文</textarea>'
                            '<script>onload=()=>{let e=document.querySelector("[autofocus]");'
                            f'e.focus();e.setSelectionRange({len(draft)},{len(draft)})}}</script>')
            cmd = ['google-chrome', '--user-data-dir=' + folder, '--no-first-run', '--no-default-browser-check',
                   '--disable-background-networking', '--disable-sync', '--ozone-platform=wayland',
                   '--force-renderer-accessibility', '--app=' + page.as_uri()]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, text=True, env=dict(os.environ, GTK_A11Y='atspi')) as child:
            try:
                samples = verify(child, args.browser, args.terminal, trigger)
                print('AT-SPI passed', len(samples), 'dialogues')
            finally:
                child.terminate()
                try:
                    child.wait(5)
                except subprocess.TimeoutExpired:
                    child.kill()
        if args.model or args.rime:
            compare(samples, Path(folder), args.rime)


if __name__ == '__main__':
    main()
