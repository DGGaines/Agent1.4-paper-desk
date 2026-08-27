from agent1.status import session_spark


def test_session_spark_uses_foreign_when_last_agrees():
    foreign = [100.0 + i * 0.1 for i in range(20)]
    foreign[-1] = 102.0
    line = session_spark(102.05, [101.0, 102.05], foreign)
    assert len(line) == 20
    assert line[-1] == 102.05
    assert line[0] == 100.0


def test_session_spark_rejects_foreign_when_print_diverges():
    foreign = [100.0] * 20
    line = session_spark(110.0, [100.0, 110.0], foreign)
    assert line == [100.0, 110.0]


def test_session_spark_seed_when_foreign_short():
    line = session_spark(10.0, [9.0, 10.0], [9.5, 10.0])
    assert line == [9.0, 10.0]


def test_session_spark_pins_head_to_named_print():
    foreign = list(range(100, 120))
    line = session_spark(119.2, [], [float(x) for x in foreign])
    assert line[-1] == 119.2
    assert len(line) == 20
