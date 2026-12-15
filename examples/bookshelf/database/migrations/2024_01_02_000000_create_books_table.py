from kitsune.database import Migration, SchemaBuilder


class CreateBooksTable(Migration):
    async def up(self, schema: SchemaBuilder) -> None:
        await schema.create("books", lambda table: (
            table.id(),
            table.string("title"),
            table.string("author").index(),
            table.integer("pages").default(0),
            table.integer("reads").default(0),
            table.timestamps(),
        ))

    async def down(self, schema: SchemaBuilder) -> None:
        await schema.drop_if_exists("books")
