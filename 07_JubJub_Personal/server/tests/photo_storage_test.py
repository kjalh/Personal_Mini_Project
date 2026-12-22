"""실제 네트워크 없이 R2 SDK 요청과 비밀 값 보호를 확인해요."""

from types import SimpleNamespace

import pytest
from botocore.stub import Stubber
from pydantic import SecretStr

from app.core.config import Settings
from app.core.errors import AppError
from app.services import photo_storage


@pytest.fixture
def r2(monkeypatch):
    settings = Settings(
        _env_file=None,
        database_url="postgresql://test:test@localhost/test",
        r2_account_id="test-account",
        r2_endpoint="https://test-account.r2.cloudflarestorage.com",
        r2_bucket_name="test-photos",
        r2_access_key_id="test-access",
        r2_secret_access_key="test-secret",
    )
    monkeypatch.setattr(photo_storage, "get_settings", lambda: settings)
    return photo_storage.R2PhotoStorage(), settings


def test_sdk_put_delete_and_signed_read(r2):
    store, settings = r2
    with Stubber(store.client) as stub:
        stub.add_response(
            "put_object", {}, {"Bucket": "test-photos", "Key": "photo.png", "Body": b"png", "ContentType": "image/png"}
        )
        stub.add_response("delete_object", {}, {"Bucket": "test-photos", "Key": "photo.png"})
        store.put("photo.png", b"png", "image/png")
        url = store.read_url("photo.png")
        assert "X-Amz-Expires=600" in url
        assert "X-Amz-Signature=" in url
        store.delete("photo.png")
        stub.assert_no_pending_responses()
    assert "test-secret" not in repr(settings)
    assert "test-access" not in repr(settings)


def test_sdk_error_is_sanitized(r2):
    store, _ = r2
    with Stubber(store.client) as stub:
        stub.add_client_error("put_object", service_error_code="AccessDenied", service_message="test-secret")
        with pytest.raises(AppError) as error:
            store.put("photo.png", b"png", "image/png")
    assert error.value.status == 503
    assert "test-secret" not in error.value.message


def test_empty_config_fails_without_network(monkeypatch):
    monkeypatch.setattr(
        photo_storage,
        "get_settings",
        lambda: Settings(
            _env_file=None,
            database_url="postgresql://test:test@localhost/test",
            r2_access_key_id="",
            r2_secret_access_key="",
            r2_bucket_name="",
            r2_account_id="",
            r2_endpoint="",
        ),
    )
    with pytest.raises(AppError) as error:
        photo_storage.R2PhotoStorage()
    assert error.value.code == "photo_storage_not_configured"


def _local_settings(tmp_path, **r2):
    values = dict(r2_account_id="", r2_endpoint="", r2_bucket_name="", r2_access_key_id="", r2_secret_access_key="")
    values.update(r2)
    for name in ("r2_access_key_id", "r2_secret_access_key"):
        values[name] = SecretStr(values[name])
    return SimpleNamespace(photo_dir=tmp_path / "photos", **values)


def test_uses_local_folder_when_r2_is_blank(monkeypatch, tmp_path):
    monkeypatch.setattr(photo_storage, "get_settings", lambda: _local_settings(tmp_path))
    store = photo_storage.get_photo_storage.__wrapped__()
    store.put("detections/a.jpg", b"photo", "image/jpeg")
    assert (tmp_path / "photos/detections/a.jpg").read_bytes() == b"photo"
    assert store.read_url("detections/a.jpg") == "data:image/jpeg;base64,cGhvdG8="
    store.delete("detections/a.jpg")
    with pytest.raises(AppError) as error:
        store.read_url("detections/a.jpg")
    assert error.value.code == "photo_not_found"
    with pytest.raises(AppError) as error:
        store.put("../outside.jpg", b"x", "image/jpeg")
    assert error.value.code == "photo_invalid"
    assert not (tmp_path / "outside.jpg").exists()


def test_partial_r2_settings_still_fail(monkeypatch, tmp_path):
    monkeypatch.setattr(photo_storage, "get_settings", lambda: _local_settings(tmp_path, r2_bucket_name="photos"))
    with pytest.raises(AppError) as error:
        photo_storage.get_photo_storage.__wrapped__()
    assert error.value.code == "photo_storage_not_configured"
