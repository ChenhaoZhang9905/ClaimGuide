import asyncio, sys
from backend.mcp.client import call_mcp_tool,list_mcp_tools

async def main():
    base = "http://localhost:8000/mcp/search"          # 独立模式：直接指向端口，无路径前缀
    tools = await list_mcp_tools(base)
    print(f"已注册工具：{[t['name'] for t in tools]}\n")

asyncio.run(main())