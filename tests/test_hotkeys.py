import main


def _data1(key, state):
    return (key << 16) | (state << 8)


def test_plain_f7_media_key_sends():
    assert main.media_key_action(8, _data1(20, 0x0A)) == "process"   # rewind down
    assert main.media_key_action(8, _data1(18, 0x0A)) == "process"   # previous down
    assert main.media_key_action(8, _data1(20, 0x0B)) == "swallow"   # key up


def test_other_media_keys_untouched():
    assert main.media_key_action(8, _data1(16, 0x0A)) is None        # play/pause
    assert main.media_key_action(8, _data1(0, 0x0A)) is None         # volume up
    assert main.media_key_action(7, _data1(20, 0x0A)) is None        # other subtype
