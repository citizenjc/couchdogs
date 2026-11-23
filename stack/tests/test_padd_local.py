"""padd tells the runner how many host inputs it holds (POST /local, ADR 0038).

The TV's home says "No controller" only while padd holds nothing and nothing is
paired: a count change goes at once, the same counts again every 30 s (a
restarted runner keeps none), and a failure is logged once per streak.
"""
import padd


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def make(sent, clock=None, reply=True):
    clock = clock or Clock()

    def post(url, body):
        sent.append((url, body))
        return reply if isinstance(reply, bool) else reply.pop(0)

    return padd.Local("http://runner:8980/", post=post, clock=clock), clock


def test_a_first_count_goes_at_once_then_a_change_and_back():
    sent = []
    local, clock = make(sent)
    local.update(0, 0)
    assert sent == [("http://runner:8980/local", {"pads": 0, "keys": 0})]
    clock.now += 29
    local.update(0, 0)  # no change, not 30 s yet
    assert len(sent) == 1
    local.update(1, 0)  # a pad: at once, so the home stops saying so
    assert sent[-1][1] == {"pads": 1, "keys": 0}
    clock.now += 10
    local.update(1, 0)  # the same counts, and the change was 10 s ago
    assert len(sent) == 2
    clock.now += padd.LOCAL_REPEAT
    local.update(1, 0)  # the same counts again after 30 s
    assert len(sent) == 3
    local.update(0, 1)  # a keyboard
    assert sent[-1][1] == {"pads": 0, "keys": 1}


def test_a_failure_is_logged_once_per_streak(capsys):
    sent = []
    local, clock = make(sent, reply=False)
    local.update(0, 0)
    local.update(1, 0)
    local.update(2, 0)
    out = capsys.readouterr().err
    assert out.count("local inputs") == 1
    # It kept trying (a streak is not a stop), and a recovery stops the line.
    assert len(sent) == 3


def test_a_post_that_raises_never_ends_the_loop():
    def post(url, body):
        raise OSError("runner gone")

    local = padd.Local("http://runner:8980", post=post, clock=Clock())
    local.update(0, 0)  # no exception escapes
    local.update(0, 0)  # still alive
