from app.auth_viewer import navigation_cause


def test_cause_never_repeats_the_authorization_url():
    exc = RuntimeError('net::ERR_TUNNEL_CONNECTION_FAILED at https://relay.example/auth?token=secret')

    assert navigation_cause(exc) == 'net::ERR_TUNNEL_CONNECTION_FAILED'


def test_cause_falls_back_to_the_exception_type():
    assert navigation_cause(RuntimeError('')) == 'RuntimeError'
