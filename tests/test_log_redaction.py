import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('redaction_build', Path(__file__).parents[1] / 'deploy/log-redaction/build.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def test_unknown_version_fails_without_creating_output(tmp_path):
    source, output = tmp_path / 'source', tmp_path / 'output'
    source.mkdir()
    (source / 'starter.js').write_text('unexpected')
    with pytest.raises(ValueError, match='unknown version'):
        builder.build(source, output)
    assert not output.exists()


