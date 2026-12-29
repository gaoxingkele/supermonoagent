"""Desktop clipboard bridge; reads content only after an explicit paste action."""
from pathlib import Path
import threading
from urllib.parse import urlsplit

from .windows_clipboard import ClipboardFiles, has_clipboard_sources, read_clipboard_text, write_clipboard_text


_CLOSED_CONFIG = {'enabled': False, 'ready': False, 'reason': 'window_closed'}


class DesktopFiles:
    def __init__(self, window, url, *, file_config_provider=None):
        self._window, self._origin = window, urlsplit(url)
        self._files = ClipboardFiles()
        self._file_config_provider = file_config_provider
        self._closed = threading.Event()
        self._page_loaded = threading.Event()
        self._beacon_allowed = False
        self._thread = None
        self._page_generation = 0
        self._retire_thread = None
        self._script = (Path(__file__).parent / 'static' / 'clipboard-files.js').read_text(encoding='utf-8')
        window.expose(self.clipboard_files, self.clipboard_chunk, self.clipboard_release, self.clipboard_has_files,
                      self.file_exchange_config, self.clipboard_read_text, self.clipboard_write_text)
        before_load = getattr(window.events, 'before_load', None)
        if before_load is not None:
            before_load += self._before_load
        window.events.loaded += self._loaded
        window.events.closed += self._close

    def _before_load(self, *_):
        self._beacon_allowed = False

    def _allowed(self):
        current = urlsplit(self._window.get_current_url() or '')
        return ((current.scheme, current.netloc) == (self._origin.scheme, self._origin.netloc)
                and current.path.rstrip('/') == '/workspace')

    def _check(self):
        if self._closed.is_set() or not self._allowed():
            raise ValueError('Clipboard unavailable on this page')

    def clipboard_files(self):
        self._check()
        retirement = self._retire_thread
        if retirement is not None and retirement.is_alive():
            retirement.join()
        self._check()
        generation = self._page_generation
        result = self._files.snapshot(cancelled=lambda: self._closed.is_set() or generation != self._page_generation)
        if self._closed.is_set() or generation != self._page_generation:
            self._files.close()
            raise ValueError('Clipboard page changed during snapshot')
        return result

    def file_exchange_config(self):
        self._check()
        # WebView2 can expose its native API before the first loaded callback.
        # Capture a generation only once the trusted workspace is loaded.
        self._page_loaded.wait(3)
        if not self._check_in_flight_config():
            return _CLOSED_CONFIG.copy()
        if not self._page_loaded.is_set():
            return {'enabled': False, 'ready': False, 'reason': 'connecting'}
        generation = self._page_generation
        from .file_companion_manager import public_config
        value = self._file_config_provider() if self._file_config_provider is not None else {
            'enabled': False, 'ready': False, 'reason': 'not_configured'}
        result = public_config(value)
        return result if self._check_in_flight_config(generation) else _CLOSED_CONFIG.copy()

    def _check_in_flight_config(self, generation=None):
        """A window can close while a previously authorized request is waiting."""
        try:
            self._check()
            if generation is not None and generation != self._page_generation:
                raise ValueError('File exchange page changed during configuration')
        except ValueError:
            if not self._closed.is_set():
                raise
        return not self._closed.is_set()

    def clipboard_has_files(self):
        self._check()
        return has_clipboard_sources()

    def _clipboard_text(self, operation, *args):
        try:
            self._check()
            generation = self._page_generation
            result = operation(*args)
            self._check()
            if generation != self._page_generation:
                raise ValueError()
            return result
        except Exception:
            raise ValueError('Clipboard text unavailable') from None

    def clipboard_read_text(self):
        """Read only for an explicit user paste; never poll text contents."""
        return self._clipboard_text(read_clipboard_text)

    def clipboard_write_text(self, text):
        """Copy caller-selected user text after verifying the workspace page."""
        return self._clipboard_text(write_clipboard_text, text)

    def clipboard_chunk(self, file_id, offset):
        self._check()
        generation = self._page_generation
        result = self._files.read(file_id, offset)
        self._check()
        if generation != self._page_generation:
            raise ValueError('Clipboard page changed during read')
        return result

    def clipboard_release(self, file_id):
        self._check()
        self._files.release(file_id)

    def _loaded(self, *_):
        if self._closed.is_set() or not self._allowed():
            self._beacon_allowed = False
            return
        self._page_generation += 1
        self._beacon_allowed = True
        self._page_loaded.set()
        self._retire_sources()
        self._window.run_js(self._script)
        if self._thread is None:
            self._thread = threading.Thread(target=self._beacon, name='clipboard-formats', daemon=True)
            self._thread.start()

    def _beacon(self):
        previous = None
        while not self._closed.is_set():
            try:
                if self._beacon_allowed:
                    value = 'true' if has_clipboard_sources() else 'false'
                    current = (self._page_generation, value)
                    if current != previous:
                        if self._allowed():
                            self._window.run_js('window.supermonoClipboardHasFiles=' + value)
                            previous = current
                        else:
                            self._beacon_allowed = False
            except Exception:
                # Optional format awareness must not interrupt the terminal.
                pass
            self._closed.wait(.25)

    def _close(self, *_):
        if self._closed.is_set():
            return
        self._beacon_allowed = False
        self._closed.set()
        self._page_loaded.set()
        self._page_generation += 1
        self._retire_sources()

    def shutdown(self):
        """Wait for this window's monitor before destroying it from the launcher thread."""
        self._close()
        if self._thread is not None:
            self._thread.join(2)
            return not self._thread.is_alive()
        return True

    def _retire_sources(self):
        if self._retire_thread is None or not self._retire_thread.is_alive():
            self._retire_thread = threading.Thread(target=self._files.close, name='clipboard-release', daemon=True)
            self._retire_thread.start()
