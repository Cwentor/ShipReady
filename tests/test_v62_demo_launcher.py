import os
from unittest.mock import patch
from scripts import launch

def test_demo_ignores_user_browser_override_and_credentials():
    with patch.dict(os.environ, {"SHIPREADY_CHROMIUM_EXECUTABLE":"evil.exe", "SHIPREADY_DATA_DIR":"private", "OPENAI_API_KEY":"synthetic", "SHIPREADY_ENABLE_SOL":"1"}, clear=True), patch.object(launch,"_trusted_windows_demo_browser",return_value=r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
        env=launch._demo_env()
    assert "SHIPREADY_CHROMIUM_EXECUTABLE" not in env
    assert env["SHIPREADY_ENABLE_SOL"]=="0"
    assert "SHIPREADY_DATA_DIR" not in env and "OPENAI_API_KEY" not in env

def test_demo_without_trusted_browser_does_not_forward_override():
    with patch.dict(os.environ,{"SHIPREADY_CHROMIUM_EXECUTABLE":"evil.exe"},clear=True), patch.object(launch,"_trusted_windows_demo_browser",return_value=None):
        assert "SHIPREADY_CHROMIUM_EXECUTABLE" not in launch._demo_env()