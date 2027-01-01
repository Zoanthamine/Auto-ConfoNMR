"""Optional model preparation owned by one trusted desktop, outside compute and SSH."""
from pathlib import Path
import secrets
import threading
import time

import v62_setup as setup


class Models:
    def __init__(self, exports):
        self.folder = Path(exports).absolute() / 'models'
        self.source = Path.home() / 'Downloads' / setup.FILENAME
        self.worker = None
        self.result = 'idle'
        self.failure = None
        self.progress = 0
        self.stopping = threading.Event()

    def close(self):
        """Closing only the wizard leaves the transfer available to a new wizard."""
        self.stopping.set()
        if self.busy():
            self.worker.join(timeout=2)

    def _obtain(self, action):
        def progress(done):
            self.progress = min(99, int(done*100/setup.SIZE))
        try:
            setup.acquire(self.folder, source=self.source if action == 'import' else None,
                          download=action == 'download', accepted=action == 'download',
                          progress=progress, stopping=self.stopping.is_set)
            self.result = 'ready'
        except setup.ModelError as exc:
            self.failure = exc.reason
            self.result = 'failed'
        except Exception:
            self.result = 'failed'

    def busy(self):
        return self.worker is not None and self.worker.is_alive()

    def inspect(self):
        if self.busy():
            return dict(state='busy', percent=self.progress)
        path = self.folder/setup.FILENAME
        if path.is_symlink() or self.folder.is_symlink():
            return dict(state='invalid')
        if path.exists():
            try:
                setup.check_model(path)
            except (ValueError, OSError):
                return dict(state='invalid')
            return dict(state='ready')
        offline = self.source.is_file() and not self.source.is_symlink()
        if self.result == 'failed':
            return dict(state='failed', reason=self.failure or 'other', offline=offline)
        return dict(state='missing', offline=offline)

    def session(self, guard):
        """A review can only be consumed once in the session that requested it."""
        pending = None

        def invoke(token, message):
            nonlocal pending
            if self.stopping.is_set():
                raise PermissionError
            guard(token)
            if type(message) is not dict:
                raise ValueError
            op = message.get('action')
            prior, pending = pending, None
            if message.keys() == {'action'} and op in ('check', 'download', 'import'):
                state = self.inspect()
                if op == 'check' or state['state'] not in ('missing', 'failed'):
                    return state
                if op == 'import' and not state['offline']:
                    return state
                key = secrets.token_hex(24)
                pending = (token, key, op, time.monotonic()+300)
                return dict(state='review', key=key, source=op, size=setup.SIZE,
                            digest=setup.MODEL_SHA256, license=setup.LICENSE, release=setup.RELEASE)
            if op != 'confirm':
                raise ValueError
            if (not prior or self.busy() or
                    message.keys() != {'action','key','confirmed','accepted'} or
                    prior[:2] != (token,message['key']) or time.monotonic() >= prior[3] or
                    message['confirmed'] is not True or message['accepted'] is not (prior[2]=='download')):
                raise PermissionError
            guard(token)
            self.result = 'idle'
            self.failure = None
            self.progress = 0
            self.worker = threading.Thread(target=self._obtain, args=(prior[2],), daemon=True)
            self.worker.start()
            return dict(state='busy', percent=0)
        return invoke

    def bind(self, page, server, owner, identify):
        def guard(token):
            if identify() != owner:
                raise PermissionError
            server.control.desktop_guard(owner, token)

        handle = self.session(guard)
        def invoke(source, token, message):
            try:
                if (source['page'] is not page or source['frame'] is not page.main_frame or
                        page.url != server.url+'/wizard' or page.main_frame.url != page.url):
                    raise PermissionError
                return handle(token, message)
            except Exception:
                return dict(state='blocked')
        page.expose_binding('prepareOmol', invoke)
