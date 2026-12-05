# backend/mcp/hello_mcp.py：最小 MCP Server（最小可运行示例，不依赖任何模型）

from mcp.server.fastmcp import FastMCP

mcp = FastMCP(name="HelloServer", stateless_http=True, json_response=True)


@mcp.tool()
async def add(a: int, b: int) -> int:
    """把两个整数相加（演示 MCP 工具的最小形态）"""
    return a + b


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(mcp.streamable_http_app(), host="0.0.0.0", port=8001)

