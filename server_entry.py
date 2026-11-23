#!/usr/bin/env python3
"""全局 MCP 入口：不依赖 cwd，可被任意项目的 MCP 客户端直接指向。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from handoff_mcp.__main__ import main  # noqa: E402

if __name__ == "__main__":
    main()
