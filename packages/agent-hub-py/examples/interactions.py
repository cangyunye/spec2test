"""Runnable interaction example. Uses the fake adapter, so no credentials needed.

    python examples/interactions.py

Shows three paths: a permission request answered by a human, an agent question
answered with free text, and an unanswered request that times out as deny/cancel.
"""

from __future__ import annotations

import asyncio
import threading
import time

import agent_hub
from agent_hub.interactions import InteractionBroker
from agent_hub.testing.fake import FakeAdapter

ANSWERS = {"permission": "allow", "question": "dev"}


def answered_turns() -> None:
    ref = agent_hub.open_session(
        "fake", ".", adapter=FakeAdapter(), permission_mode="build",
        requirement_title="interaction demo",
    )

    def answer() -> None:
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                for req in agent_hub.pending_interactions(ref):
                    agent_hub.respond(ref, req["id"], ANSWERS[req["kind"]])
            except KeyError:  # 会话关闭后停止
                return
            time.sleep(0.02)

    threading.Thread(target=answer, daemon=True).start()
    try:
        print("permission turn:", agent_hub.turn(ref, "ASK_PERMISSION").text)
        print("question turn:", agent_hub.turn(ref, "ASK_QUESTION").text)
    finally:
        agent_hub.close_session(ref)


async def timed_out_turn() -> None:
    session = await agent_hub.aopen_session(
        "fake", ".", adapter=FakeAdapter(), broker=InteractionBroker(timeout=0.2)
    )
    try:
        print("timeout turn:", (await session.turn("ASK_PERMISSION")).text)
    finally:
        await session.close()


if __name__ == "__main__":
    answered_turns()
    asyncio.run(timed_out_turn())
