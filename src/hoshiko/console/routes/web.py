from kitsune.facades import Route

from app.http.controllers.auth_controller import AuthController
from app.http.controllers.console_controller import ConsoleController
from app.http.controllers.team_controller import TeamController, TokenController

with Route.middleware("guest"):
    Route.get("/login", [AuthController, "show_login"]).name("login")
    Route.post("/login", [AuthController, "login"])
    Route.get("/register", [AuthController, "show_register"]).name("register")
    Route.post("/register", [AuthController, "register"])

with Route.middleware("auth"):
    Route.post("/logout", [AuthController, "logout"]).name("logout")
    Route.get("/", [ConsoleController, "home"]).name("home")
    Route.get("/team", [TeamController, "index"]).name("team")
    Route.post("/team/invites", [TeamController, "invite"])
    Route.post("/team/invites/{invite_id}/revoke", [TeamController, "revoke_invite"])
    Route.post("/team/members/{user_id}/access", [TeamController, "access"])
    Route.post("/team/members/{user_id}/remove", [TeamController, "remove_member"])
    Route.get("/tokens", [TokenController, "index"]).name("tokens")
    Route.post("/tokens", [TokenController, "create"])
    Route.post("/tokens/revoke", [TokenController, "revoke"])

    with Route.prefix("/console/api"):
        Route.get("/status", [ConsoleController, "status"])
        Route.post("/rollback", [ConsoleController, "rollback"])
        Route.get("/secrets", [ConsoleController, "secrets"])
        Route.put("/secrets", [ConsoleController, "put_secret"])
        Route.delete("/secrets", [ConsoleController, "delete_secret"])
        Route.post("/d1", [ConsoleController, "d1"])
        Route.post("/trigger", [ConsoleController, "trigger"])
        Route.post("/platform/{feature}", [ConsoleController, "platform"])
        Route.get("/metrics", [ConsoleController, "metrics"])
        Route.get("/configuration", [ConsoleController, "configuration"])
        Route.post("/configuration", [ConsoleController, "deploy_configuration"])
        Route.get("/workspace", [ConsoleController, "workspace"])
        Route.get("/workspace/file", [ConsoleController, "read_file"])
        Route.put("/workspace/file", [ConsoleController, "write_file"])
        Route.delete("/workspace/file", [ConsoleController, "delete_file"])
        Route.post("/workspace/reset", [ConsoleController, "reset_workspace"])
        Route.post("/workspace/deploy", [ConsoleController, "deploy_workspace"])
        Route.post("/upload-ticket", [ConsoleController, "upload_ticket"])
        Route.get("/jobs/{job_id}", [ConsoleController, "job"])
        Route.get("/logs", [ConsoleController, "logs"])
