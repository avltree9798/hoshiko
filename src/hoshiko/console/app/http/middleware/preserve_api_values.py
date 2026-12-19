"""Form normalization must never rewrite application configuration or secret values."""
from kitsune.http.middleware import TrimStrings, ConvertEmptyStringsToNull


class NormalizeForms:
    async def handle(self, request, next, *params):
        if request.url.path.startswith('/console/api/'):
            return await next(request)
        async def normalize_empty(req):
            return await ConvertEmptyStringsToNull().handle(req, next)
        return await TrimStrings().handle(request, normalize_empty)
