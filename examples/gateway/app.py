"""Routes /api/notes/... to the notes application without going over the network."""

from hoshiko import Request, Response


async def fetch(request: Request, env) -> Response:
    path = request.path
    if path.startswith("/api/"):
        inner = Request(f"http://notes{path[4:]}", method=request.method, headers=request.headers,
                        body=request.body)
        response = await env.NOTES.fetch(inner)
        response.headers.set("x-served-by", "gateway")
        return response
    return Response.text("gateway: try /api/notes/1\n")
