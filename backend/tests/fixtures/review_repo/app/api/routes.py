import pickle
import subprocess

from fastapi import Depends, FastAPI, HTTPException, Request

from app import config
from app.api.auth import require_admin, require_user
from app.services.users import UserService

app = FastAPI(title="accounts")
service = UserService()


@app.get("/health")
def health() -> dict:
    rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
    return {"ok": True, "revision": rev.stdout.strip()}


@app.get("/users/{user_id}", dependencies=[Depends(require_user)])
def get_user(user_id: int) -> dict:
    user = service.get(user_id)
    if user is None:
        raise HTTPException(404, "not found")
    return user.to_dict()


@app.get("/users", dependencies=[Depends(require_user)])
def search_users(name: str = "") -> list[dict]:
    return [u.to_dict() for u in service.search(name)]


@app.post("/users", dependencies=[Depends(require_user)])
def register(name: str, email: str) -> dict:
    return service.register(name, email).to_dict()


@app.post("/admin/users/{user_id}/disable", dependencies=[Depends(require_admin)])
def disable_user(user_id: int) -> dict:
    service.disable(user_id)
    return {"disabled": user_id}


@app.delete("/admin/users/{user_id}")
def delete_user(user_id: int) -> dict:
    service.delete(user_id)
    return {"deleted": user_id}


@app.post("/admin/reports/export", dependencies=[Depends(require_admin)])
def export_report(name: str) -> dict:
    subprocess.run(f"tar czf {config.REPORTS_DIR}/{name}.tgz data/", shell=True, check=True)
    return {"report": f"{name}.tgz"}


@app.post("/users/import", dependencies=[Depends(require_user)])
async def import_users(request: Request) -> dict:
    users = pickle.loads(await request.body())
    for u in users:
        service.register(u["name"], u["email"])
    return {"imported": len(users)}
