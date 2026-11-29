import pytest

import db
from organization import create_organization
from record_writer import save_medical_record_version
from scripts.create_test_databases import initialize_database
from seed_demo import seed_demo
from session import create_session
from user import create_user


@pytest.fixture
def integration_db(tmp_path, monkeypatch):
    path = tmp_path / "diagnosis_integration_test.db"
    initialize_database(path)
    monkeypatch.setattr(db, "DB_PATH", path)


@pytest.fixture
def demo_db(tmp_path, monkeypatch):
    path = tmp_path / "diagnosis_final_test.db"
    initialize_database(path)
    monkeypatch.setattr(db, "DB_PATH", path)
    seed_demo()


@pytest.fixture
def clinic_db(demo_db):
    create_organization("ORG_TEST", "测试机构")
    create_user("U_TEST_DOCTOR", "ORG_TEST", "doctor", "测试医生")


@pytest.fixture
def recorded_clinic_db(clinic_db):
    org, session_id, doctor = "ORG_TEST", "S008", "U_TEST_DOCTOR"
    create_session(session_id, org, doctor)
    fields = [{"field_name": "主诉", "field_value": None, "information_status": "not_mentioned"}]
    versions = [("AI草稿", None), ("医生修改版", doctor), ("医生确认版", doctor)]
    for number, (version_type, author) in enumerate(versions, start=1):
        save_medical_record_version(org, session_id, number, version_type, author, fields)
