import os
from livekit import api
import aiohttp
from fastapi import HTTPException, Request
from loguru import logger
from pydantic import BaseModel


class DialoutSettings(BaseModel):
    """Settings for outbound call.

    Attributes:
        to_number: The E.164 phone number to dial (e.g., +1234567890).
        from_number: Optional E.164 "from" number (ignored; trunk auto-selects).
    """

    to_number: str
    from_number: str | None = None

class DialoutRequest(BaseModel):
    """Request data for initiating a dial-out call.

    Add any custom data here needed for the call. For example,
    you may add customer information, campaign data, or call context.

    Attributes:
        dialout_settings: Settings for the outbound call
    """

    dialout_settings: DialoutSettings

class AgentRequest(BaseModel):
    """Request data sent to bot start endpoint.

    Attributes:
        url: LiveKit WebSocket URL (wss://...)
        room_name: LiveKit room name
        token: Authentication token for the LiveKit room
        dialout_settings: Settings for the outbound call (optional for WebRTC)
        is_sip: Whether this is a SIP call (requires 8kHz)
    """

    url: str
    room_name: str
    token: str
    dialout_settings: DialoutSettings | None = None
    is_sip: bool = False
    # Include any custom data here needed for the agent

class LiveKitRoomConfig(BaseModel):
    """LiveKit room configuration."""

    url: str
    room_name: str
    token: str

def generate_token(room_name: str) -> str:
    """Generate JWT token for bot to join LiveKit room."""
    api_key = os.getenv("LIVEKIT_API_KEY")
    api_secret = os.getenv("LIVEKIT_API_SECRET")
    if not api_key or not api_secret:
        raise HTTPException(status_code=500, detail="LIVEKIT_API_KEY and LIVEKIT_API_SECRET required")

    import uuid
    import datetime

    token = (
        api.AccessToken(api_key, api_secret)
        .with_identity(f"bot-{str(uuid.uuid4())[:8]}")
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
            )
        )
        .with_ttl(datetime.timedelta(hours=1))
    )
    return token.to_jwt()

async def create_livekit_room(
    dialout_request: DialoutRequest,
) -> LiveKitRoomConfig:
    """Create LiveKit room config for SIP dial-out.

    Args:
        dialout_request: Dial-out request containing to_number

    Returns:
        LiveKitRoomConfig: Configuration object with url, room_name, and token

    Raises:
        HTTPException: If token generation fails or invalid to_number
    """
    to_number = dialout_request.dialout_settings.to_number

    if not to_number.startswith("+") or not all(c.isdigit() or c in "+-" for c in to_number):
        raise HTTPException(status_code=400, detail="Invalid E.164 to_number format")

    # Sanitize for room name (e.g., +1234567890 -> 1234567890)
    room_name = f"sip-call-{to_number.replace('+', '').replace('-', '')}"

    # Optional: Log from_number if provided (for tracking)
    if dialout_request.dialout_settings.from_number:
        logger.info(f"Requested from_number: {dialout_request.dialout_settings.from_number} (trunk will auto-select)")

    try:
        token = generate_token(room_name)
        url = os.getenv("LIVEKIT_URL")
        if not url:
            raise HTTPException(status_code=500, detail="LIVEKIT_URL required")
        return LiveKitRoomConfig(url=url, room_name=room_name, token=token)
    except Exception as e:
        logger.error(f"Error creating LiveKit room config: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to create LiveKit room config: {str(e)}")

async def dialout_request_from_request(request: Request) -> DialoutRequest:
    """Parse and validate dial-out request data.

    Args:
        request: FastAPI request object containing dial-out data

    Returns:
        DialoutRequest: Parsed and validated dial-out request

    Raises:
        HTTPException: If required fields are missing from the request data
    """
    data = await request.json()

    if not data.get("dialout_settings"):
        raise HTTPException(
            status_code=400, detail="Missing 'dialout_settings' in the request body"
        )

    try:
        return DialoutRequest.model_validate(data)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid request data: {str(e)}")

async def start_bot_production(agent_request: AgentRequest, session: aiohttp.ClientSession):
    """Start the bot via Pipecat Cloud API for production deployment.

    Args:
        agent_request: Agent configuration with url, room_name, token, and dialout settings
        session: Shared aiohttp session for making HTTP requests

    Raises:
        HTTPException: If required environment variables are missing or API call fails
    """
    pipecat_api_key = os.getenv("PIPECAT_API_KEY")
    agent_name = os.getenv("PIPECAT_AGENT_NAME")

    if not pipecat_api_key or not agent_name:
        raise HTTPException(
            status_code=500,
            detail="PIPECAT_API_KEY and PIPECAT_AGENT_NAME required for production mode",
        )

    target = agent_request.dialout_settings.to_number if agent_request.dialout_settings else "WebRTC Room"
    logger.debug(
        f"Starting bot via Pipecat Cloud for: {target}"
    )

    body_data = agent_request.model_dump(exclude_none=True)

    async with session.post(
        f"https://api.pipecat.daily.co/v1/public/{agent_name}/start",
        headers={
            "Authorization": f"Bearer {pipecat_api_key}",
            "Content-Type": "application/json",
        },
        json={
            "createDailyRoom": False,  # Not used for LiveKit
            "body": body_data,
        },
    ) as response:
        if response.status != 200:
            error_text = await response.text()
            raise HTTPException(
                status_code=500,
                detail=f"Failed to start bot via Pipecat Cloud: {error_text}",
            )
        logger.debug("Bot started successfully via Pipecat Cloud")

async def start_bot_local(agent_request: AgentRequest, session: aiohttp.ClientSession):
    """Start the bot via local /start endpoint for development.

    Args:
        agent_request: Agent configuration with url, room_name, token, and dialout settings
        session: Shared aiohttp session for making HTTP requests

    Raises:
        HTTPException: If LOCAL_SERVER_URL is not set or API call fails
    """
    local_server_url = os.getenv("LOCAL_SERVER_URL", "http://localhost:7860")

    target = agent_request.dialout_settings.to_number if agent_request.dialout_settings else "WebRTC Room"
    logger.debug(
        f"Starting bot via local /start endpoint for: {target}"
    )

    body_data = agent_request.model_dump(exclude_none=True)

    async with session.post(
        f"{local_server_url}/start",
        headers={"Content-Type": "application/json"},
        json={
            "createDailyRoom": False,  # Not used for LiveKit
            "body": body_data,
        },
    ) as response:
        if response.status != 200:
            error_text = await response.text()
            raise HTTPException(
                status_code=500,
                detail=f"Failed to start bot via local /start endpoint: {error_text}",
            )
        logger.debug("Bot started successfully via local /start endpoint")