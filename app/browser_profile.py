"""Coherent desktop browser environment for authorization viewers.

The container runs headless Chromium on Linux.  A bare headless browser is easy
to tell apart from a normal desktop browser: ``HeadlessChrome`` in the UA,
``navigator.webdriver``, an empty plugin list, SwiftShader WebGL, a Linux
platform string, and Client Hints that disagree with the UA string.

This module builds one coherent desktop profile (macOS + Chrome by default),
renders the launch arguments / context options, and generates the init script
that closes the remaining JS-level gaps.  Everything is deterministic for a
given profile so repeated reads inside one session return stable values.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:
    from .egress import EgressIdentity

_DEFAULT_SEED = 'aitoearn-ops'

# Per-platform tokens.  Keep the UA platform token, navigator.platform, Client
# Hints platform and WebGL strings mutually consistent -- mixing them is a
# stronger signal than any single mismatch.
_PLATFORM_TOKENS: dict[str, dict[str, str]] = {
    'macos': {
        'ua': 'Macintosh; Intel Mac OS X 10_15_7',
        'navigator_platform': 'MacIntel',
        'ua_platform': 'macOS',
        'ua_platform_version': '14.5.0',
        'ua_architecture': 'arm',
        'webgl_vendor': 'Google Inc. (Apple)',
        'webgl_renderer': 'ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)',
        'screen_width': '1920',
        'screen_height': '1080',
        'avail_height': '1055',
    },
    'windows': {
        'ua': 'Windows NT 10.0; Win64; x64',
        'navigator_platform': 'Win32',
        'ua_platform': 'Windows',
        'ua_platform_version': '15.0.0',
        'ua_architecture': 'x86',
        'webgl_vendor': 'Google Inc. (Intel)',
        'webgl_renderer': (
            'ANGLE (Intel, Intel(R) UHD Graphics 630 Direct3D11 vs_5_0 ps_5_0, D3D11)'
        ),
        'screen_width': '1920',
        'screen_height': '1080',
        'avail_height': '1040',
    },
    'linux': {
        'ua': 'X11; Linux x86_64',
        'navigator_platform': 'Linux x86_64',
        'ua_platform': 'Linux',
        'ua_platform_version': '6.8.0',
        'ua_architecture': 'x86',
        'webgl_vendor': 'Google Inc. (Intel)',
        'webgl_renderer': (
            'ANGLE (Intel, Mesa Intel(R) UHD Graphics 630 (CFL GT2), OpenGL 4.6)'
        ),
        'screen_width': '1920',
        'screen_height': '1080',
        'avail_height': '1040',
    },
}


# One machine per account, not one window per account: macOS and Windows
# desktops of different sizes and GPUs, chosen by the account seed.  Every
# variant keeps the height above the fixed 1024x768 viewer frame so the outer
# window never exceeds the reported screen.
_DEVICE_VARIANTS: dict[str, list[dict[str, Any]]] = {
    'macos': [
        {'screen': (1920, 1080), 'avail': 1055, 'cpu': 8, 'memory': 8,
         'platform_version': '14.5.0',
         'webgl_vendor': 'Google Inc. (Apple)',
         'webgl_renderer': 'ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)'},
        {'screen': (1440, 900), 'avail': 875, 'cpu': 8, 'memory': 8,
         'platform_version': '14.5.0',
         'webgl_vendor': 'Google Inc. (Apple)',
         'webgl_renderer': 'ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)'},
        {'screen': (1512, 982), 'avail': 957, 'cpu': 10, 'memory': 16,
         'platform_version': '15.0.0',
         'webgl_vendor': 'Google Inc. (Apple)',
         'webgl_renderer': 'ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)'},
        {'screen': (2560, 1440), 'avail': 1415, 'cpu': 12, 'memory': 16,
         'platform_version': '14.4.0',
         'webgl_vendor': 'Google Inc. (Apple)',
         'webgl_renderer': 'ANGLE (Apple, ANGLE Metal Renderer: Apple M2 Pro, Unspecified Version)'},
        {'screen': (1680, 1050), 'avail': 1025, 'cpu': 10, 'memory': 16,
         'platform_version': '13.6.0',
         'webgl_vendor': 'Google Inc. (Apple)',
         'webgl_renderer': 'ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)'},
    ],
    'windows': [
        {'screen': (1920, 1080), 'avail': 1040, 'cpu': 8, 'memory': 8,
         'platform_version': '15.0.0',
         'webgl_vendor': 'Google Inc. (Intel)',
         'webgl_renderer': 'ANGLE (Intel, Intel(R) UHD Graphics 630 Direct3D11 vs_5_0 ps_5_0, D3D11)'},
        {'screen': (1600, 900), 'avail': 860, 'cpu': 4, 'memory': 8,
         'platform_version': '10.0.0',
         'webgl_vendor': 'Google Inc. (Intel)',
         'webgl_renderer': 'ANGLE (Intel, Intel(R) HD Graphics 620 Direct3D11 vs_5_0 ps_5_0, D3D11)'},
        {'screen': (2560, 1440), 'avail': 1400, 'cpu': 16, 'memory': 16,
         'platform_version': '19.0.0',
         'webgl_vendor': 'Google Inc. (NVIDIA)',
         'webgl_renderer': 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)'},
        {'screen': (1680, 1050), 'avail': 1010, 'cpu': 12, 'memory': 16,
         'platform_version': '15.0.0',
         'webgl_vendor': 'Google Inc. (Intel)',
         'webgl_renderer': 'ANGLE (Intel, Intel(R) Iris(R) Xe Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)'},
        {'screen': (1920, 1200), 'avail': 1160, 'cpu': 8, 'memory': 16,
         'platform_version': '15.0.0',
         'webgl_vendor': 'Google Inc. (Intel)',
         'webgl_renderer': 'ANGLE (Intel, Intel(R) UHD Graphics 770 Direct3D11 vs_5_0 ps_5_0, D3D11)'},
    ],
}


def _env(environ: Mapping[str, str] | None, key: str, default: str) -> str:
    source = os.environ if environ is None else environ
    value = source.get(key, '')
    return value.strip() if isinstance(value, str) and value.strip() else default


def _seed_of(text: str) -> int:
    """Stable 32-bit FNV-1a, so a profile survives process restarts."""
    value = 2166136261
    for byte in text.encode('utf-8'):
        value ^= byte
        value = (value * 16777619) & 0xFFFFFFFF
    return value or 1


def _languages_for(locale: str) -> tuple[str, ...]:
    primary = locale.split('-', 1)[0].lower()
    if primary == 'en':
        return (locale, 'en') if locale.lower() != 'en' else ('en',)
    if primary == 'zh':
        return (locale, 'zh', 'en') if locale.lower() != 'zh' else ('zh', 'en')
    return (locale, primary, 'en') if locale.lower() != primary else (primary, 'en')


def _int_env(environ: Mapping[str, str] | None, key: str, default: int) -> int:
    raw = _env(environ, key, str(default))
    try:
        return int(raw)
    except ValueError:
        return default


def _major_of(version: str) -> str:
    digits = ''
    for char in version.strip():
        if char.isdigit():
            digits += char
        elif digits:
            break
    return digits or '140'


@dataclass(frozen=True)
class BrowserProfile:
    """One consistent desktop browser identity."""

    user_agent: str
    full_version: str
    brands: tuple[dict[str, str], ...]
    navigator_platform: str
    ua_platform: str
    ua_platform_version: str
    ua_architecture: str
    locale: str
    languages: tuple[str, ...]
    timezone_id: str
    viewport: dict[str, int]
    screen: dict[str, int]
    avail: dict[str, int]
    outer: dict[str, int]
    device_scale_factor: int
    hardware_concurrency: int
    device_memory: int
    webgl_vendor: str
    webgl_renderer: str
    seed: int
    platform_key: str = 'macos'
    color_scheme: str = 'light'

    # ---- Playwright wiring -------------------------------------------------

    def launch_args(self) -> list[str]:
        return [
            '--disable-blink-features=AutomationControlled',
            '--no-first-run',
            '--no-default-browser-check',
            '--disable-infobars',
            '--disable-dev-shm-usage',
            '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
            '--lang=' + self.locale,
            '--window-size=%d,%d' % (self.viewport['width'], self.viewport['height']),
            '--force-device-scale-factor=%d' % self.device_scale_factor,
            # The container has no GPU.  SwiftShader keeps WebGL available and
            # avoids the "software WebGL disabled" warning, which is itself a
            # headless tell.
            '--use-angle=swiftshader',
            '--enable-unsafe-swiftshader',
        ]

    def context_options(self) -> dict[str, Any]:
        accept_language = '%s,%s;q=0.9' % (self.languages[0], self.languages[1]) \
            if len(self.languages) > 1 else self.languages[0]
        return {
            'viewport': dict(self.viewport),
            'screen': dict(self.screen),
            'device_scale_factor': self.device_scale_factor,
            'is_mobile': False,
            'has_touch': False,
            'locale': self.locale,
            'timezone_id': self.timezone_id,
            'color_scheme': self.color_scheme,
            'reduced_motion': 'no-preference',
            'forced_colors': 'none',
            'user_agent': self.user_agent,
            'extra_http_headers': {
                'Accept-Language': accept_language,
                # Chromium still sends its own "Linux" value; overwrite it so
                # the header agrees with the UA and navigator.platform.
                'sec-ch-ua-platform': '"%s"' % self.ua_platform,
            },
        }

    def cdp_metadata(self) -> dict[str, Any]:
        """Arguments for Emulation.setUserAgentOverride.

        When this succeeds Chromium generates matching Client Hints and
        navigator.userAgentData itself, which is less detectable than JS
        property patches.
        """
        full_list = [
            {
                'brand': item['brand'],
                # Chromium's GREASE entry keeps the fixed 99.0.0.0 full
                # version; only the real brands use the build version.
                'version': '99.0.0.0' if item['brand'].startswith('Not') else self.full_version,
            }
            for item in self.brands
        ]
        return {
            'userAgent': self.user_agent,
            'acceptLanguage': ','.join(self.languages),
            'platform': self.navigator_platform,
            'userAgentMetadata': {
                'brands': list(self.brands),
                'fullVersionList': full_list,
                'fullVersion': self.full_version,
                'platform': self.ua_platform,
                'platformVersion': self.ua_platform_version,
                'architecture': self.ua_architecture,
                'model': '',
                'mobile': False,
                'bitness': '64',
                'wow64': False,
            },
        }

    @property
    def init_script(self) -> str:
        payload = {
            'navigatorPlatform': self.navigator_platform,
            'uaPlatform': self.ua_platform,
            'uaPlatformVersion': self.ua_platform_version,
            'uaArchitecture': self.ua_architecture,
            'locale': self.locale,
            'languages': list(self.languages),
            'hardwareConcurrency': self.hardware_concurrency,
            'deviceMemory': self.device_memory,
            'webglVendor': self.webgl_vendor,
            'webglRenderer': self.webgl_renderer,
            'screen': {
                **self.screen,
                'availWidth': self.avail['width'],
                'availHeight': self.avail['height'],
            },
            'outer': dict(self.outer),
            'seed': self.seed,
        }
        return _INIT_SCRIPT.replace('__PROFILE__', json.dumps(payload, ensure_ascii=False))


def build_profile(
    chromium_version: str,
    environ: Mapping[str, str] | None = None,
    egress: 'EgressIdentity | None' = None,
    identity: str = '',
) -> BrowserProfile:
    """Build a profile whose Chrome major and network identity match reality.

    ``egress`` is the proxy exit identity detected by :mod:`app.egress`.
    An explicit ``OPS_BROWSER_LOCALE`` / ``OPS_BROWSER_TIMEZONE`` still wins,
    which keeps manual overrides and tests deterministic.
    """
    wanted_platform = _env(environ, 'OPS_BROWSER_PROFILE', '').lower()
    base_seed = _seed_of(_env(environ, 'OPS_BROWSER_FINGERPRINT_SEED', _DEFAULT_SEED))
    identity = identity.strip().lower()
    # The same account keeps its seed across retries and restarts; different
    # accounts land on different machines.
    seed = _seed_of('%d:%s' % (base_seed, identity)) if identity else base_seed
    if wanted_platform in _PLATFORM_TOKENS:
        platform_key = wanted_platform
    elif not identity:
        platform_key = 'macos'
    else:
        # Roughly 60/40 macOS/Windows, so the fleet is not one OS.
        platform_key = 'macos' if seed % 10 < 6 else 'windows'
    tokens = _PLATFORM_TOKENS[platform_key]
    variants = _DEVICE_VARIANTS[platform_key]
    variant = variants[seed % len(variants)] if identity else variants[0]

    major = _major_of(chromium_version)
    full_version = chromium_version.strip() or (major + '.0.0.0')
    locale = _env(environ, 'OPS_BROWSER_LOCALE', '')
    if not locale:
        locale = egress.locale if egress is not None else 'en-US'
    timezone_id = _env(environ, 'OPS_BROWSER_TIMEZONE', '')
    if not timezone_id:
        timezone_id = egress.timezone_id if egress is not None else 'America/Los_Angeles'
    # The viewer UI maps clicks against a fixed 1024x768 frame; do not change
    # the viewport without changing app/static/app.js at the same time.
    viewport = {'width': 1024, 'height': 768}
    screen = {'width': int(variant['screen'][0]), 'height': int(variant['screen'][1])}
    avail = {'width': screen['width'], 'height': int(variant['avail'])}
    # A normal window on that display: outer height includes browser chrome.
    outer = {'width': viewport['width'], 'height': viewport['height'] + 80}
    brands = (
        {'brand': 'Chromium', 'version': major},
        {'brand': 'Google Chrome', 'version': major},
        {'brand': 'Not=A?Brand', 'version': '99'},
    )
    return BrowserProfile(
        user_agent=(
            'Mozilla/5.0 (%s) AppleWebKit/537.36 (KHTML, like Gecko) '
            'Chrome/%s.0.0.0 Safari/537.36' % (tokens['ua'], major)
        ),
        full_version=full_version,
        brands=brands,
        navigator_platform=tokens['navigator_platform'],
        ua_platform=tokens['ua_platform'],
        ua_platform_version=_env(
            environ, 'OPS_BROWSER_PLATFORM_VERSION', variant['platform_version']
        ),
        ua_architecture=tokens['ua_architecture'],
        locale=locale,
        languages=_languages_for(locale),
        timezone_id=timezone_id,
        viewport=viewport,
        screen=screen,
        avail=avail,
        outer=outer,
        device_scale_factor=1,
        hardware_concurrency=max(2, min(64, _int_env(environ, 'OPS_BROWSER_CPU', int(variant['cpu'])))),
        device_memory=max(2, min(64, _int_env(environ, 'OPS_BROWSER_MEMORY', int(variant['memory'])))),
        webgl_vendor=variant['webgl_vendor'],
        webgl_renderer=variant['webgl_renderer'],
        seed=seed,
        platform_key=platform_key,
    )


_INIT_SCRIPT = r"""
(() => {
  'use strict';
  const P = __PROFILE__;

  const nativeToString = Function.prototype.toString;
  const nativeFns = new WeakSet();
  const asNative = (fn, name) => {
    try {
      Object.defineProperty(fn, 'name', { value: name, configurable: true });
    } catch (e) {}
    nativeFns.add(fn);
    return fn;
  };
  Function.prototype.toString = asNative(function toString() {
    if (nativeFns.has(this)) return 'function ' + (this.name || '') + '() { [native code] }';
    return nativeToString.call(this);
  }, 'toString');

  const defineGetter = (obj, prop, value) => {
    if (!obj) return;
    try {
      const desc = Object.getOwnPropertyDescriptor(obj, prop);
      Object.defineProperty(obj, prop, {
        configurable: true,
        enumerable: desc ? !!desc.enumerable : true,
        get: asNative(function () { return value; }, 'get ' + prop),
      });
    } catch (e) {}
  };

  const defineMethod = (proto, name, fn) => {
    if (!proto) return;
    try {
      const desc = Object.getOwnPropertyDescriptor(proto, name);
      Object.defineProperty(proto, name, {
        configurable: true,
        writable: true,
        // WebIDL operations are enumerable; built-ins such as
        // Function.prototype.toString are not.  Keep whatever was there.
        enumerable: desc ? !!desc.enumerable : true,
        value: asNative(fn, name),
      });
    } catch (e) {}
  };

  // --- navigator basics ---------------------------------------------------
  defineGetter(Navigator.prototype, 'webdriver', false);
  defineGetter(Navigator.prototype, 'platform', P.navigatorPlatform);
  defineGetter(Navigator.prototype, 'vendor', 'Google Inc.');
  defineGetter(Navigator.prototype, 'productSub', '20030107');
  defineGetter(Navigator.prototype, 'language', P.locale);
  const languages = Object.freeze(P.languages.slice());
  defineGetter(Navigator.prototype, 'languages', languages);
  defineGetter(Navigator.prototype, 'hardwareConcurrency', P.hardwareConcurrency);
  defineGetter(Navigator.prototype, 'deviceMemory', P.deviceMemory);
  defineGetter(Navigator.prototype, 'maxTouchPoints', 0);
  defineGetter(Navigator.prototype, 'pdfViewerEnabled', true);
  defineGetter(Navigator.prototype, 'cookieEnabled', true);
  defineGetter(Navigator.prototype, 'onLine', true);
  defineGetter(Navigator.prototype, 'doNotTrack', null);
  // Leave navigator.connection native: TikTok assigns to its onchange
  // handler, and a frozen stand-in breaks the login page's JS.

  // --- plugins / mimeTypes ------------------------------------------------
  const makeMime = (plugin) => ({
    type: 'application/pdf',
    suffixes: 'pdf',
    description: 'Portable Document Format',
    enabledPlugin: plugin,
  });
  const makePlugin = (name) => {
    const plugin = { name: name, filename: 'internal-pdf-viewer', description: 'Portable Document Format', length: 1 };
    const mime = makeMime(plugin);
    plugin[0] = mime;
    plugin.item = asNative(function item(i) { return i === 0 ? mime : null; }, 'item');
    plugin.namedItem = asNative(function namedItem(n) { return n === 'application/pdf' ? mime : null; }, 'namedItem');
    if (window.Plugin) Object.setPrototypeOf(plugin, Plugin.prototype);
    if (window.MimeType) Object.setPrototypeOf(mime, MimeType.prototype);
    return plugin;
  };
  const plugins = [
    makePlugin('PDF Viewer'),
    makePlugin('Chrome PDF Viewer'),
    makePlugin('Chromium PDF Viewer'),
    makePlugin('Microsoft Edge PDF Viewer'),
    makePlugin('WebKit built-in PDF'),
  ];
  const pluginArray = { length: plugins.length };
  plugins.forEach((plugin, index) => { pluginArray[index] = plugin; });
  pluginArray.item = asNative(function item(i) { return plugins[i] || null; }, 'item');
  pluginArray.namedItem = asNative(function namedItem(n) {
    return plugins.find((plugin) => plugin.name === n) || null;
  }, 'namedItem');
  pluginArray.refresh = asNative(function refresh() {}, 'refresh');
  if (window.PluginArray) Object.setPrototypeOf(pluginArray, PluginArray.prototype);
  defineGetter(Navigator.prototype, 'plugins', pluginArray);

  const mimeTypes = { length: 2 };
  mimeTypes[0] = plugins[0][0];
  mimeTypes[1] = Object.freeze({
    type: 'text/pdf', suffixes: 'pdf', description: 'Portable Document Format', enabledPlugin: plugins[0],
  });
  mimeTypes.item = asNative(function item(i) { return mimeTypes[i] || null; }, 'item');
  mimeTypes.namedItem = asNative(function namedItem(n) {
    return n === 'application/pdf' || n === 'text/pdf' ? mimeTypes[0] : null;
  }, 'namedItem');
  if (window.MimeTypeArray) Object.setPrototypeOf(mimeTypes, MimeTypeArray.prototype);
  defineGetter(Navigator.prototype, 'mimeTypes', mimeTypes);

  // --- window.chrome ------------------------------------------------------
  // A real page exposes exactly loadTimes/csi/app (no chrome.runtime), and
  // window.chrome itself is enumerable and writable.  Mirror that shape.
  try {
    const chromeObject = window.chrome || {};
    chromeObject.loadTimes = asNative(function loadTimes() {
      const t = performance.timing || {};
      const start = t.navigationStart || Date.now();
      return {
        requestTime: start / 1000,
        startLoadTime: start / 1000,
        commitLoadTime: (t.responseStart || start) / 1000,
        finishDocumentLoadTime: (t.domContentLoadedEventEnd || t.responseStart || start) / 1000,
        finishLoadTime: (t.loadEventEnd || t.domContentLoadedEventEnd || start) / 1000,
        firstPaintTime: (t.responseStart || start) / 1000,
        firstPaintAfterLoadTime: 0,
        navigationType: 'Other',
        wasFetchedViaSpdy: true,
        wasNpnNegotiated: true,
        npnNegotiatedProtocol: 'h2',
        wasAlternateProtocolAvailable: false,
        connectionInfo: 'h2',
      };
    }, 'loadTimes');
    chromeObject.csi = asNative(function csi() {
      const t = performance.timing || {};
      return {
        startE: t.navigationStart || Date.now(),
        onloadT: t.loadEventEnd || Date.now(),
        pageT: performance.now(),
        tran: 15,
      };
    }, 'csi');
    chromeObject.app = {
      isInstalled: false,
      getDetails: asNative(function getDetails() { return null; }, 'getDetails'),
      getIsInstalled: asNative(function getIsInstalled() { return false; }, 'getIsInstalled'),
      installState: null,
      runningState: null,
      InstallState: { DISABLED: 'disabled', INSTALLED: 'installed', NOT_INSTALLED: 'not_installed' },
      RunningState: { CANNOT_RUN: 'cannot_run', READY_TO_RUN: 'ready_to_run', RUNNING: 'running' },
    };
    if (window.chrome !== chromeObject) {
      Object.defineProperty(window, 'chrome', {
        configurable: true, writable: true, enumerable: true, value: chromeObject,
      });
    }
  } catch (e) {}

  // --- User-Agent Client Hints -------------------------------------------
  try {
    const uaData = navigator.userAgentData;
    if (uaData) {
      defineGetter(Object.getPrototypeOf(uaData), 'platform', P.uaPlatform);
      const originalHigh = uaData.getHighEntropyValues.bind(uaData);
      uaData.getHighEntropyValues = asNative(function getHighEntropyValues(hints) {
        return originalHigh(hints).then((values) => Object.assign(values, {
          platform: P.uaPlatform,
          platformVersion: P.uaPlatformVersion,
          architecture: P.uaArchitecture,
          bitness: '64',
          model: '',
          wow64: false,
        }));
      }, 'getHighEntropyValues');
    }
  } catch (e) {}

  // --- screen / window geometry ------------------------------------------
  defineGetter(Screen.prototype, 'width', P.screen.width);
  defineGetter(Screen.prototype, 'height', P.screen.height);
  defineGetter(Screen.prototype, 'availWidth', P.screen.availWidth);
  defineGetter(Screen.prototype, 'availHeight', P.screen.availHeight);
  defineGetter(Screen.prototype, 'colorDepth', 24);
  defineGetter(Screen.prototype, 'pixelDepth', 24);
  // Chromium installs own accessors for these on the global object, which
  // shadow a Window.prototype patch; define both so either lookup agrees.
  defineGetter(Window.prototype, 'outerWidth', P.outer.width);
  defineGetter(Window.prototype, 'outerHeight', P.outer.height);
  defineGetter(Window.prototype, 'screenX', 0);
  defineGetter(Window.prototype, 'screenY', 0);
  defineGetter(window, 'outerWidth', P.outer.width);
  defineGetter(window, 'outerHeight', P.outer.height);
  defineGetter(window, 'screenX', 0);
  defineGetter(window, 'screenY', 0);
  defineMethod(Document.prototype, 'hasFocus', function hasFocus() { return true; });

  // --- notifications / permissions ---------------------------------------
  try {
    Object.defineProperty(Notification, 'permission', {
      configurable: true,
      get: asNative(function () { return 'default'; }, 'get permission'),
    });
  } catch (e) {}
  const permissionsProto = window.Permissions && Permissions.prototype;
  if (permissionsProto) {
    const originalQuery = permissionsProto.query;
    defineMethod(permissionsProto, 'query', function query(descriptor) {
      if (descriptor && descriptor.name === 'notifications') {
        return Promise.resolve({ state: 'prompt', onchange: null });
      }
      return originalQuery.call(this, descriptor);
    });
  }

  // --- media devices ------------------------------------------------------
  const mediaProto = window.MediaDevices && MediaDevices.prototype;
  if (mediaProto && mediaProto.enumerateDevices) {
    defineMethod(mediaProto, 'enumerateDevices', function enumerateDevices() {
      const group = 'b7d4f6f2c1a34d9e8e5a1f0c2d3b4a6e';
      return Promise.resolve([
        { deviceId: 'default', groupId: group, kind: 'audioinput', label: '' },
        { deviceId: 'default', groupId: group, kind: 'audiooutput', label: '' },
        { deviceId: 'c1e2a3d4b5f60718293a4b5c6d7e8f90', groupId: group, kind: 'videoinput', label: '' },
      ]);
    });
  }

  // --- fonts --------------------------------------------------------------
  const fontProto = window.FontFaceSet && FontFaceSet.prototype;
  if (fontProto && fontProto.check) {
    const originalCheck = fontProto.check;
    defineMethod(fontProto, 'check', function check(font, text) {
      try {
        if (/PingFang|Helvetica Neue|SF Pro|Menlo|Monaco/i.test(String(font))) return true;
      } catch (e) {}
      return originalCheck.call(this, font, text);
    });
  }

  // --- WebGL --------------------------------------------------------------
  const patchGL = (proto) => {
    if (!proto || !proto.getParameter) return;
    const original = proto.getParameter;
    defineMethod(proto, 'getParameter', function getParameter(parameter) {
      if (parameter === 37445) return P.webglVendor;
      if (parameter === 37446) return P.webglRenderer;
      if (parameter === 7936) return 'WebKit';
      if (parameter === 7937) return 'WebKit WebGL';
      // SwiftShader caps textures at 8192; the GPUs this profile claims
      // report 16384.  Keep the advertised limits coherent.
      if (parameter === 3379 || parameter === 34024 || parameter === 34076) return 16384;
      if (parameter === 3386) return new Int32Array([16384, 16384]);
      return original.call(this, parameter);
    });
  };
  patchGL(window.WebGLRenderingContext && WebGLRenderingContext.prototype);
  patchGL(window.WebGL2RenderingContext && WebGL2RenderingContext.prototype);

  // --- canvas / audio fingerprint noise ----------------------------------
  // Deterministic per profile: two reads in one session agree, so the noise
  // does not itself look like a changing device.
  const makeRandom = (salt) => {
    let state = (P.seed ^ salt) >>> 0;
    return () => {
      state = (state * 1664525 + 1013904223) >>> 0;
      return state / 4294967296;
    };
  };
  const addNoise = (imageData) => {
    const data = imageData.data;
    const random = makeRandom((imageData.width * 73856093) ^ (imageData.height * 19349663));
    for (let i = 0; i < data.length; i += 4) {
      if (random() < 0.12) {
        data[i] = Math.max(0, Math.min(255, data[i] + (random() < 0.5 ? -1 : 1)));
        data[i + 1] = Math.max(0, Math.min(255, data[i + 1] + (random() < 0.5 ? -1 : 1)));
        data[i + 2] = Math.max(0, Math.min(255, data[i + 2] + (random() < 0.5 ? -1 : 1)));
      }
    }
    return imageData;
  };
  const canvasProto = window.CanvasRenderingContext2D && CanvasRenderingContext2D.prototype;
  const originalGetImageData = canvasProto && canvasProto.getImageData;
  if (canvasProto && originalGetImageData) {
    defineMethod(canvasProto, 'getImageData', function getImageData() {
      const output = originalGetImageData.apply(this, arguments);
      try { addNoise(output); } catch (e) {}
      return output;
    });
  }
  const elementProto = window.HTMLCanvasElement && HTMLCanvasElement.prototype;
  const originalToDataURL = elementProto && elementProto.toDataURL;
  if (elementProto && originalToDataURL && originalGetImageData) {
    defineMethod(elementProto, 'toDataURL', function toDataURL() {
      try {
        if (this.width >= 16 && this.height >= 16 && this.width <= 2048 && this.height <= 2048) {
          const context = this.getContext('2d');
          if (context) {
            const copy = document.createElement('canvas');
            copy.width = this.width;
            copy.height = this.height;
            const copyContext = copy.getContext('2d');
            copyContext.drawImage(this, 0, 0);
            const data = originalGetImageData.call(copyContext, 0, 0, this.width, this.height);
            copyContext.putImageData(addNoise(data), 0, 0);
            return originalToDataURL.apply(copy, arguments);
          }
        }
      } catch (e) {}
      return originalToDataURL.apply(this, arguments);
    });
  }
  const audioBufferProto = window.AudioBuffer && AudioBuffer.prototype;
  if (audioBufferProto && audioBufferProto.getChannelData) {
    const originalChannel = audioBufferProto.getChannelData;
    const touched = new WeakMap();
    defineMethod(audioBufferProto, 'getChannelData', function getChannelData(channel) {
      const data = originalChannel.call(this, channel);
      try {
        let channels = touched.get(this);
        if (!channels) { channels = new Set(); touched.set(this, channels); }
        if (!channels.has(channel)) {
          channels.add(channel);
          const random = makeRandom((this.length * 2654435761) ^ channel);
          for (let i = 0; i < data.length; i += 1) {
            data[i] += (random() - 0.5) * 1e-7;
          }
        }
      } catch (e) {}
      return data;
    });
  }
  const analyserProto = window.AnalyserNode && AnalyserNode.prototype;
  if (analyserProto && analyserProto.getFloatFrequencyData) {
    const originalAnalyser = analyserProto.getFloatFrequencyData;
    defineMethod(analyserProto, 'getFloatFrequencyData', function getFloatFrequencyData(array) {
      originalAnalyser.call(this, array);
      for (let i = 0; i < array.length; i += 1) {
        array[i] += (i % 2 === 0 ? 1 : -1) * 1e-7;
      }
    });
  }
})();
"""
