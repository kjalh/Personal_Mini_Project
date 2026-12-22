from datetime import UTC, datetime

from app.core.config import get_settings
from app.core.security import hash_password
from app.models import Park, User
from tests import patrol_fixtures

setup_client = patrol_fixtures.setup_client


def test_personal_sessions(setup_client, monkeypatch):
    client, db = setup_client
    account = db.get(User, 10)
    account.password_hash = hash_password("ExamplePass123!")
    db.commit()
    body = {"loginId": account.login_id, "password": "ExamplePass123!"}
    mobile = {**body, "mobile": True}
    monkeypatch.setattr(get_settings(), "personal_admin_login", "")
    assert client.post("/auth/login", json=mobile).status_code == 403
    monkeypatch.setattr(get_settings(), "personal_admin_login", account.login_id)
    assert client.post("/auth/login", json=mobile).status_code == 403
    db.add(Park(user_id=10, catalog_id=2, status="approved", reviewed_by=10, reviewed_at=datetime.now(UTC)))
    db.commit()
    for payload, role in [(mobile, "manager"), (body, "super_admin")]:
        result = client.post("/auth/login", json=payload).json()
        assert result["role"] == role
        client.headers["Authorization"] = "Bearer " + result["accessToken"]
        assert client.get("/me").json()["role"] == role
        if role == "manager":
            assert client.get("/park").json()["catalogId"] == "2"
            assert client.get("/admin/registrations").status_code == 403
        else:
            assert client.get("/admin/registrations").status_code == 200
    assert db.get(User, 10).role == "super_admin"
