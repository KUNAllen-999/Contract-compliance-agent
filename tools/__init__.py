"""Agent 工具层：集中管理 tool 名称与日后可扩充的 handler。

目前执行逻辑仍在 agent_router.route_and_answer；此包提供单一来源的 tool 清单，
供 router 验证与文件使用。未来可将各 tool 的执行函式迁入此包（如 tools.rag, tools.web）。
"""
from agent_router import SUPPORTED_TOOLS

__all__ = ["SUPPORTED_TOOLS"]
