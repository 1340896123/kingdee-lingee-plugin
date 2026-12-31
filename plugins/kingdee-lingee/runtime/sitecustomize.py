"""仅为 app_build_runtime 启动的 Python 进程加载环境适配。"""

import os
import sys

if os.environ.get("LINGEE_APP_BUILD_RUNTIME") == "1":
    try:
        from app_build_bridge import install
        install()
    except Exception as exc:
        # 配置适配失败时停止，避免原脚本意外使用灵基客户端的另一份环境。
        sys.stderr.write(f"app-build 环境适配失败：{type(exc).__name__}: {exc}\n")
        sys.stderr.flush()
        os._exit(2)
