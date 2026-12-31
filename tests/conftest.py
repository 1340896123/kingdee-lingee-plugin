"""Linux 测试使用独立临时加密密钥；Windows 保留原有 DPAPI 测试路径。"""

import sys

import pytest
from cryptography.fernet import Fernet


@pytest.fixture(autouse=True)
def isolated_linux_config_key(monkeypatch):
    if sys.platform != "win32":
        monkeypatch.setenv("LINGEE_CONFIG_KEY", Fernet.generate_key().decode("ascii"))
