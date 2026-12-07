import time


class Clock:
    """Monotonic clock used by the Aether runtime."""

    @staticmethod
    def get_current_time_nanosecond() -> int:
        return time.monotonic_ns()

    @staticmethod
    def get_elapsed_time_nanosecond(start_ns: int) -> int:
        return time.monotonic_ns() - start_ns
