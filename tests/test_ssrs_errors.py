"""Report server errors reach the team whole: the reason comes after 'Details:'."""
from app import ssrs


def test_an_unparsed_error_reply_keeps_the_details():
    body = (b"soap:Client" + b"The definition of this report is not valid or supported by this version of Reporting "
            b"Services. " * 3 + b"Details: The element 'Width' has an invalid value '408.3cm'.")
    text = ssrs._fault_text(body)
    assert "Details: The element 'Width' has an invalid value '408.3cm'." in text


def test_markup_is_stripped_from_an_error_reply():
    assert ssrs._fault_text(b"<a><b>Login</b> failed</a>") == "Login failed"
