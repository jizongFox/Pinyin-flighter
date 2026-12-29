"""Which OpenCode conversation is on screen, and how did its last reply end? Runs under system Python (PyGObject).

The server asks while a word is being typed; nothing happens between questions. Everything read is local
and opened read-only: OpenCode's database and, for Orca, its open tabs. Unless it is certain which
conversation the active window shows, the answer is only a reason.
"""

import json
import os
import select
import socket
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from gi.repository import Gio, GLib

OPENCODE = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share')) / 'opencode/opencode.db'
ORCA = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'orca'
TITLE = 'OC | '  # how OpenCode starts the title of its terminal
REPLY_CHARS = 150  # more did not predict better


def read_only(path):
    return closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True, timeout=0.05))


def by_title(db, window_title):
    """The conversation named in a terminal's title, or None if none or several have that name.
    The terminal may add " — <command>"."""
    name = window_title.removeprefix(TITLE)
    for title in filter(None, (name, name.rpartition(' — ')[0])):
        # OpenCode cuts long titles and ends them with an ellipsis.
        start = title[:-1] if title.endswith('…') else None
        found = db.execute('select id from session_v2 where parent_id is null and (title = ? or substr(title, 1, ?) = ?) limit 2',
                           (title, len(title) - 1, start)).fetchall()
        if found:
            return found[0][0] if len(found) == 1 else None


def in_orca(orca):
    """The OpenCode conversation in Orca's active tab, or None if the tab shows something else."""
    with read_only(orca / 'profiles/local-default/profile-state.db') as db:
        def stored(*key):
            row = db.execute("select payload from profile_state_document_parts where domain = 'workspaceSession' and part_key = ?",
                             (json.dumps(key, ensure_ascii=False, separators=(',', ':')),)).fetchone()
            return json.loads(row[0]) if row else None

        place = stored('activeWorktreeId')
        group = stored('activeGroupIdByWorktree', place)
        active = next((g['activeTabId'] for g in stored('tabGroups', place) or () if g['id'] == group), None)
        tab = next((t for t in stored('unifiedTabs', place) or () if t['id'] == active), {})
    if tab.get('contentType') != 'agent-session' or tab.get('agentSessionAgent') != 'opencode':
        return None
    with read_only(orca / 'agent-session-domain.db') as db:
        row = db.execute('select adopted_native_id from agent_session_records where session_id = ?', (tab['entityId'],)).fetchone()
    return row[0] if row else None


def last_reply(db, conversation):
    """(end of the last text the assistant wrote, when the user last sent a message)"""
    reply = db.execute("""select json_extract(p.data, '$.text') from session_message m join session_part p on p.message_id = m.id
                          where m.session_id = ? and m.type = 'assistant' and p.type = 'text'
                            and trim(json_extract(p.data, '$.text'), char(9, 10, 13, 32)) != ''
                          order by m.seq desc, p.ordinal desc limit 1""", (conversation,)).fetchone()
    sent = db.execute("select time_created from session_message where session_id = ? and type = 'user' order by seq desc limit 1",
                      (conversation,)).fetchone()
    return ' '.join(reply[0].split())[-REPLY_CHARS:] if reply else '', sent[0] / 1000 if sent else 0


class Desktop:
    """The active window, asked over the accessibility bus. Not through libatspi: it has no reliable
    timeout, and an application that does not answer must not block the next question."""

    ACCESSIBLE = 'org.a11y.atspi.Accessible'
    ROOT = '/org/a11y/atspi/accessible/root'
    ACTIVE = 1 << 1  # ATSPI_STATE_ACTIVE

    def __init__(self):
        self.bus, self.processes = None, {}

    def call(self, name, path, interface, method, args=None):
        return self.bus.call_sync(name, path, interface, method, args, None, Gio.DBusCallFlags.NONE, 50, None).unpack()[0]

    def connect(self):
        address = Gio.bus_get_sync(Gio.BusType.SESSION).call_sync(
            'org.a11y.Bus', '/org/a11y/bus', 'org.a11y.Bus', 'GetAddress', None, None, Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]
        flags = Gio.DBusConnectionFlags
        self.bus = Gio.DBusConnection.new_for_address_sync(address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION)
        self.processes.clear()

    def process(self, app):
        if app not in self.processes:
            pid = self.call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                            'GetConnectionUnixProcessID', GLib.Variant('(s)', (app,)))
            self.processes[app] = Path(f'/proc/{pid}/comm').read_text().strip()
        return self.processes[app]

    def active_window(self):
        """(process name, title), or None."""
        if self.bus is None or self.bus.is_closed():
            self.connect()
        for app, root in self.call('org.a11y.atspi.Registry', self.ROOT, self.ACCESSIBLE, 'GetChildren'):
            try:
                process = self.process(app)
                if process == 'gnome-shell':  # many panels, never the window being typed in
                    continue
                for owner, window in self.call(app, root, self.ACCESSIBLE, 'GetChildren'):
                    if self.call(owner, window, self.ACCESSIBLE, 'GetState')[0] & self.ACTIVE:
                        return process, self.call(owner, window, 'org.freedesktop.DBus.Properties', 'Get',
                                                  GLib.Variant('(ss)', (self.ACCESSIBLE, 'Name')))
            except (GLib.Error, OSError):
                continue  # gone, or did not answer in time


def look(desktop):
    try:
        window = desktop.active_window()
        if window is None:
            return {'status': 'no_window'}
        process, title = window
        if not title.startswith(TITLE) and process != 'orca-ide':
            return {'status': 'other_window'}
        with read_only(OPENCODE) as db:
            conversation = by_title(db, title) if title.startswith(TITLE) else in_orca(ORCA)
            if conversation is None:
                return {'status': 'unclear'}
            reply, sent = last_reply(db, conversation)
        if not reply:
            return {'status': 'no_reply'}
        return {'status': 'ready', 'conversation': conversation, 'reply': reply, 'sent': sent}
    except (GLib.Error, OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        return {'status': 'read_error'}


def main():
    sock = socket.socket(fileno=int(sys.argv[1]))
    desktop = Desktop()
    while question := sock.recv(32):
        while question and select.select([sock], [], [], 0)[0]:
            question = sock.recv(32)  # only the newest question matters
        if question:
            sock.send(json.dumps({'question': int(question), **look(desktop)}, ensure_ascii=False).encode())


if __name__ == '__main__':
    main()
