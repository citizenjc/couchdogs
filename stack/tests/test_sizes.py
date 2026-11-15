import pytest

from sizes import ConfigError, parse_size


@pytest.mark.parametrize("text,size", [("6g", 6 * 1024**3), ("512m", 512 * 1024**2), ("2048k", 2048 * 1024),
                                       ("100", 100), (" 1GB ", 1024**3)])
def test_parse_size(text, size):
    assert parse_size(text) == size


@pytest.mark.parametrize("text", ["", "6x", "g", "-1g", "1.5g"])
def test_parse_size_refuses(text):
    with pytest.raises(ConfigError):
        parse_size(text)
