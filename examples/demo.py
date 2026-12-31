"""Print TV state and stream change events.

Usage:
    AIOSAMSUNGTV_HOST=192.168.1.50 python examples/demo.py
"""

import asyncio
import contextlib
import os

from aiosamsungtv import SamsungTV


async def main() -> None:
    host = os.environ["AIOSAMSUNGTV_HOST"]
    async with SamsungTV(host) as tv:
        print("capabilities", await tv.capabilities())
        print("state:", await tv.state())
        async with contextlib.aclosing(tv.watch()) as events:
            async for event in events:
                print("event:", event)


if __name__ == "__main__":
    asyncio.run(main())
