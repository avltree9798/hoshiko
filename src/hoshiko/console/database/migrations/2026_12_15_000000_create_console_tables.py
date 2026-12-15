from kitsune.database import Migration, SchemaBuilder


class CreateConsoleTables(Migration):
    async def up(self, schema: SchemaBuilder) -> None:
        await schema.create("users", lambda table: (
            table.id(),
            table.string("name"),
            table.string("email").unique(),
            table.string("password"),
            table.string("role", 20).default("member"),
            table.string("remember_token", 100).nullable(),
            table.timestamps(),
        ))
        await schema.create("invites", lambda table: (
            table.id(),
            table.string("code_digest", 64).unique(),
            table.string("note").nullable(),
            table.integer("created_by"),
            table.timestamp("expires_at"),
            table.timestamp("used_at").nullable(),
            table.integer("used_by").nullable(),
            table.timestamps(),
        ))
        await schema.create("sessions", lambda table: (
            table.string("id").primary(),
            table.text("payload"),
            table.integer("last_activity").index(),
        ))

    async def down(self, schema: SchemaBuilder) -> None:
        await schema.drop_if_exists("sessions")
        await schema.drop_if_exists("invites")
        await schema.drop_if_exists("users")
