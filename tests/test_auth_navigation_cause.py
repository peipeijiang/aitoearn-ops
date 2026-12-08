from app.auth_viewer import navigation_cause


def test_navigation_cause_keeps_only_the_browser_error_code():
    exc = RuntimeError('Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED at https://example.test/?token=secret')

    assert navigation_cause(exc) == 'net::ERR_TUNNEL_CONNECTION_FAILED'


def test_navigation_cause_discards_unrecognized_exception_text():
    exc = RuntimeError('Could not reach https://example.test/?token=secret')

    assert navigation_cause(exc) == 'RuntimeError'
