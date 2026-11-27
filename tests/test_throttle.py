import asyncio

import pytest

from homedeck.throttle import CoalescingThrottle


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds
        await asyncio.sleep(0)


def make(min_interval=1.2):
    clock = FakeClock()
    sent = []

    async def send(payload):
        sent.append((clock.now, payload))

    throttle = CoalescingThrottle(send, min_interval=min_interval, clock=clock, sleep=clock.sleep)
    return throttle, clock, sent


def run(coro):
    return asyncio.run(coro)


def test_first_call_is_sent_immediately():
    async def main():
        throttle, clock, sent = make()
        throttle.submit('light.a', 10)
        await throttle.drain()
        assert sent == [(0.0, 10)]
    run(main())


def test_burst_is_coalesced_and_final_value_sent():
    async def main():
        throttle, clock, sent = make()
        throttle.submit('light.a', 0)
        await asyncio.sleep(0)  # first call goes out at once
        for value in range(5, 105, 5):  # 20 detents in one burst
            throttle.submit('light.a', value)
        await throttle.drain()
        # then only the latest one, after the interval
        assert [p for _, p in sent] == [0, 100]
        assert sent[1][0] == pytest.approx(1.2)


def test_same_instant_burst_sends_only_latest():
    async def main():
        throttle, clock, sent = make()
        for value in range(5, 105, 5):
            throttle.submit('light.a', value)
        await throttle.drain()
        assert sent == [(0.0, 100)]
    run(main())


def test_never_exceeds_rate_over_a_minute_and_sends_final():
    async def main():
        throttle, clock, sent = make()
        # A detent every 30 ms for 60 simulated seconds (2000 inputs)
        value = 0
        for i in range(2000):
            value = i
            throttle.submit('light.a', value)
            await clock.sleep(0.03)
        await throttle.drain()

        times = [t for t, _ in sent]
        assert all(b - a >= 1.2 - 1e-9 for a, b in zip(times, times[1:]))
        for start in times:
            assert sum(1 for t in times if start <= t < start + 60) <= 60
        assert sent[-1][1] == value
    run(main())


def test_keys_are_independent():
    async def main():
        throttle, clock, sent = make()
        throttle.submit('light.a', 1)
        throttle.submit('light.b', 2)
        await throttle.drain()
        assert sorted(p for _, p in sent) == [1, 2]
        assert all(t == 0.0 for t, _ in sent)
    run(main())


def test_per_key_interval_override():
    async def main():
        throttle, clock, sent = make()
        throttle.submit('light.a', 1, min_interval=5)
        await asyncio.sleep(0)
        throttle.submit('light.a', 2, min_interval=5)
        await throttle.drain()
        # 1 goes out at once; 2 must wait 5 s
        assert sent == [(0.0, 1), (5.0, 2)]
    run(main())


def test_spaced_inputs_are_not_delayed():
    async def main():
        throttle, clock, sent = make()
        throttle.submit('light.a', 1)
        await throttle.drain()
        await clock.sleep(2.0)
        throttle.submit('light.a', 2)
        await throttle.drain()
        assert sent == [(0.0, 1), (2.0, 2)]
    run(main())


def test_send_errors_do_not_stop_later_calls():
    async def main():
        clock = FakeClock()
        sent = []

        async def send(payload):
            if payload == 'boom':
                raise RuntimeError('HA down')
            sent.append(payload)

        throttle = CoalescingThrottle(send, clock=clock, sleep=clock.sleep)
        throttle.submit('light.a', 'boom')
        await throttle.drain()
        throttle.submit('light.a', 'ok')
        await throttle.drain()
        assert sent == ['ok']
    run(main())
