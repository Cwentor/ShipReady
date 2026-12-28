"""Actual controlled synthetic browser cancellation through v2 run API."""
import os
from pathlib import Path
import pytest

from qa.v6_cancel_cleanup_probe import exercise

pytestmark=pytest.mark.skipif(
    os.name!="posix" or not Path("/proc/self/stat").is_file() or not os.environ.get("SHIPREADY_CHROMIUM_EXECUTABLE"),
    reason="actual pinned sandbox Chromium and Linux owned process identity required"
)


@pytest.mark.parametrize("slow,repeat", [(False,False),(True,True)])
def test_real_v2_cancel_then_immediate_shutdown(slow,repeat):
    observation=exercise(hold_cleanup=slow,repeat_cancel=repeat)
    assert observation["actual_request"] is True
    assert observation["observed_owned_process_count"]>0
    assert observation["cancel_count_after_http"]==1
    assert observation["cancel_count_after_shutdown"]==1
    assert observation["task_done"] is True
    assert observation["stored_status"]=="CANCELLED"
    assert observation["trace_receipts"]==1
    assert observation["owned_processes_alive"]==[]
    if slow:
        assert observation["cleanup_entered"] and observation["cleanup_finished"]
