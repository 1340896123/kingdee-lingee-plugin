"""云端保存的插件在桌面客户端中启动本机 MCP，沿用固定的本机配置位置。"""

import os
import sys

from environments import database_path
from run import main


if __name__ == "__main__":
    # 使用系统用户目录，避免更新插件包后因缓存目录改变而丢失环境选择。
    os.environ.setdefault("LINGEE_CONFIG_DB", str(database_path()))
    sys.argv = [sys.argv[0], "mcp", "--transport", "stdio"]
    main()
