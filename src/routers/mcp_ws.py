"""
MCP WebSocket Router

WebSocket endpoint for MCP client connections.
"""

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Depends
from typing import Optional, Set
import asyncio
import logging
import json
from datetime import datetime

from ..mcp.connection_manager import ConnectionManager
from ..mcp.auth_jwt import MCPJWTAuth, JWTAuthConfig
from ..mcp.protocol_handler import MCPProtocolHandler
from ..mcp.audit_integration import SimpleAuditLogger
from ..core.config import settings

logger = logging.getLogger(__name__)

router = APIRouter()

# 全局单例
connection_manager = ConnectionManager()
protocol_handler = MCPProtocolHandler()


@router.websocket("/mcp/v1")
async def mcp_websocket_endpoint(
    websocket: WebSocket,
    token: Optional[str] = None,
    registry = Depends(lambda: None)  # Will be injected
):
    """
    MCP WebSocket端点

    连接URL: ws://localhost:8000/mcp/v1?token=xxx
    或通过header: Authorization: Bearer xxx

    Args:
        websocket: FastAPI WebSocket connection
        token: JWT token (from query param)
        registry: MCP Registry (injected dependency)
    """

    # 如果registry没有注入，使用全局注册表
    if registry is None:
        from ..core.dependencies import get_mcp_registry
        registry = get_mcp_registry()

    if not registry:
        logger.error("MCP Registry not available")
        await websocket.close(code=1011, reason="Server not ready")
        return

    # 初始化认证器（委托给 membership 服务）
    auth_config = JWTAuthConfig(
        membership_url=settings.membership_service_url,
        required_scope="mcp"
    )
    auth = MCPJWTAuth(auth_config)

    # 认证客户端（委托给 membership 服务）
    client_info = await auth.authenticate_websocket(websocket)
    if not client_info:
        return

    # 保存原始JWT token用于后续API调用
    token = websocket.query_params.get("token")
    auth_header = websocket.headers.get("authorization", "")
    if not token and auth_header.startswith("Bearer "):
        token = auth_header[7:]

    if not token:
        logger.error("JWT token not found in WebSocket connection")
        await websocket.close(code=4001, reason="Missing token")
        return

    client_id = client_info["client_id"]

    # 初始化审计日志（传递JWT token用于后续API调用）
    audit_logger = SimpleAuditLogger(registry, jwt_token=token)

    # 记录连接事件
    tenant_id = client_info.get("tenant_id")
    member_id = client_info.get("member_id")

    if tenant_id and member_id:
        await audit_logger.log_operation(
            tenant_id=tenant_id,
            member_id=member_id,
            action="WEBSOCKET_CONNECT",
            category="AUTH",  # WebSocket connection is an authentication event
            metadata={
                "client_id": client_id,
                "client_name": client_info.get("name"),
                "request_ip": websocket.client.host if websocket.client else None
            }
        )

    # 接受连接
    await connection_manager.connect(websocket, client_id, client_info)

    logger.info(
        f"Active connections: {connection_manager.get_connection_count()}"
    )

    # 准备上下文（包含JWT token用于工具调用）
    context = {
        "client_id": client_id,
        "client_info": client_info,
        "jwt_token": token,  # 保存JWT token用于后续API调用
        "registry": registry,
        "audit_logger": audit_logger,
        "provider_manager": getattr(websocket.app, "provider_manager", None),
        "mongodb": getattr(websocket.app, "mongodb", None),
    }

    message_semaphore = asyncio.Semaphore(8)
    send_lock = asyncio.Lock()
    active_tasks: Set[asyncio.Task] = set()

    async def _safe_send_error(
        message_id: Optional[int],
        code: int,
        error_message: str,
    ):
        await connection_manager.send_message(
            client_id,
            {
                "jsonrpc": "2.0",
                "id": message_id,
                "error": {
                    "code": code,
                    "message": error_message
                }
            }
        )

    async def process_message(raw_data: str):
        async with message_semaphore:
            message = None
            message_id = None
            try:
                message = json.loads(raw_data)
                message_id = message.get("id") if isinstance(message, dict) else None
                logger.debug("Received MCP message from %s", client_id)

                response = await protocol_handler.handle_message(message, context)

                if response:
                    async with send_lock:
                        sent = await connection_manager.send_message(client_id, response)
                        if not sent:
                            return

                    if message.get("method") == "tools/call":
                        await _log_tool_execution(
                            message, response, client_info, audit_logger
                        )

            except json.JSONDecodeError as e:
                logger.error(f"Invalid JSON from {client_id}: {e}")
                await _safe_send_error(None, -32700, "Parse error")

            except Exception as e:
                logger.error(f"Error handling message from {client_id}: {e}")
                await _safe_send_error(
                    message_id,
                    -32603,
                    "Internal error"
                )

    def task_done(task: asyncio.Task):
        active_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            logger.error(f"Unhandled error in MCP message processing: {exc}", exc_info=exc)

    try:
        # 消息循环
        while True:
            data = await websocket.receive_text()
            task = asyncio.create_task(process_message(data))
            active_tasks.add(task)
            task.add_done_callback(task_done)

    except WebSocketDisconnect:
        logger.info(f"WebSocket disconnected: {client_id}")

    except Exception as e:
        logger.error(f"WebSocket error: {e}")

    finally:
        for task in list(active_tasks):
            task.cancel()
        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)

        # 清理
        connection_manager.disconnect(client_id, websocket)

        logger.info(
            f"Active connections: {connection_manager.get_connection_count()}"
        )

        # 记录断开事件
        if tenant_id and member_id:
            await audit_logger.log_operation(
                tenant_id=tenant_id,
                member_id=member_id,
                action="WEBSOCKET_DISCONNECT",
                category="AUTH",  # WebSocket disconnection is an authentication event
                metadata={
                    "client_id": client_id,
                    "client_name": client_info.get("name")
                }
            )


async def _log_tool_execution(
    request_message: dict,
    response_message: dict,
    client_info: dict,
    audit_logger: SimpleAuditLogger
):
    """
    记录工具执行审计

    Args:
        request_message: Original request message
        response_message: Response message
        client_info: Client information
        audit_logger: Audit logger instance
    """
    try:
        tenant_id = client_info.get("tenant_id")
        member_id = client_info.get("member_id")

        if not tenant_id or not member_id:
            return

        params = request_message.get("params", {})
        tool_name = params.get("name", "")
        arguments = params.get("arguments", {})
        if tool_name == "document-export.convert_markdown":
            arguments = {}

        result = response_message.get("result", {})
        is_error = bool(response_message.get("error")) or result.get("isError", False)

        if is_error:
            content = result.get("content", [{}])[0]
            error_msg = content.get("text") if content else "Unknown error"
            action = "MCP_TOOL_CALL_ERROR"
        else:
            error_msg = None
            action = "MCP_TOOL_CALL_SUCCESS"

        await audit_logger.log_operation(
            tenant_id=tenant_id,
            member_id=member_id,
            action=action,
            category="ACCESS",  # Tool calls are access control events
            arguments=arguments,
            success=not is_error,
            error_message=error_msg
        )
    except Exception as e:
        logger.error(f"Failed to log tool execution: {e}")
