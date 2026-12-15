import json

import hoshiko
from hoshiko import Request
from kitsune.facades import Route
from kitsune.http import Request as HttpRequest

from app.models.book import Book


Route.get("/ping", lambda: {"pong": True})


async def list_books(request: HttpRequest):
    query = Book.order_by("title")
    author = request.query("author")
    if author:
        query = query.where("author", author)
    return {"books": [b.to_dict() for b in await query.get()]}


async def create_book(request: HttpRequest):
    data = await request.validate({"title": "required|string", "author": "required|string", "pages": "integer"})
    book = await Book.create(data)
    return {"book": book.to_dict()}, 201


async def read_book(book_id: int):
    book = await Book.find_or_fail(book_id)
    # Counting happens in the background: app.events.on_book_read consumes the queue.
    await hoshiko.get_env().READS.send({"book_id": book.id})
    return {"queued": True}


async def show_book(book_id: int):
    return {"book": (await Book.find_or_fail(book_id)).to_dict()}


async def shelf(request: HttpRequest, name: str):
    stub = hoshiko.get_env().SHELVES.get_by_name(name)
    if request.method == "POST":
        book = await Book.find_or_fail(int(request.input("book_id")))
        payload = json.dumps({"book_id": book.id, "title": book.title})
        response = await stub.fetch(Request(f"http://shelf/{name}", method="POST", body=payload))
    else:
        response = await stub.fetch(Request(f"http://shelf/{name}"))
    return json.loads(response.body)


async def top_books():
    # Filled in by the nightly job (app.events.nightly).
    return {"top": await hoshiko.get_env().CACHE.get("top-books", type="json") or []}


Route.get("/books", list_books)
Route.get("/top", top_books)
Route.post("/books", create_book)
Route.get("/books/{book_id}", show_book)
Route.post("/books/{book_id}/read", read_book)
Route.get("/shelves/{name}", shelf)
Route.post("/shelves/{name}", shelf)
