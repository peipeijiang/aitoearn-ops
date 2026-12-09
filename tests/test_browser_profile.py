"""The viewer profile must stay one coherent, self-consistent identity."""
import json

from app.browser_profile import build_profile


def test_profile_is_a_coherent_desktop_chrome():
    profile = build_profile('140.0.7339.16')
    assert 'HeadlessChrome' not in profile.user_agent
    assert 'Macintosh' in profile.user_agent
    assert 'Chrome/140.0.0.0' in profile.user_agent
    assert profile.navigator_platform == 'MacIntel'
    assert profile.ua_platform == 'macOS'
    assert profile.languages[0] == 'en-US'

    options = profile.context_options()
    assert options['user_agent'] == profile.user_agent
    assert options['viewport'] == {'width': 1024, 'height': 768}
    assert options['screen'] == {'width': 1920, 'height': 1080}
    assert profile.avail == {'width': 1920, 'height': 1055}
    assert profile.outer == {'width': 1024, 'height': 848}
    assert profile.avail['height'] < profile.screen['height']
    assert profile.outer['height'] > profile.viewport['height']
    assert options['device_scale_factor'] == 1
    assert options['timezone_id'] == 'America/Los_Angeles'
    assert options['extra_http_headers']['sec-ch-ua-platform'] == '"macOS"'
    assert options['extra_http_headers']['Accept-Language'].startswith('en-US,en')


def test_launch_args_hide_automation_and_pin_webrtc_to_the_proxy():
    args = build_profile('140.0.7339.16').launch_args()
    assert '--disable-blink-features=AutomationControlled' in args
    assert '--force-webrtc-ip-handling-policy=disable_non_proxied_udp' in args
    assert '--use-angle=swiftshader' in args
    assert any(item.startswith('--lang=') for item in args)
    assert '--window-size=1024,768' in args


def test_cdp_metadata_agrees_with_the_ua():
    profile = build_profile('140.0.7339.16')
    payload = profile.cdp_metadata()
    assert payload['userAgent'] == profile.user_agent
    assert payload['platform'] == 'MacIntel'
    metadata = payload['userAgentMetadata']
    assert metadata['platform'] == 'macOS'
    assert metadata['platformVersion'] == '14.5.0'
    assert metadata['architecture'] == 'arm'
    assert metadata['bitness'] == '64'
    assert metadata['mobile'] is False
    assert metadata['fullVersion'] == '140.0.7339.16'
    assert {item['brand'] for item in metadata['brands']} >= {'Chromium', 'Google Chrome'}
    versions = {item['brand']: item['version'] for item in metadata['fullVersionList']}
    assert versions['Chromium'] == '140.0.7339.16'
    assert versions['Google Chrome'] == '140.0.7339.16'
    assert versions['Not=A?Brand'] == '99.0.0.0'


def test_init_script_is_deterministic_and_fully_rendered():
    profile = build_profile('140.0.7339.16')
    script = profile.init_script
    assert '__PROFILE__' not in script
    assert script == build_profile('140.0.7339.16').init_script
    assert json.dumps('macOS') in script
    assert "defineGetter(Navigator.prototype, 'webdriver', false)" in script
    assert '37445' in script and 'getImageData' in script


def test_environment_overrides_switch_platform_and_locale():
    profile = build_profile('141.0.7000.1', {
        'OPS_BROWSER_PROFILE': 'windows',
        'OPS_BROWSER_LOCALE': 'zh-CN',
        'OPS_BROWSER_TIMEZONE': 'Asia/Shanghai',
        'OPS_BROWSER_CPU': '12',
        'OPS_BROWSER_MEMORY': '16',
    })
    assert 'Windows NT 10.0' in profile.user_agent
    assert profile.navigator_platform == 'Win32'
    assert profile.ua_platform == 'Windows'
    assert profile.languages[:2] == ('zh-CN', 'zh')
    assert profile.timezone_id == 'Asia/Shanghai'
    assert profile.hardware_concurrency == 12
    assert profile.device_memory == 16
    assert profile.context_options()['extra_http_headers']['Accept-Language'].startswith('zh-CN,zh')


def test_unknown_platform_and_bad_numbers_fall_back_to_sane_defaults():
    profile = build_profile('140.0', {
        'OPS_BROWSER_PROFILE': 'beos',
        'OPS_BROWSER_CPU': 'many',
        'OPS_BROWSER_MEMORY': '',
    })
    assert profile.platform_key == 'macos'
    assert profile.hardware_concurrency == 8
    assert profile.device_memory == 8


def test_each_account_gets_a_stable_machine_of_its_own():
    accounts = ['user%02d' % index for index in range(26)]
    profiles = [build_profile('140.0.7339.16', identity=account) for account in accounts]
    assert {profile.platform_key for profile in profiles} == {'macos', 'windows'}
    assert len({(p.screen['width'], p.screen['height']) for p in profiles}) >= 4
    assert len({p.webgl_renderer for p in profiles}) >= 4
    assert len({(p.hardware_concurrency, p.device_memory) for p in profiles}) >= 3

    again = build_profile('140.0.7339.16', identity=accounts[0])
    assert (again.user_agent, again.seed, again.screen, again.webgl_renderer) == (
        profiles[0].user_agent, profiles[0].seed, profiles[0].screen, profiles[0].webgl_renderer
    )


def test_windows_profile_stays_coherent():
    windows = [p for p in (build_profile('140.0.7339.16', identity='user%02d' % i) for i in range(40))
               if p.platform_key == 'windows']
    assert windows
    for profile in windows:
        assert 'Windows NT 10.0' in profile.user_agent
        assert profile.navigator_platform == 'Win32'
        assert profile.ua_platform == 'Windows'
        assert profile.avail['height'] < profile.screen['height']
