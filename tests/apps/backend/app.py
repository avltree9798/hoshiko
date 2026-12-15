from hoshiko import Request, Response


async def fetch(request: Request, env) -> Response:
    return Response.text(f"backend {request.path} from={request.headers.get('x-from', '-')}")
