#
# Copyright (c) 2024–2025, LiveKit (adapted from Daily)
#
# SPDX-License-Identifier: BSD 2-Clause License
#

"""Webhook server to handle dial-out requests and start the voice bot.

This server provides endpoints for initiating outbound calls:
- /dialout: Main endpoint that receives dial-out requests with phone number
- /health: Health check endpoint

The server automatically detects the environment (local vs production) and routes
bot starting requests accordingly:
- Local: Uses internal bot starting logic
- Production: Calls Pipecat Cloud API

All call data (room_name, url, token, dialout_settings) flows through the body parameter
to ensure consistency between local and cloud deployments.
"""

import os
from contextlib import asynccontextmanager

import aiohttp
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from loguru import logger

from server_utils import (
    AgentRequest,
    create_livekit_room,  # Fixed: Use LiveKit room creation
    dialout_request_from_request,
    start_bot_local,
    start_bot_production,
)

load_dotenv()

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage application lifecycle and shared resources.

    Creates a shared aiohttp session for making HTTP requests to bot endpoints.
    The session is reused across requests for better performance through connection pooling.
    """
    # Create shared HTTP session for bot API calls
    app.state.http_session = aiohttp.ClientSession()
    logger.info("Created shared HTTP session")
    yield
    # Clean up: close the session on shutdown
    await app.state.http_session.close()
    logger.info("Closed shared HTTP session")

app = FastAPI(lifespan=lifespan)

@app.post("/dialout")
async def handle_dialout_request(request: Request) -> JSONResponse:
    """Handle dial-out request.

    This endpoint:
    1. Receives dial-out request with phone number
    2. Creates a LiveKit room config (token, etc.)
    3. Starts the bot (locally or via Pipecat Cloud based on ENVIRONMENT)
    4. Returns room details for the client

    Returns:
        JSONResponse with room_name, url, and token
    """
    logger.debug("Received dial-out request")

    dialout_request = await dialout_request_from_request(request)

    livekit_room_config = await create_livekit_room(dialout_request)  # Fixed: LiveKit room creation (no session needed)

    agent_request = AgentRequest(  # Fixed: Use url and room_name for LiveKit
        url=livekit_room_config.url,
        room_name=livekit_room_config.room_name,
        token=livekit_room_config.token,
        dialout_settings=dialout_request.dialout_settings,
        is_sip=True,
    )

    try:
        if os.getenv("ENV") == "production":
            await start_bot_production(agent_request, request.app.state.http_session)
        else:
            await start_bot_local(agent_request, request.app.state.http_session)
    except Exception as e:
        logger.error(f"Error starting bot: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to start bot: {str(e)}")

    return JSONResponse(  # Fixed: Use LiveKit fields; to_number instead of sip_uri
        {
            "status": "success",
            "room_name": livekit_room_config.room_name,
            "url": livekit_room_config.url,
            "token": livekit_room_config.token,
            "to_number": dialout_request.dialout_settings.to_number,
        }
    )

@app.post("/join")
async def handle_join_request(request: Request) -> JSONResponse:
    """Handle join request for WebRTC testing.

    This endpoint:
    1. Receives request with room_name (optional)
    2. Creates a LiveKit room config (token, etc.)
    3. Starts the bot without dialout settings
    4. Returns room details for the client
    """
    logger.debug("Received join request")
    data = await request.json()
    room_name = data.get("room_name", "webrtc-test-room")

    # Generate token for the bot
    from server_utils import generate_token
    token = generate_token(room_name)
    
    # Generate a separate token for the user (manual tester)
    user_token = generate_token(room_name)
    
    url = os.getenv("LIVEKIT_URL")
    
    agent_request = AgentRequest(
        url=url,
        room_name=room_name,
        token=token,
        dialout_settings=None,
    )

    try:
        if os.getenv("ENV") == "production":
            await start_bot_production(agent_request, request.app.state.http_session)
        else:
            await start_bot_local(agent_request, request.app.state.http_session)
    except Exception as e:
        logger.error(f"Error starting bot: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to start bot: {str(e)}")

    return JSONResponse(
        {
            "status": "success",
            "room_name": room_name,
            "url": url,
            "bot_token": token,
            "user_token": user_token
        }
    )

# @app.post("/webhook")
# async def handle_livekit_webhook(request: Request):
#     """Handle incoming webhooks from LiveKit Cloud."""
#     from livekit import api
    
#     # 1. Verify the webhook signature
#     auth_token = request.headers.get("Authorization")
#     if not auth_token:
#         raise HTTPException(status_code=401, detail="Missing Authorization header")

#     api_key = os.getenv("LIVEKIT_API_KEY")
#     api_secret = os.getenv("LIVEKIT_API_SECRET")
    
#     receiver = api.WebhookReceiver(api.TokenVerifier(api_key, api_secret))
    
#     try:
#         body = await request.body()
#         event = receiver.receive(body.decode(), auth_token)
#         logger.info(f"Event : {event}")
#     except Exception as e:
#         logger.error(f"Error verifying webhook: {e}")
#         raise HTTPException(status_code=401, detail="Invalid webhook signature")

#     # 2. Handle 'room_started' event
#     if event.event == "room_started":
#         room_name = event.room.name
#         logger.info(f"LiveKit room started: {room_name}")
        
#         # Check if this is an inbound SIP room (based on your naming convention)
#         # e.g., if your dispatch rule names rooms "incoming-..."
#         # Or just join ANY room that starts.
        
#         # Generate token and config
#         from server_utils import generate_token
#         token = generate_token(room_name)
#         url = os.getenv("LIVEKIT_URL")

#         agent_request = AgentRequest(
#             url=url,
#             room_name=room_name,
#             token=token,
#             dialout_settings=None, # Inbound call = No dialout settings needed
#             is_sip=True,
#         )

#         # Spawn the bot
#         try:
#             if os.getenv("ENV") == "production":
#                 await start_bot_production(agent_request, request.app.state.http_session)
#             else:
#                 await start_bot_local(agent_request, request.app.state.http_session)
#             logger.info(f"Spawned bot for inbound room: {room_name}")
#         except Exception as e:
#             logger.error(f"Failed to spawn bot for inbound room: {e}")

#     return {"status": "ok"}

@app.get("/health")
async def health_check():
    """Health check endpoint.

    Returns:
        dict: Status indicating server health
    """
    return {"status": "healthy"}

if __name__ == "__main__":
    # Run the server
    port = int(os.getenv("PORT", "8080"))
    logger.info(f"Starting server on port {port}")
    uvicorn.run("server:app", host="0.0.0.0", port=port, reload=True)