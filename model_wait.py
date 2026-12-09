"""Bound a synchronous model request in the POSIX terminal and report silent waits."""
import signal
import sys
import threading
import time
from contextlib import contextmanager


class _Deadline(BaseException):
    """Pass through SDK transport exception handlers to unwind the stream."""


@contextmanager
def model_wait(seconds=180, interval=15, on_wait=None):
    started = time.monotonic()
    last_output = started
    last_chunk = None
    stage = "等待可显示内容"
    done = threading.Event()

    def progress(visible=False, status=None):
        nonlocal last_output, last_chunk, stage
        if status:
            stage = status
        last_chunk = time.monotonic()
        if visible:
            last_output = last_chunk

    def report():
        while not done.wait(interval):
            now = time.monotonic()
            if now - last_output >= interval:
                phase = "等待首个响应片段" if last_chunk is None else f"{stage}，距上一片段 {int(max(0, now - last_chunk))} 秒"
                message = f"已请求 {int(now - started)} 秒，{phase}…"
                if on_wait:
                    on_wait(message)
                else:
                    print(f"\n[模型] {message}", file=sys.stderr, flush=True)

    def expire(signum, frame):
        raise _Deadline()

    watcher = threading.Thread(target=report, daemon=True)
    watcher.start()
    # The terminal owns its main thread. Leave an embedding application's timer alone.
    arm = threading.current_thread() is threading.main_thread() and not signal.getitimer(signal.ITIMER_REAL)[0]
    if arm:
        previous = signal.signal(signal.SIGALRM, expire)
        signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield progress
    except _Deadline:
        raise ValueError(f"本次模型请求超过 {seconds} 秒，已停止等待") from None
    finally:
        if arm:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
        done.set()
        watcher.join()
