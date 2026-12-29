"""Predictions that know the conversation on screen: server/dialogue.py, and with --model the whole chain.

usage: /usr/bin/python3 tests/test_dialogue.py            # the reader alone, no GPU
       /usr/bin/python3 tests/test_dialogue.py --model    # plus real librime, a test server and the model
A private D-Bus with a made-up desktop and temporary databases replace the real ones. Nothing appears on
screen and no real conversation is read.
"""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from gi.repository import Gio, GLib

AI = Path(__file__).resolve().parent.parent
READER = AI / 'server/dialogue.py'
WITH_MODEL = '--model' in sys.argv
LONG = '把上周导出的季度报表按部门拆开再合并成一份带目录和页码的完整文档发给大家核对一遍'
INTERFACES = Gio.DBusNodeInfo.new_for_xml('''<node>
  <interface name="org.a11y.Bus"><method name="GetAddress"><arg direction="out" type="s"/></method></interface>
  <interface name="org.a11y.atspi.Accessible">
    <method name="GetChildren"><arg direction="out" type="a(so)"/></method>
    <method name="GetState"><arg direction="out" type="au"/></method>
    <property name="Name" type="s" access="read"/>
  </interface></node>''').interfaces


class Desktop:
    """An accessibility bus with one application that never answers and one with the given windows."""

    def __init__(self):
        self.daemon = subprocess.Popen(['dbus-daemon', '--session', '--nofork', '--print-address'], stdout=subprocess.PIPE, text=True)
        self.address = self.daemon.stdout.readline().strip()
        self.windows = []  # (title, active)
        threading.Thread(target=GLib.MainLoop().run, daemon=True).start()
        self.app, self.registry = self.connect(), self.connect()
        self.serve(self.app, '/app')
        for i in range(3):
            self.serve(self.app, f'/window/{i}')
        never = GLib.MainContext()
        never.push_thread_default()  # calls to it wait for a loop that never runs
        self.stuck = self.connect()
        self.serve(self.stuck, '/app')
        never.pop_thread_default()
        self.serve(self.registry, '/org/a11y/atspi/accessible/root')
        self.registry.register_object('/org/a11y/bus', INTERFACES[0], self.answer, None, None)
        for name in ('org.a11y.Bus', 'org.a11y.atspi.Registry'):
            self.registry.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'RequestName',
                                    GLib.Variant('(su)', (name, 0)), None, Gio.DBusCallFlags.NONE, 1000, None)

    def connect(self):
        flags = Gio.DBusConnectionFlags
        return Gio.DBusConnection.new_for_address_sync(self.address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION)

    def serve(self, connection, path):
        connection.register_object(path, INTERFACES[1], self.answer, self.name, None)

    def answer(self, _connection, _sender, path, _interface, method, _args, call):
        if method == 'GetAddress':
            call.return_value(GLib.Variant('(s)', (self.address,)))
        elif method == 'GetState':
            call.return_value(GLib.Variant('(au)', ([2 * self.windows[int(path[-1])][1], 0],)))
        elif path == '/app':
            name = self.app.get_unique_name()
            call.return_value(GLib.Variant('(a(so))', ([(name, f'/window/{i}') for i in range(len(self.windows))],)))
        else:
            call.return_value(GLib.Variant('(a(so))', ([(c.get_unique_name(), '/app') for c in (self.stuck, self.app)],)))

    def name(self, _connection, _sender, path, _interface, _property):
        return GLib.Variant('s', self.windows[int(path[-1])][0])


def write_opencode(path):
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as db:
        db.executescript('''create table session_v2 (id text primary key, parent_id text, title text);
            create table session_message (id text primary key, session_id text, type text, seq integer, time_created integer);
            create table session_part (message_id text, ordinal integer, type text, data text);''')
        photo = [('user', []), ('assistant', [('text', '先看一下照片。'), ('tool', '')]), ('user', []),
                 ('assistant', [('reasoning', '想'), ('text', '**照片太暗了**，\n\n你想怎么处理？'), ('text', ' \n')]), ('assistant', [('tool', '')])]
        training = [('user', []), ('assistant', [('text', '甲' * 200 + '训练时损失震荡，你想怎么处理？')])]
        for key, parent, title, messages in [
                ('photo', None, '修照片 — 第二版', photo), ('photo-helper', 'photo', '修照片 — 第二版', training),
                ('training', None, LONG, training), ('twin-1', None, '同名', photo), ('twin-2', None, '同名', training),
                ('fresh', None, '还没有回复', [('user', [])])]:
            db.execute('insert into session_v2 values (?, ?, ?)', (key, parent, title))
            for seq, (kind, parts) in enumerate(messages):
                db.execute('insert into session_message values (?, ?, ?, ?, ?)', (f'{key}-{seq}', key, kind, seq, 1000 * (seq + 1)))
                db.executemany('insert into session_part values (?, ?, ?, ?)',
                               [(f'{key}-{seq}', n, t, json.dumps({'type': t, 'text': x})) for n, (t, x) in enumerate(parts)])


