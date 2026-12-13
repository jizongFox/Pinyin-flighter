"""Read one focused chat on demand. Runs under system Python for AT-SPI bindings."""

import json
from pathlib import Path
import socket
import sys

import gi

gi.require_version('Atspi', '2.0')
from gi.repository import Atspi, GLib

Role, State = Atspi.Role, Atspi.StateType
INCOMING = ('assistant', 'chatgpt', 'assistant message', 'incoming message', '对方', '收到的消息', '助手')
HISTORY = ('chat history', 'messages', '聊天记录', '消息列表', '聊天消息')


def focused(editor):
    editor.clear_cache()
    state = editor.get_state_set()
    return (editor.get_role() in (Role.TEXT, Role.ENTRY) and state.contains(State.FOCUSED)
            and state.contains(State.EDITABLE) and editor.is_text() and not Atspi.Text.get_n_selections(editor))


def last_message(editor):
    # Stay inside the nearest conversation, never search other windows or tabs.
    branch = editor
    for _ in range(6):
        if branch.get_role() in (Role.DOCUMENT_WEB, Role.FRAME, Role.DIALOG, Role.APPLICATION):
            break
        parent = branch.get_parent()
        if not parent:
            break
        index = branch.get_index_in_parent()
        if index > 0:
            node = parent.get_child_at_index(index - 1)
            role = node.get_role()
            if role == Role.LOG or (role in (Role.LIST, Role.LIST_BOX) and node.get_name().casefold() in HISTORY):
                n = node.get_child_count()
                if n == 0:
                    return None
                node = node.get_child_at_index(n - 1)
            elif role not in (Role.ARTICLE, Role.TEXT, Role.PARAGRAPH, Role.LABEL, Role.LIST_ITEM):
                branch = parent
                continue
            label = node.get_name().casefold().rstrip(':： ')
            if label not in INCOMING and not label.startswith(('chatgpt said', 'chatgpt 说')):
                return None
            for _ in range(4):
                if node.get_role() == Role.PASSWORD_TEXT or node.get_state_set().contains(State.EDITABLE):
                    return None
                if node.is_text() and node.get_character_count() > 0 and not node.get_child_count():
                    return node
                if node.get_child_count() != 1:
                    return None
                node = node.get_child_at_index(0)
            return None
        branch = parent


def snapshot(editor):
    if not editor or not focused(editor):
        return None
    message = last_message(editor)
    if not message:
        return None
    pos = editor.get_caret_offset()
    if pos < 0:
        return None
    end = message.get_character_count()
    peer = Atspi.Text.get_text(message, max(0, end - 64), end).strip()
    draft = Atspi.Text.get_text(editor, max(0, pos - 32), pos) if pos else ''
    if peer and focused(editor) and editor.get_caret_offset() == pos and last_message(editor) == message:
        return peer, draft


def main():
    sock = socket.socket(fileno=int(sys.argv[1]))
    allowed = set(sys.argv[2:])
    all_apps = '*' in allowed
    editor = None
    loop = GLib.MainLoop()
    Atspi.init()
    Atspi.set_timeout(30, 100)

    def prepare(node):
        # Prime the accessibility bridge without fetching the conversation text.
        try:
            if node == editor and focused(node):
                node.get_caret_offset()
                node.get_index_in_parent()
        except (GLib.Error, AttributeError):
            pass
        return False

    def focus(event, *_):
        nonlocal editor
        if not event.detail1 and event.source != editor:
            return
        editor = None
        if event.detail1:
            try:
                if all_apps or Path('/proc', str(event.source.get_process_id()), 'comm').read_text().strip() in allowed:
                    editor = event.source
                    GLib.idle_add(prepare, editor)
            except (GLib.Error, OSError, AttributeError):
                pass

    def request(_fd, condition):
        if condition & GLib.IO_HUP:
            loop.quit()
            return False
        token = sock.recv(32)
        if not token:
            loop.quit()
            return False
        pair = None
        try:
            pair = snapshot(editor)
        except (GLib.Error, AttributeError, ValueError, TypeError):
            pass
        sock.send(token + b' ' + json.dumps(pair, ensure_ascii=False).encode())
        return True

    listener = Atspi.EventListener.new(focus)
    listener.register('object:state-changed:focused')
    GLib.io_add_watch(sock.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP, request)
    loop.run()


if __name__ == '__main__':
    main()
