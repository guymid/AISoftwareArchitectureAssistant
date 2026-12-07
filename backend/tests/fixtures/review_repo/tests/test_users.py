from app.services.users import normalise_email

TEST_PASSWORD = "Tr0ub4dor-x9Kq2Lm"


def test_normalise_email():
    assert normalise_email("  Ann@Example.COM ") == "ann@example.com"


def test_password_fixture_is_long():
    assert len(TEST_PASSWORD) > 12
