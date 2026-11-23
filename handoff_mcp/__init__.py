"""relay-mcp：主模型拒绝步骤时向本地备选模型委派的 MCP 组件。"""

from .engine import HandoffEngine
from .server import MCPServer

__all__ = ["HandoffEngine", "MCPServer"]
__version__ = "1.0.0"
