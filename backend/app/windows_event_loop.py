import asyncio
import sys


def windows_proactor_loop_factory() -> asyncio.AbstractEventLoop:
    if sys.platform != "win32":
        raise RuntimeError("The Proactor event-loop factory is only for Windows.")
    return asyncio.ProactorEventLoop()
