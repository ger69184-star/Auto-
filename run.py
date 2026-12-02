"""
Точка запуска Auto-Avito.
Корректно настраивает консоль Windows (без битых ANSI-символов ←[32m),
при запуске из start.bat автоматически открывает браузер на http://localhost:8000.
"""
import os
import sys
import threading
import time
import webbrowser

import uvicorn


def _setup_windows_console() -> bool:
    """Включает поддержку цветов в Windows cmd.exe; если не поддерживается — отключает цвет, чтобы не было ←[32m."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_ulong()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
            if kernel32.SetConsoleMode(handle, mode.value | 0x0004):
                return True
    except Exception:
        pass
    return False


def _open_browser_later(url: str) -> None:
    time.sleep(1.5)
    try:
        webbrowser.open(url)
    except Exception:
        pass


if __name__ == "__main__":
    use_colors = _setup_windows_console()
    port = int(os.getenv("PORT", "8000"))
    url = f"http://localhost:{port}"

    print("=" * 60)
    print(f"  Auto-Avito запущен -> {url}")
    print("  Не закрывайте это окно во время работы с приложением.")
    print("=" * 60)

    if os.getenv("AUTO_OPEN_BROWSER", "0") == "1":
        threading.Thread(target=_open_browser_later, args=(url,), daemon=True).start()

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=port,
        reload=False,
        use_colors=use_colors,
        access_log=False,
    )
