#!/usr/bin/env python3
"""Build scoped overlays from precisely checked compiled files; never edits a deployment."""
import hashlib
from pathlib import Path
import sys

EXPECTED = {
    'starter.js': '129ea467b613f1d7e6bdac9952dd93ec12ba101197fb77ece69b24f79a71c0c3',
    'error.serializer.js': 'da8362b52c0ec8b15b812e41d16e6eec58b42cfe78cf619e12433a58f5403f56',
    'relay-exception.filter.js': '2bc82273e9a850e23e4a03bfaba4f9fc45bf8266ac89fc622a362b781e85e6bc',
    'relay-client.service.js': '5654dfc8e197c97bbc47984675c5e2f6a7c24bd9cd49a960e9733ac6e8754e60',
}

def replace_once(s, old, new):
    if s.count(old) != 1:
        raise ValueError('expected source fragment absent or ambiguous')
    return s.replace(old, new, 1)

def build(source, dest):
    contents = {}
    for name, expected in EXPECTED.items():
        data = (source / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f'unknown version: {name}')
        contents[name] = data.decode('utf-8')
    s = contents['starter.js']
    s = replace_once(s, '    if (config.enableConfigLogging) {\n        logger.log(JSON.stringify(config, null, 2));\n    }', '    // Configuration may contain credentials; never log it.')
    s = replace_once(s, '                    serializers: {\n', "                    serializers: {\n                        req: () => ({}),\n                        res: res => ({ statusCode: res.statusCode }),\n")
    begin = s.index("                        const incomingRequestId = req.headers['x-request-id'];")
    end = s.index("                        req.headers['x-request-id'] = requestId;", begin)
    s = s[:begin] + '                        const requestId = reqIdGenerator();\n' + s[end:]
    contents['starter.js'] = s
    s = contents['error.serializer.js']
    begin = s.index('function serializeError(error) {')
    end = s.index('function pruneAxiosSocketData', begin)
    s = s[:begin] + "function serializeError(_error) {\n    return { type: 'Error' };\n}\n" + s[end:]
    contents['error.serializer.js'] = s
    s = contents['relay-exception.filter.js']
    begin = s.index('                this.logger.debug({\n                    method: request.method,')
    end = s.index('                const proxyResponse =', begin)
    s = s[:begin] + s[end:]
    s = replace_once(s, '                this.logger.debug({\n                    proxyResponse,\n                });\n', '')
    s = replace_once(s, "this.logger.error(error, 'Relay proxy request failed');", "this.logger.error('Relay proxy request failed');")
    s = replace_once(s, "this.logger.error(error, 'Relay exception filter failed');\n            return super.catch(error, host);", "this.logger.error('Relay exception filter failed');\n            return super.catch(new common_2.AppException(common_2.ResponseCode.RelayServerUnavailable), host);")
    contents['relay-exception.filter.js'] = s
    s = contents['relay-client.service.js']
    s = replace_once(s, "throw new Error(`uploadSign returned no uploadUrl: ${JSON.stringify(signResult)}`);", "throw new Error('uploadSign returned no uploadUrl');")
    s = replace_once(s, "this.logger.error({ message: 'Relay API returned error', url: options.url, code: response.data.code, relayMessage: response.data.message });", "this.logger.error('Relay API returned error');")
    s = replace_once(s, "this.logger.error(error, `Relay request failed: ${options.url}`);", "this.logger.error('Relay request failed');")
    contents['relay-client.service.js'] = s
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, content in contents.items():
        (dest / name).write_text(content, encoding='utf-8')

if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('usage: build.py BASELINE_DIR NEW_OUTPUT_DIR')
    try:
        build(Path(sys.argv[1]), Path(sys.argv[2]))
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
