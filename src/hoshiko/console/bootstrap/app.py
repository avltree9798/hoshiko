from pathlib import Path

from kitsune.foundation import Application
from kitsune.http.middleware import TrimStrings, ConvertEmptyStringsToNull
from app.http.middleware.preserve_api_values import NormalizeForms

from bootstrap.providers import PROVIDERS

app = (
    Application.configure(Path(__file__).resolve().parent.parent)
    .with_providers(PROVIDERS)
    .with_routing(
        web="routes/web.py",
        health="/up",
    )
    .with_middleware(lambda middleware: middleware.remove(TrimStrings, ConvertEmptyStringsToNull).append(NormalizeForms))
    .with_exceptions(lambda exceptions: None)
    .create()
)