def write_orca(folder, place, tab):
    """Orca showing `tab` in workspace `place`; another workspace has its own active tab."""
    profile = folder / 'profiles/local-default/profile-state.db'
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.unlink(missing_ok=True)
    other = dict(id='t0', contentType='agent-session', agentSessionAgent='opencode', entityId='orca-0')
    parts = {('activeWorktreeId',): place}
    for where, shown in (('folder:其他', other), ('repo::/家/项目', tab)):
        parts.update({('activeGroupIdByWorktree', where): 'g2', ('unifiedTabs', where): [dict(other, id='t9'), shown],
                      ('tabGroups', where): [{'id': 'g1', 'activeTabId': 't9'}, {'id': 'g2', 'activeTabId': shown['id']}]})
    with sqlite3.connect(profile) as db:
        db.execute('create table profile_state_document_parts (domain text, part_key text, payload text)')
        db.executemany("insert into profile_state_document_parts values ('workspaceSession', ?, ?)",
                       [(json.dumps(k, ensure_ascii=False, separators=(',', ':')), json.dumps(v)) for k, v in parts.items()])
    if not (folder / 'agent-session-domain.db').exists():
        with sqlite3.connect(folder / 'agent-session-domain.db') as db:
            db.execute('create table agent_session_records (session_id text, adopted_native_id text)')
            db.executemany('insert into agent_session_records values (?, ?)', [('orca-0', 'photo'), ('orca-1', 'training'), ('orca-2', None)])


class DialogueTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='aip-dialogue-', dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None)
        cls.folder = Path(cls.temp.name)
        write_opencode(cls.folder / 'data/opencode/opencode.db')
        cls.desktop = Desktop()
        cls.env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=cls.desktop.address, XDG_DATA_HOME=str(cls.folder / 'data'),
                       XDG_CONFIG_HOME=str(cls.folder / 'config'))

    @classmethod
    def tearDownClass(cls):
        cls.desktop.daemon.kill()
        cls.temp.cleanup()

    def ask(self, windows, process='python3', questions=1, **env):
        """The reader's answer to the last of `questions` sent at once."""
        self.desktop.windows = windows
        own = Path('/proc/self/comm').read_text()
        Path('/proc/self/comm').write_text(process)
        ours, theirs = socket.socketpair(type=socket.SOCK_SEQPACKET)
        with theirs:
            reader = subprocess.Popen(['/usr/bin/python3', '-B', READER, str(theirs.fileno())], pass_fds=(theirs.fileno(),),
                                      env=dict(self.env, **env))
        try:
            ours.settimeout(10)
            for n in range(1, questions + 1):
                ours.send(str(n).encode())
            while True:
                answer = json.loads(ours.recv(8192))
                if answer.pop('question') == questions:
                    return answer
        finally:
            ours.close()
            self.assertEqual(reader.wait(10), 0)
            Path('/proc/self/comm').write_text(own)

    def test_terminal_title_names_the_conversation(self):
        photo = dict(status='ready', conversation='photo', reply='**照片太暗了**， 你想怎么处理？', sent=3.0)
        for title in ('OC | 修照片 — 第二版', 'OC | 修照片 — 第二版 — opencode -c'):
            self.assertEqual(self.ask([('别的窗口', False), (title, True)]), photo)
        self.assertEqual(self.ask([('OC | 修照片 — 第二版', True)], questions=20), photo)
        cut = self.ask([(f'OC | {LONG[:37]}… — opencode', True)])
        self.assertEqual((cut['conversation'], len(cut['reply'])), ('training', 150))
        self.assertTrue(cut['reply'].endswith('甲训练时损失震荡，你想怎么处理？'))

    def test_uncertain_means_no_text(self):
        for windows, status in [([], 'no_window'), ([('OC | 修照片 — 第二版', False)], 'no_window'), ([('微信', True)], 'other_window'),
                                ([('关于 OC | 修照片 — 第二版', True)], 'other_window'), ([('OC | 同名', True)], 'unclear'),
                                ([('OC | 没有这个会话', True)], 'unclear'), ([('OC | ', True)], 'unclear'),
                                ([(f'OC | {LONG[:20]}', True)], 'unclear'), ([('OC | 还没有回复', True)], 'no_reply')]:
            self.assertEqual(self.ask(windows), {'status': status}, windows)
        photo = [('OC | 修照片 — 第二版', True)]
        self.assertEqual(self.ask(photo, XDG_DATA_HOME='/nonexistent'), {'status': 'read_error'})
        self.assertEqual(self.ask(photo, DBUS_SESSION_BUS_ADDRESS='unix:path=/nonexistent'), {'status': 'read_error'})

    def test_orca_shows_its_active_tab(self):
        orca, tab = self.folder / 'config/orca', dict(id='t1', contentType='agent-session', agentSessionAgent='opencode', entityId='orca-1')
        for place, change, expected in [('repo::/家/项目', {}, 'training'), ('folder:其他', {}, 'photo'), ('folder:没有标签页', {}, None),
                                        ('repo::/家/项目', dict(contentType='terminal'), None), ('repo::/家/项目', dict(agentSessionAgent='codex'), None),
                                        ('repo::/家/项目', dict(entityId='orca-2'), None)]:
            write_orca(orca, place, dict(tab, **change))
            answer = self.ask([('Orca', True)], process='orca-ide')
            self.assertEqual((answer['status'], answer.get('conversation')), ('ready', expected) if expected else ('unclear', None), (place, change))
        self.assertEqual(self.ask([('Orca', True)]), {'status': 'other_window'})  # the title alone proves nothing

    @unittest.skipUnless(WITH_MODEL, 'needs --model')
    def test_whole_chain(self):
        subprocess.run([AI / 'eval/setup_rime.sh'], check=True, capture_output=True)
        path, log = str(self.folder / 'aip.sock'), self.folder / 'log'
        server = subprocess.Popen([AI / '.venv/bin/python', AI / 'server/aipinyin_server.py', '--dialogue', '--socket', path, '--log-dir', log],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=dict(self.env, HF_HUB_OFFLINE='1'))
        try:
            next(line for line in server.stderr if 'loaded in' in line)
            threading.Thread(target=server.stderr.read, daemon=True).start()

            def menus(title, *scripts):
                self.desktop.windows = [(title, True)]
                time.sleep(.6)  # the server asks again
                out = subprocess.run([AI / 'eval/rime_keys', AI / 'eval/rime_ai', 'rime_ice'], input=''.join(s + '\n' for s in scripts), text=True,
                                     capture_output=True, check=True, env=dict(os.environ, AIPINYIN_SOCKET=path, RIME_KEYS_GROUP_DELAY_MS='150')).stdout
                return [block.splitlines()[-1].split('cands=')[1].split('\t')[0].split('|') for block in out.strip().split('\n\n')]

            keys = '\twoxiang {space} tiao {space} yixia {space}'
            photo, training, plain = (menus(title, keys)[0][:3] for title in ('OC | 修照片 — 第二版', f'OC | {LONG[:37]}…', '记事本'))
            print('\nphoto:', photo, '| training:', training, '| no conversation:', plain)
            self.assertIn('亮度', photo)
            self.assertNotIn('亮度', training)
            self.assertNotEqual(training, plain)
            subprocess.run(['pkill', '-P', str(server.pid), '-f', 'server/dialogue.py'], check=True)
            self.assertEqual(menus('OC | 修照片 — 第二版', keys)[0][:3], plain)  # goes on without the reader
            time.sleep(1)
        finally:
            server.terminate()
            server.wait(30)
        rows = [json.loads(line) for line in (log / 'decisions.jsonl').read_text().splitlines()]
        last = [r for r in rows if r['event'] == 'prediction'][2::3]
        self.assertEqual([(r['dialogue_status'], r.get('conversation')) for r in last], [('matched', 'photo'), ('matched', 'training'), ('other_window', None), ('pending', None)])
        self.assertTrue(all(isinstance(x, int) for r in last[:2] for x in [r['ctx'], *r['cands']]))
        self.assertNotIn('照片', str(rows))
        self.assertNotIn('震荡', str(rows))


if __name__ == '__main__':
    unittest.main(argv=[sys.argv[0], *(a for a in sys.argv[1:] if a != '--model')], verbosity=2)
