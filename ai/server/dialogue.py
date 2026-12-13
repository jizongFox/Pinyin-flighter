"""Read one focused chat on demand. Runs under system Python for AT-SPI bindings."""

import json
from collections import deque
from pathlib import Path
import socket
import sys
import time

import gi

gi.require_version('Atspi', '2.0')
from gi.repository import Atspi, GLib

Role, State = Atspi.Role, Atspi.StateType
INCOMING = ('assistant', 'chatgpt', 'assistant message', 'incoming message', '对方', '收到的消息', '助手')
HISTORY = ('chat history', 'messages', '聊天记录', '消息列表', '聊天消息')


def message_body(node):
    # Walk backwards inside a single labelled reply, bounded even on large pages.
    pending = [node]
    parts = []
    remaining = 64
    for _ in range(16):
        if not pending or remaining <= 0:
            break
        current = pending.pop()
        role = current.get_role()
        if role in (Role.BUTTON, Role.TOOL_BAR, Role.HEADING):
            continue
        if role == Role.PASSWORD_TEXT or current.get_state_set().contains(State.EDITABLE):
            return ''
        if current != node and role not in (Role.TEXT, Role.PARAGRAPH, Role.STATIC, Role.LABEL, Role.SECTION, Role.PANEL):
            break
        size = current.get_child_count()
        if size:
            # Never fall through to an earlier paragraph when the tail is truncated.
            if size > 6:
                pending.clear()
            pending.extend(current.get_child_at_index(i) for i in range(max(0, size - 6), size))
        elif current.is_text():
            end = current.get_character_count()
            text = Atspi.Text.get_text(current, max(0, end - remaining), end).strip()
            if text:
                parts.append(text)
                remaining -= len(text) + 1
    return ' '.join(reversed(parts))[-64:]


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
            node.clear_cache()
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
            return node
        branch = parent


def read_context(editor):
    if not editor:
        return 'no_focus'
    if editor.get_role() == Role.TERMINAL:
        return 'terminal'
    if not focused(editor):
        return 'unsupported_field'
    message = last_message(editor)
    if not message:
        return 'no_message'
    pos = editor.get_caret_offset()
    if pos < 0:
        return 'no_caret'
    peer = message_body(message)
    if not peer:
        return 'no_body'
    draft = Atspi.Text.get_text(editor, max(0, pos - 32), pos) if pos else ''
    if peer and focused(editor) and editor.get_caret_offset() == pos and last_message(editor) == message:
        return peer, draft
    return 'changed_focus'


def snapshot(editor):
    result = read_context(editor)
    return result if isinstance(result, tuple) else None


def main():
    sock = socket.socket(fileno=int(sys.argv[1]))
    allowed = set(sys.argv[2:])
    all_apps = '*' in allowed
    editor = None
    cached = None
    loop = GLib.MainLoop()
    Atspi.init()
    Atspi.set_timeout(30, 100)

    def permitted(node):
        return all_apps or Path('/proc', str(node.get_process_id()), 'comm').read_text().strip() in allowed

    def current_focus():
        desktop = Atspi.get_desktop(0)
        for i in range(desktop.get_child_count()):
            try:
                app = desktop.get_child_at_index(i)
                if not app or not permitted(app):
                    continue
                for j in range(app.get_child_count()):
                    window = app.get_child_at_index(j)
                    if not window.get_state_set().contains(State.ACTIVE):
                        continue
                    pending = deque([window])
                    for _ in range(256):
                        if not pending:
                            break
                        node = pending.popleft()
                        if node.get_role() != Role.TERMINAL and focused(node):
                            return node
                        if node.get_role() not in (Role.TERMINAL, Role.PASSWORD_TEXT):
                            pending.extend(node.get_child_at_index(k)
                                           for k in range(min(32, node.get_child_count())))
            except (GLib.Error, OSError, AttributeError):
                pass

    def prepare(node):
        nonlocal cached
        # Prime the accessibility bridge without fetching the conversation text.
        try:
            if node == editor and focused(node):
                caret = node.get_caret_offset()
                node.get_index_in_parent()
                cached = node, caret, time.monotonic(), read_context(node)
        except (GLib.Error, AttributeError):
            pass
        return False

    def changed(event, *_):
        try:
            if editor and event.source.get_process_id() == editor.get_process_id():
                GLib.idle_add(prepare, editor)
        except (GLib.Error, AttributeError):
            pass

    def focus(event, *_):
        nonlocal editor
        nonlocal cached
        if event.type == 'object:text-caret-moved':
            if event.source == editor:
                GLib.idle_add(prepare, editor)
                return
            try:
                if permitted(event.source) and focused(event.source):
                    editor = event.source
            except (GLib.Error, OSError, AttributeError):
                pass
            return
        if not event.detail1 and event.source != editor:
            return
        editor = None
        if event.detail1:
            try:
                if permitted(event.source):
                    editor = event.source
                    cached = None
                    GLib.idle_add(prepare, editor)
            except (GLib.Error, OSError, AttributeError):
                pass

    def request(_fd, condition):
        nonlocal editor
        if condition & GLib.IO_HUP:
            loop.quit()
            return False
        token = sock.recv(32)
        if not token:
            loop.quit()
            return False
        try:
            if cached and cached[0] == editor and time.monotonic() - cached[2] < 1:
                result = cached[3] if focused(editor) and editor.get_caret_offset() == cached[1] else 'changed_focus'
            else:
                result = read_context(editor)
            if result in ('no_focus', 'unsupported_field', 'terminal', 'no_caret'):
                editor = current_focus()
                result = read_context(editor)
        except (GLib.Error, AttributeError, ValueError, TypeError):
            result = 'read_error'
        sock.send(token + b' ' + json.dumps(result, ensure_ascii=False).encode())
        return True

    listener = Atspi.EventListener.new(focus)
    listener.register('object:state-changed:focused')
    listener.register('object:text-caret-moved')
    text_listener = Atspi.EventListener.new(changed)
    text_listener.register('object:text-changed')
    initial = current_focus()
    if editor is None and initial is not None:
        editor = initial
        GLib.idle_add(prepare, editor)
    GLib.io_add_watch(sock.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP, request)
    loop.run()


if __name__ == '__main__':
    main()
