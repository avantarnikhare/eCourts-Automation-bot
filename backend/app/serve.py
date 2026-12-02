import os
import sys

import uvicorn

from app.config import settings


def main() -> None:
    loop = (
        "app.windows_event_loop:windows_proactor_loop_factory"
        if sys.platform == "win32"
        else "auto"
    )
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=int(os.environ.get("PORT", settings.port)),
        reload=False,
        loop=loop,
    )


if __name__ == "__main__":
    main()
