"""MCP 大结果的临时下载口（``/api/mcp/artifacts/{id}``）。

**为什么这个口没有身份验证。**
链接是要给用户直接在浏览器里打开的 —— 浏览器带不上 MCP 的 bearer 令牌。
所以**链接本身是凭据**：32 字符随机串 + 短期有效（见
``app/mcp/artifacts.py``）。过期即删，并回 ``no-store`` 与
``no-referrer``，不让它经缓存或 Referer 扩散。

路径必须在 ``/api/`` 下：nginx 的 ``location ~ ^/api/mcp`` 才会把它转给
后端（否则落到前端回退，拿到的是一段 HTML）。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.mcp import artifacts

router = APIRouter(tags=["MCP"])


@router.get(artifacts.ARTIFACT_URL_PATH + "/{artifact_id}", include_in_schema=False)
def download_artifact(artifact_id: str):
    """下载一次工具调用留下的完整结果。"""
    path = artifacts.resolve(artifact_id)
    if path is None:
        raise HTTPException(status_code=404, detail="链接已失效或不存在")
    return FileResponse(
        path,
        media_type="application/json; charset=utf-8",
        filename=f"{artifact_id}.json",
        headers={"Cache-Control": "no-store",
                 "Referrer-Policy": "no-referrer",
                 "X-Content-Type-Options": "nosniff"},
    )
