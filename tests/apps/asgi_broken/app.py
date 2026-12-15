from hoshiko import DurableObject


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        await receive()
        await send({"type": "lifespan.startup.failed", "message": "database unreachable"})


class Counter(DurableObject):
    pass
