import sys

import uvicorn


def main() -> None:
    loop = (
        "app.windows_event_loop:windows_proactor_loop_factory"
        if sys.platform == "win32"
        else "auto"
    )
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=8000,
        reload=True,
        loop=loop,
    )


if __name__ == "__main__":
    main()
